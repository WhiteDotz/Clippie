import os
import pytest
from unittest.mock import patch, MagicMock
from clippy.wa_store import wa_connect, wa_init_db, upsert_client, create_order, approve_order
from clippy.tools_print import dispatch, TOOL_NAMES, TOOLS, _print_file

@pytest.fixture
def wa_conn(tmp_path):
    c = wa_connect(str(tmp_path / "wa.db"))
    wa_init_db(c)
    return c

BRIDGE = "http://127.0.0.1:3000"

def test_tool_names_match_tools(wa_conn):
    declared = {t["function"]["name"] for t in TOOLS}
    assert declared == TOOL_NAMES

def test_get_print_orders_empty(wa_conn):
    result = dispatch(wa_conn, BRIDGE, "get_print_orders", {})
    assert "sin pedidos" in result

def test_get_print_orders_lists_active(wa_conn):
    cid = upsert_client(wa_conn, "521111111111", "Juan")
    create_order(wa_conn, cid, "5 copias color")
    result = dispatch(wa_conn, BRIDGE, "get_print_orders", {})
    assert "P001" in result
    assert "nuevo" in result

def test_approve_order_sends_wa_message(wa_conn):
    cid = upsert_client(wa_conn, "521111111111", "Juan")
    create_order(wa_conn, cid, "5 copias")
    with patch("clippy.tools_print.requests.post") as mock_post:
        mock_post.return_value = MagicMock(ok=True)
        result = dispatch(wa_conn, BRIDGE, "approve_print_order", {"order_num": "P001", "price": 25.0})
    assert "aprobado" in result.lower()
    assert "25" in result
    mock_post.assert_called_once()
    call_body = mock_post.call_args.kwargs["json"]
    assert "aprobado" in call_body["message"].lower() or "P001" in call_body["message"]

def test_approve_order_not_found(wa_conn):
    result = dispatch(wa_conn, BRIDGE, "approve_print_order", {"order_num": "P999", "price": 25.0})
    assert "no existe" in result

def test_approve_order_already_approved(wa_conn):
    cid = upsert_client(wa_conn, "521111111111")
    create_order(wa_conn, cid, "test")
    approve_order(wa_conn, "P001", 25.0)
    with patch("clippy.tools_print.requests.post"):
        result = dispatch(wa_conn, BRIDGE, "approve_print_order", {"order_num": "P001", "price": 30.0})
    assert "ya no está" in result or "aprobado" in result

def test_update_status_listo(wa_conn):
    cid = upsert_client(wa_conn, "521111111111")
    create_order(wa_conn, cid, "test")
    with patch("clippy.tools_print.requests.post") as mock_post:
        mock_post.return_value = MagicMock(ok=True)
        result = dispatch(wa_conn, BRIDGE, "update_print_status", {"order_num": "P001", "status": "listo"})
    assert "listo" in result
    mock_post.assert_called_once()

def test_register_payment_partial(wa_conn):
    cid = upsert_client(wa_conn, "521111111111")
    create_order(wa_conn, cid, "test")
    approve_order(wa_conn, "P001", 50.0)
    with patch("clippy.tools_print.requests.post") as mock_post:
        mock_post.return_value = MagicMock(ok=True)
        result = dispatch(wa_conn, BRIDGE, "register_print_payment",
                          {"order_num": "P001", "amount": 30.0, "note": "efectivo"})
    assert "30" in result
    assert "20" in result  # saldo

def test_get_print_debts(wa_conn):
    cid = upsert_client(wa_conn, "521111111111")
    create_order(wa_conn, cid, "test")
    approve_order(wa_conn, "P001", 50.0)
    with patch("clippy.tools_print.requests.post"):
        dispatch(wa_conn, BRIDGE, "register_print_payment", {"order_num": "P001", "amount": 20.0})
    result = dispatch(wa_conn, BRIDGE, "get_print_debts", {})
    assert "P001" in result
    assert "30" in result  # saldo pendiente


def test_retry_print_order_not_found(wa_conn):
    result = dispatch(wa_conn, BRIDGE, "retry_print_order", {"order_num": "P999"})
    assert "no existe" in result

def test_retry_print_order_missing_file(wa_conn):
    cid = upsert_client(wa_conn, "521111111111")
    create_order(wa_conn, cid, "sin archivo")
    result = dispatch(wa_conn, BRIDGE, "retry_print_order", {"order_num": "P001"})
    assert "archivo no encontrado" in result

def test_retry_print_order_success_notifies_client_and_updates_status(wa_conn, tmp_path):
    pdf = tmp_path / "doc.pdf"
    pdf.write_text("dummy")
    cid = upsert_client(wa_conn, "521111111111")
    create_order(wa_conn, cid, "reimpresion", file_path=str(pdf))
    with patch("clippy.tools_print.requests.post") as mock_post, \
         patch("clippy.tools_print._print_file", return_value=(True, "request id is X")):
        result = dispatch(wa_conn, BRIDGE, "retry_print_order", {"order_num": "P001"})
    assert "✅" in result
    assert "P001" in result
    mock_post.assert_called_once()

def test_retry_print_order_print_failure_reports_error(wa_conn, tmp_path):
    pdf = tmp_path / "doc.pdf"
    pdf.write_text("dummy")
    cid = upsert_client(wa_conn, "521111111111")
    create_order(wa_conn, cid, "reimpresion", file_path=str(pdf))
    with patch("clippy.tools_print.requests.post") as mock_post, \
         patch("clippy.tools_print._print_file", return_value=(False, "lp error boom")):
        result = dispatch(wa_conn, BRIDGE, "retry_print_order", {"order_num": "P001"})
    assert "⚠️" in result
    assert "lp error boom" in result
    mock_post.assert_not_called()

def test_print_docx_converts_to_pdf_first(tmp_path):
    """CUPS no soporta docx directo — debe pasar por libreoffice --convert-to pdf."""
    docx = tmp_path / "informe.docx"
    docx.write_text("dummy")
    seen_outdir = {}

    def fake_run(cmd, **kwargs):
        if cmd[0] == "libreoffice":
            outdir = cmd[cmd.index("--outdir") + 1]
            seen_outdir["path"] = outdir
            with open(os.path.join(outdir, "informe.pdf"), "w") as f:
                f.write("%PDF-1.4 fake")
            return MagicMock(returncode=0, stdout="", stderr="")
        assert cmd[0] == "lp"
        assert cmd[-1].endswith(".pdf")
        return MagicMock(returncode=0, stdout="request id is X", stderr="")

    with patch("clippy.tools_print.subprocess.run", side_effect=fake_run):
        ok, msg = _print_file(str(docx), None)
    assert ok
    assert "request id" in msg
    assert not os.path.exists(seen_outdir["path"])  # temp dir limpiado


def test_print_docx_conversion_failure_reports_error(tmp_path):
    docx = tmp_path / "roto.docx"
    docx.write_text("dummy")
    with patch("clippy.tools_print.subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=1, stdout="", stderr="libreoffice boom")
        ok, msg = _print_file(str(docx), None)
    assert not ok
    assert "libreoffice boom" in msg
    mock_run.assert_called_once()  # nunca llega a invocar lp


def test_print_pdf_does_not_invoke_libreoffice(tmp_path):
    pdf = tmp_path / "doc.pdf"
    pdf.write_text("dummy")
    with patch("clippy.tools_print.subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stdout="request id is Y", stderr="")
        ok, msg = _print_file(str(pdf), None)
    assert ok
    mock_run.assert_called_once()
    assert mock_run.call_args[0][0][0] == "lp"


def test_print_image_converts_to_pdf_first(tmp_path):
    """CUPS cancela en el printer los jobs de imagen cruda (confirmado en
    vivo: hasta un JPEG sintético mínimo falla) — debe convertirse a PDF con
    Pillow antes de lp, detectado por contenido (no por extensión, ej.
    'file.image' de WhatsApp con extensión rota pero contenido JPEG real)."""
    from PIL import Image
    img = tmp_path / "file.image"
    Image.new("RGB", (20, 20), color=(10, 20, 30)).save(str(img), "JPEG")

    with patch("clippy.tools_print.subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stdout="request id is X", stderr="")
        ok, msg = _print_file(str(img), None)
    assert ok
    assert "request id" in msg
    assert mock_run.call_args[0][0][-1].endswith(".pdf")


def test_print_image_conversion_failure_reports_error(tmp_path):
    from PIL import Image
    img = tmp_path / "foto.jpg"
    Image.new("RGB", (20, 20)).save(str(img), "JPEG")
    with patch("clippy.tools_print._convert_image_to_pdf", return_value=(None, "pillow boom")), \
         patch("clippy.tools_print.subprocess.run") as mock_run:
        ok, msg = _print_file(str(img), None)
    assert not ok
    assert "conversión de imagen" in msg
    assert "pillow boom" in msg
    mock_run.assert_not_called()  # nunca llega a invocar lp


def test_print_garbage_named_jpg_is_not_treated_as_image(tmp_path):
    """Un archivo con extensión .jpg pero contenido no-imagen no debe
    intentar conversión de imagen — pasa directo a lp (dejando que CUPS
    decida, igual que cualquier archivo no reconocido)."""
    fake_img = tmp_path / "roto.jpg"
    fake_img.write_bytes(b"no es una imagen de verdad")
    with patch("clippy.tools_print.subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stdout="request id is Z", stderr="")
        ok, msg = _print_file(str(fake_img), None)
    assert ok
    assert mock_run.call_args[0][0][-1] == str(fake_img)  # sin conversión, path original


def test_multifile_order_prints_every_file(wa_conn, tmp_path):
    """Un pedido multi-archivo guarda las rutas en `file_path` separadas por
    newline. `os.path.exists()` sobre ese string entero daba False, así que el
    pedido se aprobaba y el cliente recibía '¡aprobado!' SIN que se imprimiera
    nada. Ahora se desarma y se imprime cada archivo."""
    a = tmp_path / "a.pdf"; a.write_bytes(b"%PDF-1.4\n")
    b = tmp_path / "b.pdf"; b.write_bytes(b"%PDF-1.4\n")
    cid = upsert_client(wa_conn, "521111111111", "Juan")
    create_order(wa_conn, cid, "a.pdf | b.pdf", f"{a}\n{b}", "normal", "bn", 1)

    with patch("clippy.tools_print.requests.post") as mock_post, \
         patch("clippy.tools_print.subprocess.run") as mock_run:
        mock_post.return_value = MagicMock(ok=True)
        mock_run.return_value = MagicMock(returncode=0, stdout="request id P-1", stderr="")
        result = dispatch(wa_conn, BRIDGE, "approve_print_order",
                          {"order_num": "P001", "price": 30.0})

    assert "imprimiendo" in result
    printed = [c.args[0][-1] for c in mock_run.call_args_list]
    assert printed == [str(a), str(b)]        # los DOS, no el string pegado


def test_multifile_order_reports_partial_failure(wa_conn, tmp_path):
    """Si un archivo del pedido falla, el resultado NO puede decir 'imprimiendo'."""
    a = tmp_path / "a.pdf"; a.write_bytes(b"%PDF-1.4\n")
    b = tmp_path / "b.pdf"; b.write_bytes(b"%PDF-1.4\n")
    cid = upsert_client(wa_conn, "521111111111", "Juan")
    create_order(wa_conn, cid, "a.pdf | b.pdf", f"{a}\n{b}", "normal", "bn", 1)

    def _lp(cmd, **kw):
        ok = cmd[-1] == str(a)
        return MagicMock(returncode=0 if ok else 1,
                         stdout="request id P-1" if ok else "",
                         stderr="" if ok else "lp: sin papel")

    with patch("clippy.tools_print.requests.post") as mock_post, \
         patch("clippy.tools_print.subprocess.run", side_effect=_lp):
        mock_post.return_value = MagicMock(ok=True)
        result = dispatch(wa_conn, BRIDGE, "approve_print_order",
                          {"order_num": "P001", "price": 30.0})

    assert "falló" in result
    assert "1/2" in result


def test_update_print_status_rejects_invalid_status(wa_conn):
    """El LLM puede inventar un estado; el tool debe devolver error, no reventar."""
    cid = upsert_client(wa_conn, "521111111111", "Juan")
    create_order(wa_conn, cid, "5 copias")
    result = dispatch(wa_conn, BRIDGE, "update_print_status",
                      {"order_num": "P001", "status": "imprimiendoo"})
    assert "error" in result.lower()
    from clippy.wa_store import get_order
    assert get_order(wa_conn, "P001")["status"] == "nuevo"
