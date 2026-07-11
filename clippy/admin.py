"""Lado admin (Telegram): callbacks de los botones inline que acompañan cada
notificación de pedido (aprobar / rechazar / editar precio / posponer).

Pensado para engancharse en una Application de python-telegram-bot ya
existente: registrá `handle_print_callback` para los callback_data con
prefijo `print:` (ver __main__.py para el cableado mínimo standalone).
"""
import asyncio

from clippy import tools_print, wa_store


async def handle_print_callback(query, wa_conn, bridge_url: str) -> None:
    """Procesa callbacks print:approve / print:reject / print:edit_price /
    print:postpone."""
    parts = query.data.split(":")
    action = parts[1]
    order_num = parts[2]

    if action == "approve":
        price_str = parts[3] if len(parts) > 3 else "0"
        price = float(price_str) if price_str != "0" else None
        if price is None:
            await query.edit_message_reply_markup(None)
            await query.message.reply_text(
                f"¿A qué precio apruebo *{order_num}*? Responde: `{order_num.lower()} aprobar <precio>`",
                parse_mode="Markdown")
        else:
            result = await asyncio.to_thread(
                tools_print.dispatch, wa_conn, bridge_url,
                "approve_print_order", {"order_num": order_num, "price": price})
            await query.edit_message_text(result, reply_markup=None)

    elif action == "reject":
        result = await asyncio.to_thread(
            tools_print.dispatch, wa_conn, bridge_url,
            "update_print_status", {"order_num": order_num, "status": "cancelado"})
        await query.edit_message_text(result, reply_markup=None)

    elif action == "edit_price":
        await query.edit_message_reply_markup(None)
        await query.message.reply_text(
            f"Editar precio para *{order_num}*. Responde: `{order_num.lower()} aprobar <nuevo_precio>`",
            parse_mode="Markdown")

    elif action == "postpone":
        await asyncio.to_thread(wa_store.snooze_order, wa_conn, order_num)
        await query.edit_message_text(f"⏰ *{order_num}* pospuesto 2h", parse_mode="Markdown",
                                      reply_markup=None)
