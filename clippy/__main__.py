"""Runner standalone mínimo: webhook + loop de pedidos viejos + bot admin.

El flujo del cliente vive en WhatsApp (via bridge/); el control admin vive en
Telegram (notificaciones con botones inline). Config por variables de entorno:

    TELEGRAM_BOT_TOKEN   bot admin (BotFather)
    ADMIN_CHAT_ID        chat de Telegram que recibe/controla pedidos
    WA_DB_PATH           sqlite de pedidos (default ./wa.db)
    WA_BRIDGE_URL        REST del bridge Node (default http://127.0.0.1:3010)
    WA_WEBHOOK_PORT      puerto del webhook que consume el bridge (default 5001)
    ADMIN_PHONES         teléfonos (coma) que hablan en modo admin, no cliente
"""
import asyncio
import logging
import os
import re

from telegram import Update
from telegram.ext import (Application, CallbackQueryHandler, ContextTypes,
                          MessageHandler, filters)

from clippy import tools_print, wa_store
from clippy.admin import handle_print_callback
from clippy.wa_handler import start_wa_server
from clippy.wa_scheduler import run_wa_stale_loop

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(message)s")

# Comandos de texto del dueño en Telegram. Los botones inline cubren aprobar (al
# precio sugerido), rechazar y posponer; todo lo demás — aprobar a un precio que
# el estimador no sugirió, mover el pedido de estado, registrar un pago — llega
# como texto. Sin este handler, "¿a qué precio apruebo P001?" no tenía respuesta
# posible: el pedido quedaba trabado.
_ADMIN_CMD = re.compile(
    r"^\s*(?P<order>p\d+)\s+(?P<verb>aprobar|pagado|listo|entregado|cancelado)"
    r"(?:\s+(?P<arg>[\d.]+))?\s*$", re.IGNORECASE)

_VERB_STATUS = {"listo": "listo", "entregado": "entregado", "cancelado": "cancelado"}


def _parse_admin_text(text: str) -> tuple[str, dict] | None:
    """'P001 aprobar 45' → ('approve_print_order', {...}). None si no matchea."""
    m = _ADMIN_CMD.match(text or "")
    if not m:
        return None
    order_num = m.group("order").upper()
    verb = m.group("verb").lower()
    arg = m.group("arg")

    if verb == "aprobar":
        if arg is None:
            return None
        return "approve_print_order", {"order_num": order_num, "price": float(arg)}
    if verb == "pagado":
        if arg is None:
            return None
        return "register_print_payment", {"order_num": order_num, "amount": float(arg)}
    return "update_print_status", {"order_num": order_num, "status": _VERB_STATUS[verb]}


def main() -> None:
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat_id = int(os.environ["ADMIN_CHAT_ID"])
    db_path = os.environ.get("WA_DB_PATH", "wa.db")
    bridge_url = os.environ.get("WA_BRIDGE_URL", "http://127.0.0.1:3010")
    port = int(os.environ.get("WA_WEBHOOK_PORT", 5001))
    admin_phones = frozenset(
        x.strip() for x in os.environ.get("ADMIN_PHONES", "").split(",") if x.strip())

    wa_conn = wa_store.wa_connect(db_path)
    wa_store.wa_init_db(wa_conn)

    async def on_callback(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query.message.chat_id != chat_id:
            return
        await query.answer()
        if query.data.startswith("print:"):
            await handle_print_callback(query, wa_conn, bridge_url)

    async def on_admin_text(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        if update.effective_chat.id != chat_id:
            return
        parsed = _parse_admin_text(update.message.text)
        if parsed is None:
            return
        tool, args = parsed
        result = await asyncio.to_thread(
            tools_print.dispatch, wa_conn, bridge_url, tool, args)
        await update.message.reply_text(result)

    application = Application.builder().token(token).build()
    application.add_handler(CallbackQueryHandler(on_callback))
    application.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, on_admin_text))

    async def post_init(app: Application) -> None:
        asyncio.create_task(start_wa_server(
            wa_conn, app.bot, chat_id, bridge_url, port, admin_phones))
        asyncio.create_task(run_wa_stale_loop(wa_conn, app.bot, chat_id))

    application.post_init = post_init
    application.run_polling()


if __name__ == "__main__":
    main()
