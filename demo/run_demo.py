"""Run the whole print shop with no WhatsApp account, no Telegram bot and no
printer — just a browser.

    python demo/run_demo.py     →     http://127.0.0.1:8080

What is fake:
  * the WhatsApp bridge   → the left pane of the page IS the customer's phone
  * the Telegram admin bot→ the right pane IS the owner's chat, buttons and all
  * the printer           → demo/lp writes the job into demo/printed/

What is real: everything in between. The same webhook, the same conversation
state machine, the same phone lock, the same SQLite store, the same ink
estimator, the same tools_print (which really does convert with LibreOffice
before "printing"). No demo-only branches were added to the library code — if
this works, the product works.
"""
import asyncio
import json
import os
import sys
import time
from pathlib import Path

DEMO_DIR = Path(__file__).resolve().parent
ROOT = DEMO_DIR.parent

# Point the library at demo paths BEFORE importing it: wa_handler reads FILES_DIR
# and PRICES_PATH at import time, and tools_print resolves `lp` through PATH.
os.environ.setdefault("WA_FILES_DIR", str(DEMO_DIR / "files"))
os.environ.setdefault("PRICES_PATH", str(ROOT / "prices.yaml"))
os.environ.setdefault("WA_DB_PATH", str(DEMO_DIR / "demo.db"))
os.environ["PATH"] = f"{DEMO_DIR}{os.pathsep}{os.environ.get('PATH', '')}"
sys.path.insert(0, str(ROOT))

from aiohttp import web                                    # noqa: E402
import requests                                            # noqa: E402

from clippy import tools_print, wa_store                   # noqa: E402
from clippy.__main__ import _parse_admin_text              # noqa: E402
from clippy.admin import handle_print_callback             # noqa: E402
from clippy.wa_handler import start_wa_server              # noqa: E402
from clippy.wa_scheduler import run_wa_stale_loop          # noqa: E402

CUSTOMER_PHONE = "5215550001111"
ADMIN_CHAT_ID = 1
# Deliberately NOT the production defaults (5001 / 8080): the demo is meant to be
# runnable on a box where the real thing is already listening.
WEBHOOK_PORT = int(os.environ.get("WA_WEBHOOK_PORT", 5055))
DEMO_PORT = int(os.environ.get("DEMO_PORT", 8123))
BRIDGE_URL = f"http://127.0.0.1:{DEMO_PORT}"      # clippy POSTs /send here

# ── The two chats, held in memory ──────────────────────────────────────────

customer_chat: list[dict] = []      # {from: shop|me, text}
admin_chat: list[dict] = []         # {id, text, buttons: [[{text, data}]] | None}
_next_admin_id = [100]


def _customer_say(sender: str, text: str) -> None:
    customer_chat.append({"from": sender, "text": text})


def _keyboard_to_json(markup) -> list | None:
    """InlineKeyboardMarkup → plain data the page can render as buttons."""
    if markup is None:
        return None
    return [[{"text": b.text, "data": b.callback_data} for b in row]
            for row in markup.inline_keyboard]


class FakeBot:
    """Stands in for telegram.Bot. wa_handler and wa_scheduler only ever call
    send_message on it, so that is all there is to implement."""

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
        _next_admin_id[0] += 1
        msg = {"id": _next_admin_id[0], "text": text,
               "buttons": _keyboard_to_json(reply_markup)}
        admin_chat.append(msg)
        return msg


class FakeMessage:
    def __init__(self, msg: dict):
        self._msg = msg
        self.message_id = msg["id"]
        self.chat_id = ADMIN_CHAT_ID

    async def reply_text(self, text, parse_mode=None, reply_markup=None):
        _next_admin_id[0] += 1
        admin_chat.append({"id": _next_admin_id[0], "text": text,
                           "buttons": _keyboard_to_json(reply_markup)})


class FakeQuery:
    """Stands in for telegram.CallbackQuery, so admin.py runs untouched."""

    def __init__(self, msg: dict, data: str):
        self._msg = msg
        self.data = data
        self.message = FakeMessage(msg)

    async def answer(self):
        pass

    async def edit_message_text(self, text, parse_mode=None, reply_markup=None):
        self._msg["text"] = text
        self._msg["buttons"] = _keyboard_to_json(reply_markup)

    async def edit_message_reply_markup(self, reply_markup):
        self._msg["buttons"] = _keyboard_to_json(reply_markup)


# ── Demo HTTP surface ──────────────────────────────────────────────────────

async def demo_send(request: web.Request) -> web.Response:
    """POST /send — this is the bridge endpoint clippy calls to reply to the
    customer. Instead of WhatsApp, it lands in the left pane."""
    data = await request.json()
    _customer_say("shop", data.get("message", ""))
    return web.json_response({"ok": True})


async def customer_message(request: web.Request) -> web.Response:
    """The customer typed / attached something in the browser."""
    reader = await request.multipart()
    body, media_path = "", None

    async for part in reader:
        if part.name == "body":
            body = (await part.text()).strip()
        elif part.name == "file" and part.filename:
            # Stage it exactly where the real bridge stages downloaded media:
            # inside FILES_DIR. The webhook rejects anything outside it.
            files_dir = Path(os.environ["WA_FILES_DIR"])
            incoming = files_dir / f"incoming_{int(time.time() * 1000)}"
            incoming.mkdir(parents=True, exist_ok=True)
            dest = incoming / Path(part.filename).name
            with open(dest, "wb") as fh:
                while chunk := await part.read_chunk():
                    fh.write(chunk)
            media_path = str(dest)

    if body:
        _customer_say("me", body)
    if media_path:
        _customer_say("me", f"📎 {Path(media_path).name}")

    await asyncio.to_thread(
        requests.post,
        f"http://127.0.0.1:{WEBHOOK_PORT}/wa/incoming",
        json={"from": CUSTOMER_PHONE, "body": body,
              "media_path": media_path, "timestamp": int(time.time())},
        timeout=10)
    return web.json_response({"ok": True})


async def admin_click(request: web.Request) -> web.Response:
    """The owner pressed one of the inline buttons."""
    data = await request.json()
    msg = next((m for m in admin_chat if m["id"] == data["id"]), None)
    if msg is None:
        return web.json_response({"ok": False})
    await handle_print_callback(FakeQuery(msg, data["data"]),
                                request.app["wa_conn"], BRIDGE_URL)
    return web.json_response({"ok": True})


async def admin_text(request: web.Request) -> web.Response:
    """The owner typed a command ('p001 aprobar 45'). Same parser the real
    standalone runner uses."""
    data = await request.json()
    text = (data.get("text") or "").strip()
    _next_admin_id[0] += 1
    admin_chat.append({"id": _next_admin_id[0], "text": f"🧑 {text}", "buttons": None})

    parsed = _parse_admin_text(text)
    if parsed is None:
        _next_admin_id[0] += 1
        admin_chat.append({
            "id": _next_admin_id[0],
            "text": "No entendí. Comandos: `p001 aprobar 45` · `p001 pagado 20` · "
                    "`p001 listo` · `p001 entregado` · `p001 cancelado`",
            "buttons": None})
        return web.json_response({"ok": True})

    tool, args = parsed
    result = await asyncio.to_thread(
        tools_print.dispatch, request.app["wa_conn"], BRIDGE_URL, tool, args)
    _next_admin_id[0] += 1
    admin_chat.append({"id": _next_admin_id[0], "text": result, "buttons": None})
    return web.json_response({"ok": True})


async def state(request: web.Request) -> web.Response:
    printed_dir = DEMO_DIR / "printed"
    printed = sorted(p.name for p in printed_dir.glob("*")
                     if p.is_file() and not p.name.endswith(".opts")) \
        if printed_dir.exists() else []
    return web.json_response({"customer": customer_chat, "admin": admin_chat,
                              "printed": printed})


async def index(request: web.Request) -> web.Response:
    return web.Response(text=(DEMO_DIR / "index.html").read_text(encoding="utf-8"),
                        content_type="text/html")


# ── Wiring ─────────────────────────────────────────────────────────────────

async def main() -> None:
    (DEMO_DIR / "files").mkdir(exist_ok=True)
    (DEMO_DIR / "printed").mkdir(exist_ok=True)

    wa_conn = wa_store.wa_connect(os.environ["WA_DB_PATH"])
    wa_store.wa_init_db(wa_conn)
    bot = FakeBot()

    app = web.Application()
    app["wa_conn"] = wa_conn
    app.router.add_get("/", index)
    app.router.add_post("/send", demo_send)              # ← clippy calls this
    app.router.add_post("/demo/customer", customer_message)
    app.router.add_post("/demo/click", admin_click)
    app.router.add_post("/demo/admin_text", admin_text)
    app.router.add_get("/demo/state", state)

    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", DEMO_PORT).start()

    # The real webhook + the real stale-order loop, unmodified.
    asyncio.create_task(start_wa_server(
        wa_conn, bot, ADMIN_CHAT_ID, BRIDGE_URL, WEBHOOK_PORT, frozenset()))
    asyncio.create_task(run_wa_stale_loop(wa_conn, bot, ADMIN_CHAT_ID))

    print(f"\n  Clippy demo → http://127.0.0.1:{DEMO_PORT}\n"
          f"  jobs land in {DEMO_DIR / 'printed'}\n"
          f"  state in {os.environ['WA_DB_PATH']} (delete it to start over)\n")
    await asyncio.Event().wait()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
