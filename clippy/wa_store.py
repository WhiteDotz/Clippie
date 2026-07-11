import sqlite3
import json
from datetime import datetime

def wa_connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn

WA_SCHEMA = """
CREATE TABLE IF NOT EXISTS wa_clients(
  id INTEGER PRIMARY KEY,
  phone TEXT UNIQUE NOT NULL,
  name TEXT,
  first_seen_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS wa_orders(
  id INTEGER PRIMARY KEY,
  order_num TEXT UNIQUE NOT NULL,
  client_id INTEGER NOT NULL REFERENCES wa_clients(id),
  description TEXT,
  file_path TEXT,
  paper_type TEXT,
  color TEXT,
  quantity INTEGER DEFAULT 1,
  total_price REAL,
  status TEXT NOT NULL DEFAULT 'nuevo',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS wa_payments(
  id INTEGER PRIMARY KEY,
  order_id INTEGER NOT NULL REFERENCES wa_orders(id),
  amount REAL NOT NULL,
  note TEXT,
  paid_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS wa_conv_state(
  phone TEXT PRIMARY KEY,
  step TEXT NOT NULL DEFAULT 'idle',
  data TEXT NOT NULL DEFAULT '{}',
  updated_at TEXT NOT NULL
);
"""

def wa_init_db(conn) -> None:
    conn.executescript(WA_SCHEMA)
    conn.commit()

def _now() -> str:
    # Use UTC to avoid timezone interpretation issues in SQLite
    from datetime import timezone
    return datetime.now(timezone.utc).replace(microsecond=0, tzinfo=None).isoformat()

def upsert_client(conn, phone: str, name: str = None) -> int:
    now = _now()
    conn.execute(
        "INSERT INTO wa_clients(phone, name, first_seen_at, last_seen_at) VALUES (?,?,?,?) "
        "ON CONFLICT(phone) DO UPDATE SET last_seen_at=excluded.last_seen_at, "
        "name=COALESCE(excluded.name, wa_clients.name)",
        (phone, name, now, now))
    conn.commit()
    return conn.execute("SELECT id FROM wa_clients WHERE phone=?", (phone,)).fetchone()["id"]

def next_order_num(conn) -> str:
    row = conn.execute("SELECT COUNT(*) as n FROM wa_orders").fetchone()
    return f"P{row['n'] + 1:03d}"

def create_order(conn, client_id: int, description: str, file_path: str = None,
                 paper_type: str = None, color: str = None, quantity: int = 1) -> str:
    now = _now()
    order_num = next_order_num(conn)
    conn.execute(
        "INSERT INTO wa_orders(order_num, client_id, description, file_path, "
        "paper_type, color, quantity, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (order_num, client_id, description, file_path, paper_type, color, quantity, now, now))
    conn.commit()
    return order_num

def get_order(conn, order_num: str):
    return conn.execute(
        "SELECT o.*, c.phone, c.name as client_name FROM wa_orders o "
        "JOIN wa_clients c ON c.id=o.client_id WHERE o.order_num=?",
        (order_num,)).fetchone()

def get_active_orders(conn, status: str = None):
    if status:
        return conn.execute(
            "SELECT o.*, c.phone, c.name as client_name FROM wa_orders o "
            "JOIN wa_clients c ON c.id=o.client_id WHERE o.status=? ORDER BY o.created_at DESC",
            (status,)).fetchall()
    return conn.execute(
        "SELECT o.*, c.phone, c.name as client_name FROM wa_orders o "
        "JOIN wa_clients c ON c.id=o.client_id "
        "WHERE o.status NOT IN ('entregado','cancelado') ORDER BY o.created_at DESC").fetchall()

def get_client_balance_by_phone(conn, phone: str) -> float:
    """Deuda total pendiente del cliente (pedidos aprobados/imprimiendo, sin cancelados/entregados)."""
    row = conn.execute(
        """SELECT COALESCE(SUM(o.total_price - COALESCE(p.paid, 0)), 0) as debt
           FROM wa_orders o
           JOIN wa_clients c ON c.id = o.client_id
           LEFT JOIN (SELECT order_id, SUM(amount) as paid FROM wa_payments GROUP BY order_id) p
             ON p.order_id = o.id
           WHERE c.phone = ?
             AND o.status NOT IN ('cancelado', 'entregado')
             AND o.total_price IS NOT NULL""",
        (phone,)).fetchone()
    return float(row["debt"]) if row and row["debt"] else 0.0


def snooze_order(conn, order_num: str) -> None:
    """Resetea updated_at a ahora → no aparece en stale por 2h."""
    conn.execute("UPDATE wa_orders SET updated_at=? WHERE order_num=?", (_now(), order_num))
    conn.commit()

def approve_order(conn, order_num: str, price: float) -> bool:
    now = _now()
    cur = conn.execute(
        "UPDATE wa_orders SET status='aprobado', total_price=?, updated_at=? "
        "WHERE order_num=? AND status='nuevo'",
        (price, now, order_num))
    conn.commit()
    return cur.rowcount > 0

# Valid order states. update_status used to accept any string: a typo from the
# LLM ("imprimiendoo") left the order in a state no query recognizes — invisible
# in /pedidos and out of the stale sweep.
VALID_STATUS = frozenset({"nuevo", "aprobado", "imprimiendo", "listo",
                          "entregado", "cancelado"})

def update_status(conn, order_num: str, status: str) -> bool:
    if status not in VALID_STATUS:
        raise ValueError(
            f"estado inválido: {status!r} (válidos: {', '.join(sorted(VALID_STATUS))})")
    now = _now()
    cur = conn.execute(
        "UPDATE wa_orders SET status=?, updated_at=? WHERE order_num=?",
        (status, now, order_num))
    conn.commit()
    return cur.rowcount > 0

def register_payment(conn, order_num: str, amount: float, note: str = None) -> dict:
    order = get_order(conn, order_num)
    if not order:
        raise ValueError(f"Pedido {order_num} no existe")
    # An amount <= 0 corrupts the balance (a negative one INFLATES the debt).
    if not isinstance(amount, (int, float)) or amount <= 0:
        raise ValueError(f"monto inválido: {amount!r} (debe ser > 0)")
    conn.execute(
        "INSERT INTO wa_payments(order_id, amount, note, paid_at) VALUES (?,?,?,?)",
        (order["id"], amount, note, _now()))
    conn.commit()
    return get_order_balance(conn, order["id"])

def get_order_balance(conn, order_id: int) -> dict:
    order = conn.execute("SELECT * FROM wa_orders WHERE id=?", (order_id,)).fetchone()
    paid = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) as total FROM wa_payments WHERE order_id=?",
        (order_id,)).fetchone()["total"]
    total = order["total_price"] or 0.0
    return {"total": total, "paid": paid, "balance": round(total - paid, 2)}

def get_debts(conn):
    return conn.execute(
        """SELECT o.order_num, o.description, o.total_price, o.status,
                  c.phone, c.name as client_name,
                  COALESCE(SUM(p.amount), 0) as paid
           FROM wa_orders o
           JOIN wa_clients c ON c.id=o.client_id
           LEFT JOIN wa_payments p ON p.order_id=o.id
           WHERE o.status NOT IN ('cancelado') AND o.total_price IS NOT NULL
           GROUP BY o.id
           HAVING o.total_price - COALESCE(SUM(p.amount), 0) > 0
           ORDER BY o.created_at""").fetchall()

def get_stale_orders(conn, nuevo_min: int = 120, aprobado_min: int = 240):
    return conn.execute(
        """SELECT *,
           CAST((julianday('now') - julianday(updated_at)) * 1440 AS INTEGER) as minutes_ago
           FROM wa_orders
           WHERE (status='nuevo'
                  AND CAST((julianday('now') - julianday(updated_at)) * 1440 AS INTEGER) >= ?)
              OR (status='aprobado'
                  AND CAST((julianday('now') - julianday(updated_at)) * 1440 AS INTEGER) >= ?)
        """, (nuevo_min, aprobado_min)).fetchall()

def get_conv_state(conn, phone: str) -> dict:
    row = conn.execute(
        "SELECT step, data FROM wa_conv_state WHERE phone=?", (phone,)
    ).fetchone()
    if row is None:
        return {"step": "idle", "data": {}}
    return {"step": row["step"], "data": json.loads(row["data"])}

def set_conv_state(conn, phone: str, step: str, data: dict) -> None:
    now = _now()
    conn.execute(
        "INSERT INTO wa_conv_state(phone, step, data, updated_at) VALUES (?,?,?,?) "
        "ON CONFLICT(phone) DO UPDATE SET step=excluded.step, data=excluded.data, "
        "updated_at=excluded.updated_at",
        (phone, step, json.dumps(data), now))
    conn.commit()

def clear_conv_state(conn, phone: str) -> None:
    set_conv_state(conn, phone, "idle", {})
