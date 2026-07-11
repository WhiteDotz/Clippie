from unittest.mock import patch
from clippy import wa_ai


# _parse
def test_parse_clean_json():
    out = '{"summary": "2 copias del contrato", "color": "bn", "copies": 2, "double_sided": true, "finishing": "engargolado"}'
    d = wa_ai._parse(out)
    assert d["summary"] == "2 copias del contrato"
    assert d["color"] == "bn"
    assert d["copies"] == 2
    assert d["double_sided"] is True
    assert d["finishing"] == "engargolado"


def test_parse_extracts_json_amid_text():
    out = 'Claro, aquí está:\n{"summary": "foto tamaño carta", "color": "color"}\nEspero ayude.'
    d = wa_ai._parse(out)
    assert d["summary"] == "foto tamaño carta"
    assert d["color"] == "color"
    assert d["copies"] is None


def test_parse_normalizes_bad_fields():
    out = '{"summary": "algo", "color": "sepia", "copies": -3, "double_sided": "quizas", "finishing": null}'
    d = wa_ai._parse(out)
    assert d["color"] is None       # color inválido → None
    assert d["copies"] is None      # copies <= 0 → None
    assert d["double_sided"] is None
    assert d["finishing"] is None


def test_parse_rejects_no_summary():
    assert wa_ai._parse('{"color": "bn"}') is None


def test_parse_rejects_garbage():
    assert wa_ai._parse("no json aquí") is None
    assert wa_ai._parse("") is None
    assert wa_ai._parse(None) is None


# describe_order
def test_describe_order_empty_text():
    assert wa_ai.describe_order("") is None
    assert wa_ai.describe_order("   ") is None


def test_describe_order_no_cli_available():
    with patch.object(wa_ai, "_resolve", return_value=None):
        assert wa_ai.describe_order("2 copias a color") is None


def test_describe_order_falls_back_to_claude():
    """agy no disponible → usa claude; verifica que intenta ambos en orden."""
    calls = []

    def fake_resolve(bins, name):
        calls.append(name)
        return None if name == "agy" else "/fake/claude"

    with patch.object(wa_ai, "_resolve", side_effect=fake_resolve), \
         patch.object(wa_ai, "_run_cli", return_value='{"summary": "ok", "color": "bn"}'):
        d = wa_ai.describe_order("copias en negro")
    assert calls == ["agy", "claude"]
    assert d["summary"] == "ok"
