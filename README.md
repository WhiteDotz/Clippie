# Clippy — WhatsApp print-shop assistant

Small production system that runs a print shop over WhatsApp: customers
send documents and a description in a chat; the owner approves, prices and
tracks every order from Telegram; printing goes straight to a CUPS printer.

Extracted as a standalone snapshot from a larger personal-assistant bot.
Databases and credentials are excluded; history is a single squashed commit.

## Try it in 30 seconds — no WhatsApp, no printer

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python demo/run_demo.py      # → http://127.0.0.1:8123
```

One page, two panes: the left is the customer's phone, the right is the
owner's Telegram (inline buttons and all). Send a PDF, watch it get priced by
ink coverage, approve it, and find the print job waiting in `demo/printed/`.

Only three things are faked — the WhatsApp bridge, the Telegram bot and the
printer. Everything between them is the product, unmodified: same webhook,
same state machine, same store, same ink estimator, same printing path. See
[`demo/README.md`](demo/README.md).

## How it works

```
customer ──WhatsApp──▶ bridge/ (Node, Baileys) ──HTTP──▶ clippy webhook (aiohttp)
                                                            │  conversation state machine
                                                            │  orders in SQLite
                                                            ▼
owner ◀──Telegram (inline buttons: approve/price/reject)── admin bot
   │
   └── approve ▶ customer notified on WhatsApp ▶ lp/CUPS prints ▶ payment tracked
```

- **Bridge** (`bridge/index.js`) — Baileys keeps the WhatsApp session
  (QR pairing, auto-reconnect), downloads incoming media, and forwards
  every message as JSON to the Python webhook. Exposes `POST /send` so the
  Python side can reply. No Meta business API, no fees.
- **Conversation flow** (`clippy/wa_handler.py`, `clippy/wa_conv.py`) — a
  per-phone state machine: greet, collect one or many files (buffered, so a
  customer sending three files back-to-back doesn't lose two of them), ask
  color/size when missing, confirm, create the order. An `asyncio.Lock` per
  phone number serializes one customer's messages without blocking anyone
  else's. `media_path` arrives over an unauthenticated local webhook, so it
  is rejected unless it resolves inside the staging directory — it feeds
  `shutil.move` and `shutil.rmtree`.
- **AI order descriptions** (`clippy/wa_ai.py`) — free-text descriptions
  ("3 copies double-sided, the PDF in color") are parsed by a local CLI
  agent in non-interactive mode, with a second CLI as fallback and a
  keyword heuristic as the final fallback. The flow never blocks on AI:
  ~15-20 s latency is hidden behind a "processing" message.
- **Ink estimator** (`clippy/ink_estimator.py`) — rasterizes the document,
  measures ink coverage per page and suggests a price from a YAML
  catalog (`prices.yaml`: paper type × color × coverage bracket).
- **Admin on Telegram** (`clippy/admin.py`, `clippy/wa_scheduler.py`) —
  each new order posts to the owner's chat with inline buttons (approve at
  suggested price, edit price, reject, postpone). Anything the buttons don't
  cover is a text reply: `p001 aprobar 45`, `p001 pagado 20`, `p001 listo`.
  Stale orders re-notify after a configurable delay. Customers never see
  Telegram; the owner never needs WhatsApp Web open.
- **Printing** (`clippy/tools_print.py`) — sends to CUPS via `lp`; office
  formats are converted to PDF with headless LibreOffice first. Also
  tracks payments and debts per client.
- **Store** (`clippy/wa_store.py`) — SQLite: clients, orders, files,
  conversation state, payments.

## Setup

Bridge (Node ≥ 18):

```bash
cd bridge
npm install
node index.js      # first run prints a QR — scan it from WhatsApp > Linked devices
```

Python side:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

TELEGRAM_BOT_TOKEN=123:abc \
ADMIN_CHAT_ID=11111111 \
.venv/bin/python -m clippy
```

Environment variables (all optional except the two above): `WA_DB_PATH`,
`WA_BRIDGE_URL` (default `http://127.0.0.1:3010`), `WA_WEBHOOK_PORT`
(default 5001), `ADMIN_PHONES` (comma-separated numbers treated as admins,
not customers), `WA_FILES_DIR`, `PRINTER_NAME`, `PRICES_PATH`.

Tests:

```bash
.venv/bin/pip install pytest pytest-asyncio
.venv/bin/python -m pytest -q     # 207 tests, hermetic
```

## Design notes

- The webhook binds to `127.0.0.1` — bridge and Python are expected to
  share a host; nothing here is meant to face the internet.
- Order mutations only happen on explicit owner action (button press or
  admin command); the AI layer only ever fills in a *description*, it
  cannot approve, price or print anything.
- Money paths are validated in the store, not at the caller: a payment must
  be `> 0` (a negative one would inflate the customer's debt) and an order
  status must be one of the six known values (a typo would strand the order
  in a state no query matches).
- `GET /health` on the bridge reports the real WhatsApp connection state and
  answers 503 when the session is logged out. A bridge that has been logged
  out still accepts TCP connections while being unable to send or receive —
  a health check that only proves the port is open is worse than none.
- The Baileys session lives in `~/.wa-auth` (mode 700), outside the repo.
