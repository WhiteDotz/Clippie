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

from telegram import Update
from telegram.ext import Application, CallbackQueryHandler, ContextTypes

from clippy import wa_store
from clippy.admin import handle_print_callback
from clippy.wa_handler import start_wa_server
from clippy.wa_scheduler import run_wa_stale_loop

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(message)s")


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

    application = Application.builder().token(token).build()
    application.add_handler(CallbackQueryHandler(on_callback))

    async def post_init(app: Application) -> None:
        asyncio.create_task(start_wa_server(
            wa_conn, app.bot, chat_id, bridge_url, port, admin_phones))
        asyncio.create_task(run_wa_stale_loop(wa_conn, app.bot, chat_id))

    application.post_init = post_init
    application.run_polling()


if __name__ == "__main__":
    main()
