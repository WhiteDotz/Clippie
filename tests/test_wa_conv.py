import pytest
from clippy.wa_conv import (
    detect_command, detect_color, is_affirmative, is_negative, detect_menu_choice,
)


# detect_menu_choice
def test_menu_choice_by_number():
    assert detect_menu_choice("1") == "imprimir"
    assert detect_menu_choice("2") == "ia"
    assert detect_menu_choice("0") == "menu"

def test_menu_choice_by_word():
    assert detect_menu_choice("menu") == "menu"
    assert detect_menu_choice("/menu") == "menu"
    assert detect_menu_choice("imprimir") == "imprimir"
    assert detect_menu_choice("/imprimir") == "imprimir"

def test_menu_choice_case_and_accents():
    assert detect_menu_choice("  MENÚ  ") == "menu"
    assert detect_menu_choice("Imprimir") == "imprimir"

def test_menu_choice_none_for_noise():
    assert detect_menu_choice("hola") is None
    assert detect_menu_choice("5 copias color") is None
    assert detect_menu_choice("") is None
    assert detect_menu_choice("3") is None  # opción inexistente


# detect_command
def test_detect_command_imprimir():
    assert detect_command("/imprimir") == "imprimir"

def test_detect_command_salir():
    assert detect_command("/salir") == "salir"

def test_detect_command_case_insensitive():
    assert detect_command("/IMPRIMIR") == "imprimir"

def test_detect_command_none_for_regular_text():
    assert detect_command("quiero copias") is None

def test_detect_command_none_for_empty():
    assert detect_command("") is None

def test_detect_command_leading_space():
    assert detect_command("  /salir") == "salir"


# detect_color
def test_detect_color_color_variants():
    assert detect_color("a color") == "color"
    assert detect_color("color") == "color"
    assert detect_color("a colores") == "color"
    assert detect_color("quiero a color por favor") == "color"

def test_detect_color_bn_variants():
    assert detect_color("blanco y negro") == "bn"
    assert detect_color("bn") == "bn"
    assert detect_color("b/n") == "bn"
    assert detect_color("en negro") == "bn"

def test_detect_color_none():
    assert detect_color("aquí está mi archivo") is None
    assert detect_color("") is None

def test_detect_color_case_insensitive():
    assert detect_color("A COLOR") == "color"
    assert detect_color("Blanco Y Negro") == "bn"


# is_affirmative
def test_is_affirmative_variants():
    for word in ["sí", "si", "yes", "ok", "dale", "va", "ándale", "andale"]:
        assert is_affirmative(word) is True, f"Expected True for '{word}'"

def test_is_affirmative_case_insensitive():
    assert is_affirmative("SÍ") is True
    assert is_affirmative("OK") is True

def test_is_affirmative_false_for_no():
    assert is_affirmative("no") is False

def test_is_affirmative_false_for_random():
    assert is_affirmative("quiero un descuento") is False


# is_negative
def test_is_negative_variants():
    for word in ["no", "cancel", "cancelar", "nope"]:
        assert is_negative(word) is True, f"Expected True for '{word}'"

def test_is_negative_case_insensitive():
    assert is_negative("NO") is True
    assert is_negative("CANCEL") is True

def test_is_negative_false_for_si():
    assert is_negative("sí") is False

def test_is_negative_false_for_random():
    assert is_negative("envíame el total") is False


from clippy.wa_conv import (
    is_done, parse_remove, format_page_ranges, wants_all_pages,
    parse_page_selection,
)


# is_done
def test_is_done_variants():
    for word in ["listo", "ya", "ya esta", "eso es todo"]:
        assert is_done(word) is True

def test_is_done_case_insensitive():
    assert is_done("LISTO") is True

def test_is_done_false_for_random():
    assert is_done("mandame el precio") is False


# parse_remove
def test_parse_remove_valid():
    assert parse_remove("quitar 2") == 2

def test_parse_remove_none_without_keyword():
    assert parse_remove("el archivo 2") is None

def test_parse_remove_case_insensitive():
    assert parse_remove("QUITAR 3") == 3


# format_page_ranges
def test_format_page_ranges_mixed():
    assert format_page_ranges([1, 2, 3, 5, 7, 8, 9]) == "1-3,5,7-9"

def test_format_page_ranges_single_page():
    assert format_page_ranges([4]) == "4"

def test_format_page_ranges_all_consecutive():
    assert format_page_ranges([1, 2, 3, 4]) == "1-4"

def test_format_page_ranges_empty():
    assert format_page_ranges([]) == ""

def test_format_page_ranges_unsorted_and_duplicates():
    assert format_page_ranges([5, 1, 3, 2, 3]) == "1-3,5"


# wants_all_pages
def test_wants_all_pages_affirmative():
    assert wants_all_pages("sí") is True

def test_wants_all_pages_todas_keyword():
    assert wants_all_pages("todas") is True
    assert wants_all_pages("todo completo") is True

def test_wants_all_pages_false_for_random():
    assert wants_all_pages("omitir 2") is False


# parse_page_selection
def test_parse_page_selection_all_affirmative():
    result, error = parse_page_selection("sí", 10)
    assert result == "all"
    assert error is None

def test_parse_page_selection_todas_keyword():
    result, error = parse_page_selection("todas", 10)
    assert result == "all"
    assert error is None

def test_parse_page_selection_include_range():
    result, error = parse_page_selection("1-3,5", 10)
    assert error is None
    assert result == [1, 2, 3, 5]

def test_parse_page_selection_single_page():
    result, error = parse_page_selection("7", 10)
    assert error is None
    assert result == [7]

def test_parse_page_selection_exclude_keyword():
    result, error = parse_page_selection("omitir 2,4", 5)
    assert error is None
    assert result == [1, 3, 5]

def test_parse_page_selection_exclude_menos_keyword():
    result, error = parse_page_selection("menos la 3", 5)
    assert error is None
    assert result == [1, 2, 4, 5]

def test_parse_page_selection_exclude_all_is_error():
    result, error = parse_page_selection("omitir 1,2,3", 3)
    assert result is None
    assert "omitir todas" in error.lower()

def test_parse_page_selection_out_of_range():
    result, error = parse_page_selection("1-3,8", 5)
    assert result is None
    assert "8" in error

def test_parse_page_selection_garbage_text():
    result, error = parse_page_selection("no se que quiero", 5)
    assert result is None
    assert error is not None

def test_parse_page_selection_reversed_range_is_lenient():
    """'5-3' se interpreta como 3-5, no como error."""
    result, error = parse_page_selection("5-3", 10)
    assert error is None
    assert result == [3, 4, 5]

def test_parse_page_selection_todas_menos_is_exclusion():
    """'todas menos la 3' debe excluir la página 3, no imprimir todas."""
    result, error = parse_page_selection("todas menos la 3", 5)
    assert error is None
    assert result == [1, 2, 4, 5]

def test_parse_page_selection_todo_excepto_is_exclusion():
    """'todo excepto la 5' debe excluir la página 5, no imprimir todas."""
    result, error = parse_page_selection("todo excepto la 5", 10)
    assert error is None
    assert result == [1, 2, 3, 4, 6, 7, 8, 9, 10]

def test_parse_page_selection_all_with_incidental_exclude_word():
    """'todas sin problema' es 'todas', no una exclusión — sin dígitos no hay nada que excluir."""
    result, error = parse_page_selection("todas sin problema", 5)
    assert result == "all"
    assert error is None

def test_parse_page_selection_all_with_incidental_quitar_word():
    """'imprime todas, no quitar nada' es 'todas' — sin dígitos no hay exclusión real."""
    result, error = parse_page_selection("imprime todas, no quitar nada", 5)
    assert result == "all"
    assert error is None


from clippy.wa_conv import parse_admin_command


# parse_admin_command
def test_parse_admin_command_pedidos():
    assert parse_admin_command("/pedidos") == ("pedidos", "")

def test_parse_admin_command_pedidos_case_insensitive():
    assert parse_admin_command("/PEDIDOS") == ("pedidos", "")

def test_parse_admin_command_deudas_sin_nombre():
    assert parse_admin_command("/deudas") == ("deudas", "")

def test_parse_admin_command_deudas_con_nombre():
    assert parse_admin_command("/deudas Juan") == ("deudas", "Juan")

def test_parse_admin_command_deudas_nombre_con_espacios():
    assert parse_admin_command("/deudas Juan Perez") == ("deudas", "Juan Perez")

def test_parse_admin_command_deudas_case_insensitive_comando():
    assert parse_admin_command("/DEUDAS Juan") == ("deudas", "Juan")

def test_parse_admin_command_none_para_otros_comandos():
    assert parse_admin_command("/imprimir") is None
    assert parse_admin_command("/salir") is None

def test_parse_admin_command_none_para_texto_normal():
    assert parse_admin_command("hola quiero copias") is None
    assert parse_admin_command("") is None

def test_parse_admin_command_leading_space():
    assert parse_admin_command("  /pedidos") == ("pedidos", "")
