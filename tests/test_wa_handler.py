import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from aiohttp.test_utils import AioHTTPTestCase
from clippy.wa_store import wa_connect, wa_init_db
from clippy.wa_handler import create_wa_app, PRICES_PATH


class TestWaHandler(AioHTTPTestCase):
    async def get_application(self):
        import tempfile, os
        import clippy.wa_handler as wh
        self.tmp = tempfile.mkdtemp()
        # El webhook solo acepta media_path dentro de FILES_DIR (guard contra
        # rutas arbitrarias). En tests, FILES_DIR ES el tmpdir — antes los tests
        # movían archivos al directorio de producción de verdad.
        self._orig_files_dir = wh.FILES_DIR
        wh.FILES_DIR = self.tmp
        self.wa_conn = wa_connect(os.path.join(self.tmp, "wa.db"))
        wa_init_db(self.wa_conn)
        self.mock_bot = AsyncMock()
        self.mock_bot.send_message = AsyncMock()
        self.bridge_url = "http://localhost:3000"
        app = create_wa_app(self.wa_conn, self.mock_bot, 12345, self.bridge_url)
        return app

    async def tearDownAsync(self):
        import clippy.wa_handler as wh
        wh.FILES_DIR = self._orig_files_dir
        await super().tearDownAsync()

    async def _post(self, json_data):
        """POST to /wa/incoming and drain background tasks before returning."""
        resp = await self.client.post("/wa/incoming", json=json_data)
        # handle_incoming returns immediately; _process_incoming runs as a task.
        # Sleep gives the event loop + thread pool time to finish.
        await asyncio.sleep(0.3)
        return resp

    async def test_idle_text_is_silent(self):
        """Texto en idle sin /imprimir → el bot no responde nada (sordo)."""
        with patch("clippy.wa_handler.requests.post") as mock_post:
            resp = await self._post({
                "from": "521234567890",
                "body": "5 copias color",
                "media_path": None,
                "timestamp": 1234567890,
            })
            assert resp.status == 200
            mock_post.assert_not_called()
        count = self.wa_conn.execute("SELECT COUNT(*) FROM wa_orders").fetchone()[0]
        assert count == 0

    async def test_idle_text_does_not_notify_admin(self):
        """Texto en idle sin comando → no se notifica al admin."""
        with patch("clippy.wa_handler.requests.post"):
            await self._post({
                "from": "521234567890",
                "body": "5 copias color",
                "media_path": None,
                "timestamp": 1234567890,
            })
        self.mock_bot.send_message.assert_not_called()

    async def test_incoming_text_without_imprimir_is_silent(self):
        with patch("clippy.wa_handler.requests.post") as mock_post:
            await self._post({
                "from": "521234567890",
                "body": "quiero copias",
                "media_path": None,
                "timestamp": 1234567890,
            })
            mock_post.assert_not_called()

    async def test_empty_message_ignored(self):
        resp = await self._post({
            "from": "521234567890",
            "body": "",
            "media_path": None,
            "timestamp": 1234567890,
        })
        assert resp.status == 200
        count = self.wa_conn.execute("SELECT COUNT(*) FROM wa_orders").fetchone()[0]
        assert count == 0

    # ── Conversational flow tests ──────────────────────────────────────────

    async def test_imprimir_command_transitions_to_awaiting_doc(self):
        with patch("clippy.wa_handler.requests.post"):
            resp = await self._post({
                "from": "521234567890", "body": "/imprimir",
                "media_path": None, "timestamp": 1234567890,
            })
        assert resp.status == 200
        count = self.wa_conn.execute("SELECT COUNT(*) FROM wa_orders").fetchone()[0]
        assert count == 0
        from clippy.wa_store import get_conv_state
        state = get_conv_state(self.wa_conn, "521234567890")
        assert state["step"] == "awaiting_doc"

    async def test_imprimir_sends_welcome_to_client(self):
        with patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            await self._post({
                "from": "521234567890", "body": "/imprimir",
                "media_path": None, "timestamp": 1234567890,
            })
            mock_post.assert_called_once()
            call_args = str(mock_post.call_args)
            assert "521234567890" in call_args
            assert "imprimir" in call_args.lower() or "color" in call_args.lower()

    async def test_salir_from_idle_is_silent(self):
        """/salir sin pedido activo → sordo, igual que cualquier otro mensaje en idle."""
        with patch("clippy.wa_handler.requests.post") as mock_post:
            resp = await self._post({
                "from": "521234567890", "body": "/salir",
                "media_path": None, "timestamp": 1234567890,
            })
        assert resp.status == 200
        mock_post.assert_not_called()

    async def test_awaiting_doc_text_only_stores_color_hint(self):
        from clippy.wa_store import set_conv_state, get_conv_state
        set_conv_state(self.wa_conn, "521234567890", "awaiting_doc", {})
        with patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            await self._post({
                "from": "521234567890", "body": "a color",
                "media_path": None, "timestamp": 1234567890,
            })
        count = self.wa_conn.execute("SELECT COUNT(*) FROM wa_orders").fetchone()[0]
        assert count == 0
        state = get_conv_state(self.wa_conn, "521234567890")
        assert state["step"] == "awaiting_doc"
        assert state["data"].get("color_hint") == "color"

    async def test_awaiting_confirm_affirmative_creates_order(self):
        import tempfile, os
        tmp_file = os.path.join(self.tmp, "test.txt")
        with open(tmp_file, "w") as f:
            f.write("dummy")
        from clippy.wa_store import set_conv_state, upsert_client
        set_conv_state(self.wa_conn, "521234567890", "awaiting_confirm", {
            "file_path": tmp_file,
            "description": "3 hojas a color",
            "color": "color",
            "paper_type": "normal",
            "suggested_price": 15.0,
        })
        upsert_client(self.wa_conn, "521234567890")
        with patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            await self._post({
                "from": "521234567890", "body": "sí",
                "media_path": None, "timestamp": 1234567890,
            })
        count = self.wa_conn.execute("SELECT COUNT(*) FROM wa_orders").fetchone()[0]
        assert count == 1
        from clippy.wa_store import get_conv_state
        state = get_conv_state(self.wa_conn, "521234567890")
        assert state["step"] == "idle"

    async def test_awaiting_confirm_escapes_markdown_special_chars(self):
        """Descripción/nombre con '_' suelto no debe romper el parser Markdown de Telegram."""
        import tempfile, os
        tmp_file = os.path.join(self.tmp, "informe_final_v2.txt")
        with open(tmp_file, "w") as f:
            f.write("dummy")
        from clippy.wa_store import set_conv_state, upsert_client
        set_conv_state(self.wa_conn, "521234567890", "awaiting_confirm", {
            "file_path": tmp_file,
            "description": "informe_final sin cotejar",
            "color": "bn",
            "paper_type": "normal",
            "suggested_price": 10.0,
        })
        upsert_client(self.wa_conn, "521234567890")
        with patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            await self._post({
                "from": "521234567890", "body": "sí",
                "media_path": None, "timestamp": 1234567890,
            })
        # Un solo intento (Markdown válido tras escapar) y sin excepción sin manejar.
        self.mock_bot.send_message.assert_called_once()
        sent_text = self.mock_bot.send_message.call_args.args[1]
        assert "\\_" in sent_text

    async def test_awaiting_confirm_client_confirmed_even_if_admin_notify_fails(self):
        """Si notificar al admin falla (Markdown u otro error), el cliente igual recibe su confirmación."""
        import tempfile, os
        tmp_file = os.path.join(self.tmp, "test.txt")
        with open(tmp_file, "w") as f:
            f.write("dummy")
        from clippy.wa_store import set_conv_state, upsert_client
        set_conv_state(self.wa_conn, "521234567890", "awaiting_confirm", {
            "file_path": tmp_file,
            "description": "3 hojas a color",
            "color": "color",
            "paper_type": "normal",
            "suggested_price": 15.0,
        })
        upsert_client(self.wa_conn, "521234567890")
        self.mock_bot.send_message.side_effect = [Exception("BadRequest boom"), None]
        with patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            await self._post({
                "from": "521234567890", "body": "sí",
                "media_path": None, "timestamp": 1234567890,
            })
        # Cliente recibió su confirmación de pedido creado.
        mock_post.assert_called_once()
        assert "creado" in str(mock_post.call_args).lower()
        # Admin: primer intento falló, segundo (fallback sin Markdown) se hizo.
        assert self.mock_bot.send_message.call_count == 2
        count = self.wa_conn.execute("SELECT COUNT(*) FROM wa_orders").fetchone()[0]
        assert count == 1

    async def test_awaiting_confirm_negative_cancels(self):
        from clippy.wa_store import set_conv_state, get_conv_state, upsert_client
        upsert_client(self.wa_conn, "521234567890")
        set_conv_state(self.wa_conn, "521234567890", "awaiting_confirm", {
            "file_path": None, "description": "test",
            "color": "bn", "paper_type": "normal", "suggested_price": None,
        })
        with patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            await self._post({
                "from": "521234567890", "body": "no",
                "media_path": None, "timestamp": 1234567890,
            })
        count = self.wa_conn.execute("SELECT COUNT(*) FROM wa_orders").fetchone()[0]
        assert count == 0
        state = get_conv_state(self.wa_conn, "521234567890")
        assert state["step"] == "idle"

    async def test_salir_from_awaiting_doc_cancels(self):
        from clippy.wa_store import set_conv_state, get_conv_state
        set_conv_state(self.wa_conn, "521234567890", "awaiting_doc", {})
        with patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            await self._post({
                "from": "521234567890", "body": "/salir",
                "media_path": None, "timestamp": 1234567890,
            })
        state = get_conv_state(self.wa_conn, "521234567890")
        assert state["step"] == "idle"

    async def test_awaiting_confirm_ambiguous_text_asks_again(self):
        from clippy.wa_store import set_conv_state, get_conv_state
        set_conv_state(self.wa_conn, "521234567890", "awaiting_confirm", {
            "file_path": None, "description": "test",
            "color": "bn", "paper_type": "normal", "suggested_price": 5.0,
        })
        with patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            await self._post({
                "from": "521234567890", "body": "me puedes dar descuento",
                "media_path": None, "timestamp": 1234567890,
            })
        count = self.wa_conn.execute("SELECT COUNT(*) FROM wa_orders").fetchone()[0]
        assert count == 0
        state = get_conv_state(self.wa_conn, "521234567890")
        assert state["step"] == "awaiting_confirm"

    # ── Multi-archivo: acumulación en awaiting_doc ──────────────────────────

    async def _make_pdf(self, name: str) -> str:
        import os
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as f:
            f.write(b"%PDF-1.4\n")
        return path

    async def test_multiple_docs_accumulate_before_listo(self):
        from clippy.wa_store import set_conv_state, get_conv_state
        set_conv_state(self.wa_conn, "521234567890", "awaiting_doc", {})
        pdf1 = await self._make_pdf("a.pdf")
        pdf2 = await self._make_pdf("b.pdf")

        with patch("clippy.wa_handler.requests.post"):
            await self._post({
                "from": "521234567890", "body": "", "media_path": pdf1,
                "timestamp": 1,
            })
            await self._post({
                "from": "521234567890", "body": "", "media_path": pdf2,
                "timestamp": 2,
            })

        state = get_conv_state(self.wa_conn, "521234567890")
        assert state["step"] == "awaiting_doc"
        assert len(state["data"]["files"]) == 2

    async def test_listo_without_files_reprompts(self):
        from clippy.wa_store import set_conv_state, get_conv_state
        set_conv_state(self.wa_conn, "521234567890", "awaiting_doc", {})
        with patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            await self._post({
                "from": "521234567890", "body": "listo",
                "media_path": None, "timestamp": 1,
            })
        state = get_conv_state(self.wa_conn, "521234567890")
        assert state["step"] == "awaiting_doc"
        mock_post.assert_called_once()

    async def test_quitar_removes_file(self):
        from clippy.wa_store import set_conv_state, get_conv_state
        pdf1 = await self._make_pdf("a.pdf")
        set_conv_state(self.wa_conn, "521234567890", "awaiting_doc",
            {"files": [{"file_path": pdf1, "ext": ".pdf"}]})
        with patch("clippy.wa_handler.requests.post"):
            await self._post({
                "from": "521234567890", "body": "quitar 1",
                "media_path": None, "timestamp": 1,
            })
        state = get_conv_state(self.wa_conn, "521234567890")
        assert state["data"]["files"] == []

    async def test_quitar_invalid_index_does_not_crash(self):
        from clippy.wa_store import set_conv_state, get_conv_state
        pdf1 = await self._make_pdf("a.pdf")
        set_conv_state(self.wa_conn, "521234567890", "awaiting_doc",
            {"files": [{"file_path": pdf1, "ext": ".pdf"}]})
        with patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            resp = await self._post({
                "from": "521234567890", "body": "quitar 5",
                "media_path": None, "timestamp": 1,
            })
        assert resp.status == 200
        state = get_conv_state(self.wa_conn, "521234567890")
        assert len(state["data"]["files"]) == 1

    async def test_image_during_batch_rejected(self):
        import os
        from clippy.wa_store import set_conv_state, get_conv_state
        pdf1 = await self._make_pdf("a.pdf")
        set_conv_state(self.wa_conn, "521234567890", "awaiting_doc",
            {"files": [{"file_path": pdf1, "ext": ".pdf"}]})
        img_path = os.path.join(self.tmp, "foto.png")
        from PIL import Image
        Image.new("RGB", (5, 5)).save(img_path)

        with patch("clippy.wa_handler.requests.post"):
            await self._post({
                "from": "521234567890", "body": "", "media_path": img_path,
                "timestamp": 1,
            })
        state = get_conv_state(self.wa_conn, "521234567890")
        assert state["step"] == "awaiting_doc"
        assert len(state["data"]["files"]) == 1

    async def test_listo_with_files_no_color_asks_color(self):
        from clippy.wa_store import set_conv_state, get_conv_state
        pdf1 = await self._make_pdf("a.pdf")
        set_conv_state(self.wa_conn, "521234567890", "awaiting_doc",
            {"files": [{"file_path": pdf1, "ext": ".pdf"}]})
        with patch("clippy.wa_handler.requests.post"):
            await self._post({
                "from": "521234567890", "body": "listo",
                "media_path": None, "timestamp": 1,
            })
        state = get_conv_state(self.wa_conn, "521234567890")
        assert state["step"] == "awaiting_color"
        assert len(state["data"]["files"]) == 1

    # ── awaiting_color con múltiples archivos ───────────────────────────────

    async def test_awaiting_color_multi_single_page_goes_to_confirm(self):
        from clippy.wa_store import set_conv_state, get_conv_state
        pdf1 = await self._make_pdf("a.pdf")
        set_conv_state(self.wa_conn, "521234567890", "awaiting_color",
            {"files": [{"file_path": pdf1, "ext": ".pdf"}]})

        with patch("clippy.wa_handler.ink_estimator.estimate") as mock_est, \
             patch("clippy.wa_handler.requests.post"):
            mock_est.return_value = {
                "pages": 1, "avg_coverage_pct": 10.0,
                "color_ratio": 0.0, "category": "baja",
            }
            await self._post({
                "from": "521234567890", "body": "a color",
                "media_path": None, "timestamp": 1,
            })

        state = get_conv_state(self.wa_conn, "521234567890")
        assert state["step"] == "awaiting_confirm"
        assert "files" in state["data"]
        assert state["data"]["files"][0]["pages"] == 1

    async def test_awaiting_color_multi_multipage_goes_to_pages_choice(self):
        from clippy.wa_store import set_conv_state, get_conv_state
        pdf1 = await self._make_pdf("a.pdf")
        set_conv_state(self.wa_conn, "521234567890", "awaiting_color",
            {"files": [{"file_path": pdf1, "ext": ".pdf"}]})

        with patch("clippy.wa_handler.ink_estimator.estimate") as mock_est, \
             patch("clippy.wa_handler.requests.post"):
            mock_est.return_value = {
                "pages": 3, "avg_coverage_pct": 10.0,
                "color_ratio": 0.0, "category": "baja",
            }
            await self._post({
                "from": "521234567890", "body": "a color",
                "media_path": None, "timestamp": 1,
            })

        state = get_conv_state(self.wa_conn, "521234567890")
        assert state["step"] == "awaiting_pages_choice"
        assert state["data"]["color"] == "color"

    # ── awaiting_pages_choice ────────────────────────────────────────────────

    async def test_awaiting_pages_choice_all_goes_to_confirm(self):
        from clippy.wa_store import set_conv_state, get_conv_state
        pdf1 = await self._make_pdf("a.pdf")
        set_conv_state(self.wa_conn, "521234567890", "awaiting_pages_choice", {
            "color": "bn",
            "files": [{
                "file_path": pdf1, "ext": ".pdf", "pages": 3,
                "est": {"pages": 3, "avg_coverage_pct": 10.0,
                        "color_ratio": 0.0, "category": "baja"},
                "selected_pages": None,
            }],
        })
        with patch("clippy.wa_handler.requests.post"):
            await self._post({
                "from": "521234567890", "body": "todas",
                "media_path": None, "timestamp": 1,
            })
        state = get_conv_state(self.wa_conn, "521234567890")
        assert state["step"] == "awaiting_confirm"

    async def test_awaiting_pages_choice_no_goes_to_awaiting_pages(self):
        from clippy.wa_store import set_conv_state, get_conv_state
        pdf1 = await self._make_pdf("a.pdf")
        set_conv_state(self.wa_conn, "521234567890", "awaiting_pages_choice", {
            "color": "bn",
            "files": [{
                "file_path": pdf1, "ext": ".pdf", "pages": 3,
                "est": {"pages": 3, "avg_coverage_pct": 10.0,
                        "color_ratio": 0.0, "category": "baja"},
                "selected_pages": None,
            }],
        })
        with patch("clippy.wa_handler.requests.post"):
            await self._post({
                "from": "521234567890", "body": "quiero omitir una",
                "media_path": None, "timestamp": 1,
            })
        state = get_conv_state(self.wa_conn, "521234567890")
        assert state["step"] == "awaiting_pages"
        assert state["data"]["pending_file_idx"] == 0

    # ── awaiting_pages (archivo por archivo) ────────────────────────────────

    async def test_awaiting_pages_valid_range_updates_and_confirms_single_file(self):
        from clippy.wa_store import set_conv_state, get_conv_state
        pdf1 = await self._make_pdf("a.pdf")
        set_conv_state(self.wa_conn, "521234567890", "awaiting_pages", {
            "color": "bn", "pending_file_idx": 0,
            "files": [{
                "file_path": pdf1, "ext": ".pdf", "pages": 5,
                "est": {"pages": 5, "avg_coverage_pct": 10.0,
                        "color_ratio": 0.0, "category": "baja"},
                "selected_pages": None,
            }],
        })
        with patch("clippy.wa_handler.ink_estimator.estimate") as mock_est, \
             patch("clippy.wa_handler.requests.post"):
            mock_est.return_value = {
                "pages": 2, "avg_coverage_pct": 10.0,
                "color_ratio": 0.0, "category": "baja",
            }
            await self._post({
                "from": "521234567890", "body": "1-2",
                "media_path": None, "timestamp": 1,
            })
            mock_est.assert_called_once_with(pdf1, PRICES_PATH, "1,2")

        state = get_conv_state(self.wa_conn, "521234567890")
        assert state["step"] == "awaiting_confirm"
        assert state["data"]["files"][0]["selected_pages"] == [1, 2]

    async def test_awaiting_pages_advances_to_next_multipage_file(self):
        from clippy.wa_store import set_conv_state, get_conv_state
        pdf1 = await self._make_pdf("a.pdf")
        pdf2 = await self._make_pdf("b.pdf")
        set_conv_state(self.wa_conn, "521234567890", "awaiting_pages", {
            "color": "bn", "pending_file_idx": 0,
            "files": [
                {"file_path": pdf1, "ext": ".pdf", "pages": 3,
                 "est": {"pages": 3, "avg_coverage_pct": 10.0,
                         "color_ratio": 0.0, "category": "baja"},
                 "selected_pages": None},
                {"file_path": pdf2, "ext": ".pdf", "pages": 4,
                 "est": {"pages": 4, "avg_coverage_pct": 10.0,
                         "color_ratio": 0.0, "category": "baja"},
                 "selected_pages": None},
            ],
        })
        with patch("clippy.wa_handler.ink_estimator.estimate") as mock_est, \
             patch("clippy.wa_handler.requests.post"):
            mock_est.return_value = {
                "pages": 2, "avg_coverage_pct": 10.0,
                "color_ratio": 0.0, "category": "baja",
            }
            await self._post({
                "from": "521234567890", "body": "1-2",
                "media_path": None, "timestamp": 1,
            })

        state = get_conv_state(self.wa_conn, "521234567890")
        assert state["step"] == "awaiting_pages"
        assert state["data"]["pending_file_idx"] == 1
        assert state["data"]["files"][0]["selected_pages"] == [1, 2]

    async def test_awaiting_pages_invalid_range_reprompts(self):
        from clippy.wa_store import set_conv_state, get_conv_state
        pdf1 = await self._make_pdf("a.pdf")
        set_conv_state(self.wa_conn, "521234567890", "awaiting_pages", {
            "color": "bn", "pending_file_idx": 0,
            "files": [{
                "file_path": pdf1, "ext": ".pdf", "pages": 3,
                "est": {"pages": 3, "avg_coverage_pct": 10.0,
                        "color_ratio": 0.0, "category": "baja"},
                "selected_pages": None,
            }],
        })
        with patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            await self._post({
                "from": "521234567890", "body": "8-9",
                "media_path": None, "timestamp": 1,
            })
        state = get_conv_state(self.wa_conn, "521234567890")
        assert state["step"] == "awaiting_pages"
        assert state["data"]["files"][0]["selected_pages"] is None

    # ── awaiting_confirm multi-archivo ──────────────────────────────────────

    async def test_awaiting_confirm_multi_affirmative_creates_combo_order(self):
        from clippy.wa_store import set_conv_state, get_conv_state, upsert_client
        pdf1 = await self._make_pdf("tarea.pdf")
        pdf2 = await self._make_pdf("examen.pdf")
        upsert_client(self.wa_conn, "521234567890")
        set_conv_state(self.wa_conn, "521234567890", "awaiting_confirm", {
            "color": "bn", "total_price": 12.5,
            "files": [
                {"file_path": pdf1, "ext": ".pdf", "pages": 5,
                 "est": {"pages": 2, "avg_coverage_pct": 10.0,
                         "color_ratio": 0.0, "category": "baja"},
                 "selected_pages": [1, 2]},
                {"file_path": pdf2, "ext": ".pdf", "pages": 1,
                 "est": {"pages": 1, "avg_coverage_pct": 10.0,
                         "color_ratio": 0.0, "category": "baja"},
                 "selected_pages": None},
            ],
        })
        with patch("clippy.wa_handler.requests.post"):
            await self._post({
                "from": "521234567890", "body": "sí",
                "media_path": None, "timestamp": 1,
            })

        row = self.wa_conn.execute(
            "SELECT description, file_path, total_price FROM wa_orders").fetchone()
        assert row is not None
        assert "tarea.pdf" in row["description"]
        assert "examen.pdf" in row["description"]
        assert "1-2" in row["description"]
        assert "todas" in row["description"]
        assert pdf1 in row["file_path"]
        assert pdf2 in row["file_path"]
        # total_price no se fija hasta que el admin aprueba (igual que pedidos
        # de un solo archivo) — el total ya viaja en el mensaje de confirmación
        # y en la notificación a Telegram independientemente de esta columna.
        assert row["total_price"] is None
        self.mock_bot.send_message.assert_called_once()

    async def test_awaiting_confirm_multi_negative_cleans_all_files(self):
        import os
        from clippy.wa_store import set_conv_state
        pdf1 = await self._make_pdf("tarea.pdf")
        pdf2 = await self._make_pdf("examen.pdf")
        set_conv_state(self.wa_conn, "521234567890", "awaiting_confirm", {
            "color": "bn", "total_price": 5.0,
            "files": [
                {"file_path": pdf1, "ext": ".pdf", "pages": 1,
                 "est": {}, "selected_pages": None},
                {"file_path": pdf2, "ext": ".pdf", "pages": 1,
                 "est": {}, "selected_pages": None},
            ],
        })
        with patch("clippy.wa_handler.requests.post"):
            await self._post({
                "from": "521234567890", "body": "no",
                "media_path": None, "timestamp": 1,
            })
        assert not os.path.exists(pdf1)
        assert not os.path.exists(pdf2)
        count = self.wa_conn.execute("SELECT COUNT(*) FROM wa_orders").fetchone()[0]
        assert count == 0

    # ── Compat: archivo directo sin /imprimir (flujo viejo, forma single-file) ──

    async def test_direct_upload_without_imprimir_is_silent_and_cleans_up(self):
        """Cliente manda PDF directo (sin /imprimir) en idle → sordo, no arranca
        pedido, y el archivo temporal recibido se limpia (no queda basura)."""
        from clippy.wa_store import get_conv_state
        import os
        pdf1 = await self._make_pdf("directo.pdf")
        with patch("clippy.wa_handler.requests.post") as mock_post:
            await self._post({
                "from": "521234567890", "body": "", "media_path": pdf1,
                "timestamp": 1,
            })
            mock_post.assert_not_called()
        state = get_conv_state(self.wa_conn, "521234567890")
        assert state["step"] == "idle"
        assert not os.path.exists(pdf1)
        count = self.wa_conn.execute("SELECT COUNT(*) FROM wa_orders").fetchone()[0]
        assert count == 0

    # ── Concurrencia: dos mensajes casi simultáneos del mismo teléfono ──────

    async def test_concurrent_file_uploads_do_not_lose_a_file(self):
        """Dos archivos llegando casi simultáneos (sin esperar entre uno y otro) no deben
        pisarse — ambos deben terminar en data.files, no solo el último en escribir."""
        from clippy.wa_store import set_conv_state, get_conv_state
        set_conv_state(self.wa_conn, "521234567890", "awaiting_doc", {})
        pdf1 = await self._make_pdf("a.pdf")
        pdf2 = await self._make_pdf("b.pdf")

        with patch("clippy.wa_handler.requests.post"):
            # Sin sleep entre los dos posts — dispara ambas tareas de fondo casi a la vez.
            resp1 = await self.client.post("/wa/incoming", json={
                "from": "521234567890", "body": "", "media_path": pdf1, "timestamp": 1,
            })
            resp2 = await self.client.post("/wa/incoming", json={
                "from": "521234567890", "body": "", "media_path": pdf2, "timestamp": 2,
            })
            assert resp1.status == 200
            assert resp2.status == 200
            # Ahora sí esperamos a que ambas tareas de fondo terminen.
            await asyncio.sleep(0.5)

        state = get_conv_state(self.wa_conn, "521234567890")
        assert len(state["data"]["files"]) == 2

    async def test_salir_at_awaiting_color_cleans_up_file(self):
        import os
        from clippy.wa_store import set_conv_state
        pdf1 = await self._make_pdf("directo.pdf")
        set_conv_state(self.wa_conn, "521234567890", "awaiting_color",
            {"files": [{"file_path": pdf1, "ext": ".pdf"}]})
        with patch("clippy.wa_handler.requests.post"):
            await self._post({
                "from": "521234567890", "body": "/salir",
                "media_path": None, "timestamp": 1,
            })
        assert not os.path.exists(pdf1)

    # ── Comandos admin: /pedidos y /deudas ──────────────────────────────────

    async def _post_to_app(self, app, json_data):
        from aiohttp.test_utils import TestClient, TestServer
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/wa/incoming", json=json_data)
            await asyncio.sleep(0.3)
            return resp

    async def test_pedidos_admin_lists_active_orders(self):
        from clippy.wa_handler import create_wa_app
        from clippy.wa_store import upsert_client, create_order
        client_id = upsert_client(self.wa_conn, "5215559876543", "Maria")
        create_order(self.wa_conn, client_id, "examen.pdf", "/tmp/examen.pdf",
                     "normal", "bn", 1)
        app = create_wa_app(self.wa_conn, self.mock_bot, 12345, self.bridge_url,
                             admin_phones={"5215551110000"})
        with patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            await self._post_to_app(app, {
                "from": "5215551110000", "body": "/pedidos",
                "media_path": None, "timestamp": 1,
            })
        sent_body = mock_post.call_args.kwargs["json"]
        assert "Maria" in sent_body["message"]
        assert "examen.pdf" in sent_body["message"]
        assert "nuevo" in sent_body["message"]

    async def test_pedidos_no_activos(self):
        from clippy.wa_handler import create_wa_app
        app = create_wa_app(self.wa_conn, self.mock_bot, 12345, self.bridge_url,
                             admin_phones={"5215551110000"})
        with patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            await self._post_to_app(app, {
                "from": "5215551110000", "body": "/pedidos",
                "media_path": None, "timestamp": 1,
            })
        sent_body = mock_post.call_args.kwargs["json"]
        assert "No hay pedidos activos" in sent_body["message"]

    async def test_pedidos_no_admin_es_silencio(self):
        from clippy.wa_handler import create_wa_app
        from clippy.wa_store import upsert_client, create_order
        client_id = upsert_client(self.wa_conn, "5215559876543", "Maria")
        create_order(self.wa_conn, client_id, "examen.pdf", "/tmp/examen.pdf",
                     "normal", "bn", 1)
        app = create_wa_app(self.wa_conn, self.mock_bot, 12345, self.bridge_url,
                             admin_phones={"5215551110000"})
        with patch("clippy.wa_handler.requests.post") as mock_post:
            await self._post_to_app(app, {
                "from": "5215559999999", "body": "/pedidos",
                "media_path": None, "timestamp": 1,
            })
        mock_post.assert_not_called()

    async def test_deudas_con_nombre_filtra_por_cliente(self):
        from clippy.wa_handler import create_wa_app
        from clippy.wa_store import upsert_client, create_order
        juan_id = upsert_client(self.wa_conn, "5215551234567", "Juan")
        ana_id = upsert_client(self.wa_conn, "5215559998888", "Ana")
        order_juan = create_order(self.wa_conn, juan_id, "tarea.pdf", "/tmp/t.pdf",
                                   "normal", "bn", 1)
        self.wa_conn.execute("UPDATE wa_orders SET total_price=15.0 WHERE order_num=?",
                              (order_juan,))
        order_ana = create_order(self.wa_conn, ana_id, "cuaderno.pdf", "/tmp/c.pdf",
                                  "normal", "bn", 1)
        self.wa_conn.execute("UPDATE wa_orders SET total_price=5.0 WHERE order_num=?",
                              (order_ana,))
        self.wa_conn.commit()
        app = create_wa_app(self.wa_conn, self.mock_bot, 12345, self.bridge_url,
                             admin_phones={"5215551110000"})
        with patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            await self._post_to_app(app, {
                "from": "5215551110000", "body": "/deudas Juan",
                "media_path": None, "timestamp": 1,
            })
        sent_body = mock_post.call_args.kwargs["json"]
        assert "Juan" in sent_body["message"]
        assert "$15.00" in sent_body["message"]
        assert "Ana" not in sent_body["message"]

    async def test_deudas_sin_nombre_lista_todos(self):
        from clippy.wa_handler import create_wa_app
        from clippy.wa_store import upsert_client, create_order
        juan_id = upsert_client(self.wa_conn, "5215551234567", "Juan")
        order_juan = create_order(self.wa_conn, juan_id, "tarea.pdf", "/tmp/t.pdf",
                                   "normal", "bn", 1)
        self.wa_conn.execute("UPDATE wa_orders SET total_price=15.0 WHERE order_num=?",
                              (order_juan,))
        self.wa_conn.commit()
        app = create_wa_app(self.wa_conn, self.mock_bot, 12345, self.bridge_url,
                             admin_phones={"5215551110000"})
        with patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            await self._post_to_app(app, {
                "from": "5215551110000", "body": "/deudas",
                "media_path": None, "timestamp": 1,
            })
        sent_body = mock_post.call_args.kwargs["json"]
        assert "Juan" in sent_body["message"]

    async def test_deudas_sin_coincidencias(self):
        from clippy.wa_handler import create_wa_app
        app = create_wa_app(self.wa_conn, self.mock_bot, 12345, self.bridge_url,
                             admin_phones={"5215551110000"})
        with patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            await self._post_to_app(app, {
                "from": "5215551110000", "body": "/deudas Pedro",
                "media_path": None, "timestamp": 1,
            })
        sent_body = mock_post.call_args.kwargs["json"]
        assert "No encontré cliente" in sent_body["message"]
        assert "Pedro" in sent_body["message"]

    async def test_admin_command_no_toca_conv_state_existente(self):
        """Admin con un pedido propio en curso: /pedidos no lo interrumpe."""
        from clippy.wa_handler import create_wa_app
        from clippy.wa_store import set_conv_state, get_conv_state
        set_conv_state(self.wa_conn, "5215551110000", "awaiting_color", {"files": []})
        app = create_wa_app(self.wa_conn, self.mock_bot, 12345, self.bridge_url,
                             admin_phones={"5215551110000"})
        with patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            await self._post_to_app(app, {
                "from": "5215551110000", "body": "/pedidos",
                "media_path": None, "timestamp": 1,
            })
        state = get_conv_state(self.wa_conn, "5215551110000")
        assert state["step"] == "awaiting_color"

    # ── Menú numerado + atajos ──────────────────────────────────────────────
    async def test_menu_command_shows_menu(self):
        """/menu en idle → muestra el menú y NO cambia de estado."""
        with patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            await self._post({
                "from": "521234567890", "body": "/menu",
                "media_path": None, "timestamp": 1,
            })
            sent = mock_post.call_args.kwargs["json"]["message"]
        assert "Imprimir" in sent
        assert "1️⃣" in sent and "2️⃣" in sent
        from clippy.wa_store import get_conv_state
        assert get_conv_state(self.wa_conn, "521234567890")["step"] == "idle"

    async def test_menu_number_1_starts_imprimir(self):
        """Atajo '1' en idle arranca el flujo de impresión sin escribir /imprimir."""
        with patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            await self._post({
                "from": "521234567890", "body": "1",
                "media_path": None, "timestamp": 1,
            })
        from clippy.wa_store import get_conv_state
        assert get_conv_state(self.wa_conn, "521234567890")["step"] == "awaiting_doc"

    async def test_menu_number_2_starts_ai_desc(self):
        """Atajo '2' en idle entra al flujo de descripción por IA."""
        with patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            await self._post({
                "from": "521234567890", "body": "2",
                "media_path": None, "timestamp": 1,
            })
        from clippy.wa_store import get_conv_state
        assert get_conv_state(self.wa_conn, "521234567890")["step"] == "awaiting_ai_desc"

    # ── Opción IA (descripción libre → IA) ──────────────────────────────────
    async def test_ai_desc_needs_file_before_processing(self):
        """Solo descripción, sin archivo → guarda y pide el archivo, no llama IA."""
        from clippy.wa_store import set_conv_state, get_conv_state
        set_conv_state(self.wa_conn, "521234567890", "awaiting_ai_desc", {})
        with patch("clippy.wa_handler.wa_ai.describe_order") as mock_ai, \
             patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            await self._post({
                "from": "521234567890", "body": "2 copias a color engargolado",
                "media_path": None, "timestamp": 1,
            })
            mock_ai.assert_not_called()
        state = get_conv_state(self.wa_conn, "521234567890")
        assert state["step"] == "awaiting_ai_desc"
        assert state["data"]["description"] == "2 copias a color engargolado"

    async def test_ai_desc_file_plus_text_goes_to_confirm(self):
        """Archivo + descripción → IA interpreta y pasa a confirmación."""
        from clippy.wa_store import set_conv_state, get_conv_state
        set_conv_state(self.wa_conn, "521234567890", "awaiting_ai_desc", {})
        pdf = await self._make_pdf("contrato.pdf")
        parsed = {"summary": "2 copias del contrato", "color": "bn",
                  "copies": 2, "double_sided": True, "finishing": "engargolado"}
        with patch("clippy.wa_handler.wa_ai.describe_order", return_value=parsed), \
             patch("clippy.wa_handler.ink_estimator.estimate",
                   return_value={"pages": 2, "color_ratio": 0.0}), \
             patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            await self._post({
                "from": "521234567890", "body": "2 copias del contrato en negro",
                "media_path": pdf, "timestamp": 1,
            })
        state = get_conv_state(self.wa_conn, "521234567890")
        assert state["step"] == "awaiting_confirm"
        d = state["data"]
        assert d["color"] == "bn"
        assert "2 copias del contrato" in d["description"]
        assert "engargolado" in d["description"]

    async def test_ai_desc_fallback_uses_raw_when_ai_none(self):
        """IA no disponible (None) → usa el texto crudo como descripción."""
        from clippy.wa_store import set_conv_state, get_conv_state
        set_conv_state(self.wa_conn, "521234567890", "awaiting_ai_desc", {})
        pdf = await self._make_pdf("doc.pdf")
        with patch("clippy.wa_handler.wa_ai.describe_order", return_value=None), \
             patch("clippy.wa_handler.ink_estimator.estimate",
                   return_value={"pages": 1, "color_ratio": 0.0}), \
             patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            await self._post({
                "from": "521234567890", "body": "quiero esto en blanco y negro",
                "media_path": pdf, "timestamp": 1,
            })
        state = get_conv_state(self.wa_conn, "521234567890")
        assert state["step"] == "awaiting_confirm"
        assert state["data"]["description"] == "quiero esto en blanco y negro"
        assert state["data"]["color"] == "bn"  # detectado por heurística

    async def test_ai_desc_asks_color_when_undetermined(self):
        """IA sin color + texto sin keyword de color → pregunta color, no confirma."""
        from clippy.wa_store import set_conv_state, get_conv_state
        set_conv_state(self.wa_conn, "521234567890", "awaiting_ai_desc", {})
        pdf = await self._make_pdf("doc.pdf")
        parsed = {"summary": "una copia del documento", "color": None,
                  "copies": None, "double_sided": None, "finishing": None}
        with patch("clippy.wa_handler.wa_ai.describe_order", return_value=parsed), \
             patch("clippy.wa_handler.ink_estimator.estimate",
                   return_value={"pages": 1, "color_ratio": 0.0}), \
             patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            await self._post({
                "from": "521234567890", "body": "imprime este documento por favor",
                "media_path": pdf, "timestamp": 1,
            })
        state = get_conv_state(self.wa_conn, "521234567890")
        assert state["step"] == "awaiting_ai_color"
        assert state["data"]["description"] == "una copia del documento"
        assert "est" in state["data"]  # est guardado para no re-invocar la IA

    async def test_ai_color_answer_goes_to_confirm(self):
        """Respondido el color en awaiting_ai_color → pasa a confirmación sin re-llamar IA."""
        from clippy.wa_store import set_conv_state, get_conv_state
        pdf = await self._make_pdf("doc.pdf")
        set_conv_state(self.wa_conn, "521234567890", "awaiting_ai_color", {
            "file_path": pdf, "description": "una copia del documento",
            "est": {"pages": 1, "color_ratio": 0.0},
        })
        with patch("clippy.wa_handler.wa_ai.describe_order") as mock_ai, \
             patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            await self._post({
                "from": "521234567890", "body": "a color",
                "media_path": None, "timestamp": 1,
            })
            mock_ai.assert_not_called()
        state = get_conv_state(self.wa_conn, "521234567890")
        assert state["step"] == "awaiting_confirm"
        assert state["data"]["color"] == "color"

    # ── Guard de media_path (el webhook no está autenticado) ────────────────

    async def test_media_path_outside_files_dir_is_rejected(self):
        """El webhook acepta `media_path` del bridge por HTTP sin auth, y ese path
        terminaba en shutil.move / shutil.rmtree(dirname(...)): un POST con una
        ruta arbitraria podía BORRAR directorios del host. Ahora solo se acepta lo
        que cae dentro de FILES_DIR."""
        import os
        from clippy.wa_store import set_conv_state, get_conv_state

        victim_dir = os.path.join(self.tmp, "..", "victima")
        victim_dir = os.path.abspath(victim_dir)
        os.makedirs(victim_dir, exist_ok=True)
        victim_file = os.path.join(victim_dir, "importante.txt")
        with open(victim_file, "w") as f:
            f.write("no me borres")

        set_conv_state(self.wa_conn, "521234567890", "idle", {})
        with patch("clippy.wa_handler.requests.post") as mock_post:
            mock_post.return_value = MagicMock(ok=True)
            await self._post({
                "from": "521234567890", "body": "hola",
                "media_path": victim_file, "timestamp": 1,
            })

        # _discard_idle_media habría hecho rmtree del dirname → el guard lo frena.
        assert os.path.exists(victim_file)
        assert os.path.exists(victim_dir)
        import shutil as _sh
        _sh.rmtree(victim_dir, ignore_errors=True)

    async def test_traversal_media_path_rejected(self):
        """Variante con '..' explícito: realpath lo resuelve fuera de FILES_DIR."""
        from clippy.wa_handler import _safe_media_path
        import os
        assert _safe_media_path(os.path.join(self.tmp, "ok.pdf")) is not None
        assert _safe_media_path(os.path.join(self.tmp, "..", "..", "etc", "passwd")) is None
        assert _safe_media_path("/etc/passwd") is None
        assert _safe_media_path(None) is None
