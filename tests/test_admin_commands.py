"""Parser de los comandos de texto del dueño en Telegram.

Los botones inline solo cubren aprobar-al-precio-sugerido, rechazar y posponer.
Cuando el estimador no sugiere precio, el bot pide `p001 aprobar <precio>` — y sin
un MessageHandler que lo consuma esa respuesta caía al vacío: el pedido quedaba
trabado sin forma de aprobarlo.
"""
import pytest

from clippy.__main__ import _parse_admin_text


def test_approve_with_price():
    assert _parse_admin_text("P001 aprobar 45") == (
        "approve_print_order", {"order_num": "P001", "price": 45.0})


def test_order_num_is_case_insensitive_and_price_may_be_decimal():
    assert _parse_admin_text("p12 aprobar 37.50") == (
        "approve_print_order", {"order_num": "P12", "price": 37.5})


def test_payment():
    assert _parse_admin_text("P001 pagado 20") == (
        "register_print_payment", {"order_num": "P001", "amount": 20.0})


@pytest.mark.parametrize("verb", ["listo", "entregado", "cancelado"])
def test_status_verbs_need_no_argument(verb):
    assert _parse_admin_text(f"P001 {verb}") == (
        "update_print_status", {"order_num": "P001", "status": verb})


@pytest.mark.parametrize("text", [
    "P001 aprobar",          # aprobar sin precio: ambiguo, no se adivina
    "P001 pagado",           # pago sin monto
    "hola qué tal",          # charla normal del dueño
    "aprobar 45",            # sin número de pedido
    "P001 imprimir 45",      # verbo inexistente
    "",
])
def test_non_commands_are_ignored(text):
    assert _parse_admin_text(text) is None
