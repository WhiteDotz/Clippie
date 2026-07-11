"""Interpreta la descripción libre de un pedido de impresión con un CLI de IA.

Motor: `agy` (Antigravity CLI) primero; si no está o falla, `claude` CLI. Ambos
en modo print no interactivo (-p). Devuelve un dict estructurado o None si no se
pudo — en ese caso el flujo cae a heurística (usa el texto crudo como
descripción y detecta color por keywords).

Latencia típica: ~15-20s por CLI (arranque de subproceso), por eso solo se usa
fuera del path de menú, con un mensaje de "procesando" al cliente y serializado
por el lock de teléfono.
"""
import json
import logging
import os
import re
import shutil
import subprocess

logger = logging.getLogger(__name__)

TIMEOUT = 45  # s por CLI; cap sobre los ~15-20s típicos de print mode

# El servicio systemd --user corre con PATH mínimo (sin ~/.local/bin donde viven
# agy y claude) → resolvemos por PATH y luego por rutas conocidas, igual que
# claude_cli.
_AGY_BINS = (os.path.expanduser("~/.local/bin/agy"),)
_CLAUDE_BINS = (
    os.path.expanduser("~/.local/bin/claude"),
    os.path.expanduser("~/.claude/local/claude"),
)

# Con ANTHROPIC_API_KEY en el entorno, los CLI usan auth por API (key vieja) en
# vez de la suscripción → los sacamos del subproceso (ver claude_cli).
_STRIP_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")

_PROMPT = (
    "Eres asistente de una imprenta. Un cliente describe un pedido de impresión "
    "en lenguaje natural. Extrae los datos y responde SOLO con un JSON válido, "
    "sin texto adicional ni fences de código, con esta forma exacta:\n"
    '{{"summary": "<resumen breve y claro del pedido para el operador, en '
    'español>", "color": "color"|"bn"|null, "copies": <entero>|null, '
    '"double_sided": true|false|null, "finishing": "<acabado, ej. engargolado>"'
    "|null}}\n"
    "Si un dato no se menciona, usa null. No inventes datos.\n"
    'Descripción del cliente: "{text}"'
)


def _resolve(bins: tuple[str, ...], name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for p in bins:
        if os.path.exists(p) and os.access(p, os.X_OK):
            return p
    return None


def _clean_env() -> dict:
    return {k: v for k, v in os.environ.items() if k not in _STRIP_ENV}


def _run_cli(binary: str, prompt: str, timeout: int) -> str | None:
    try:
        r = subprocess.run([binary, "-p", prompt], capture_output=True,
                           text=True, timeout=timeout, env=_clean_env())
    except subprocess.TimeoutExpired:
        logger.warning("wa_ai: timeout (%ds) en %s", timeout, binary)
        return None
    except Exception as e:
        logger.warning("wa_ai: error lanzando %s: %s", binary, e)
        return None
    if r.returncode != 0:
        logger.warning("wa_ai: %s exit %d — %s", binary, r.returncode, (r.stderr or "")[:200])
        return None
    return (r.stdout or "").strip() or None


_JSON_RE = re.compile(r'\{.*\}', re.DOTALL)


def _parse(out: str | None) -> dict | None:
    if not out:
        return None
    m = _JSON_RE.search(out)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict) or not data.get("summary"):
        return None
    color = data.get("color")
    if color not in ("color", "bn"):
        color = None
    copies = data.get("copies")
    finishing = data.get("finishing")
    return {
        "summary": str(data["summary"]).strip(),
        "color": color,
        "copies": copies if isinstance(copies, int) and copies > 0 else None,
        "double_sided": data.get("double_sided") if isinstance(data.get("double_sided"), bool) else None,
        "finishing": str(finishing).strip() if finishing else None,
    }


def describe_order(text: str, timeout: int = TIMEOUT) -> dict | None:
    """Interpreta `text` (descripción libre del cliente) → dict o None.

    dict: {summary, color, copies, double_sided, finishing}. None si ningún CLI
    de IA está disponible o falló — el llamador usa el texto crudo como fallback.
    """
    if not text or not text.strip():
        return None
    prompt = _PROMPT.format(text=text.replace('"', "'"))
    for bins, name in ((_AGY_BINS, "agy"), (_CLAUDE_BINS, "claude")):
        binary = _resolve(bins, name)
        if not binary:
            continue
        parsed = _parse(_run_cli(binary, prompt, timeout))
        if parsed:
            logger.info("wa_ai: pedido interpretado por %s", name)
            return parsed
    return None
