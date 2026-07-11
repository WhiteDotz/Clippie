import pytest
from unittest.mock import AsyncMock
from clippy.wa_store import wa_connect, wa_init_db, upsert_client, create_order, approve_order
from clippy.wa_scheduler import check_stale_orders


@pytest.fixture
def wa_conn(tmp_path):
    c = wa_connect(str(tmp_path / "wa.db"))
    wa_init_db(c)
    return c


@pytest.mark.asyncio
async def test_no_alert_for_recent_orders(wa_conn):
    cid = upsert_client(wa_conn, "521111111111")
    create_order(wa_conn, cid, "recent order")
    mock_bot = AsyncMock()
    await check_stale_orders(wa_conn, mock_bot, 12345)
    mock_bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_alert_for_stale_nuevo(wa_conn):
    cid = upsert_client(wa_conn, "521111111111")
    create_order(wa_conn, cid, "stale order")
    wa_conn.execute(
        "UPDATE wa_orders SET updated_at=datetime('now', '-3 hours') WHERE order_num='P001'"
    )
    wa_conn.commit()
    mock_bot = AsyncMock()
    await check_stale_orders(wa_conn, mock_bot, 12345, nuevo_min=120, aprobado_min=240)
    mock_bot.send_message.assert_called_once()
    call_text = str(mock_bot.send_message.call_args)
    assert "P001" in call_text
    assert "sin aprobar" in call_text or "nuevo" in call_text.lower()


@pytest.mark.asyncio
async def test_alert_for_stale_aprobado(wa_conn):
    cid = upsert_client(wa_conn, "521111111111")
    create_order(wa_conn, cid, "stale approved")
    approve_order(wa_conn, "P001", 25.0)
    wa_conn.execute(
        "UPDATE wa_orders SET updated_at=datetime('now', '-5 hours') WHERE order_num='P001'"
    )
    wa_conn.commit()
    mock_bot = AsyncMock()
    await check_stale_orders(wa_conn, mock_bot, 12345, nuevo_min=120, aprobado_min=240)
    mock_bot.send_message.assert_called_once()
    call_text = str(mock_bot.send_message.call_args)
    assert "P001" in call_text
    assert "sin imprimir" in call_text


@pytest.mark.asyncio
async def test_alert_escapes_markdown_special_chars(wa_conn):
    cid = upsert_client(wa_conn, "521111111111")
    create_order(wa_conn, cid, "informe_final sin cotejar")
    wa_conn.execute(
        "UPDATE wa_orders SET updated_at=datetime('now', '-3 hours') WHERE order_num='P001'"
    )
    wa_conn.commit()
    mock_bot = AsyncMock()
    await check_stale_orders(wa_conn, mock_bot, 12345, nuevo_min=120, aprobado_min=240)
    mock_bot.send_message.assert_called_once()
    assert "\\_" in str(mock_bot.send_message.call_args)


@pytest.mark.asyncio
async def test_alert_falls_back_to_plain_text_if_markdown_send_fails(wa_conn):
    cid = upsert_client(wa_conn, "521111111111")
    create_order(wa_conn, cid, "stale order")
    wa_conn.execute(
        "UPDATE wa_orders SET updated_at=datetime('now', '-3 hours') WHERE order_num='P001'"
    )
    wa_conn.commit()
    mock_bot = AsyncMock()
    mock_bot.send_message.side_effect = [Exception("BadRequest boom"), None]
    await check_stale_orders(wa_conn, mock_bot, 12345, nuevo_min=120, aprobado_min=240)
    assert mock_bot.send_message.call_count == 2
