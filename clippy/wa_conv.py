import re
import unicodedata


def _normalize(text: str) -> str:
    """Lowercase + strip accents for comparison."""
    nfkd = unicodedata.normalize("NFKD", text.lower().strip())
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def detect_command(text: str) -> str | None:
    """Returns 'imprimir', 'salir', or None."""
    m = re.match(r'\s*/(\w+)', text, re.IGNORECASE)
    if m:
        cmd = m.group(1).lower()
        if cmd in ("imprimir", "salir"):
            return cmd
    return None


# Menú de entrada: se muestra con /menu (o "menu"/"0") y sus opciones se eligen
# por número. Vive aparte de detect_command a propósito — detect_command es
# slash-only porque lo consultan los handlers de flujo (awaiting_pages, etc.)
# donde un "1" suelto significa "página 1", no "opción 1". detect_menu_choice
# SOLO se usa en idle, así que ahí sí un "1" bare puede ser un atajo.
MENU_TEXT = (
    "🖨️ *¿Qué necesitas?*\n"
    "1️⃣ Imprimir un documento\n"
    "2️⃣ Describir mi pedido (te ayuda la IA)\n\n"
    "Responde con el *número* de la opción."
)

_MENU_CHOICES = {
    "menu": "menu", "0": "menu",
    "imprimir": "imprimir", "1": "imprimir",
    "describir": "ia", "ia": "ia", "2": "ia",
}


def detect_menu_choice(text: str) -> str | None:
    """En idle: mapea un token (número o palabra, con o sin slash) a una opción
    de menú: 'menu', 'imprimir' o 'ia'. Retorna None si el texto no es una sola
    palabra reconocida — así el bot sigue sordo al ruido ('hola', frases largas).
    """
    norm = _normalize(text)
    m = re.fullmatch(r'/?(\w+)', norm)
    if not m:
        return None
    return _MENU_CHOICES.get(m.group(1))


def detect_color(text: str) -> str | None:
    """Returns 'color', 'bn', or None based on keywords in text."""
    norm = _normalize(text)
    color_patterns = [r'\bcolor(es)?\b', r'\ba color(es)?\b']
    bn_patterns = [r'\bblanco y negro\b', r'\bbn\b', r'\bb/n\b', r'\bnegro\b']
    for pat in color_patterns:
        if re.search(pat, norm):
            return "color"
    for pat in bn_patterns:
        if re.search(pat, norm):
            return "bn"
    return None


def is_affirmative(text: str) -> bool:
    norm = _normalize(text)
    return norm in {"si", "yes", "ok", "dale", "va", "andale"}


def is_negative(text: str) -> bool:
    norm = _normalize(text)
    return norm in {"no", "cancel", "cancelar", "nope"}


def is_done(text: str) -> bool:
    """Returns True si el cliente indica que terminó de mandar archivos."""
    norm = _normalize(text)
    return norm in {"listo", "ya", "ya esta", "eso es todo", "ya termine"}


def parse_remove(text: str) -> int | None:
    """Detecta 'quitar N' y retorna N (1-indexed), o None si no aplica."""
    norm = _normalize(text)
    m = re.search(r'\bquitar\s+(\d+)\b', norm)
    return int(m.group(1)) if m else None


def format_page_ranges(pages: list[int]) -> str:
    """Comprime [1,2,3,5,7,8,9] -> '1-3,5,7-9'."""
    if not pages:
        return ""
    ordered = sorted(set(pages))
    ranges = []
    start = prev = ordered[0]
    for p in ordered[1:]:
        if p == prev + 1:
            prev = p
            continue
        ranges.append(f"{start}-{prev}" if start != prev else str(start))
        start = prev = p
    ranges.append(f"{start}-{prev}" if start != prev else str(start))
    return ",".join(ranges)


def wants_all_pages(text: str) -> bool:
    """Returns True si el texto indica 'todas las páginas' (afirmativo o 'todo'/'todas')."""
    norm = _normalize(text)
    return is_affirmative(text) or bool(re.search(r'\btod[ao]s?\b', norm))


_EXCLUDE_RE = re.compile(r'\b(omite|omitir|menos|excepto|quitar|sin)\b')
_NUM_RANGE_RE = re.compile(r'(\d+)(?:\s*-\s*(\d+))?')


def parse_page_selection(text: str, total_pages: int) -> tuple[str | list[int] | None, str | None]:
    """
    Interpreta la respuesta del cliente sobre qué páginas imprimir.

    Retorna (resultado, error) — exactamente uno de los dos es None:
      - ("all", None) si el cliente quiere todas las páginas.
      - (lista_ordenada_sin_duplicados, None) con las páginas a incluir.
      - (None, "mensaje de error") si no se pudo interpretar o es inválido.
    """
    norm = _normalize(text)

    numbers: set[int] = set()
    out_of_range: set[int] = set()
    found_any = False
    for m in _NUM_RANGE_RE.finditer(norm):
        found_any = True
        start = int(m.group(1))
        end = int(m.group(2)) if m.group(2) else start
        if start > end:
            start, end = end, start
        for p in range(start, end + 1):
            if 1 <= p <= total_pages:
                numbers.add(p)
            else:
                out_of_range.add(p)

    # Solo se considera modo exclusión si hay una keyword de exclusión Y al
    # menos un número — evita falsos positivos en frases como "todas sin
    # problema" donde "sin" no tiene intención de excluir nada.
    exclude_mode = found_any and bool(_EXCLUDE_RE.search(norm))

    if wants_all_pages(text) and not exclude_mode:
        return "all", None

    if not found_any:
        return None, "No entendí qué páginas quieres. Responde *todas*, un rango (*1-3,5*) o *omitir 2,4*."

    if out_of_range:
        fuera = ", ".join(str(p) for p in sorted(out_of_range))
        return None, f"Página(s) fuera de rango: {fuera}. El documento tiene {total_pages} páginas."

    if not numbers:
        return None, "No entendí qué páginas quieres. Responde *todas*, un rango (*1-3,5*) o *omitir 2,4*."

    if exclude_mode:
        included = sorted(set(range(1, total_pages + 1)) - numbers)
        if not included:
            return None, "No puedes omitir todas las páginas."
        return included, None

    return sorted(numbers), None


_ADMIN_CMD_RE = re.compile(r'^\s*/(pedidos|deudas)(?:\s+(.*))?\s*$', re.IGNORECASE)


def parse_admin_command(text: str) -> tuple[str, str] | None:
    """Reconoce comandos de admin ('/pedidos', '/deudas [nombre]').

    Retorna (comando, argumento) con comando en minúsculas y argumento
    ("" si no viene), o None si el texto no es un comando admin reconocido.
    Distinto de detect_command: estos comandos toman argumento libre y
    pertenecen a una superficie separada (admin, no flujo de cliente).
    """
    m = _ADMIN_CMD_RE.match(text)
    if not m:
        return None
    cmd = m.group(1).lower()
    arg = (m.group(2) or "").strip()
    return cmd, arg
