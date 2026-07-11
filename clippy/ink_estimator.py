"""
ink_estimator.py — Estimador de cobertura de tinta y precio sugerido.

Detecta el tipo de archivo por extensión:
  .pdf              → Ghostscript render PNG → Pillow
  .png/.jpg/.jpeg   → Pillow
  .docx/.doc        → LibreOffice headless → PDF → Ghostscript render

Si gs o libreoffice no están disponibles, retorna None sin crashear.
"""

import os
import subprocess
import tempfile

import yaml
from PIL import Image

# Ruta por defecto del catálogo de precios (puede sobreescribirse)
DEFAULT_PRICES_PATH = os.environ.get(
    "PRICES_PATH",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "prices.yaml"),
)


# ---------------------------------------------------------------------------
# Helpers internos
# ---------------------------------------------------------------------------

def _category(pct: float) -> str:
    """Clasifica cobertura de tinta en baja / media / alta."""
    if pct < 30:
        return "baja"
    if pct <= 70:
        return "media"
    return "alta"


# ---------------------------------------------------------------------------
# Estimadores por tipo
# ---------------------------------------------------------------------------

def estimate_pdf(path: str, page_list: str | None = None) -> dict | None:
    """Estima cobertura de un PDF renderizando páginas a PNG con Ghostscript.

    page_list: si viene (ej. "1,3,5-7"), Ghostscript renderiza SOLO esas
    páginas — soporta listas no contiguas nativamente, sin loops.
    """
    try:
        with tempfile.TemporaryDirectory() as tmp:
            cmd = ["gs", "-dBATCH", "-dNOPAUSE", "-sDEVICE=png16m", "-r72"]
            if page_list:
                cmd.append(f"-sPageList={page_list}")
            cmd += [f"-sOutputFile={tmp}/page%d.png", path]
            r = subprocess.run(cmd, capture_output=True, timeout=120)
            if r.returncode != 0:
                return None
            pngs = sorted(f for f in os.listdir(tmp) if f.endswith(".png"))
            if not pngs:
                return None
            results = [estimate_image(os.path.join(tmp, p)) for p in pngs]
            results = [x for x in results if x]
            if not results:
                return None
            avg_cov = sum(x["avg_coverage_pct"] for x in results) / len(results)
            avg_color = sum(x["color_ratio"] for x in results) / len(results)
            return {
                "pages": len(results),
                "avg_coverage_pct": round(avg_cov, 1),
                "color_ratio": round(min(avg_color, 1.0), 3),
                "category": _category(avg_cov),
            }
    except FileNotFoundError:
        return None
    except Exception:
        return None


def estimate_image(path: str) -> dict | None:
    """Estima cobertura de una imagen (PNG/JPG) usando Pillow."""
    try:
        img = Image.open(path).convert("RGB")
        w, h = img.size
        total_pixels = w * h
        # Extraer canales vía split+tobytes (compatible con Pillow 14+)
        r_band, g_band, b_band = img.split()
        r_data = r_band.tobytes()
        g_data = g_band.tobytes()
        b_data = b_band.tobytes()

        non_white = sum(
            1 for r, g, b in zip(r_data, g_data, b_data) if min(r, g, b) < 240
        )
        coverage_pct = non_white / total_pixels * 100

        # Píxeles cromáticos: diferencia significativa entre canales RGB
        colorful = sum(
            1 for r, g, b in zip(r_data, g_data, b_data)
            if max(r, g, b) - min(r, g, b) > 30
        )
        color_ratio = colorful / max(non_white, 1)

        return {
            "pages": 1,
            "avg_coverage_pct": round(coverage_pct, 1),
            "color_ratio": round(min(color_ratio, 1.0), 3),
            "category": _category(coverage_pct),
        }
    except Exception:
        return None


def estimate_docx(path: str, page_list: str | None = None) -> dict | None:
    """
    Convierte DOCX → PDF via LibreOffice headless y luego aplica estimate_pdf.
    Retorna None si libreoffice no está disponible.
    """
    try:
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [
                    "libreoffice", "--headless", "--convert-to", "pdf",
                    "--outdir", tmp, path,
                ],
                capture_output=True,
                timeout=90,
            )
            basename = os.path.splitext(os.path.basename(path))[0]
            pdf_path = os.path.join(tmp, basename + ".pdf")
            if os.path.exists(pdf_path):
                return estimate_pdf(pdf_path, page_list)
    except FileNotFoundError:
        return None
    except Exception:
        return None
    return None


# ---------------------------------------------------------------------------
# Interfaz pública
# ---------------------------------------------------------------------------

def estimate(
    file_path: str,
    prices_yaml: str = DEFAULT_PRICES_PATH,
    page_list: str | None = None,
) -> dict:
    """
    Estima cobertura de tinta del archivo y retorna un dict con:
      pages, avg_coverage_pct, color_ratio, category ('baja'|'media'|'alta'),
      suggested_price (float o None si precios no disponibles)

    page_list (solo aplica a PDF/DOCX): renderiza y estima SOLO esas páginas.

    Retorna {} si file_path es None/vacío, no existe o el formato no está soportado.
    Si gs/libreoffice no están disponibles, también retorna {} (sin crashear).
    """
    if not file_path:
        return {}

    ext = os.path.splitext(file_path)[1].lower()

    if ext == ".pdf":
        raw = estimate_pdf(file_path, page_list)
    elif ext in (".png", ".jpg", ".jpeg", ".webp"):
        raw = estimate_image(file_path)
    elif ext in (".docx", ".doc"):
        raw = estimate_docx(file_path, page_list)
    else:
        return {}

    if not raw:
        return {}

    # Calcular precio sugerido usando prices_yaml
    try:
        expanded = os.path.expanduser(prices_yaml)
        with open(expanded) as f:
            prices = yaml.safe_load(f)
        color = "color" if raw["color_ratio"] > 0.3 else "bn"
        paper_type = "normal"
        category = raw["category"]
        paper_prices = prices.get(paper_type, {})
        color_prices = paper_prices.get(color, {})
        base = color_prices.get("base")
        if base:
            factor = color_prices.get(category, 1.0) if category != "baja" else 1.0
            raw["suggested_price"] = round(base * factor * raw["pages"], 2)
        else:
            raw["suggested_price"] = None
    except Exception:
        raw["suggested_price"] = None

    return raw


def load_prices(yaml_path: str = DEFAULT_PRICES_PATH) -> dict:
    """Carga el catálogo de precios desde un archivo YAML."""
    expanded = os.path.expanduser(yaml_path)
    with open(expanded) as f:
        return yaml.safe_load(f)


def calculate_price(
    paper_type: str,
    color: str,
    quantity: int,
    estimate_result: dict,
    prices: dict,
) -> float | None:
    """
    Calcula el precio sugerido por hoja × cantidad.

    Lógica:
      precio = base * factor_categoria * quantity
    donde factor_categoria es 1.0 para 'baja', o el valor del YAML para
    'media'/'alta'.

    Retorna None si no hay datos suficientes en prices.
    """
    try:
        paper_prices = prices.get(paper_type, {})
        color_prices = paper_prices.get(color, {})
        base = color_prices.get("base")
        if not base:
            return None

        category = estimate_result.get("category", "baja")
        # 'baja' no tiene multiplicador en el YAML → factor 1.0
        factor = color_prices.get(category, 1.0) if category != "baja" else 1.0

        return round(base * factor * quantity, 2)
    except Exception:
        return None
