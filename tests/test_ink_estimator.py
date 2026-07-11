"""
tests/test_ink_estimator.py — Pruebas del estimador de tinta.

PDF: usa mock de subprocess.run (no requiere gs instalado).
PNG: usa imágenes sintéticas creadas con Pillow en memoria / fixtures.
"""

import os
from unittest.mock import patch, MagicMock

import pytest
from PIL import Image

from clippy.ink_estimator import estimate, load_prices, calculate_price

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "ink")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _gs_pdf_side_effect(page_images: list):
    """
    Fake gs side effect: escribe PNGs en el dir de -sOutputFile y retorna éxito.
    page_images: lista de PIL Images, una por página.
    """
    def _run(cmd, **kwargs):
        out_arg = next((a for a in cmd if "-sOutputFile=" in a), None)
        if out_arg:
            out_pattern = out_arg.split("=", 1)[1]
            out_dir = os.path.dirname(out_pattern)
            for i, img in enumerate(page_images, 1):
                img.save(os.path.join(out_dir, f"page{i}.png"))
        m = MagicMock()
        m.returncode = 0
        return m
    return _run


# ---------------------------------------------------------------------------
# Pruebas de estimate() con PNG real (Pillow, sin gs)
# ---------------------------------------------------------------------------

class TestEstimatePng:
    def test_half_black_png_coverage(self):
        """PNG con 50 % de píxeles negros → cobertura ~50 %, categoría válida."""
        path = os.path.join(FIXTURES, "half_black.png")
        result = estimate(path)
        assert result is not None
        assert 40 <= result["avg_coverage_pct"] <= 60
        assert result["category"] in ("baja", "media", "alta")
        assert result["pages"] == 1
        assert 0.0 <= result["color_ratio"] <= 1.0

    def test_all_white_image(self, tmp_path):
        """Imagen completamente blanca → cobertura ~0 %, categoría 'baja'."""
        img = Image.new("RGB", (50, 50), (255, 255, 255))
        p = tmp_path / "white.png"
        img.save(str(p))
        result = estimate(str(p))
        assert result is not None
        assert result["avg_coverage_pct"] < 5
        assert result["category"] == "baja"

    def test_all_black_image(self, tmp_path):
        """Imagen completamente negra → cobertura ~100 %, categoría 'alta'."""
        img = Image.new("RGB", (50, 50), (0, 0, 0))
        p = tmp_path / "black.png"
        img.save(str(p))
        result = estimate(str(p))
        assert result is not None
        assert result["avg_coverage_pct"] > 90
        assert result["category"] == "alta"

    def test_jpg_extension_supported(self, tmp_path):
        """Extensión .jpg también se procesa."""
        img = Image.new("RGB", (20, 20), (128, 0, 0))
        p = tmp_path / "test.jpg"
        img.save(str(p))
        result = estimate(str(p))
        assert result is not None

    def test_color_image_has_color_ratio(self, tmp_path):
        """Imagen a color tiene color_ratio > 0."""
        img = Image.new("RGB", (50, 50), (255, 0, 0))  # rojo puro
        p = tmp_path / "red.png"
        img.save(str(p))
        result = estimate(str(p))
        assert result is not None
        assert result["color_ratio"] > 0


# ---------------------------------------------------------------------------
# Pruebas de estimate() con PDF (gs mockeado)
# ---------------------------------------------------------------------------

class TestEstimatePdf:
    def test_single_page_pdf_low_coverage(self, tmp_path):
        """PDF de una página con cobertura baja (página casi blanca)."""
        fake_pdf = tmp_path / "doc.pdf"
        fake_pdf.write_bytes(b"%PDF-1.4\n")

        white_page = Image.new("RGB", (50, 50), (255, 255, 255))
        with patch("subprocess.run", side_effect=_gs_pdf_side_effect([white_page])):
            result = estimate(str(fake_pdf))

        assert result is not None
        assert result["pages"] == 1
        assert result["avg_coverage_pct"] < 5
        assert result["category"] == "baja"

    def test_multipage_pdf(self, tmp_path):
        """PDF de 3 páginas → pages == 3."""
        fake_pdf = tmp_path / "multi.pdf"
        fake_pdf.write_bytes(b"%PDF-1.4\n")

        pages = [
            Image.new("RGB", (10, 10), (240, 240, 240)),  # casi blanca → baja
            Image.new("RGB", (10, 10), (128, 128, 128)),  # gris → media
            Image.new("RGB", (10, 10), (0, 0, 0)),        # negra → alta
        ]
        with patch("subprocess.run", side_effect=_gs_pdf_side_effect(pages)):
            result = estimate(str(fake_pdf))

        assert result is not None
        assert result["pages"] == 3
        assert result["category"] in ("baja", "media", "alta")

    def test_gs_not_available_returns_none(self, tmp_path):
        """Si gs no está instalado, estimate() retorna {} sin crashear."""
        fake_pdf = tmp_path / "doc.pdf"
        fake_pdf.write_bytes(b"%PDF-1.4\n")

        with patch("subprocess.run", side_effect=FileNotFoundError("gs not found")):
            result = estimate(str(fake_pdf))

        assert result == {}

    def test_pdf_color_ratio_computed(self, tmp_path):
        """color_ratio > 0 para página con color, ~0 para página BN."""
        fake_pdf = tmp_path / "doc.pdf"
        fake_pdf.write_bytes(b"%PDF-1.4\n")

        pages = [
            Image.new("RGB", (20, 20), (255, 0, 0)),      # rojo → color
            Image.new("RGB", (20, 20), (100, 100, 100)),  # gris → bn
        ]
        with patch("subprocess.run", side_effect=_gs_pdf_side_effect(pages)):
            result = estimate(str(fake_pdf))

        assert result is not None
        assert result["color_ratio"] > 0


# ---------------------------------------------------------------------------
# Pruebas de casos límite / extensiones
# ---------------------------------------------------------------------------

class TestEstimateEdgeCases:
    def test_unknown_extension_returns_none(self):
        result = estimate("/tmp/documento.xyz")
        assert result == {}

    def test_none_file_path_returns_none(self):
        result = estimate(None)
        assert result == {}

    def test_empty_string_returns_none(self):
        result = estimate("")
        assert result == {}


# ---------------------------------------------------------------------------
# Pruebas de load_prices()
# ---------------------------------------------------------------------------

class TestLoadPrices:
    def test_structure_basic(self, tmp_path):
        yaml_file = tmp_path / "prices.yaml"
        yaml_file.write_text(
            "normal:\n"
            "  bn:    {base: 2.0, media: 1.2, alta: 1.5}\n"
            "  color: {base: 5.0, media: 1.3, alta: 1.6}\n"
            "glossy:\n"
            "  color: {base: 8.0, media: 1.2, alta: 1.4}\n"
        )
        prices = load_prices(str(yaml_file))
        assert prices["normal"]["bn"]["base"] == 2.0
        assert prices["normal"]["color"]["media"] == 1.3
        assert prices["glossy"]["color"]["alta"] == 1.4

    def test_missing_file_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            load_prices(str(tmp_path / "nope.yaml"))


# ---------------------------------------------------------------------------
# Pruebas de calculate_price()
# ---------------------------------------------------------------------------

class TestCalculatePrice:
    @pytest.fixture
    def prices(self, tmp_path):
        yaml_file = tmp_path / "prices.yaml"
        yaml_file.write_text(
            "normal:\n"
            "  bn:    {base: 2.0, media: 1.2, alta: 1.5}\n"
            "  color: {base: 5.0, media: 1.3, alta: 1.6}\n"
            "glossy:\n"
            "  color: {base: 8.0, media: 1.2, alta: 1.4}\n"
        )
        return load_prices(str(yaml_file))

    def test_bn_normal_baja(self, prices):
        """Categoría baja → factor 1.0 → precio = base * qty."""
        est = {"pages": 1, "avg_coverage_pct": 15.0, "color_ratio": 0.0, "category": "baja"}
        price = calculate_price("normal", "bn", 5, est, prices)
        assert price == pytest.approx(2.0 * 5)

    def test_color_normal_media(self, prices):
        """Categoría media → factor media del YAML."""
        est = {"pages": 1, "avg_coverage_pct": 35.0, "color_ratio": 0.6, "category": "media"}
        price = calculate_price("normal", "color", 3, est, prices)
        assert price == pytest.approx(5.0 * 1.3 * 3)

    def test_color_normal_alta(self, prices):
        """Categoría alta → factor alta del YAML."""
        est = {"pages": 1, "avg_coverage_pct": 80.0, "color_ratio": 0.9, "category": "alta"}
        price = calculate_price("normal", "color", 2, est, prices)
        assert price == pytest.approx(5.0 * 1.6 * 2)

    def test_glossy_color_media(self, prices):
        """Papel glossy, media."""
        est = {"pages": 1, "avg_coverage_pct": 50.0, "color_ratio": 0.8, "category": "media"}
        price = calculate_price("glossy", "color", 1, est, prices)
        assert price == pytest.approx(8.0 * 1.2 * 1)

    def test_unknown_paper_returns_none(self, prices):
        est = {"pages": 1, "avg_coverage_pct": 20.0, "color_ratio": 0.0, "category": "baja"}
        price = calculate_price("silk", "color", 1, est, prices)
        assert price is None

    def test_quantity_multiplies(self, prices):
        est = {"pages": 1, "avg_coverage_pct": 15.0, "color_ratio": 0.0, "category": "baja"}
        assert calculate_price("normal", "bn", 10, est, prices) == pytest.approx(20.0)
        assert calculate_price("normal", "bn", 1, est, prices) == pytest.approx(2.0)


# ---------------------------------------------------------------------------
# Pruebas de page_list (selección de páginas específicas)
# ---------------------------------------------------------------------------

class TestEstimatePdfPageList:
    def test_page_list_passed_to_gs(self, tmp_path):
        """Cuando se pasa page_list, el comando gs incluye -sPageList=...."""
        fake_pdf = tmp_path / "doc.pdf"
        fake_pdf.write_bytes(b"%PDF-1.4\n")

        captured_cmds = []
        page = Image.new("RGB", (10, 10), (0, 0, 0))

        def _run(cmd, **kwargs):
            captured_cmds.append(cmd)
            out_arg = next(a for a in cmd if "-sOutputFile=" in a)
            out_dir = os.path.dirname(out_arg.split("=", 1)[1])
            page.save(os.path.join(out_dir, "page1.png"))
            m = MagicMock()
            m.returncode = 0
            return m

        with patch("subprocess.run", side_effect=_run):
            result = estimate(str(fake_pdf), page_list="1,3,5-7")

        assert any("-sPageList=1,3,5-7" in arg for cmd in captured_cmds for arg in cmd)
        assert result["pages"] == 1

    def test_page_list_filters_page_count(self, tmp_path):
        """page_list de 2 páginas -> result['pages'] == 2."""
        fake_pdf = tmp_path / "multi.pdf"
        fake_pdf.write_bytes(b"%PDF-1.4\n")

        pages = [
            Image.new("RGB", (10, 10), (0, 0, 0)),
            Image.new("RGB", (10, 10), (255, 255, 255)),
        ]
        with patch("subprocess.run", side_effect=_gs_pdf_side_effect(pages)):
            result = estimate(str(fake_pdf), page_list="3,7")

        assert result["pages"] == 2

    def test_no_page_list_omits_flag(self, tmp_path):
        """Sin page_list, el comando gs NO incluye -sPageList."""
        fake_pdf = tmp_path / "doc.pdf"
        fake_pdf.write_bytes(b"%PDF-1.4\n")

        captured_cmds = []
        page = Image.new("RGB", (10, 10), (255, 255, 255))

        def _run(cmd, **kwargs):
            captured_cmds.append(cmd)
            out_arg = next(a for a in cmd if "-sOutputFile=" in a)
            out_dir = os.path.dirname(out_arg.split("=", 1)[1])
            page.save(os.path.join(out_dir, "page1.png"))
            m = MagicMock()
            m.returncode = 0
            return m

        with patch("subprocess.run", side_effect=_run):
            estimate(str(fake_pdf))

        assert not any("-sPageList" in arg for cmd in captured_cmds for arg in cmd)
