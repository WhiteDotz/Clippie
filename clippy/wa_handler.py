import asyncio
import os
import re
import shutil
from aiohttp import web
import requests
from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from clippy import wa_store, ink_estimator, wa_conv, wa_ai

FILES_DIR = os.environ.get("WA_FILES_DIR", os.path.join(os.getcwd(), "files"))
PRICES_PATH = os.environ.get(
    "PRICES_PATH", os.path.join(os.getcwd(), "prices.yaml"))

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
_DOC_EXTS = {".pdf", ".docx", ".doc"}

def _sanitize(name: str) -> str:
    return re.sub(r'[^\w\-.]', '_', name)[:100]


def _safe_media_path(media_path) -> str | None:
    """The bridge sends `media_path` over HTTP and the webhook is unauthenticated.
    That path ends up in `shutil.move` and in `shutil.rmtree(dirname(...))`, so a
    POST with an arbitrary path could move or DELETE anything on the host. Only
    paths inside FILES_DIR are accepted."""
    if not media_path:
        return None
    try:
        real = os.path.realpath(str(media_path))
        base = os.path.realpath(FILES_DIR)
    except (OSError, ValueError):
        return None
    if real != base and not real.startswith(base + os.sep):
        import logging
        logging.getLogger(__name__).warning(
            "media_path outside FILES_DIR, rejected: %r", media_path)
        return None
    return real


_MD_SPECIAL_RE = re.compile(r'([_*`\[])')


def _escape_md(text: str) -> str:
    """Escapa chars especiales de Markdown legacy de Telegram (_ * ` [).

    Sin esto, un nombre de archivo o descripción con un carácter especial
    suelto (ej. "informe_final.pdf") rompe el parser de Telegram
    (BadRequest: Can't parse entities) y aborta el mensaje completo.
    """
    return _MD_SPECIAL_RE.sub(r'\\\1', text or "")


def _cleanup_pending_file(file_path: str | None) -> None:
    if file_path:
        try:
            os.remove(file_path)
        except OSError:
            pass


def _make_order_keyboard(order_num: str, suggested_price: float | None) -> InlineKeyboardMarkup:
    """Construye el teclado inline para aceptar/editar/cancelar/posponer un pedido."""
    approve_label = f"✅ Aceptar ${suggested_price:.0f}" if suggested_price else "✅ Aceptar"
    approve_data = f"print:approve:{order_num}:{suggested_price or 0}"
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(approve_label, callback_data=approve_data),
            InlineKeyboardButton("✏️ Precio", callback_data=f"print:edit_price:{order_num}"),
        ],
        [
            InlineKeyboardButton("❌ Cancelar", callback_data=f"print:reject:{order_num}"),
            InlineKeyboardButton("⏰ Posponer", callback_data=f"print:postpone:{order_num}"),
        ],
    ])


def _send_wa_sync(bridge_url: str, phone: str, message: str) -> None:
    try:
        r = requests.post(f"{bridge_url}/send", json={"to": phone, "message": message}, timeout=10)
        if not r.ok:
            import logging
            logging.getLogger(__name__).error(
                "wa-bridge /send fallo para %s: %s %s", phone, r.status_code, r.text)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Error enviando WA a %s", phone)


async def _send_wa(bridge_url: str, phone: str, message: str) -> None:
    await asyncio.to_thread(_send_wa_sync, bridge_url, phone, message)


async def _notify_admin_new_order(bot, chat_id: int, phone: str, order_num: str,
                                   description: str, file_path: str | None,
                                   price_info: str, suggested_price: float | None) -> None:
    file_info = f"\n📎 `{_escape_md(file_path)}`" if file_path else ""
    keyboard = _make_order_keyboard(order_num, suggested_price)
    text = (f"🖨️ Pedido *{order_num}*\n📱 +{phone}\n"
            f"📝 {_escape_md(description)}{file_info}{price_info}")
    try:
        await bot.send_message(
            chat_id, text, parse_mode="Markdown", reply_markup=keyboard)
    except Exception:
        import logging
        logging.getLogger(__name__).exception(
            "Fallo notificando admin de pedido %s, reintentando sin Markdown", order_num)
        plain_file_info = f"\n📎 {file_path}" if file_path else ""
        await bot.send_message(
            chat_id,
            f"🖨️ Pedido {order_num}\n📱 +{phone}\n📝 {description}{plain_file_info}{price_info}",
            reply_markup=keyboard)


def _build_price_breakdown(est: dict, color: str) -> tuple[str, float | None]:
    """Retorna (texto_desglose, precio_sugerido) según estimación y preferencia de color."""
    if not est:
        return "", None

    total_pages = est.get("pages", 1)
    color_ratio = est.get("color_ratio", 0.0)

    if color == "bn":
        color_pages, bn_pages = 0, total_pages
    else:
        color_pages = max(round(total_pages * color_ratio), 1) if total_pages > 0 else 0
        bn_pages = total_pages - color_pages

    try:
        prices = ink_estimator.load_prices(PRICES_PATH)
    except Exception:
        label = "hoja" if total_pages == 1 else "hojas"
        return f"📄 {total_pages} {label}", None

    lines = []
    total = 0.0

    if color_pages > 0:
        p = ink_estimator.calculate_price("normal", "color", color_pages, est, prices)
        label = "hoja" if color_pages == 1 else "hojas"
        if p is not None:
            lines.append(f"🎨 Color: {color_pages} {label} · ${p/color_pages:.2f} c/u → *${p:.2f}*")
            total += p
        else:
            lines.append(f"🎨 Color: {color_pages} {label}")

    if bn_pages > 0:
        p = ink_estimator.calculate_price("normal", "bn", bn_pages, est, prices)
        label = "hoja" if bn_pages == 1 else "hojas"
        if p is not None:
            lines.append(f"⬛ B/N: {bn_pages} {label} · ${p/bn_pages:.2f} c/u → *${p:.2f}*")
            total += p
        else:
            lines.append(f"⬛ B/N: {bn_pages} {label}")

    if not lines:
        label = "hoja" if total_pages == 1 else "hojas"
        lines.append(f"📄 {total_pages} {label}")

    breakdown = "\n".join(lines)
    suggested = round(total, 2) if total > 0 else None
    return breakdown, suggested


async def _build_confirm_msg(phone: str, est: dict, color: str, wa_conn) -> tuple[str, float | None]:
    """Construye el mensaje de confirmación con desglose de precio y deuda."""
    breakdown, suggested_price = _build_price_breakdown(est, color)
    debt = await asyncio.to_thread(wa_store.get_client_balance_by_phone, wa_conn, phone)

    lines = ["📋 *Resumen del pedido*\n"]
    if breakdown:
        lines.append(breakdown)
    if suggested_price:
        lines.append(f"{'─' * 18}\n💰 *Total estimado: ${suggested_price:.2f}*")
    if debt > 0:
        lines.append(f"💳 Deuda pendiente: ${debt:.2f}")
    lines.append("\n¿Confirmamos? Responde *sí* o *no*.")

    return "\n".join(lines), suggested_price


# ── State handlers ─────────────────────────────────────────────────────────

_PROMPT_AWAITING_DOC = (
    "¿Qué necesitas imprimir? 📄\n"
    "Manda el archivo y dime si lo quieres *a color* o *blanco y negro*.")


async def _start_imprimir(phone: str, wa_conn, bridge_url: str) -> None:
    await asyncio.to_thread(wa_store.set_conv_state, wa_conn, phone, "awaiting_doc", {})
    await _send_wa(bridge_url, phone, _PROMPT_AWAITING_DOC)


def _discard_idle_media(media_path) -> None:
    """Borra el archivo recibido en idle para no acumular basura en wa-bot/files."""
    if media_path and os.path.exists(media_path):
        try:
            shutil.rmtree(os.path.dirname(media_path), ignore_errors=True)
        except OSError:
            pass


async def _handle_idle(phone: str, body: str, media_path,
                       wa_conn, bot, chat_id: int, bridge_url: str) -> None:
    choice = wa_conv.detect_menu_choice(body)

    if choice == "menu":
        await _send_wa(bridge_url, phone, wa_conv.MENU_TEXT)
        _discard_idle_media(media_path)
        return

    if choice == "imprimir" or wa_conv.detect_command(body) == "imprimir":
        _discard_idle_media(media_path)
        await _start_imprimir(phone, wa_conn, bridge_url)
        return

    if choice == "ia":
        _discard_idle_media(media_path)
        await _start_ai_desc(phone, wa_conn, bridge_url)
        return

    # Sordo fuera del menú: sin pedido activo, cualquier otro mensaje (texto
    # suelto, /salir, archivo directo) no genera respuesta — el bot solo
    # despierta cuando lo llaman explícitamente.
    _discard_idle_media(media_path)


_PROMPT_AI_DESC = (
    "🤖 Cuéntame tu pedido en tus palabras: qué imprimir, cuántas copias, "
    "color o blanco y negro, doble cara, acabado (engargolado, grapado)...\n"
    "Y manda el archivo 📎 (puedes ponerlo todo en un solo mensaje).")


async def _start_ai_desc(phone: str, wa_conn, bridge_url: str) -> None:
    await asyncio.to_thread(wa_store.set_conv_state, wa_conn, phone, "awaiting_ai_desc", {})
    await _send_wa(bridge_url, phone, _PROMPT_AI_DESC)


def _compose_ai_description(parsed: dict | None, raw: str) -> str:
    """Arma la descripción para el admin desde lo que interpretó la IA.

    Toma el `summary` y le anexa los datos estructurados que no siempre quedan
    en el resumen (copias, doble cara, acabado). Si la IA falló, usa el texto
    crudo del cliente.
    """
    if not parsed:
        return raw
    parts = [parsed["summary"]]
    extras = []
    if parsed.get("copies"):
        extras.append(f"{parsed['copies']} copias")
    if parsed.get("double_sided"):
        extras.append("doble cara")
    if parsed.get("finishing"):
        extras.append(parsed["finishing"])
    if extras:
        parts.append("(" + ", ".join(extras) + ")")
    return " ".join(parts)


async def _handle_awaiting_ai_desc(phone: str, body: str, media_path,
                                    wa_conn, bot, chat_id: int, bridge_url: str) -> None:
    state = await asyncio.to_thread(wa_store.get_conv_state, wa_conn, phone)
    d = state["data"]

    cmd = wa_conv.detect_command(body)
    if cmd == "salir":
        _cleanup_pending_file(d.get("file_path"))
        await asyncio.to_thread(wa_store.clear_conv_state, wa_conn, phone)
        await _send_wa(bridge_url, phone, "Pedido cancelado 🚫")
        return
    if cmd == "imprimir":
        _cleanup_pending_file(d.get("file_path"))
        await _start_imprimir(phone, wa_conn, bridge_url)
        return

    file_path = d.get("file_path")
    description = d.get("description") or ""

    if media_path:
        order_num_peek = await asyncio.to_thread(wa_store.next_order_num, wa_conn)
        moved = await asyncio.to_thread(_move_media_sync, media_path, order_num_peek)
        if moved:
            if file_path:
                _cleanup_pending_file(file_path)  # reemplaza el archivo anterior
            file_path = moved

    if body:
        description = f"{description} {body}".strip() if description else body

    # Faltan piezas: guardamos lo que haya y pedimos el resto.
    if not file_path:
        await asyncio.to_thread(wa_store.set_conv_state, wa_conn, phone,
            "awaiting_ai_desc", {"description": description})
        await _send_wa(bridge_url, phone, "Recibí tu descripción ✅ Ahora manda el archivo 📎")
        return
    if not description:
        await asyncio.to_thread(wa_store.set_conv_state, wa_conn, phone,
            "awaiting_ai_desc", {"file_path": file_path})
        await _send_wa(bridge_url, phone,
            "Archivo recibido 📎 Ahora descríbeme cómo lo quieres imprimir.")
        return

    # Ya tenemos archivo + descripción → interpretar con IA (lento; avisamos).
    await asyncio.to_thread(wa_store.set_conv_state, wa_conn, phone,
        "awaiting_ai_desc", {"file_path": file_path, "description": description})
    await _send_wa(bridge_url, phone, "Dame un momento, estoy leyendo tu pedido 🤖⏳")

    parsed = await asyncio.to_thread(wa_ai.describe_order, description)
    color = (parsed and parsed.get("color")) or wa_conv.detect_color(description)
    final_desc = _compose_ai_description(parsed, description)
    est = await asyncio.to_thread(ink_estimator.estimate, file_path, PRICES_PATH)

    # Color no determinado por la IA ni por keywords → preguntar explícito en vez
    # de asumir. Guardamos lo ya interpretado (est incluido) para NO re-invocar la
    # IA lenta cuando el cliente responda el color.
    if not color:
        await asyncio.to_thread(wa_store.set_conv_state, wa_conn, phone, "awaiting_ai_color",
            {"file_path": file_path, "description": final_desc, "est": est})
        await _send_wa(bridge_url, phone,
            f"🤖 Entendí: {final_desc}\n\n¿Lo quieres *a color* o *blanco y negro*?")
        return

    await _ai_go_to_confirm(phone, file_path, final_desc, color, est, wa_conn, bridge_url)


async def _ai_go_to_confirm(phone: str, file_path: str, description: str, color: str,
                             est: dict, wa_conn, bridge_url: str) -> None:
    """Arma el mensaje de confirmación del flujo IA y deja el pedido en awaiting_confirm."""
    base_msg, suggested_price = await _build_confirm_msg(phone, est, color, wa_conn)
    color_label = "a color" if color == "color" else "blanco y negro"
    msg = f"🤖 Entendí: {description}\n🎨 Impresión: {color_label}\n\n{base_msg}"
    confirm_data = {
        "file_path": file_path, "description": description,
        "color": color, "paper_type": "normal",
        "suggested_price": suggested_price, "est": est,
    }
    await asyncio.to_thread(wa_store.set_conv_state, wa_conn, phone, "awaiting_confirm", confirm_data)
    await _send_wa(bridge_url, phone, msg)


async def _handle_awaiting_ai_color(phone: str, body: str,
                                     wa_conn, bot, chat_id: int, bridge_url: str) -> None:
    state = await asyncio.to_thread(wa_store.get_conv_state, wa_conn, phone)
    d = state["data"]

    cmd = wa_conv.detect_command(body)
    if cmd == "salir":
        _cleanup_pending_file(d.get("file_path"))
        await asyncio.to_thread(wa_store.clear_conv_state, wa_conn, phone)
        await _send_wa(bridge_url, phone, "Pedido cancelado 🚫")
        return
    if cmd == "imprimir":
        _cleanup_pending_file(d.get("file_path"))
        await _start_imprimir(phone, wa_conn, bridge_url)
        return

    color = wa_conv.detect_color(body)
    if not color:
        await _send_wa(bridge_url, phone,
            "No entendí 😅 Responde *a color* o *blanco y negro*.")
        return

    await _ai_go_to_confirm(phone, d["file_path"], d["description"], color,
                            d.get("est"), wa_conn, bridge_url)


async def _handle_awaiting_doc(phone: str, body: str, media_path,
                                wa_conn, bot, chat_id: int, bridge_url: str) -> None:
    current_state = await asyncio.to_thread(wa_store.get_conv_state, wa_conn, phone)
    state_data = current_state["data"]
    files = list(state_data.get("files", []))

    cmd = wa_conv.detect_command(body)
    if cmd == "salir":
        for f in files:
            _cleanup_pending_file(f.get("file_path"))
        await asyncio.to_thread(wa_store.clear_conv_state, wa_conn, phone)
        await _send_wa(bridge_url, phone, "Pedido cancelado 🚫")
        return
    if cmd == "imprimir":
        for f in files:
            _cleanup_pending_file(f.get("file_path"))
        await asyncio.to_thread(wa_store.set_conv_state, wa_conn, phone, "awaiting_doc", {})
        await _send_wa(bridge_url, phone,
            "¿Qué necesitas imprimir? 📄\n"
            "Manda el archivo y dime si lo quieres *a color* o *blanco y negro*.")
        return

    color_hint = state_data.get("color_hint") or wa_conv.detect_color(body)

    remove_idx = wa_conv.parse_remove(body)
    if remove_idx is not None:
        if 1 <= remove_idx <= len(files):
            removed = files.pop(remove_idx - 1)
            _cleanup_pending_file(removed.get("file_path"))
            new_data = {"files": files}
            if color_hint:
                new_data["color_hint"] = color_hint
            await asyncio.to_thread(wa_store.set_conv_state, wa_conn, phone, "awaiting_doc", new_data)
            await _send_wa(bridge_url, phone, f"🗑️ Archivo {remove_idx} eliminado del pedido.")
        else:
            await _send_wa(bridge_url, phone, f"No hay archivo número {remove_idx} en tu pedido.")
        return

    order_num_peek = await asyncio.to_thread(wa_store.next_order_num, wa_conn)
    file_path = await asyncio.to_thread(_move_media_sync, media_path, order_num_peek)

    if file_path is not None:
        ext = os.path.splitext(file_path)[1].lower()
        if ext in _IMAGE_EXTS:
            if files:
                _cleanup_pending_file(file_path)
                await _send_wa(bridge_url, phone,
                    "📸 Las fotos van en un pedido aparte. Termina este pedido de "
                    "documentos (escribe *listo*) y luego manda /imprimir para la foto.")
                return
            await asyncio.to_thread(wa_store.set_conv_state, wa_conn, phone,
                "awaiting_image_details", {"file_path": file_path, "description": body or "(solo archivo)"})
            await _send_wa(bridge_url, phone,
                "🖼️ Imagen recibida.\n"
                "¿Cómo la quieres imprimir?\n"
                "Dime el *tamaño* (ej: 10×15 cm, carta, media carta), si va con *borde o sin borde*, "
                "y cualquier detalle de posicionamiento.")
            return

        files.append({"file_path": file_path, "ext": ext})
        new_data = {"files": files}
        if color_hint:
            new_data["color_hint"] = color_hint
        await asyncio.to_thread(wa_store.set_conv_state, wa_conn, phone, "awaiting_doc", new_data)
        name = os.path.basename(file_path)
        await _send_wa(bridge_url, phone,
            f"📎 Archivo {len(files)} recibido: {name}.\n"
            "Manda más archivos o escribe *listo* cuando termines.")
        return

    if wa_conv.is_done(body):
        if not files:
            await _send_wa(bridge_url, phone,
                "Aún no me mandas ningún archivo 📎 Mándalo y luego escribe *listo*.")
            return
        if color_hint:
            await _advance_past_color(phone, color_hint, wa_conn, bot, chat_id, bridge_url, files)
            return
        await asyncio.to_thread(wa_store.set_conv_state, wa_conn, phone, "awaiting_color", {"files": files})
        await _send_wa(bridge_url, phone, "¿Lo quieres *a color* o *blanco y negro*?")
        return

    new_data = {"files": files}
    if color_hint:
        new_data["color_hint"] = color_hint
    await asyncio.to_thread(wa_store.set_conv_state, wa_conn, phone, "awaiting_doc", new_data)
    if files:
        await _send_wa(bridge_url, phone,
            "Recibido ✅ Manda más archivos o escribe *listo* cuando termines.")
    else:
        await _send_wa(bridge_url, phone,
            "Recibido ✅ Ahora manda el archivo que quieres imprimir 📎")


async def _advance_past_color(phone: str, color: str, wa_conn, bot, chat_id: int,
                               bridge_url: str, files: list[dict]) -> None:
    """Estima páginas/tinta de cada archivo y decide si preguntar selección de páginas."""
    estimated_files = []
    for f in files:
        est = await asyncio.to_thread(ink_estimator.estimate, f["file_path"], PRICES_PATH)
        estimated_files.append({
            **f,
            "pages": est.get("pages", 1) if est else 1,
            "est": est,
            "selected_pages": None,
        })

    multi_page = [f for f in estimated_files if f["pages"] > 1]
    if not multi_page:
        await _go_to_confirm_multi(phone, color, wa_conn, bot, chat_id, bridge_url, estimated_files)
        return

    await asyncio.to_thread(wa_store.set_conv_state, wa_conn, phone, "awaiting_pages_choice",
        {"files": estimated_files, "color": color})
    total_pages = sum(f["pages"] for f in estimated_files)
    await _send_wa(bridge_url, phone,
        f"¿Imprimimos todo completo ({total_pages} hojas en total) o quieres omitir algo?")


def _build_confirm_msg_multi(files: list[dict], color: str, debt: float) -> tuple[str, float | None]:
    """Construye el mensaje de confirmación para un pedido de varios archivos."""
    lines = ["📋 *Resumen del pedido*\n"]
    total_price = 0.0
    for i, f in enumerate(files, 1):
        name = os.path.basename(f["file_path"])
        est = f.get("est") or {}
        pages_selected = f.get("selected_pages")
        n_shown = len(pages_selected) if pages_selected else f.get("pages", 1)
        if pages_selected:
            pages_label = f"{wa_conv.format_page_ranges(pages_selected)} ({n_shown} de {f['pages']})"
        else:
            pages_label = "todas"
        _, price = _build_price_breakdown(est, color)
        price_str = f"${price:.2f}" if price else "sin precio"
        lines.append(f"{i}. {name} — páginas: {pages_label} — {price_str}")
        if price:
            total_price += price

    if total_price:
        lines.append(f"{'─' * 18}\n💰 *Total estimado: ${total_price:.2f}*")
    if debt > 0:
        lines.append(f"💳 Deuda pendiente: ${debt:.2f}")
    lines.append("\n¿Confirmamos? Responde *sí* o *no*.")

    return "\n".join(lines), (round(total_price, 2) if total_price else None)


async def _go_to_confirm_multi(phone: str, color: str, wa_conn, bot, chat_id: int,
                                bridge_url: str, files: list[dict]) -> None:
    debt = await asyncio.to_thread(wa_store.get_client_balance_by_phone, wa_conn, phone)
    msg, total_price = _build_confirm_msg_multi(files, color, debt)
    await asyncio.to_thread(wa_store.set_conv_state, wa_conn, phone, "awaiting_confirm",
        {"files": files, "color": color, "total_price": total_price})
    await _send_wa(bridge_url, phone, msg)


async def _handle_awaiting_color(phone: str, body: str,
                                  wa_conn, bot, chat_id: int, bridge_url: str) -> None:
    state = await asyncio.to_thread(wa_store.get_conv_state, wa_conn, phone)
    files = state["data"]["files"]

    cmd = wa_conv.detect_command(body)
    if cmd == "salir":
        for f in files:
            _cleanup_pending_file(f.get("file_path"))
        await asyncio.to_thread(wa_store.clear_conv_state, wa_conn, phone)
        await _send_wa(bridge_url, phone, "Pedido cancelado 🚫")
        return
    if cmd == "imprimir":
        for f in files:
            _cleanup_pending_file(f.get("file_path"))
        await asyncio.to_thread(wa_store.set_conv_state, wa_conn, phone, "awaiting_doc", {})
        await _send_wa(bridge_url, phone,
            "¿Qué necesitas imprimir? 📄\n"
            "Manda el archivo y dime si lo quieres *a color* o *blanco y negro*.")
        return

    color = wa_conv.detect_color(body)
    if not color:
        await _send_wa(bridge_url, phone,
            "No entendí 😅 Responde *a color* o *blanco y negro*.")
        return

    await _advance_past_color(phone, color, wa_conn, bot, chat_id, bridge_url, files)


async def _handle_awaiting_image_details(phone: str, body: str,
                                          wa_conn, bot, chat_id: int, bridge_url: str) -> None:
    state = await asyncio.to_thread(wa_store.get_conv_state, wa_conn, phone)
    d = state["data"]

    cmd = wa_conv.detect_command(body)
    if cmd == "salir":
        _cleanup_pending_file(d.get("file_path"))
        await asyncio.to_thread(wa_store.clear_conv_state, wa_conn, phone)
        await _send_wa(bridge_url, phone, "Pedido cancelado 🚫")
        return
    if cmd == "imprimir":
        _cleanup_pending_file(d.get("file_path"))
        await asyncio.to_thread(wa_store.set_conv_state, wa_conn, phone, "awaiting_doc", {})
        await _send_wa(bridge_url, phone,
            "¿Qué necesitas imprimir? 📄\n"
            "Manda el archivo y dime si lo quieres *a color* o *blanco y negro*.")
        return

    if not body:
        await _send_wa(bridge_url, phone,
            "Dime el tamaño, orientación y si quieres borde o sin borde 📐")
        return

    file_path = d.get("file_path")
    description = body
    color = wa_conv.detect_color(body) or "color"

    est = await asyncio.to_thread(ink_estimator.estimate, file_path, PRICES_PATH)
    msg, suggested_price = await _build_confirm_msg(phone, est, color, wa_conn)
    confirm_data = {
        "file_path": file_path, "description": description,
        "color": color, "paper_type": "normal",
        "suggested_price": suggested_price, "est": est,
    }
    await asyncio.to_thread(wa_store.set_conv_state, wa_conn, phone, "awaiting_confirm", confirm_data)
    await _send_wa(bridge_url, phone, msg)


async def _ask_pages_for_file(phone: str, files: list[dict], idx: int, bridge_url: str) -> None:
    multi_page = [(i, f) for i, f in enumerate(files) if f["pages"] > 1]
    if len(multi_page) > 1:
        listing = "\n".join(
            f"{i + 1}. {os.path.basename(f['file_path'])} ({f['pages']} hojas)"
            for i, f in multi_page
        )
        await _send_wa(bridge_url, phone, f"Tus archivos:\n{listing}")
    name = os.path.basename(files[idx]["file_path"])
    await _send_wa(bridge_url, phone,
        f"¿Cuáles páginas de *{name}* imprimimos?\n"
        "(*todas* / *1-3,5* / *omitir 2,4*)")


async def _handle_awaiting_pages_choice(phone: str, body: str,
                                         wa_conn, bot, chat_id: int, bridge_url: str) -> None:
    state = await asyncio.to_thread(wa_store.get_conv_state, wa_conn, phone)
    d = state["data"]
    files = d["files"]
    color = d["color"]

    cmd = wa_conv.detect_command(body)
    if cmd == "salir":
        for f in files:
            _cleanup_pending_file(f.get("file_path"))
        await asyncio.to_thread(wa_store.clear_conv_state, wa_conn, phone)
        await _send_wa(bridge_url, phone, "Pedido cancelado 🚫")
        return
    if cmd == "imprimir":
        for f in files:
            _cleanup_pending_file(f.get("file_path"))
        await asyncio.to_thread(wa_store.set_conv_state, wa_conn, phone, "awaiting_doc", {})
        await _send_wa(bridge_url, phone,
            "¿Qué necesitas imprimir? 📄\n"
            "Manda el archivo y dime si lo quieres *a color* o *blanco y negro*.")
        return

    if wa_conv.wants_all_pages(body):
        await _go_to_confirm_multi(phone, color, wa_conn, bot, chat_id, bridge_url, files)
        return

    idx = next(i for i, f in enumerate(files) if f["pages"] > 1)
    new_data = {"files": files, "color": color, "pending_file_idx": idx}
    await asyncio.to_thread(wa_store.set_conv_state, wa_conn, phone, "awaiting_pages", new_data)
    await _ask_pages_for_file(phone, files, idx, bridge_url)


async def _handle_awaiting_pages(phone: str, body: str,
                                  wa_conn, bot, chat_id: int, bridge_url: str) -> None:
    state = await asyncio.to_thread(wa_store.get_conv_state, wa_conn, phone)
    d = state["data"]
    files = d["files"]
    color = d["color"]
    idx = d["pending_file_idx"]

    cmd = wa_conv.detect_command(body)
    if cmd == "salir":
        for f in files:
            _cleanup_pending_file(f.get("file_path"))
        await asyncio.to_thread(wa_store.clear_conv_state, wa_conn, phone)
        await _send_wa(bridge_url, phone, "Pedido cancelado 🚫")
        return
    if cmd == "imprimir":
        for f in files:
            _cleanup_pending_file(f.get("file_path"))
        await asyncio.to_thread(wa_store.set_conv_state, wa_conn, phone, "awaiting_doc", {})
        await _send_wa(bridge_url, phone,
            "¿Qué necesitas imprimir? 📄\n"
            "Manda el archivo y dime si lo quieres *a color* o *blanco y negro*.")
        return

    current_file = files[idx]
    result, error = wa_conv.parse_page_selection(body, current_file["pages"])
    if error:
        await _send_wa(bridge_url, phone, f"😅 {error}")
        return

    selected = None if result == "all" else result
    page_list = ",".join(str(p) for p in selected) if selected else None
    est = await asyncio.to_thread(ink_estimator.estimate, current_file["file_path"], PRICES_PATH, page_list)

    files = list(files)
    files[idx] = {**current_file, "selected_pages": selected, "est": est}

    remaining = [i for i, f in enumerate(files) if i > idx and f["pages"] > 1]
    if remaining:
        next_idx = remaining[0]
        new_data = {"files": files, "color": color, "pending_file_idx": next_idx}
        await asyncio.to_thread(wa_store.set_conv_state, wa_conn, phone, "awaiting_pages", new_data)
        await _ask_pages_for_file(phone, files, next_idx, bridge_url)
        return

    await _go_to_confirm_multi(phone, color, wa_conn, bot, chat_id, bridge_url, files)


def _cleanup_confirm_data(d: dict) -> None:
    """Limpia archivo(s) pendientes de un data dict de awaiting_confirm (single o multi)."""
    if "files" in d:
        for f in d["files"]:
            _cleanup_pending_file(f.get("file_path"))
    else:
        _cleanup_pending_file(d.get("file_path"))


async def _handle_awaiting_confirm(phone: str, body: str,
                                    wa_conn, bot, chat_id: int, bridge_url: str) -> None:
    current_state = await asyncio.to_thread(wa_store.get_conv_state, wa_conn, phone)
    d = current_state["data"]
    is_multi = "files" in d

    cmd = wa_conv.detect_command(body)
    if cmd == "salir":
        _cleanup_confirm_data(d)
        await asyncio.to_thread(wa_store.clear_conv_state, wa_conn, phone)
        await _send_wa(bridge_url, phone, "Pedido cancelado 🚫")
        return
    if cmd == "imprimir":
        _cleanup_confirm_data(d)
        await asyncio.to_thread(wa_store.set_conv_state, wa_conn, phone, "awaiting_doc", {})
        await _send_wa(bridge_url, phone,
            "¿Qué necesitas imprimir? 📄\n"
            "Manda el archivo y dime si lo quieres *a color* o *blanco y negro*.")
        return

    if wa_conv.is_affirmative(body):
        client_id = await asyncio.to_thread(wa_store.upsert_client, wa_conn, phone)

        if is_multi:
            files = d["files"]
            color = d["color"]
            parts = []
            file_paths = []
            for f in files:
                name = os.path.basename(f["file_path"])
                pages_selected = f.get("selected_pages")
                pages_label = wa_conv.format_page_ranges(pages_selected) if pages_selected else "todas"
                parts.append(f"{name} (páginas: {pages_label})")
                file_paths.append(f["file_path"])
            description = " | ".join(parts)
            file_path = "\n".join(file_paths)
            total_price = d.get("total_price")
        else:
            description = d.get("description", "(sin descripción)")
            file_path = d.get("file_path")
            color = d.get("color")
            total_price = d.get("suggested_price")

        order_num = await asyncio.to_thread(
            wa_store.create_order, wa_conn, client_id,
            description, file_path, d.get("paper_type", "normal"), color, 1)
        await asyncio.to_thread(wa_store.clear_conv_state, wa_conn, phone)

        price_info = f"\n💰 Total estimado: ${total_price:.2f}" if total_price else ""

        # Confirmación al cliente primero: el pedido ya quedó creado en BD,
        # así que si notificar al admin falla (ej. Markdown roto por un
        # nombre de archivo con guión bajo suelto) el cliente igual se entera.
        await _send_wa(bridge_url, phone,
            f"✅ Pedido *{order_num}* creado. En breve confirmamos el precio ⏳")

        await _notify_admin_new_order(
            bot, chat_id, phone, order_num, description, file_path, price_info, total_price)
        return

    if wa_conv.is_negative(body):
        _cleanup_confirm_data(d)
        await asyncio.to_thread(wa_store.clear_conv_state, wa_conn, phone)
        await _send_wa(bridge_url, phone,
            "Pedido cancelado. Si cambias de opinión manda /imprimir 👋")
        return

    await _send_wa(bridge_url, phone,
        "Responde *sí* para confirmar o *no* para cancelar.")


def _move_media_sync(media_path, order_num_peek: str) -> str | None:
    if not media_path or not os.path.exists(media_path):
        return None
    order_dir = os.path.join(FILES_DIR, order_num_peek)
    os.makedirs(order_dir, exist_ok=True)
    fname = _sanitize(os.path.basename(media_path))
    dest = os.path.join(order_dir, fname)
    shutil.move(media_path, dest)
    return dest


# ── Main handler ────────────────────────────────────────────────────────────

_phone_locks: dict[str, asyncio.Lock] = {}


def _get_phone_lock(phone: str) -> asyncio.Lock:
    """Un lock por número — serializa mensajes del mismo cliente sin bloquear otros."""
    return _phone_locks.setdefault(phone, asyncio.Lock())


_MAX_PHONE_LOCKS = 500


def _prune_phone_locks() -> None:
    """The dict grew one entry per phone number that ever wrote in. A free lock
    holds no state (the conversation lives in the DB), so it can be dropped and
    recreated with no consequence. Only swept once past the ceiling, so the sweep
    isn't paid on every message."""
    if len(_phone_locks) <= _MAX_PHONE_LOCKS:
        return
    for p in [p for p, lk in _phone_locks.items() if not lk.locked()]:
        _phone_locks.pop(p, None)


def _build_pedidos_msg(wa_conn) -> str:
    orders = wa_store.get_active_orders(wa_conn)
    if not orders:
        return "No hay pedidos activos ✅"
    lines = [f"📋 Pedidos activos ({len(orders)}):"]
    for o in orders:
        quien = o["client_name"] or o["phone"]
        precio = f"${o['total_price']:.2f}" if o["total_price"] is not None else "sin precio"
        lines.append(f"{o['order_num']} — {quien} — {o['description']} — {o['status']} — {precio}")
    return "\n".join(lines)


def _build_deudas_msg(wa_conn, name_query: str) -> str:
    rows = wa_store.get_debts(wa_conn)
    query = name_query.lower().strip()
    if query:
        rows = [r for r in rows if query in (r["client_name"] or "").lower()]
        if not rows:
            return f"No encontré cliente que coincida con '{name_query}' 🤷"
    elif not rows:
        return "Nadie debe nada ✅"

    by_phone: dict[str, dict] = {}
    for r in rows:
        entry = by_phone.setdefault(r["phone"], {
            "name": r["client_name"] or r["phone"], "total": 0.0, "orders": [],
        })
        saldo = (r["total_price"] or 0.0) - (r["paid"] or 0.0)
        entry["total"] += saldo
        entry["orders"].append((r["order_num"], r["description"], saldo))

    blocks = []
    for entry in by_phone.values():
        block = [f"💳 {entry['name']} — deuda total: ${entry['total']:.2f}"]
        for order_num, description, saldo in entry["orders"]:
            block.append(f"   {order_num} — {description} — ${saldo:.2f}")
        blocks.append("\n".join(block))
    return "\n\n".join(blocks)


async def _handle_admin_command(admin_cmd: tuple[str, str], phone: str,
                                 wa_conn, bridge_url: str) -> None:
    cmd, arg = admin_cmd
    if cmd == "pedidos":
        msg = await asyncio.to_thread(_build_pedidos_msg, wa_conn)
    else:
        msg = await asyncio.to_thread(_build_deudas_msg, wa_conn, arg)
    await _send_wa(bridge_url, phone, msg)


async def _process_incoming(phone: str, body: str, media_path,
                             wa_conn, bot, chat_id: int, bridge_url: str,
                             admin_phones: frozenset[str] = frozenset()) -> None:
    async with _get_phone_lock(phone):
        try:
            admin_cmd = wa_conv.parse_admin_command(body)
            if admin_cmd is not None:
                if phone in admin_phones:
                    await _handle_admin_command(admin_cmd, phone, wa_conn, bridge_url)
                return

            state = await asyncio.to_thread(wa_store.get_conv_state, wa_conn, phone)
            step = state["step"]

            if step == "awaiting_doc":
                await _handle_awaiting_doc(phone, body, media_path, wa_conn, bot, chat_id, bridge_url)
            elif step == "awaiting_ai_desc":
                await _handle_awaiting_ai_desc(phone, body, media_path, wa_conn, bot, chat_id, bridge_url)
            elif step == "awaiting_ai_color":
                await _handle_awaiting_ai_color(phone, body, wa_conn, bot, chat_id, bridge_url)
            elif step == "awaiting_color":
                await _handle_awaiting_color(phone, body, wa_conn, bot, chat_id, bridge_url)
            elif step == "awaiting_image_details":
                await _handle_awaiting_image_details(phone, body, wa_conn, bot, chat_id, bridge_url)
            elif step == "awaiting_pages_choice":
                await _handle_awaiting_pages_choice(phone, body, wa_conn, bot, chat_id, bridge_url)
            elif step == "awaiting_pages":
                await _handle_awaiting_pages(phone, body, wa_conn, bot, chat_id, bridge_url)
            elif step == "awaiting_confirm":
                await _handle_awaiting_confirm(phone, body, wa_conn, bot, chat_id, bridge_url)
            else:
                await _handle_idle(phone, body, media_path, wa_conn, bot, chat_id, bridge_url)
        except Exception as exc:
            import logging
            logging.getLogger(__name__).exception("Error processing WA message from %s: %s", phone, exc)
    _prune_phone_locks()   # outside the lock: inside, this phone's lock is held


async def handle_incoming(request: web.Request) -> web.Response:
    data = await request.json()
    phone = str(data.get("from", "")).strip()
    body = str(data.get("body", "")).strip()
    media_path = _safe_media_path(data.get("media_path"))

    if not body and not media_path:
        return web.Response(text="ok")

    wa_conn = request.app["wa_conn"]
    bot = request.app["bot"]
    chat_id = request.app["chat_id"]
    bridge_url = request.app["bridge_url"]
    admin_phones = request.app["admin_phones"]

    # Procesar en background para liberar al bridge inmediatamente.
    # Sin esto: bridge espera respuesta de Python → Python llama /send al bridge
    # → bridge ocupado → deadlock → timeout 10s en ambos lados.
    asyncio.create_task(_process_incoming(phone, body, media_path, wa_conn, bot,
                                           chat_id, bridge_url, admin_phones))
    return web.Response(text="ok")


def create_wa_app(wa_conn, bot, chat_id: int, bridge_url: str,
                   admin_phones: frozenset[str] = frozenset()) -> web.Application:
    app = web.Application()
    app["wa_conn"] = wa_conn
    app["bot"] = bot
    app["chat_id"] = chat_id
    app["bridge_url"] = bridge_url
    app["admin_phones"] = admin_phones
    app.router.add_post("/wa/incoming", handle_incoming)
    return app


async def start_wa_server(wa_conn, bot, chat_id: int, bridge_url: str, port: int = 5001,
                           admin_phones: frozenset[str] = frozenset()):
    app = create_wa_app(wa_conn, bot, chat_id, bridge_url, admin_phones)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", port)
    await site.start()
    while True:
        await asyncio.sleep(3600)
