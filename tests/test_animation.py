"""Animation and voice regressions without a microphone, speaker or model call."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import ast
import json
import math
import platform
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PyQt6.QtCore import QTimer, qInstallMessageHandler
from PyQt6.QtGui import QColor, QImage, QPainter
from PyQt6.QtWidgets import QApplication

from core.avatar import HoloAvatar
from core.voice_profiles import resolve_voice
from gui.reactor import Reactor3D
from gui import hud as hud_module, theme
from memory import config_manager as config


class FaceMotionTests(unittest.TestCase):
    def test_idle_pose_moves_without_moving_the_mouth_to_the_microphone(self):
        face = HoloAvatar(seed=57)
        before = face._pose()[0].copy()
        for _ in range(90):
            face.step(1 / 60, 0.8, state="LISTENING")
        self.assertGreater(float(np.max(np.abs(face._pose()[0] - before))), 0.02)
        self.assertEqual(face._mouth, 0.0)

    def test_speaking_with_muted_microphone_still_articulates(self):
        face = HoloAvatar(seed=57)
        for _ in range(30):
            face.step(1 / 60, 0.7, speaking=True, muted=True,
                      state="SPEAKING", v_open=0.9, v_level=0.7)
        self.assertGreater(face._mouth, 0.7)
        for _ in range(30):
            face.step(1 / 60, 0.8, state="LISTENING")
        self.assertLess(face._mouth, 0.002)

    def test_viseme_closures_are_identical_at_different_render_rates(self):
        frames = [(0.7, 0.9, 0.0)] * 8 + [(0.0, 0.0, 0.0)] * 3
        mouths = []
        for batch in (1, 2, 3):
            face = HoloAvatar(seed=57)
            for i in range(0, len(frames), batch):
                seq = frames[i:i + batch]
                face.step(0.02 * len(seq), 0.7, speaking=True, v_seq=seq, v_hop=0.02)
            mouths.append(face._mouth)
        self.assertLess(max(mouths), 0.01)
        self.assertAlmostEqual(max(mouths), min(mouths), places=7)

    def test_blink_has_an_approach_closed_lid_and_reopening_geometry(self):
        face = HoloAvatar(seed=57)
        face._blink_at = 0.01
        samples, heights = [], []
        idx = face._lm["eye_l"]
        for _ in range(24):
            face.step(0.01, 0.0, state="LISTENING")
            samples.append(face._blink)
            verts, _ = face._pose()
            heights.append(float(np.ptp(verts[idx, 1])))
        self.assertLess(samples[0], 0.1)
        self.assertGreater(max(samples), 0.97)
        self.assertEqual(samples[-1], 0.0)
        self.assertLess(min(heights), max(heights) * 0.2)

    def test_state_transitions_after_long_uptime_do_not_teleport(self):
        face = HoloAvatar(seed=57)
        for _ in range(1200):
            face.step(0.1, 0.0, state="LISTENING")
        previous = np.array((face._yaw, face._pitch, face._roll))
        for state, speaking in [("SPEAKING", True), ("THINKING", False), ("SLEEPING", False), ("LISTENING", False)]:
            face.step(1 / 60, 0.7, speaking=speaking, state=state)
            current = np.array((face._yaw, face._pitch, face._roll))
            self.assertLess(float(np.max(np.abs(current - previous))), 0.025)
            self.assertTrue(np.isfinite(face._pose()[0]).all())
            previous = current

    def test_sleep_lids_return_to_attentive_without_changing_shared_mesh(self):
        face, other = HoloAvatar(seed=57), HoloAvatar(seed=58)
        original = other._v0.copy()
        for _ in range(120):
            face.step(1 / 60, 0.0, state="SLEEPING")
        self.assertLess(face._eye_aperture, 0.3)
        face._pose()
        np.testing.assert_array_equal(original, other._v0)
        for _ in range(120):
            face.step(1 / 60, 0.0, state="LISTENING")
        self.assertGreater(face._eye_aperture, 0.9)


class ReactorMotionTests(unittest.TestCase):
    def test_idle_precession_is_visible_within_one_second(self):
        reactor = Reactor3D()
        start = reactor._orbits()[0][0] @ reactor._ring
        for _ in range(60):
            reactor.step(1 / 60, False, False, False)
        self.assertGreater(float(np.max(np.abs(reactor._orbits()[0][0] @ reactor._ring - start))), 0.12)

    def test_rotation_and_envelopes_follow_wall_time_not_frame_count(self):
        values = []
        for fps in (20, 30, 60):
            reactor = Reactor3D()
            for _ in range(fps * 3):
                reactor.step(1 / fps, True, False, False, amp=0.6)
            values.append((reactor.spin, reactor._energy))
        self.assertLess(np.ptp([v[0] for v in values]), 0.008)
        self.assertLess(np.ptp([v[1] for v in values]), 0.001)

    def test_state_acceleration_is_smooth_and_muted_speech_stays_active(self):
        reactor = Reactor3D()
        reactor.step(1 / 60, False, True, False)
        self.assertLess(reactor._speed, 0.51)
        for _ in range(180):
            reactor.step(1 / 60, True, False, True, amp=0.7)
        self.assertGreater(reactor._speed, 0.7)
        self.assertGreater(reactor._energy, 0.65)
        before = reactor._energy
        reactor.step(1 / 60, False, False, True, state="SLEEPING")
        self.assertGreater(reactor._energy, 0.0)
        self.assertLess(reactor._energy, before)


class HudMotionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.patch = patch.object(config, "CONFIG_FILE", Path(self.temp.name) / "settings.json")
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.canvas = hud_module.HudCanvas("")
        self.canvas._tmr.stop()
        self.canvas.resize(760, 640)
        self.addCleanup(self.canvas.deleteLater)
        self.canvas._step_t = 100.0

    def tick(self, seconds):
        with patch.object(hud_module.time, "time", return_value=seconds), \
             patch.object(hud_module.time, "monotonic", return_value=seconds):
            self.canvas._step()

    def test_future_audio_does_not_open_the_mouth_early(self):
        self.canvas.set_activity_state("SPEAKING")
        self.canvas.push_visemes([(0.7, 1.0, 0.0)] * 5, 0.02, 100.03)
        self.tick(100.02)
        self.assertIsNone(self.canvas._vis_i)
        self.assertEqual(self.canvas._avatar._mouth, 0.0)
        self.tick(100.04)
        self.assertGreater(self.canvas._avatar._mouth, 0.4)

    def test_contiguous_batches_are_kept_and_interrupt_discards_the_schedule(self):
        self.canvas.set_activity_state("SPEAKING")
        with patch.object(hud_module.time, "time", return_value=100.0):
            self.canvas.push_visemes([(0.7, 1.0, 0.0)] * 10, 0.02, 100.0)
            self.canvas.push_visemes([(0.0, 0.0, 0.0)] * 10, 0.02, 100.2)
        self.assertEqual(len(self.canvas._visemes[0]), 20)
        self.tick(100.04)
        self.canvas.set_activity_state("LISTENING")
        self.assertIsNone(self.canvas._visemes)
        for i in range(1, 30):
            self.tick(100.04 + i / 60)
        self.assertLess(self.canvas._avatar._mouth, 0.002)
        self.assertLess(self.canvas._amp_disp, 0.02)

    def test_audio_thread_posts_and_non_finite_input_cannot_poison_animation(self):
        self.canvas.set_activity_state("SPEAKING")
        errors = []
        def post():
            try:
                for i in range(50):
                    self.canvas.set_audio_level(0.5)
                    self.canvas.push_visemes([(0.6, 0.8, 0.0)] * 3, 0.02, 100.0 + i * 0.06)
            except Exception as error:
                errors.append(error)
        worker = threading.Thread(target=post)
        worker.start()
        for i in range(60):
            self.tick(100.0 + i / 60)
        worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.canvas.set_audio_level(float("nan"))
        self.canvas.push_visemes([(float("nan"), 0.5, 0.0)], 0.02, 102.0)
        self.assertTrue(math.isfinite(self.canvas._amp_disp))
        self.assertTrue(all(math.isfinite(x) for f in self.canvas._visemes[0] for x in f))

    def test_switching_models_keeps_the_same_speech_and_motion_clock(self):
        self.canvas.hud_style = "core"
        self.canvas.set_activity_state("SPEAKING")
        self.canvas.push_visemes([(0.7, 1.0, 0.0)] * 10, 0.02, 100.0)
        self.tick(100.02)
        self.assertGreater(self.canvas._avatar._mouth, 0.4)
        spin = self.canvas._reactor.spin
        self.canvas.hud_style = "face"
        self.tick(100.04)
        self.assertGreater(self.canvas._reactor.spin, spin)
        self.assertAlmostEqual(self.canvas._reactor._time, self.canvas._avatar._t, places=6)

    def test_both_themes_render_changing_frames_and_fallback_without_painter_errors(self):
        errors = []
        previous = qInstallMessageHandler(lambda kind, context, text: errors.append(text) if "QPainter" in text else None)
        reactor = self.canvas._reactor
        try:
            for palette in ("titanium", "porcelain"):
                self.canvas._reactor = reactor
                theme.apply_theme(palette)
                for mode in ("face", "core"):
                    self.canvas.hud_style = mode
                    self.canvas.muted = True
                    self.canvas.set_activity_state("SPEAKING")
                    frames = []
                    for i in range(2):
                        if mode == "face":
                            self.canvas._avatar.step(0.1, 0.6, speaking=True, muted=True)
                        else:
                            self.canvas._reactor.step(0.1, True, False, True, amp=0.6)
                        image = QImage(760, 640, QImage.Format.Format_ARGB32)
                        painter = QPainter(image)
                        self.canvas.render(painter)
                        painter.end()
                        frames.append(bytes(image.constBits().asstring(image.sizeInBytes())))
                    self.assertNotEqual(*frames)
                self.canvas._reactor = None
                self.canvas.render(QImage(760, 640, QImage.Format.Format_ARGB32))
            self.assertEqual(errors, [])
        finally:
            qInstallMessageHandler(previous)
            theme.apply_theme("titanium")


class VoiceProfileTests(unittest.TestCase):
    def test_old_voices_are_unchanged_and_unknown_names_remain_supported(self):
        for name in ("Charon", "Puck", "Kore", "Fenrir", "Aoede"):
            self.assertEqual(resolve_voice(name), (name, ""))
        self.assertEqual(resolve_voice("missing"), ("Charon", ""))

    def test_jarvis_persists_without_touching_other_settings_or_keys(self):
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(config, "CONFIG_DIR", Path(folder)), \
             patch.object(config, "CONFIG_FILE", Path(folder) / "settings.json"):
            config.update_config(voice_name="Puck", sentinel="keep", gemini_api_key="test-only")
            config.save_voice("JARVIS")
            self.assertEqual(config.get_voice(), "JARVIS")
            self.assertEqual(config.load_api_keys()["sentinel"], "keep")
            self.assertEqual(config.load_api_keys()["gemini_api_key"], "test-only")

    def test_real_live_config_resolves_preset_and_only_directs_the_native_speech_engine(self):
        # Compile the actual config builder in isolation: importing main would
        # initialise hardware and unrelated integrations during a unit test.
        from google.genai import types
        source = Path(__file__).resolve().parents[1] / "main.py"
        tree = ast.parse(source.read_text(encoding="utf-8-sig"))
        function = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_build_config")
        with tempfile.TemporaryDirectory() as folder:
            settings = Path(folder) / "settings.json"
            settings.write_text('{}')
            namespace = {"types": types, "json": json, "API_CONFIG_PATH": settings,
                         "load_memory": lambda: {}, "format_memory_for_prompt": lambda memory: "",
                         "_load_system_prompt": lambda: "Keep existing tool and language rules.",
                         "_render_prompt": lambda text, values: text,
                         "_platform": platform, "_describe_tools": lambda tools: "",
                         "_describe_limits": lambda **kwargs: "", "TOOL_DECLARATIONS": [],
                         "strip_meta": lambda tools: tools, "get_voice": lambda: "JARVIS"}
            exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), "exec"), namespace)
            owner = SimpleNamespace(_engine_caps=None, _resume_handle=None, _enhanced_live=False, _tuned_live=False,
                                    _action_registry=SimpleNamespace(get_tool_declarations=lambda: []),
                                    _plugin_registry=SimpleNamespace(get_tool_declarations=lambda: []))
            live = namespace["_build_config"](owner)
            self.assertEqual(live.speech_config.voice_config.prebuilt_voice_config.voice_name, "Charon")
            self.assertIn("British accent", str(live.system_instruction))
            self.assertIn("user's language", str(live.system_instruction))
            owner._engine_caps = {"tools": True, "vision": True}
            pipeline = namespace["_build_config"](owner)
            self.assertNotIn("[SPEECH DELIVERY]", str(pipeline.system_instruction))


if __name__ == "__main__":
    unittest.main()
