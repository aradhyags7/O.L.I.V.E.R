"""Synthetic microphone and engine events. No devices or model connection."""

import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import numpy as np

from core.presentation_mic import PresentationMic


def load_method(path, name, namespace):
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    node = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), namespace)
    return namespace[name]


ROOT = Path(__file__).resolve().parents[1]
SAMPLES = 1024
FRAME = SAMPLES * 2
RATE = 16000


class PresentationMicTests(unittest.TestCase):
    def setUp(self):
        self.queue = asyncio.Queue()
        self.ui = SimpleNamespace(presentation_token=11, muted=False, user_speech_started=Mock())
        self.mic = PresentationMic()
        self.owner = SimpleNamespace(
            out_queue=self.queue, ui=self.ui, _presentation_mic=self.mic,
            _is_speaking=False, _wake_enabled=False, _awake=True, _phone_active=False,
            _echo=Mock(required_blocks=5), _tail_until=123, interrupt=Mock())
        self.owner.interrupt.side_effect = lambda **kwargs: setattr(self.owner, "_is_speaking", False)
        namespace = {"np": np, "asyncio": asyncio, "CHUNK_SIZE": SAMPLES, "SEND_SAMPLE_RATE": RATE}
        namespace["_pcm_level"] = load_method(ROOT / "main.py", "_pcm_level",
                                              {"np": np, "_LEVEL_FLOOR": 60, "_LEVEL_FULL": 2600})
        self.route = load_method(ROOT / "main.py", "_presentation_input", namespace)

    def frame(self, value=1200):
        return np.full(SAMPLES, value, dtype="<i2").tobytes()

    def send(self, data, *, speaking=False, source="desktop", token=11, queue=None):
        self.route(self.owner, self.queue if queue is None else queue, token, source, data, speaking)

    def queued(self):
        chunks = []
        while not self.queue.empty():
            chunks.append(self.queue.get_nowait()["data"])
        return b"".join(chunks)

    def test_listening_sustained_onset_dismisses_and_streams_input_once(self):
        self.send(self.frame(0))
        self.send(self.frame())
        self.send(self.frame(0))
        self.ui.user_speech_started.assert_not_called()
        for _ in range(5):
            self.send(self.frame())
        self.ui.user_speech_started.assert_called_once_with(11)
        self.assertEqual(len(self.queued()), FRAME * 8)
        self.owner.interrupt.assert_not_called()

    def test_microphone_echo_never_interrupts_or_reaches_engine(self):
        self.owner._is_speaking = True
        self.owner._echo.is_user_speech.return_value = False
        for _ in range(12):
            self.send(self.frame(), speaking=True)
        self.ui.user_speech_started.assert_not_called()
        self.owner.interrupt.assert_not_called()
        self.assertEqual(self.queued(), b"")

    def test_phone_barge_in_replays_whole_utterance_and_in_flight_frame(self):
        self.owner._is_speaking = True
        self.owner._echo.is_user_speech.return_value = True
        blocks = [self.frame(1000 + i * 50) for i in range(7)]
        self.send(b"".join(blocks[:4]), source="phone", speaking=True)
        self.assertFalse(self.ui.user_speech_started.called)
        self.send(b"".join(blocks[4:6]), source="phone", speaking=True)
        self.ui.presentation_token = 0
        self.send(blocks[6], source="phone", speaking=True)
        self.owner.interrupt.assert_called_once_with(presentation=True)
        self.ui.user_speech_started.assert_called_once_with(11)
        self.assertEqual(self.queued(), b"".join(blocks))
        self.assertEqual(self.owner._tail_until, 0)

    def test_hidden_or_replaced_result_ignores_old_speech_and_transcription(self):
        self.owner._is_speaking = True
        self.owner._echo.is_user_speech.return_value = True
        self.send(self.frame() * 4, speaking=True)
        self.ui.presentation_token = 12
        self.send(self.frame(), speaking=True)
        self.assertEqual(self.queued(), b"")
        self.assertFalse(self.mic.corroborate(12))
        self.ui.user_speech_started.assert_not_called()

    def test_asleep_muted_and_disconnected_sources_have_no_effect(self):
        for field, value in (("_phone_active", True), ("_awake", False)):
            self.owner._wake_enabled = True
            setattr(self.owner, field, value)
            self.send(self.frame() * 6)
            setattr(self.owner, field, not value)
        self.ui.muted = True
        self.send(self.frame() * 6)
        self.ui.muted = False
        self.send(self.frame() * 6, queue=asyncio.Queue())
        self.assertEqual(self.queued(), b"")
        self.ui.user_speech_started.assert_not_called()

    def test_short_quiet_input_can_be_confirmed_only_for_observed_display(self):
        self.assertFalse(self.mic.corroborate(11))
        self.send(self.frame(0))
        self.send(self.frame(250))
        self.ui.user_speech_started.assert_not_called()
        self.assertFalse(self.mic.corroborate(12))
        self.assertTrue(self.mic.corroborate(11))
        self.assertFalse(self.mic.corroborate(11))

    def test_local_cancel_marker_is_ordered_after_stale_audio(self):
        marker = object()
        gen = Mock()
        gen.done.return_value = False
        owner = SimpleNamespace(_gen=gen, _queue=asyncio.Queue())
        owner._queue.put_nowait(b"old")
        interrupt = load_method(ROOT / "providers/engine_pipeline.py", "interrupt",
                                {"Msg": SimpleNamespace(turn_end=lambda: marker)})
        interrupt(owner, end_turn=True)
        gen.cancel.assert_called_once()
        self.assertEqual(owner._queue.get_nowait(), b"old")
        self.assertIs(owner._queue.get_nowait(), marker)
        interrupt(owner)
        self.assertTrue(owner._queue.empty())

    def test_constant_background_noise_cannot_dismiss_a_result(self):
        for _ in range(20):
            self.send(self.frame(900))
        self.ui.user_speech_started.assert_not_called()
        self.assertFalse(self.mic.corroborate(11))

    def test_verified_user_voice_in_speaker_tail_returns_immediately(self):
        data = self.frame(250)
        self.route(self.owner, self.queue, 11, "desktop", data, False, True)
        self.ui.user_speech_started.assert_called_once_with(11)
        self.assertEqual(self.queued(), data)
        self.owner.interrupt.assert_not_called()
