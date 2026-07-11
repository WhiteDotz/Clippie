import os
import shutil
import subprocess
import tempfile
import requests
from PIL import Image
from clippy import wa_store

PRINTER = os.environ.get("PRINTER_NAME", "Brother_DCP_T530DW")

# CUPS/lp no soporta estos formatos directo (falta filtro en Debian) —
# hay que convertirlos a PDF con LibreOffice headless antes de imprimir.
_OFFICE_EXTS = {".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
                ".odt", ".ods", ".odp", ".rtf"}

TOOL_NAMES = {
    "get_print_orders", "approve_print_order", "update_print_status",
    "register_print_payment", "get_print_debts", "retry_print_order",
}

TOOLS = [
    {"type": "function", "function": {
        "name": "get_print_orders",
        "description": "Lista pedidos de imprenta. filter opcional: nuevo|aprobado|imprimiendo|listo|todos",
        "parameters": {"type": "object", "properties": {
            "filter": {"type": "string"}}}}},
    {"type": "function", "function": {
        "name": "approve_print_order",
        "description": "Aprueba un pedido de imprenta con precio y notifica al cliente por WhatsApp.",
        "parameters": {"type": "object", "properties": {
            "order_num": {"type": "string", "description": "ej: P042"},
            "price": {"type": "number", "description": "precio total en pesos MXN"}},
            "required": ["order_num", "price"]}}},
    {"type": "function", "function": {
        "name": "update_print_status",
        "description": "Cambia el estado de un pedido y notifica al cliente. status: imprimiendo|listo|entregado|cancelado",
        "parameters": {"type": "object", "properties": {
            "order_num": {"type": "string"},
            "status": {"type": "string"}},
            "required": ["order_num", "status"]}}},
    {"type": "function", "function": {
        "name": "register_print_payment",
        "description": "Registra un abono (pago parcial o total) a un pedido de imprenta.",
        "parameters": {"type": "object", "properties": {
            "order_num": {"type": "string"},
            "amount": {"type": "number", "description": "monto en pesos MXN"},
            "note": {"type": "string", "description": "ej: efectivo, transferencia"}},
            "required": ["order_num", "amount"]}}},
    {"type": "function", "function": {
        "name": "get_print_debts",
        "description": "Lista todos los pedidos con saldo pendiente (deudas de clientes).",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "retry_print_order",
        "description": "Reintenta mandar a imprimir el archivo de un pedido ya aprobado "
                        "(usar cuando la impresión falló antes, ej. error de formato).",
        "parameters": {"type": "object", "properties": {
            "order_num": {"type": "string", "description": "ej: P042"}},
            "required": ["order_num"]}}},
]

_STATUS_MSG = {
    "imprimiendo": "Tu pedido {num} está siendo impreso 🖨️",
    "listo":       "Tu pedido {num} está listo para recoger 📦",
    "entregado":   "Pedido {num} entregado. ¡Gracias! 🙌",
    "cancelado":   "Tu pedido {num} fue cancelado. Contáctanos si tienes dudas.",
}


def dispatch(wa_conn, bridge_url: str, name: str, args: dict) -> str:
    if name == "get_print_orders":
        f = args.get("filter")
        orders = wa_store.get_active_orders(wa_conn, f if f != "todos" else None)
        if not orders:
            return "sin pedidos activos"
        return "\n".join(
            f"{o['order_num']} [{o['status']}] +{o['phone']} — {o['description'] or '(sin desc)'}"
            for o in orders)

    if name == "approve_print_order":
        order_num = str(args["order_num"]).upper()
        price = float(args["price"])
        order = wa_store.get_order(wa_conn, order_num)
        if not order:
            return f"pedido {order_num} no existe"
        ok = wa_store.approve_order(wa_conn, order_num, price)
        if not ok:
            return f"{order_num} ya no está en estado 'nuevo' (actual: {order['status']})"
        fp = order["file_path"]
        print_note = ""
        if any(os.path.exists(p) for p in _order_files(fp)):
            ok, msg = _print_order(fp, order["color"])
            if ok:
                wa_store.update_status(wa_conn, order_num, "imprimiendo")
                _send_wa(bridge_url, order["phone"],
                         f"Tu pedido {order_num} fue aprobado 🎉\nTotal: ${price:.2f}\n"
                         f"Ya está imprimiéndose, te avisamos cuando esté listo.")
                print_note = f" · imprimiendo ({msg})"
            else:
                _send_wa(bridge_url, order["phone"],
                         f"Tu pedido {order_num} fue aprobado 🎉\nTotal: ${price:.2f}\n"
                         f"Te avisamos cuando esté listo para recoger.")
                print_note = f" · ⚠️ impresión falló: {msg}"
        else:
            _send_wa(bridge_url, order["phone"],
                     f"Tu pedido {order_num} fue aprobado 🎉\nTotal: ${price:.2f}\n"
                     f"Te avisamos cuando esté listo para recoger.")
        return f"✅ {order_num} aprobado a ${price:.2f}{print_note}"

    if name == "update_print_status":
        order_num = str(args["order_num"]).upper()
        status = str(args["status"])
        order = wa_store.get_order(wa_conn, order_num)
        if not order:
            return f"pedido {order_num} no existe"
        try:
            wa_store.update_status(wa_conn, order_num, status)
        except ValueError as e:
            return f"error: {e}"
        msg_tpl = _STATUS_MSG.get(status)
        if msg_tpl:
            _send_wa(bridge_url, order["phone"], msg_tpl.format(num=order_num))
        return f"✅ {order_num} → {status}"

    if name == "register_print_payment":
        order_num = str(args["order_num"]).upper()
        amount = float(args["amount"])
        note = args.get("note")
        try:
            balance = wa_store.register_payment(wa_conn, order_num, amount, note)
        except ValueError as e:
            return str(e)
        order = wa_store.get_order(wa_conn, order_num)
        if balance["balance"] > 0:
            _send_wa(bridge_url, order["phone"],
                     f"Abono de ${amount:.2f} registrado. Saldo pendiente: ${balance['balance']:.2f}")
        else:
            _send_wa(bridge_url, order["phone"], "Pago completo registrado. ¡Gracias! 🙌")
        return (f"💰 {order_num}: total ${balance['total']:.2f} · "
                f"pagado ${balance['paid']:.2f} · saldo ${balance['balance']:.2f}")

    if name == "retry_print_order":
        order_num = str(args["order_num"]).upper()
        order = wa_store.get_order(wa_conn, order_num)
        if not order:
            return f"pedido {order_num} no existe"
        fp = order["file_path"]
        if not any(os.path.exists(p) for p in _order_files(fp)):
            return f"{order_num}: archivo no encontrado ({fp})"
        ok, msg = _print_order(fp, order["color"])
        if not ok:
            return f"⚠️ {order_num} impresión falló: {msg}"
        wa_store.update_status(wa_conn, order_num, "imprimiendo")
        _send_wa(bridge_url, order["phone"],
                 f"Tu pedido {order_num} se está imprimiendo 🖨️")
        return f"✅ {order_num} reimpresión enviada ({msg})"

    if name == "get_print_debts":
        debts = wa_store.get_debts(wa_conn)
        if not debts:
            return "sin deudas pendientes"
        return "\n".join(
            f"{d['order_num']} +{d['phone']} — ${d['total_price'] - d['paid']:.2f} pendiente"
            for d in debts)

    return f"error: tool desconocido '{name}'"


def _convert_to_pdf(file_path: str) -> tuple[str | None, str | None]:
    # The caller only removes the tmpdir when conversion SUCCEEDS (it gets the pdf
    # and rmtree's its dirname). The error paths have to clean up here or the dir
    # is orphaned in /tmp on every failure.
    outdir = tempfile.mkdtemp(prefix="print_conv_")
    try:
        r = subprocess.run(
            ["libreoffice", "--headless", "--convert-to", "pdf", "--outdir", outdir, file_path],
            capture_output=True, text=True, timeout=60,
        )
        if r.returncode != 0:
            shutil.rmtree(outdir, ignore_errors=True)
            return None, r.stderr.strip() or "libreoffice error"
        base = os.path.splitext(os.path.basename(file_path))[0]
        pdf_path = os.path.join(outdir, base + ".pdf")
        if not os.path.exists(pdf_path):
            shutil.rmtree(outdir, ignore_errors=True)
            return None, "conversión no generó PDF"
        return pdf_path, None
    except Exception as e:
        shutil.rmtree(outdir, ignore_errors=True)
        return None, str(e)


def _is_image(file_path: str) -> bool:
    try:
        with Image.open(file_path) as im:
            im.verify()
        return True
    except Exception:
        return False


def _convert_image_to_pdf(file_path: str) -> tuple[str | None, str | None]:
    outdir = tempfile.mkdtemp(prefix="print_conv_")
    try:
        pdf_path = os.path.join(outdir, "image.pdf")
        with Image.open(file_path) as im:
            im.convert("RGB").save(pdf_path, "PDF")
        return pdf_path, None
    except Exception as e:
        shutil.rmtree(outdir, ignore_errors=True)
        return None, str(e)


def _order_files(file_path: str | None) -> list[str]:
    """A multi-file order stores its paths in `file_path` separated by newlines.
    Without splitting them, `os.path.exists` was False for the whole blob and the
    order got approved WITHOUT printing anything (the customer was told it was
    approved)."""
    if not file_path:
        return []
    return [p for p in (s.strip() for s in file_path.split("\n")) if p]


def _print_order(file_path: str | None, color: str | None) -> tuple[bool, str]:
    """Prints every file in the order. Success = all of them printed."""
    paths = [p for p in _order_files(file_path) if os.path.exists(p)]
    if not paths:
        return False, "archivo no encontrado"
    results = [_print_file(p, color) for p in paths]
    oks = [msg for ok, msg in results if ok]
    errs = [msg for ok, msg in results if not ok]
    if errs:
        return False, f"{len(errs)}/{len(paths)} fallaron: {'; '.join(errs)}"
    return True, "; ".join(oks)


def _print_file(file_path: str, color: str | None) -> tuple[bool, str]:
    tmp_pdf = None
    ext = os.path.splitext(file_path)[1].lower()
    if ext in _OFFICE_EXTS:
        tmp_pdf, err = _convert_to_pdf(file_path)
        if err:
            return False, f"conversión a PDF falló: {err}"
        file_path = tmp_pdf
    elif ext != ".pdf" and _is_image(file_path):
        # El filtro de imagen de CUPS para esta impresora cancela el job en
        # el dispositivo (confirmado: hasta un JPEG sintético mínimo falla),
        # mientras que la misma imagen embebida en un PDF imprime bien.
        tmp_pdf, err = _convert_image_to_pdf(file_path)
        if err:
            return False, f"conversión de imagen a PDF falló: {err}"
        file_path = tmp_pdf

    cmd = ["lp", "-d", PRINTER]
    if color == "bn":
        cmd += ["-o", "ColorModel=Gray", "-o", "print-color-mode=monochrome"]
    cmd.append(file_path)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if r.returncode == 0:
            return True, r.stdout.strip()
        return False, r.stderr.strip() or "lp error"
    except Exception as e:
        return False, str(e)
    finally:
        if tmp_pdf:
            shutil.rmtree(os.path.dirname(tmp_pdf), ignore_errors=True)


def _send_wa(bridge_url: str, phone: str, message: str) -> None:
    try:
        requests.post(f"{bridge_url}/send",
                      json={"to": phone, "message": message}, timeout=10)
    except Exception:
        pass
