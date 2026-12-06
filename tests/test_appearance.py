"""Native appearance regression checks. No live model, microphone or real settings.

Run: python -m unittest discover -s tests -v
Set JARVIS_UI_SCREENSHOTS=1 to save the review screens under output/ui-review.
"""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from PyQt6.QtCore import Qt, QTimer, qInstallMessageHandler
from PyQt6.QtGui import QFontDatabase
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QLabel, QPushButton

from memory import config_manager as config
from gui import theme
from gui.window import MainWindow
from gui.overlays import (SetupOverlay, CustomizeOverlay, PluginManagerOverlay,
                          PluginSettingsOverlay, RemoteKeyOverlay, ConfirmBanner)


class AppearanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        # Windows' offscreen QPA has no platform font database. Load installed
        # system fonts for test renders only; no font files are distributed.
        if not QFontDatabase.families() and sys.platform == "win32":
            for name in ("segoeui.ttf", "seguisb.ttf", "segoeuib.ttf", "seguisym.ttf", "consola.ttf"):
                QFontDatabase.addApplicationFont(str(Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / name))
        cls.qt_errors = []
        cls.previous_handler = qInstallMessageHandler(
            lambda kind, context, text: cls.qt_errors.append(text)
            if any(word in text.lower() for word in ("cannot parse", "different thread", "qpainter::", "unknown property")) else None)

    @classmethod
    def tearDownClass(cls):
        qInstallMessageHandler(cls.previous_handler)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.patches = [
            patch.object(config, "CONFIG_DIR", self.root),
            patch.object(config, "CONFIG_FILE", self.root / "settings.json"),
            patch.object(theme, "API_FILE", self.root / "settings.json"),
            patch.object(MainWindow, "_warm_wake_state", lambda self: None),
            patch.object(MainWindow, "_check_autostart", lambda self: False),
        ]
        for item in self.patches:
            item.start()
        config.update_config(os_system="windows", local_only=True, hud_style="core",
                             assistant_name="JARVIS", voice_name="Puck",
                             sentinel="preserve unrelated settings")
        self.win = MainWindow("")
        self.win.resize(1440, 900)
        self.win.show()
        self.win._apply_state("LISTENING")
        self.app.processEvents()
        self.qt_errors.clear()

    def tearDown(self):
        for timer in self.win.findChildren(QTimer):
            timer.stop()
        self.win.close()
        self.win.deleteLater()
        self.app.processEvents()
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()
        self.assertEqual(self.qt_errors, [])

    def capture(self, name):
        if os.environ.get("JARVIS_UI_SCREENSHOTS"):
            target = Path(__file__).resolve().parents[1] / "output" / "ui-review"
            target.mkdir(parents=True, exist_ok=True)
            self.app.processEvents()
            self.assertTrue(self.win.grab().save(str(target / f"{name}.png")))

    def test_both_themes_round_trip_all_open_surfaces(self):
        self.win._log.append_log("JARVIS: A readable existing transcript.")
        QTest.qWait(180)
        self.win._open_customize()
        form = self.win._customize_overlay
        field_text = form._name_input.text()
        self.win._show_content("News", "Content and #20201e are user text, not theme tokens.")
        content = self.win._content_display.toPlainText()
        # Retheme in place with a form open: don't reconstruct or lose input.
        for name in ("porcelain", "titanium", "porcelain", "titanium"):
            old = theme.current_palette()
            theme.apply_theme(name)
            theme.retheme_all_widgets(old, theme.current_palette())
            self.assertEqual(form._name_input.text(), field_text)
            self.assertEqual(self.win._content_display.toPlainText(), content)
            self.assertIn(theme.C.DARK, form._name_input.styleSheet())
            self.assertIn(theme.C.PANEL, form.styleSheet())
            self.assertEqual(self.app.palette().color(self.app.palette().ColorRole.Window).name(), theme.C.BG)
            self.app.processEvents()

    def test_saved_appearance_picker_and_restart(self):
        self.win._open_customize()
        self.win._customize_overlay._name_input.setText("Unfinished name")
        self.win._open_appearance()
        picker = self.win._appearance_overlay
        QTest.mouseClick(picker.choices["porcelain"], Qt.MouseButton.LeftButton)
        self.assertEqual(config.get_ui_theme(), "porcelain")
        self.assertEqual(theme.theme_name(), "porcelain")
        self.assertTrue(picker.choices["porcelain"].isChecked())
        self.assertFalse(picker.choices["titanium"].isChecked())
        self.assertEqual(self.win._customize_overlay._name_input.text(), "Unfinished name")
        self.win._customize_overlay.hide()
        self.assertEqual(config.load_api_keys()["sentinel"], "preserve unrelated settings")
        self.capture("porcelain-appearance")
        picker.hide()
        second = MainWindow("")
        self.assertEqual(theme.theme_name(), "porcelain")
        second.close()
        second.deleteLater()
        self.win._set_ui_theme("titanium")
        self.assertEqual(config.get_ui_theme(), "titanium")

    def test_command_mic_interrupt_and_hud_callbacks(self):
        received = []
        event = threading.Event()
        def command(text):
            received.append(text)
            event.set()
        self.win.on_text_command = command
        self.win._input.setText("show my tasks")
        QTest.keyClick(self.win._input, Qt.Key.Key_Return)
        self.assertTrue(event.wait(2))
        self.assertEqual(received, ["show my tasks"])
        self.assertEqual(self.win._input.text(), "")
        QTest.mouseClick(self.win._mute_btn, Qt.MouseButton.LeftButton)
        self.assertTrue(self.win._muted)
        self.assertTrue(self.win.hud.muted)
        QTest.mouseClick(self.win._mute_btn, Qt.MouseButton.LeftButton)
        self.assertFalse(self.win._muted)
        interrupted = []
        self.win.on_interrupt = lambda: interrupted.append(True)
        QTest.mouseClick(self.win._interrupt_btn, Qt.MouseButton.LeftButton)
        self.assertEqual(interrupted, [True])
        for mode in ("face", "core"):
            QTest.mouseClick(self.win.hud._mode_buttons[mode], Qt.MouseButton.LeftButton)
            self.assertEqual(config.get_hud_style(), mode)
            self.assertEqual(self.win.hud.hud_style, mode)
            self.assertTrue(self.win.hud._mode_buttons[mode].isChecked())

    def test_customisation_preview_cancel_and_save(self):
        self.win._open_customize()
        form = self.win._customize_overlay
        expected = theme.C.PRI
        form._set_color("#778877")
        self.assertEqual(theme.C.PRI, "#778877")
        form._cancel()
        self.assertEqual(theme.C.PRI, expected)
        self.assertEqual(config.load_api_keys().get("ui_color", ""), "")
        self.win._open_customize()
        form = self.win._customize_overlay
        form._name_input.setText("Atlas")
        form._user_input.setText("Alex")
        changed = []
        self.win.on_voice_change = lambda: changed.append(True)
        form._on_voice_pick("Kore")
        form._save()
        self.assertEqual(self.win._assistant_name, "Atlas")
        self.assertEqual(config.load_api_keys()["user_name"], "Alex")
        self.assertEqual(config.get_voice(), "Kore")
        self.assertEqual(changed, [True])
        self.assertEqual(config.load_api_keys()["sentinel"], "preserve unrelated settings")

    def test_jarvis_voice_selection_cancel_save_and_switch_back(self):
        self.win._open_customize()
        form = self.win._customize_overlay
        QTest.mouseClick(form._voice_btns["JARVIS"], Qt.MouseButton.LeftButton)
        self.assertIn("British", form._voice_hint.text())
        form._cancel()
        self.assertEqual(config.get_voice(), "Puck")
        self.win._open_customize()
        form = self.win._customize_overlay
        changes = []
        self.win.on_voice_change = lambda: changes.append(True)
        QTest.mouseClick(form._voice_btns["JARVIS"], Qt.MouseButton.LeftButton)
        form._save()
        self.assertEqual(config.get_voice(), "JARVIS")
        self.assertEqual(changes, [True])
        self.assertEqual(config.load_api_keys()["sentinel"], "preserve unrelated settings")
        self.win._open_customize()
        form = self.win._customize_overlay
        self.assertTrue(form._voice_btns["JARVIS"].isChecked())
        QTest.mouseClick(form._voice_btns["Puck"], Qt.MouseButton.LeftButton)
        form._save()
        self.assertEqual(config.get_voice(), "Puck")
        self.assertEqual(changes, [True, True])

    def test_file_attachment_and_quiz_review_survive_switch(self):
        uploaded = []
        event = threading.Event()
        self.win.on_text_command = lambda text: (uploaded.append(text), event.set())
        file = self.root / "example.txt"
        file.write_text("Sample attachment", encoding="utf-8")
        self.win._drop_zone._set_file(str(file))
        self.assertEqual(self.win._drop_zone.current_file(), str(file))
        self.assertTrue(event.wait(2))
        self.assertIn("[FILE_UPLOADED]", uploaded[0])
        self.win._show_quiz("Quick check", [{"question": "Two plus two?", "options": ["3", "4"], "answer": "4"}], None)
        self.win._set_ui_theme("porcelain")
        self.assertTrue(self.win._quiz_panel.isVisible())
        self.assertIn("Two plus two", self.win._quiz_q_lbl.text())
        self.capture("porcelain-quiz")
        self.win._hide_quiz()
        self.win._show_review("Example document", "Readable summary", [{"severity": "warning", "heading": "Check a detail", "detail": "A useful explanation", "quote": "Original wording"}], [])
        self.win._set_ui_theme("titanium")
        self.assertIn("Original wording", self.win._content_display.toPlainText())
        self.assertTrue(self.win._content_panel.isVisible())
        self.capture("titanium-review")

    def test_secondary_surfaces_in_both_themes(self):
        from core import audio_devices
        from memory import memory_manager
        from gui.overlays import AudioDeviceOverlay, MemoryOverlay
        from gui.providers_panel import ProvidersOverlay
        # Device discovery and memory content are fixtures; no device is opened.
        with patch.object(audio_devices, "list_devices", lambda kind: ["Example device"]), \
             patch.object(memory_manager, "all_entries_for_ui", lambda: []), \
             patch("dashboard.server.blocking_firewall_rules", return_value=[]):
            for name in ("titanium", "porcelain"):
                self.win._set_ui_theme(name)
                factories = {
                    "setup": lambda: SetupOverlay(self.win.centralWidget()),
                    "customise": lambda: CustomizeOverlay(parent=self.win.centralWidget()),
                    "audio": lambda: AudioDeviceOverlay(self.win.centralWidget()),
                    "memory": lambda: MemoryOverlay(self.win.centralWidget()),
                    "plugins": lambda: PluginManagerOverlay([], self.win.centralWidget()),
                    "plugin-settings": lambda: PluginSettingsOverlay([], self.win.centralWidget()),
                    "remote": lambda: RemoteKeyOverlay("https://example.invalid", "ABC234", auto_login_url="https://example.invalid/auto-login?key=ABC234", parent=self.win.centralWidget()),
                    "confirm": lambda: ConfirmBanner("Example action", "Review before continuing.", self.win.centralWidget()),
                }
                for label, factory in factories.items():
                    overlay = factory()
                    self.win._centre_overlay(overlay)
                    QTest.qWait(30)
                    self.assertIn(theme.C.PANEL, overlay.styleSheet())
                    self.assertFalse(overlay.grab().isNull())
                    self.capture(f"{name}-{label}")
                    overlay.hide()
                    overlay.deleteLater()
                    self.app.processEvents()
                self.win._open_providers()
                provider = self.win._providers_overlay
                self.assertTrue(provider.isVisible())
                provider._set_mode("pipeline")
                QTest.qWait(60)
                self.assertGreater(provider._scroll.verticalScrollBar().maximum(), 0)
                for index in range(provider._body_lay.count()):
                    section = provider._body_lay.itemAt(index).widget()
                    if section is not None:
                        self.assertGreaterEqual(section.height(), section.minimumSizeHint().height())
                self.capture(f"{name}-providers")
                provider.hide()
                self.win.hud.hud_style = "face"
                self.win.hud.refresh_mode_buttons()
                self.win._apply_state("SPEAKING")
                self.capture(f"{name}-face")
                self.win.hud.hud_style = "core"
                self.win.hud.refresh_mode_buttons()
                self.win._apply_state("LISTENING")
                self.win._show_content("Current events", "Search results and document content appear here.")
                self.capture(f"{name}-main")

    def test_minimum_window_stays_usable(self):
        for name in ("porcelain", "titanium"):
            self.win._set_ui_theme(name)
            self.win.resize(820, 580)
            self.app.processEvents()
            self.assertGreaterEqual(self.win.hud.width(), 290)
            self.assertGreater(self.win._input.width(), 80)
            for gauge in (self.win._g_cpu, self.win._g_mem, self.win._g_gpu, self.win._g_tmp):
                bottom = gauge.mapTo(self.win._system_panel, gauge.rect().bottomRight())
                self.assertLess(bottom.y(), self.win._system_panel.height())
            for widget in (self.win._input, self.win._mute_btn, self.win._interrupt_btn):
                point = widget.mapTo(self.win.centralWidget(), widget.rect().bottomRight())
                self.assertLessEqual(point.x(), self.win.centralWidget().width())
                self.assertLessEqual(point.y(), self.win.centralWidget().height())
            self.capture(f"{name}-compact")

    def test_audio_and_plugin_settings_still_save(self):
        from core import audio_devices
        from gui.overlays import AudioDeviceOverlay
        with patch.object(audio_devices, "list_devices", lambda kind: ["Example device"]):
            audio = AudioDeviceOverlay(self.win.centralWidget())
            changed = []
            audio.picked.connect(lambda: changed.append(True))
            audio._in_box.setCurrentIndex(1)
            old = theme.current_palette()
            theme.apply_theme("porcelain")
            theme.retheme_all_widgets(old, theme.current_palette())
            audio._apply()
            self.assertEqual(config.get_input_device(), "Example device")
            self.assertEqual(changed, [True])
            audio._apply()
            self.assertEqual(changed, [True])  # a no-op still avoids reconnecting
        plugin = PluginSettingsOverlay([{
            "namespace": "appearance_test", "title": "Example plugin",
            "fields": [{"key": "label", "type": "text", "label": "Label"},
                       {"key": "mode", "type": "choice", "options": ["One", "Two"]},
                       {"key": "enabled", "type": "toggle"}],
            "values": {"label": "Keep this input", "mode": "Two", "enabled": True},
        }], self.win.centralWidget())
        old = theme.current_palette()
        theme.apply_theme("titanium")
        theme.retheme_all_widgets(old, theme.current_palette())
        plugin._save_all()
        self.assertEqual(config.get_plugin_config("appearance_test"),
                         {"label": "Keep this input", "mode": "Two", "enabled": True})
        self.assertEqual(config.load_api_keys()["sentinel"], "preserve unrelated settings")

    def test_remote_and_confirmation_controls(self):
        with patch("dashboard.server.blocking_firewall_rules", return_value=[]):
            remote = RemoteKeyOverlay("https://example.invalid", "ABC234",
                                      auto_login_url="https://example.invalid/auto-login?key=ABC234",
                                      parent=self.win.centralWidget())
            self.assertFalse(remote._qr_label.pixmap().isNull())
            remote.set_new_key_callback(lambda: ("https://example.invalid", "DEF567", "https://example.invalid/next"))
            remote._refresh_key()
            self.assertEqual(remote._key_lbl.text(), "DEF567")
            remote.mark_connected()
            self.assertEqual(remote._key_lbl.text(), "CONNECTED")
            self.assertFalse(remote._ctimer.isActive())
        confirmation = ConfirmBanner("Test only", "No external action.", self.win.centralWidget())
        answered = []
        confirmation.answered.connect(answered.append)
        cancel = next(button for button in confirmation.findChildren(QPushButton) if button.text() == "Cancel")
        QTest.mouseClick(cancel, Qt.MouseButton.LeftButton)
        self.assertEqual(answered, [False])

    def test_populated_memory_keeps_user_text_when_rethemed(self):
        from memory import memory_manager
        from gui.overlays import MemoryOverlay
        row = {"category": "preferences", "key": "Example", "value": "Keep literal #deddd6", "updated": "2026-11-24"}
        with patch.object(memory_manager, "all_entries_for_ui", lambda: [row]):
            memory = MemoryOverlay(self.win.centralWidget())
            label = next(widget for widget in memory.findChildren(QLabel) if "Keep literal" in widget.text())
            self.win._set_ui_theme("porcelain")
            self.assertIn("Keep literal #deddd6", label.text())
            self.assertIn(f"color:{theme.C.TEXT_MED}", label.text())


if __name__ == "__main__":
    unittest.main()
