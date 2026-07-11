import sqlite3
import pytest
from clippy.wa_store import (
    wa_connect, wa_init_db, upsert_client, next_order_num, create_order,
    get_order, get_active_orders, approve_order, update_status,
    register_payment, get_order_balance, get_debts, get_stale_orders,
    get_conv_state, set_conv_state, clear_conv_state,
)

@pytest.fixture
def conn(tmp_path):
    c = wa_connect(str(tmp_path / "wa_test.db"))
    wa_init_db(c)
    return c

def test_upsert_client_creates_new(conn):
    cid = upsert_client(conn, "521234567890", "Juan")
    assert cid == 1
    row = conn.execute("SELECT * FROM wa_clients WHERE id=1").fetchone()
    assert row["phone"] == "521234567890"
    assert row["name"] == "Juan"

def test_upsert_client_idempotent(conn):
    id1 = upsert_client(conn, "521234567890", "Juan")
    id2 = upsert_client(conn, "521234567890")
    assert id1 == id2
    count = conn.execute("SELECT COUNT(*) FROM wa_clients").fetchone()[0]
    assert count == 1

def test_next_order_num_sequential(conn):
    assert next_order_num(conn) == "P001"
    cid = upsert_client(conn, "521111111111")
    create_order(conn, cid, "5 copias")
    assert next_order_num(conn) == "P002"

def test_create_order_returns_num(conn):
    cid = upsert_client(conn, "521111111111")
    num = create_order(conn, cid, "3 fotos glossy", paper_type="glossy", color="color", quantity=3)
    assert num == "P001"
    order = get_order(conn, "P001")
    assert order["description"] == "3 fotos glossy"
    assert order["status"] == "nuevo"
    assert order["quantity"] == 3

def test_approve_order_sets_price(conn):
    cid = upsert_client(conn, "521111111111")
    create_order(conn, cid, "test")
    ok = approve_order(conn, "P001", 25.0)
    assert ok is True
    order = get_order(conn, "P001")
    assert order["status"] == "aprobado"
    assert order["total_price"] == 25.0

def test_approve_order_fails_if_not_nuevo(conn):
    cid = upsert_client(conn, "521111111111")
    create_order(conn, cid, "test")
    approve_order(conn, "P001", 25.0)
    ok = approve_order(conn, "P001", 30.0)  # already aprobado
    assert ok is False

def test_update_status(conn):
    cid = upsert_client(conn, "521111111111")
    create_order(conn, cid, "test")
    ok = update_status(conn, "P001", "listo")
    assert ok is True
    assert get_order(conn, "P001")["status"] == "listo"

def test_register_payment_and_balance(conn):
    cid = upsert_client(conn, "521111111111")
    create_order(conn, cid, "test")
    approve_order(conn, "P001", 50.0)
    balance = register_payment(conn, "P001", 30.0, "efectivo")
    assert balance["total"] == 50.0
    assert balance["paid"] == 30.0
    assert balance["balance"] == 20.0

def test_get_debts_lists_unpaid_orders(conn):
    cid = upsert_client(conn, "521111111111")
    create_order(conn, cid, "test")
    approve_order(conn, "P001", 50.0)
    register_payment(conn, "P001", 20.0)
    debts = get_debts(conn)
    assert len(debts) == 1
    assert debts[0]["order_num"] == "P001"

def test_get_debts_excludes_fully_paid(conn):
    cid = upsert_client(conn, "521111111111")
    create_order(conn, cid, "test")
    approve_order(conn, "P001", 50.0)
    register_payment(conn, "P001", 50.0)
    debts = get_debts(conn)
    assert len(debts) == 0

def test_get_active_orders_excludes_terminal(conn):
    cid = upsert_client(conn, "521111111111")
    create_order(conn, cid, "pedido activo")
    cid2 = upsert_client(conn, "529999999999")
    create_order(conn, cid2, "pedido entregado")
    update_status(conn, "P002", "entregado")
    orders = get_active_orders(conn)
    assert len(orders) == 1
    assert orders[0]["order_num"] == "P001"

def test_get_stale_orders_nuevo(conn):
    cid = upsert_client(conn, "521111111111")
    create_order(conn, cid, "stale order")
    # Force updated_at to 3 hours ago
    conn.execute(
        "UPDATE wa_orders SET updated_at=datetime('now', '-3 hours') WHERE order_num='P001'"
    )
    conn.commit()
    stale = get_stale_orders(conn, nuevo_min=120, aprobado_min=240)
    assert len(stale) == 1
    assert stale[0]["order_num"] == "P001"

def test_get_stale_orders_recent_not_stale(conn):
    cid = upsert_client(conn, "521111111111")
    create_order(conn, cid, "recent order")
    stale = get_stale_orders(conn, nuevo_min=120, aprobado_min=240)
    assert len(stale) == 0

def test_get_conv_state_default_idle(conn):
    state = get_conv_state(conn, "521234567890")
    assert state == {"step": "idle", "data": {}}

def test_set_and_get_conv_state(conn):
    set_conv_state(conn, "521234567890", "awaiting_doc", {"color_hint": "color"})
    state = get_conv_state(conn, "521234567890")
    assert state["step"] == "awaiting_doc"
    assert state["data"]["color_hint"] == "color"

def test_set_conv_state_overwrites(conn):
    set_conv_state(conn, "521234567890", "awaiting_doc", {"color_hint": "color"})
    set_conv_state(conn, "521234567890", "awaiting_confirm", {"price": 5.0})
    state = get_conv_state(conn, "521234567890")
    assert state["step"] == "awaiting_confirm"
    assert state["data"]["price"] == 5.0
    assert "color_hint" not in state["data"]

def test_clear_conv_state(conn):
    set_conv_state(conn, "521234567890", "awaiting_doc", {"color_hint": "bn"})
    clear_conv_state(conn, "521234567890")
    state = get_conv_state(conn, "521234567890")
    assert state == {"step": "idle", "data": {}}

def test_conv_state_independent_per_phone(conn):
    set_conv_state(conn, "521111111111", "awaiting_doc", {})
    set_conv_state(conn, "529999999999", "awaiting_confirm", {"price": 10.0})
    assert get_conv_state(conn, "521111111111")["step"] == "awaiting_doc"
    assert get_conv_state(conn, "529999999999")["step"] == "awaiting_confirm"


def test_register_payment_rejects_non_positive_amount(conn):
    """Un pago ≤ 0 corrompe el saldo: un monto negativo INFLA la deuda del
    cliente en vez de reducirla. La validación vive en el store porque el monto
    entra por comando de admin y por tool del LLM."""
    cid = upsert_client(conn, "521234567890")
    num = create_order(conn, cid, "tarea.pdf", "/tmp/t.pdf", "normal", "bn", 1)
    approve_order(conn, num, 50.0)

    with pytest.raises(ValueError):
        register_payment(conn, num, 0)
    with pytest.raises(ValueError):
        register_payment(conn, num, -20)

    bal = register_payment(conn, num, 20)          # válido
    assert bal["paid"] == 20
    assert conn.execute("SELECT COUNT(*) c FROM wa_payments").fetchone()["c"] == 1


def test_update_status_rejects_unknown_status(conn):
    """update_status aceptaba cualquier string: un typo del LLM ('imprimiendoo')
    dejaba el pedido en un estado que ninguna query reconoce — invisible en
    /pedidos y fuera del barrido de stale."""
    cid = upsert_client(conn, "521234567890")
    num = create_order(conn, cid, "tarea.pdf", "/tmp/t.pdf", "normal", "bn", 1)

    with pytest.raises(ValueError):
        update_status(conn, num, "imprimiendoo")
    assert get_order(conn, num)["status"] == "nuevo"   # intacto

    assert update_status(conn, num, "imprimiendo") is True
    assert get_order(conn, num)["status"] == "imprimiendo"
