import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from clippy.wa_handler import _make_order_keyboard
from clippy import tools_print
from clippy.wa_store import wa_connect, wa_init_db, upsert_client, create_order, get_order
from clippy.admin import handle_print_callback as _handle_print_callback


# ---------------------------------------------------------------------------
# _make_order_keyboard
# ---------------------------------------------------------------------------

def test_make_order_keyboard_structure_with_price():
    kb = _make_order_keyboard("P001", 25.0)
    buttons = kb.inline_keyboard
    # Expect two rows
    assert len(buttons) == 2
    # Flatten all buttons
    all_buttons = [btn for row in buttons for btn in row]
    # Find approve button
    approve_btn = next((b for b in all_buttons if "print:approve" in b.callback_data), None)
    assert approve_btn is not None
    assert "P001" in approve_btn.callback_data
    assert "25.0" in approve_btn.callback_data
    # Label shows price
    assert "25" in approve_btn.text


def test_make_order_keyboard_structure_without_price():
    kb = _make_order_keyboard("P002", None)
    all_buttons = [btn for row in kb.inline_keyboard for btn in row]
    approve_btn = next((b for b in all_buttons if "print:approve" in b.callback_data), None)
    assert approve_btn is not None
    assert "P002" in approve_btn.callback_data
    # callback_data ends with :0 when no price
    assert approve_btn.callback_data.endswith(":0")
    # Label has no dollar amount
    assert "$" not in approve_btn.text


def test_make_order_keyboard_has_reject_button():
    kb = _make_order_keyboard("P003", 30.0)
    all_buttons = [btn for row in kb.inline_keyboard for btn in row]
    reject_btn = next((b for b in all_buttons if "print:reject" in b.callback_data), None)
    assert reject_btn is not None
    assert "P003" in reject_btn.callback_data


def test_make_order_keyboard_has_edit_price_button():
    kb = _make_order_keyboard("P004", 15.0)
    all_buttons = [btn for row in kb.inline_keyboard for btn in row]
    edit_btn = next((b for b in all_buttons if "print:edit_price" in b.callback_data), None)
    assert edit_btn is not None
    assert "P004" in edit_btn.callback_data


# ---------------------------------------------------------------------------
# handle_print_callback via tools_print.dispatch (integration smoke test)
# ---------------------------------------------------------------------------

def test_dispatch_approve_called_with_correct_args(tmp_path):
    """Verifica que dispatch recibe los args correctos en el flujo de aprobación."""
    wa_conn = wa_connect(str(tmp_path / "wa.db"))
    wa_init_db(wa_conn)
    cid = upsert_client(wa_conn, "521234567890")
    create_order(wa_conn, cid, "10 copias")

    with patch("clippy.tools_print.requests.post") as mock_post:
        mock_post.return_value = MagicMock(ok=True)
        result = tools_print.dispatch(
            wa_conn, "http://127.0.0.1:3000",
            "approve_print_order", {"order_num": "P001", "price": 25.0})

    assert "aprobado" in result.lower()
    assert "25" in result


def test_dispatch_reject_updates_status(tmp_path):
    """Verifica que dispatch rechaza un pedido correctamente."""
    wa_conn = wa_connect(str(tmp_path / "wa.db"))
    wa_init_db(wa_conn)
    cid = upsert_client(wa_conn, "521234567890")
    create_order(wa_conn, cid, "5 copias")

    with patch("clippy.tools_print.requests.post") as mock_post:
        mock_post.return_value = MagicMock(ok=True)
        result = tools_print.dispatch(
            wa_conn, "http://127.0.0.1:3000",
            "update_print_status", {"order_num": "P001", "status": "cancelado"})

    assert "cancelado" in result
    order = get_order(wa_conn, "P001")
    assert order["status"] == "cancelado"


# ---------------------------------------------------------------------------
# _handle_print_callback — verifica que inline keyboard se elimina tras la acción
# ---------------------------------------------------------------------------

def _make_query(callback_data: str) -> MagicMock:
    """Helper: construye un mock de CallbackQuery con los campos necesarios."""
    query = MagicMock()
    query.data = callback_data
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    query.edit_message_reply_markup = AsyncMock()
    query.message = MagicMock()
    query.message.reply_text = AsyncMock()
    return query


async def test_approve_removes_keyboard(tmp_path):
    """Después de aprobar, edit_message_text debe llamarse con reply_markup=None."""
    wa_conn = wa_connect(str(tmp_path / "wa.db"))
    wa_init_db(wa_conn)
    cid = upsert_client(wa_conn, "521234567890")
    create_order(wa_conn, cid, "10 copias")

    query = _make_query("print:approve:P001:25.0")

    with patch("clippy.tools_print.requests.post") as mock_post:
        mock_post.return_value = MagicMock(ok=True)
        await _handle_print_callback(query, wa_conn, "http://127.0.0.1:3000")

    query.edit_message_text.assert_called_once()
    _, kwargs = query.edit_message_text.call_args
    assert kwargs.get("reply_markup") is None


async def test_reject_removes_keyboard(tmp_path):
    """Después de rechazar, edit_message_text debe llamarse con reply_markup=None."""
    wa_conn = wa_connect(str(tmp_path / "wa.db"))
    wa_init_db(wa_conn)
    cid = upsert_client(wa_conn, "521234567890")
    create_order(wa_conn, cid, "5 copias")

    query = _make_query("print:reject:P001")

    with patch("clippy.tools_print.requests.post") as mock_post:
        mock_post.return_value = MagicMock(ok=True)
        await _handle_print_callback(query, wa_conn, "http://127.0.0.1:3000")

    query.edit_message_text.assert_called_once()
    _, kwargs = query.edit_message_text.call_args
    assert kwargs.get("reply_markup") is None


# ---------------------------------------------------------------------------
# Wiring: on_callback → _handle_print_callback → tools_print.dispatch
# ---------------------------------------------------------------------------

async def test_on_callback_wiring_calls_dispatch(tmp_path):
    """Verifica que _handle_print_callback (la función real de telegram_bot.py)
    invoca tools_print.dispatch con los argumentos correctos al procesar print:approve."""
    wa_conn = wa_connect(str(tmp_path / "wa.db"))
    wa_init_db(wa_conn)
    cid = upsert_client(wa_conn, "521234567890")
    create_order(wa_conn, cid, "15 copias")

    query = _make_query("print:approve:P001:30.0")

    with patch("clippy.tools_print.dispatch") as mock_dispatch:
        mock_dispatch.return_value = "✅ Pedido P001 aprobado a $30.0/hoja"
        await _handle_print_callback(query, wa_conn, "http://127.0.0.1:3000")

    mock_dispatch.assert_called_once_with(
        wa_conn, "http://127.0.0.1:3000",
        "approve_print_order", {"order_num": "P001", "price": 30.0},
    )
