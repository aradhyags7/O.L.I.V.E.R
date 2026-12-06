"""Ownership of the media, task and interactive surfaces during automatic return."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QColor, QImage
from PyQt6.QtWidgets import QApplication

from gui import theme
from gui.window import MainWindow
from memory import config_manager as config


class ResultSurfaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for setting in (
            patch.object(config, "CONFIG_DIR", self.root),
            patch.object(config, "CONFIG_FILE", self.root / "settings.json"),
            patch.object(theme, "API_FILE", self.root / "settings.json"),
            patch.object(MainWindow, "_warm_wake_state", return_value=None),
            patch.object(MainWindow, "_check_autostart", return_value=False),
        ):
            setting.start()
            self.addCleanup(setting.stop)
        config.update_config(local_only=True, os_system="windows")
        self.win = MainWindow("")
        self.win.show()
        self.addCleanup(self.close)

    def close(self):
        for timer in self.win.findChildren(QTimer):
            timer.stop()
        self.win.close()
        self.win.deleteLater()
        self.app.processEvents()

    def test_running_then_finished_jobs_and_background_progress_after_dismissal(self):
        now = time.time()
        first = {"started": now - 20, "finished": None, "status": "writing", "folder": "One"}
        second = {**first, "started": now - 10, "folder": "Two"}
        with patch.object(self.win, "_track_presentation", wraps=self.win._track_presentation) as track:
            self.win._show_code_job(first)
            self.assertEqual(self.win._presentation_kind, "job")
            self.assertFalse(self.win._return_timer.isActive())
            self.win._dismiss_presentation()
            self.assertTrue(self.win._content_panel.isHidden())
            track.reset_mock()
            self.win._show_code_job({**first, "status": "checking"})
            self.win._show_code_job({**first, "status": "done", "finished": now})
            track.assert_not_called()
            self.assertTrue(self.win._content_panel.isHidden())
            self.win._show_code_job(second)
            self.assertFalse(self.win._return_timer.isActive())
            token = self.win._presentation_token
            self.win._show_code_job({**second, "status": "done", "finished": now})
            self.assertEqual(self.win._presentation_token, token)
            self.assertTrue(self.win._return_timer.isActive())
            track.reset_mock()
            self.win._set_ui_theme("porcelain")
            track.assert_not_called()
            self.assertFalse(self.win._content_panel.isHidden())

    def test_completed_task_detail_uses_the_return_delay(self):
        engine = Mock()
        engine.get.return_value = {"status": "done", "title": "Research", "result": "Details"}
        with patch("core.tasks.desktop.engine", return_value=engine):
            self.win._open_task("example")
        self.assertEqual(self.win._presentation_kind, "content")
        self.assertTrue(self.win._return_timer.isActive())
        self.assertIn("Details", self.win._content_display.toPlainText())
        self.win._dismiss_presentation()
        self.assertTrue(self.win._content_panel.isHidden())

    def test_image_yields_to_quiz_and_a_late_camera_stop_leaves_the_image_visible(self):
        photo = self.root / "sample.png"
        image = QImage(8, 8, QImage.Format.Format_RGB32)
        image.fill(QColor("#777777"))
        self.assertTrue(image.save(str(photo)))
        self.win._on_image_open(str(photo), "Sample")
        self.win._on_cam_stream(False)
        self.assertEqual(self.win._presentation_kind, "image")
        self.assertEqual(self.win._hud_cam_stack.currentIndex(), 2)
        self.win._show_quiz("Example", [{"question": "Two plus two?", "options": ["4"]}])
        self.assertEqual(self.win._hud_cam_stack.currentIndex(), 0)
        self.assertFalse(self.win.video_is_playing())
        self.win._dismiss_presentation()
        self.assertFalse(self.win._quiz_panel.isHidden())
        self.assertIsNotNone(self.win._quiz)

    def test_news_arriving_during_a_quiz_preserves_answer_area_after_return(self):
        self.win.resize(1440, 900)
        self.win._show_quiz("Example", [{"question": "Two plus two?", "options": ["4"]}])
        self.app.processEvents()
        self.win._show_news("News", [], "Fixture headline.")
        self.app.processEvents()
        self.win._dismiss_presentation()
        self.app.processEvents()
        self.assertGreater(self.win._quiz_panel.height(), 60)
        self.assertFalse(self.win._quiz_panel.isHidden())
        self.assertEqual(self.win._quiz["i"], 0)

    @unittest.skipUnless(theme.HAVE_VIDEO, "Qt Multimedia is unavailable")
    def test_video_return_is_armed_only_at_actual_end_and_cancelled_by_replay(self):
        status = theme.QMediaPlayer.MediaStatus
        self.win._hud_cam_stack.setCurrentIndex(2)
        self.win._video_on = True
        self.win._video_kind = "video"
        with patch.object(self.win, "_video_player") as player:
            player.mediaStatus.return_value = status.BufferedMedia
            self.win._on_video_status(status.EndOfMedia)
            self.win._on_video_status(status.BufferedMedia)
            self.win._dismiss_presentation()
            self.assertEqual(self.win._hud_cam_stack.currentIndex(), 2)
            player.stop.assert_not_called()
            player.mediaStatus.return_value = status.EndOfMedia
            self.win._on_video_status(status.EndOfMedia)
            self.assertEqual(self.win._presentation_kind, "video")
            player.mediaStatus.return_value = status.BufferedMedia
            self.win._on_video_status(status.BufferedMedia)
            self.assertIsNone(self.win._presentation_kind)
            self.assertTrue(self.win.video_is_playing())


if __name__ == "__main__":
    unittest.main()
