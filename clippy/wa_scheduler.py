import asyncio
import logging
from clippy import wa_store
from clippy.wa_handler import _make_order_keyboard, _escape_md


async def check_stale_orders(wa_conn, bot, chat_id: int,
                              nuevo_min: int = 120, aprobado_min: int = 240) -> None:
    stale = wa_store.get_stale_orders(wa_conn, nuevo_min, aprobado_min)
    for order in stale:
        mins = order["minutes_ago"]
        h, m = divmod(mins, 60)
        label = "sin aprobar" if order["status"] == "nuevo" else "sin imprimir"
        time_str = f"{h}h {m}m" if h else f"{m}m"
        keyboard = _make_order_keyboard(order["order_num"], order["total_price"])
        description = _escape_md(order["description"]) or "(sin descripción)"
        try:
            await bot.send_message(
                chat_id,
                f"⚠️ Pedido *{order['order_num']}* {label} ({time_str})\n"
                f"📝 {description}",
                parse_mode="Markdown",
                reply_markup=keyboard,
            )
        except Exception:
            logging.exception(
                "Fallo notificando stale order %s, reintentando sin Markdown", order["order_num"])
            await bot.send_message(
                chat_id,
                f"⚠️ Pedido {order['order_num']} {label} ({time_str})\n"
                f"📝 {order['description'] or '(sin descripción)'}",
                reply_markup=keyboard,
            )


async def run_wa_stale_loop(wa_conn, bot, chat_id: int, poll_minutes: int = 30) -> None:
    while True:
        try:
            await check_stale_orders(wa_conn, bot, chat_id)
        except Exception:
            logging.exception("wa_stale_loop error")
        await asyncio.sleep(poll_minutes * 60)
