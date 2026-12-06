"""News data, media limits and central-stage behaviour without network calls."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import tempfile
import asyncio
import ast
from datetime import datetime
from types import SimpleNamespace
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PyQt6.QtCore import QBuffer, QIODevice, Qt, QTimer
from PyQt6.QtGui import QColor, QImage, QDesktopServices
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QLabel, QPushButton

from actions import web_search as search
from core.news import NewsBundle, articles, from_text, web_url
from gui.news_stage import NewsStage, _public_image_url, _fetch_image
from gui import theme
from gui.window import MainWindow
from memory import config_manager as config


ROWS = [{"title": "A sourced headline for a layout test", "snippet": "Preview data only, not a live news report.",
         "url": "https://example.com/story", "source": "Preview publisher", "image": "https://example.com/photo.png", "published": "Preview"}]


class NewsDataTests(unittest.TestCase):
    def test_urls_are_http_only_and_duplicates_or_malformed_rows_are_ignored(self):
        self.assertEqual(web_url("javascript:alert(1)"), "")
        self.assertEqual(web_url("https://user:pass@example.com/private"), "")
        self.assertEqual(web_url("http://example.com:1234/data"), "")
        self.assertEqual(articles({"bad": "shape"}), [])
        self.assertEqual(len(articles(ROWS * 3 + [None, "bad"])), 1)

    def test_text_fallback_only_uses_returned_headlines_and_sources(self):
        rows = from_text("Latest news\n1. Real returned headline\n Summary.\n https://example.com/one\n2. A second returned headline\n No photo.")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["url"], "https://example.com/one")
        self.assertTrue(all(not row["image"] for row in rows))

    def test_successful_ddg_bundle_keeps_media_out_of_spoken_result_and_avoids_extra_model_call(self):
        with patch.object(search, "_ddg_news", return_value=ROWS), \
             patch.object(search, "_run_bounded", side_effect=lambda fn, **kwargs: fn()), \
             patch.object(search, "_gemini_search") as model:
            bundle = search._news_bundle("preview")
        self.assertEqual(bundle.articles[0]["image"], ROWS[0]["image"])
        self.assertIn(ROWS[0]["title"], bundle.text)
        self.assertNotIn(ROWS[0]["image"], bundle.text)
        model.assert_not_called()

    def test_legacy_plain_text_news_api_is_preserved(self):
        with patch.object(search, "_news_bundle", return_value=NewsBundle("original text", ROWS)):
            self.assertEqual(search._news("preview"), "original text")

    def test_tool_presents_once_and_still_returns_untrusted_source_text(self):
        player = Mock()
        with patch.object(search, "_news_bundle", return_value=NewsBundle("Returned source text", ROWS)):
            answer = search.web_search({"mode": "news", "query": "preview"}, player=player)
        player.show_news.assert_called_once_with("preview", ROWS, "Returned source text")
        self.assertIn("UNTRUSTED", answer)
        self.assertIn("Returned source text", answer)

    def test_failed_search_does_not_replace_the_current_display(self):
        player = Mock()
        with patch.object(search, "_news_bundle", return_value=NewsBundle("No news found for: preview", [])):
            search.web_search({"mode": "news", "query": "preview"}, player=player)
        player.show_news.assert_not_called()

    def test_private_thumbnails_are_rejected_before_fetching(self):
        for url in ("http://localhost/image", "http://device.local/image"):
            self.assertEqual(_public_image_url(url), "")
        with patch("gui.news_stage.socket.getaddrinfo", return_value=[(None, None, None, None, ("127.0.0.1", 0))]):
            self.assertEqual(_public_image_url("https://example.com/image.png"), "")

    def test_media_downloads_are_size_and_redirect_limited(self):
        response = Mock(is_redirect=False, status_code=200, headers={"Content-Type": "image/png"})
        response.iter_content.return_value = [b"x" * 1_100_000, b"y" * 1_100_000]
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        with patch("gui.news_stage._public_image_url", side_effect=lambda url: url), \
             patch("requests.get", return_value=response):
            self.assertEqual(_fetch_image("https://example.com/a.png", threading.Event()), b"")


class NewsStageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        for item in (patch.object(config, "CONFIG_DIR", root), patch.object(config, "CONFIG_FILE", root / "settings.json"),
                     patch.object(theme, "API_FILE", root / "settings.json"),
                     patch.object(MainWindow, "_warm_wake_state", return_value=None),
                     patch.object(MainWindow, "_check_autostart", return_value=False)):
            item.start()
            self.addCleanup(item.stop)
        config.update_config(local_only=True, os_system="windows", hud_style="face", voice_name="JARVIS")
        self.win = MainWindow("")
        self.win.resize(1440, 900)
        self.win.show()
        self.addCleanup(self.close)

    def close(self):
        self.win._news_stage.cancel_images()
        for timer in self.win.findChildren(QTimer):
            timer.stop()
        self.win.close()
        self.win.deleteLater()
        self.app.processEvents()

    def test_thread_safe_news_uses_voice_stage_and_back_keeps_avatar_and_mode(self):
        from ui import JarvisUI
        proxy = JarvisUI.__new__(JarvisUI)
        proxy._win = self.win
        avatar = self.win.hud._avatar
        with patch("gui.news_stage._fetch_image", return_value=b""):
            worker = threading.Thread(target=lambda: proxy.show_news("Preview", ROWS, "Preview result"))
            worker.start()
            worker.join(2)
            QTest.qWait(50)
        self.assertEqual(self.win._hud_cam_stack.currentWidget(), self.win._news_stage)
        self.assertIs(self.win.hud._avatar, avatar)
        self.assertFalse(self.win._content_panel.isVisible())
        self.win._close_news()
        self.assertEqual(self.win._hud_cam_stack.currentIndex(), 0)
        self.assertEqual(self.win.hud.hud_style, "face")

    def test_news_does_not_interrupt_camera_or_video(self):
        for page in (1, 2):
            self.win._hud_cam_stack.setCurrentIndex(page)
            self.win._show_news("Preview", [], "Returned headline text")
            self.assertEqual(self.win._hud_cam_stack.currentIndex(), page)
            self.assertIn("Returned headline text", self.win._content_display.toPlainText())

    def test_reading_delay_starts_after_audio_and_preserves_selected_hud(self):
        self.win._return_timer.setInterval(100)
        self.win._await_reply(2.0)
        self.win._show_news("Briefing", [], "Headline")
        self.win._reply_finished(1.0)  # the greeting finished playing
        self.win._apply_state("LISTENING")  # the search tool returned
        self.assertFalse(self.win._return_timer.isActive())
        self.win._apply_state("SPEAKING")
        QTest.qWait(140)
        self.assertEqual(self.win._hud_cam_stack.currentIndex(), 3)
        self.win._reply_finished(3.0)
        self.assertTrue(self.win._return_timer.isActive())
        QTest.qWait(180)
        self.assertIs(self.win._hud_cam_stack.currentWidget(), self.win.hud)
        self.assertEqual(self.win.hud.hud_style, "face")

    def test_silent_result_expires_and_new_result_gets_its_own_speech_token(self):
        from ui import JarvisUI
        proxy = JarvisUI.__new__(JarvisUI)
        proxy._win = self.win
        self.win._return_timer.setInterval(70)
        proxy.show_news("First", [], "Headline")
        old = proxy.presentation_token
        proxy.show_content("Search", "Second result")
        self.assertTrue(self.win._content_panel.isVisible())
        proxy.user_speech_started(old)
        self.assertTrue(self.win._content_panel.isVisible())
        QTest.qWait(180)
        self.assertTrue(self.win._content_panel.isHidden())
        self.assertEqual(proxy.presentation_token, 0)

    def test_speaking_again_dismisses_news_from_audio_thread(self):
        from ui import JarvisUI
        proxy = JarvisUI.__new__(JarvisUI)
        proxy._win = self.win
        proxy.reply_pending()
        proxy.show_news("Briefing", [], "Headline")
        worker = threading.Thread(target=proxy.user_speech_started, args=(proxy.presentation_token,))
        worker.start()
        worker.join(2)
        self.app.processEvents()
        self.assertIs(self.win._hud_cam_stack.currentWidget(), self.win.hud)
        self.assertFalse(self.win._return_timer.isActive())

    def test_stale_images_are_ignored_and_actual_source_link_is_used(self):
        stage = self.win._news_stage
        with patch("gui.news_stage._fetch_image", return_value=b""):
            stage.present("Preview", ROWS)
            old = stage._generation
            stage.present("Preview", ROWS)
        image = QImage(32, 24, QImage.Format.Format_ARGB32)
        image.fill(QColor("#778877"))
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, "PNG")
        data = bytes(buffer.data())
        stage._set_image(old, 0, data)
        self.assertTrue(stage._images[0].isHidden())
        stage._set_image(stage._generation, 0, data)
        self.assertFalse(stage._images[0].isHidden())
        with patch.object(QDesktopServices, "openUrl", return_value=True) as opened:
            link = next(button for button in stage.findChildren(QPushButton) if button.text() == "Read source ↗")
            QTest.mouseClick(link, Qt.MouseButton.LeftButton)
            self.assertEqual(opened.call_args.args[0].toString(), ROWS[0]["url"])

    def test_untrusted_titles_are_plain_text_and_both_themes_preserve_articles(self):
        stage = self.win._news_stage
        row = {**ROWS[0], "title": "<img src='file:///secret'>", "image": ""}
        stage.present("Preview", [row])
        title = next(label for label in stage.findChildren(QLabel) if label.text() == row["title"])
        self.assertEqual(title.textFormat(), Qt.TextFormat.PlainText)
        for name in ("porcelain", "titanium"):
            self.win._set_ui_theme(name)
            self.assertEqual(stage._articles[0]["title"], row["title"])
            self.assertEqual(stage._articles[0]["url"], row["url"])
            self.assertIn(theme.C.BG, stage.styleSheet())

    def test_narrow_stage_gives_headline_text_priority_and_restores_images_when_widened(self):
        row = {**ROWS[0], "image": ""}
        self.win._show_news("Preview", [row])
        stage = self.win._news_stage
        image = QImage(20, 20, QImage.Format.Format_ARGB32)
        image.fill(QColor("#778877"))
        data = QBuffer()
        data.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(data, "PNG")
        self.win.resize(820, 580)
        self.app.processEvents()
        stage._set_image(stage._generation, 0, bytes(data.data()))
        self.assertTrue(stage._images[0].isHidden())
        self.win.resize(1440, 900)
        self.app.processEvents()
        self.assertFalse(stage._images[0].isHidden())


class StartupNewsTests(unittest.IsolatedAsyncioTestCase):
    async def test_startup_briefing_presents_the_same_bundle_it_sends_for_speech(self):
        source = Path(__file__).resolve().parents[1] / "main.py"
        tree = ast.parse(source.read_text(encoding="utf-8-sig"))
        method = next(node for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef) and node.name == "_send_startup_briefing")
        async def no_delay(seconds):
            await asyncio.sleep(0)
        proxy = SimpleNamespace(get_event_loop=asyncio.get_event_loop, sleep=no_delay,
                                to_thread=asyncio.to_thread, wrap_future=asyncio.wrap_future,
                                wait_for=asyncio.wait_for, TimeoutError=asyncio.TimeoutError, create_task=asyncio.create_task)
        namespace = {"asyncio": proxy, "datetime": datetime, "load_memory": lambda: {},
                     "pop_last_session": lambda: None, "_fetch_news_bundle_sync": lambda topic: NewsBundle("Real returned source text", ROWS)}
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(source), "exec"), namespace)
        sent, tasks = [], []
        event = asyncio.Event()
        async def send(**kwargs):
            sent.append(kwargs)
            event.set()
        owner = SimpleNamespace(session=SimpleNamespace(send_client_content=send), ui=Mock(),
                                _turn_done_event=event, _keep_task=lambda task: tasks.append(task))
        await namespace["_send_startup_briefing"](owner, {"news_topic": "Preview"})
        await asyncio.gather(*tasks)
        owner.ui.show_news.assert_called_once_with("Preview", ROWS, "Real returned source text")
        self.assertEqual(len(sent), 2)
        self.assertIn("Real returned source text", sent[1]["turns"]["parts"][0]["text"])


if __name__ == "__main__":
    unittest.main()
