"""PCM identity and output-loop checks; no sound device or live model is used."""
import asyncio
import ast
from pathlib import Path
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
from core.playback import PlaybackBuffer, run_output


class PlaybackBufferTests(unittest.TestCase):
    def render(self, buffer, frames=20, now=1.0):
        output = bytearray(frames * 2)
        buffer.render(output, frames, 0.03, now=now, monotonic=now)
        return bytes(output)

    def test_idle_then_jittered_start_keeps_every_first_word_sample(self):
        buffer = PlaybackBuffer(sample_rate=1000)
        self.assertEqual(self.render(buffer), bytes(40))
        words = [b"\x11\x12" * 30, b"\x21\x22" * 30, b"\x31\x32" * 30]
        buffer.try_put(words[0], "first", now=1.0)
        self.assertEqual(self.render(buffer, now=1.01), bytes(40))
        buffer.try_put(words[1], "second", now=1.02)
        self.assertEqual(self.render(buffer, now=1.03), bytes(40))
        buffer.try_put(words[2], "third", now=1.04)
        output = b"".join(self.render(buffer, now=1.05 + i * 0.02) for i in range(5))
        self.assertEqual(output[:180], b"".join(words))
        self.assertEqual(output[180:], bytes(20))
        self.assertEqual([item.metadata for item in buffer.take_starts()], ["first", "second", "third"])

    def test_short_reply_is_released_at_eof_or_startup_timeout(self):
        for finish in (True, False):
            buffer = PlaybackBuffer(sample_rate=1000)
            buffer.try_put(b"\x23\x24" * 10, now=1.0)
            if finish:
                buffer.finish()
            self.assertEqual(self.render(buffer, now=1.13), b"\x23\x24" * 10 + bytes(20))

    def test_backpressure_never_replaces_old_audio(self):
        buffer = PlaybackBuffer(sample_rate=1000, capacity_seconds=0.1, prebuffer_seconds=0)
        self.assertTrue(buffer.try_put(b"\x11\x12" * 100))
        self.assertFalse(buffer.try_put(b"\x21\x22" * 20))
        self.assertEqual(self.render(buffer), b"\x11\x12" * 20)
        self.assertTrue(buffer.try_put(b"\x21\x22" * 20))
        self.assertEqual(b"".join(self.render(buffer) for _ in range(5)), b"\x11\x12" * 80 + b"\x21\x22" * 20)

    def test_clear_cancels_old_producers_and_resets_notices(self):
        buffer = PlaybackBuffer(sample_rate=1000, prebuffer_seconds=0)
        old = buffer.epoch
        buffer.try_put(b"\x11\x12" * 30, "old", old)
        self.render(buffer)
        buffer.clear()
        self.assertEqual(buffer.take_starts(), [])
        self.assertFalse(buffer.try_put(b"\x11\x12" * 10, epoch=old))
        self.assertTrue(buffer.try_put(b"\x21\x22" * 20, "new", buffer.epoch))
        self.assertEqual(self.render(buffer), b"\x21\x22" * 20)

    def test_start_notices_use_dac_time_and_drain_waits_for_audible_tail(self):
        buffer = PlaybackBuffer(sample_rate=1000, prebuffer_seconds=0)
        buffer.try_put(b"\x11\x12" * 5, "one")
        buffer.try_put(b"\x21\x22" * 5, "two")
        self.render(buffer, now=10.0)
        notices = buffer.take_starts()
        self.assertAlmostEqual(notices[0].at, 10.03)
        self.assertAlmostEqual(notices[1].at, 10.035)
        self.assertFalse(buffer.drained(now=10.039))
        self.assertTrue(buffer.drained(now=10.041))

    def test_invalid_pcm_cannot_split_int16_samples(self):
        buffer = PlaybackBuffer()
        for bad in (b"", b"1", b"1" * (buffer.capacity + 2)):
            with self.assertRaises(ValueError):
                buffer.try_put(bad)


class FakeStream:
    def __init__(self, loop, **kwargs):
        self.loop, self.callback = loop, kwargs["callback"]
        self.kwargs = kwargs
        self.latency = 0.02
        self.active = False
        self.closed = False
        self.blocks = []
        self.aborts = 0
        self._pump_task = None

    def start(self):
        self.active = True
        self.loop.call_soon_threadsafe(self._start_pump)

    def _start_pump(self):
        if self._pump_task is None or self._pump_task.done():
            self._pump_task = self.loop.create_task(self._pump())

    async def _pump(self):
        while self.active and not self.closed:
            output = bytearray(480)
            info = SimpleNamespace(currentTime=0.0, outputBufferDacTime=0.02)
            self.callback(output, 240, info, None)
            self.blocks.append((time.time(), bytes(output)))
            await asyncio.sleep(0.01)

    def abort(self):
        self.aborts += 1
        self.active = False

    def close(self):
        self.closed = True
        self.active = False


class PlaybackLoopTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.streams = []
        self.owner = SimpleNamespace(_playback=None, _is_speaking=False, _interrupted=False,
                                     _turn_done_event=asyncio.Event(), _turn_completed_at=1.0,
                                     audio_in_queue=asyncio.Queue(),
                                     _out_latency=0.02, _out_level=0.0, _play_cursor=0.0,
                                     _echo=SimpleNamespace(note_output=Mock()),
                                     _visemes=SimpleNamespace(frames=lambda frames, hop: frames),
                                     ui=SimpleNamespace(write_log=Mock(), push_visemes=Mock(), set_audio_level=Mock(),
                                                        reply_finished=Mock()))
        self.states = []
        def speaking(value):
            self.owner._is_speaking = value
            self.owner.ui.state = "SPEAKING" if value else "LISTENING"
            self.states.append((value, time.time()))
        self.owner.set_speaking = speaking
        loop = asyncio.get_running_loop()
        def factory(**kwargs):
            stream = FakeStream(loop, **kwargs)
            self.streams.append(stream)
            return stream
        self.sd = SimpleNamespace(RawOutputStream=factory)
        self.task = None

    async def asyncTearDown(self):
        if self.task:
            self.task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await self.task
        for stream in self.streams:
            stream.close()
            if stream._pump_task:
                await stream._pump_task

    async def start(self, analyze=None):
        self.task = asyncio.create_task(run_output(self.owner, sd=self.sd, sample_rate=24000, channels=1,
                                                  resolve_device=lambda name, kind: None, output_name="",
                                                  analyze=analyze or (lambda pcm, sr: [(0.6, 0.8, 0.0)]),
                                                  level=lambda pcm: 0.6, viseme_hop=0.02))
        await asyncio.sleep(0.04)
        return self.streams[0]

    async def wait_drained(self):
        for _ in range(100):
            await asyncio.sleep(0.01)
            if not self.owner._is_speaking and self.owner._turn_done_event.is_set() is False:
                return
        self.fail("Playback did not drain")

    async def test_first_samples_play_after_idle_and_state_waits_for_dac_tail(self):
        stream = await self.start()
        self.assertTrue(all(not any(data) for _, data in stream.blocks))
        self.assertEqual(stream.kwargs["blocksize"], 0)
        pcm = b"\x11\x12" * 2400
        self.owner.audio_in_queue.put_nowait(pcm)
        self.owner._turn_done_event.set()
        await self.wait_drained()
        nonzero = b"".join(data for _, data in stream.blocks if any(data))
        self.owner.ui.reply_finished.assert_called_once_with(self.owner._turn_completed_at)
        self.assertEqual(nonzero[:len(pcm)], pcm)
        last_audio_time = max(at for at, data in stream.blocks if any(data))
        stopped = next(at for value, at in reversed(self.states) if not value)
        self.assertGreaterEqual(stopped, last_audio_time + 0.02)
        self.owner.ui.push_visemes.assert_called()

    async def test_analysis_failure_does_not_remove_any_audio(self):
        def broken(*args, **kwargs):
            raise RuntimeError("synthetic analysis error")
        stream = await self.start(broken)
        pcm = b"\x21\x22" * 2400
        self.owner.audio_in_queue.put_nowait(pcm)
        self.owner._turn_done_event.set()
        await self.wait_drained()
        self.assertEqual(b"".join(data for _, data in stream.blocks if any(data))[:len(pcm)], pcm)

    async def test_actual_output_reasserts_speaking_after_a_tool_status_update(self):
        await self.start()
        self.owner.audio_in_queue.put_nowait(b"\x21\x22" * 2400)
        for _ in range(100):
            if self.owner.ui.push_visemes.call_count:
                break
            await asyncio.sleep(0.005)
        self.assertGreater(self.owner.ui.push_visemes.call_count, 0)
        self.owner.ui.state = "THINKING"
        self.owner.audio_in_queue.put_nowait(b"\x31\x32" * 2400)
        self.owner._turn_done_event.set()
        for _ in range(100):
            if self.owner.ui.state == "SPEAKING":
                break
            await asyncio.sleep(0.005)
        self.assertEqual(self.owner.ui.state, "SPEAKING")

    async def test_interrupt_flushes_hardware_then_new_reply_keeps_its_beginning(self):
        stream = await self.start()
        for _ in range(10):
            self.owner.audio_in_queue.put_nowait(b"\x11\x12" * 1200)
        await asyncio.sleep(0.04)
        self.owner._interrupted = True
        self.owner._playback.clear()
        while not self.owner.audio_in_queue.empty():
            self.owner.audio_in_queue.get_nowait()
        await asyncio.sleep(0.05)
        self.assertGreaterEqual(stream.aborts, 1)
        start = len(stream.blocks)
        self.owner._interrupted = False
        pcm = b"\x31\x32" * 2400
        self.owner.audio_in_queue.put_nowait(pcm)
        self.owner._turn_done_event.set()
        await self.wait_drained()
        self.assertEqual(b"".join(data for _, data in stream.blocks[start:] if any(data))[:len(pcm)], pcm)


class AppPlaybackStateTests(unittest.TestCase):
    def owner(self):
        tree = ast.parse((Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8-sig"))
        methods = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name in ("interrupt", "set_speaking")]
        namespace = {"time": time, "_TAIL_MARGIN": 0.05}
        exec(compile(ast.Module(body=methods, type_ignores=[]), "app_playback_methods", "exec"), namespace)
        owner = SimpleNamespace(_is_speaking=False, _interrupted=False, _playback=Mock(), audio_in_queue=None,
                                _speaking_lock=threading.Lock(), _out_latency=0.02, _tail_until=0.0,
                                _visemes=Mock(), _turn_done_event=Mock(), _engine=None, ui=Mock(muted=True))
        owner.set_speaking = lambda value: namespace["set_speaking"](owner, value)
        return owner, namespace

    def test_interrupt_while_idle_cannot_discard_the_next_reply(self):
        owner, namespace = self.owner()
        namespace["interrupt"](owner)
        self.assertFalse(owner._interrupted)
        owner._playback.clear.assert_called_once()

    def test_muted_microphone_still_leaves_speaking_state_when_audio_finishes(self):
        owner, _ = self.owner()
        owner._is_speaking = True
        owner.set_speaking(False)
        owner.ui.set_state.assert_called_once_with("MUTED")

    def test_active_interrupt_discards_old_generation_until_acknowledged(self):
        owner, namespace = self.owner()
        owner._is_speaking = True
        namespace["interrupt"](owner)
        self.assertTrue(owner._interrupted)


class ReceiveCancellationTests(unittest.IsolatedAsyncioTestCase):
    async def test_server_cancellation_releases_old_gate_before_new_reply(self):
        source = Path(__file__).resolve().parents[1] / "main.py"
        tree = ast.parse(source.read_text(encoding="utf-8-sig"))
        method = next(node for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef) and node.name == "_receive_audio")
        namespace = {"asyncio": asyncio, "traceback": __import__("traceback")}
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(source), "exec"), namespace)
        first_word = b"\x23\x24" * 1200
        async def receive():
            yield SimpleNamespace(session_resumption_update=None, server_content=SimpleNamespace(interrupted=True), data=None)
            yield SimpleNamespace(session_resumption_update=None, server_content=None, data=first_word, tool_call=None)
            await asyncio.Event().wait()
        owner = SimpleNamespace(session=SimpleNamespace(receive=receive), _clear_stall=Mock(), _interrupted=True,
                                _resume_handle=None, _visemes=Mock(), _turn_done_event=asyncio.Event(), audio_in_queue=asyncio.Queue(),
                                _is_speaking=False, set_speaking=Mock())
        def interrupt():
            owner._interrupted = True
        owner.interrupt = Mock(side_effect=interrupt)
        task = asyncio.create_task(namespace["_receive_audio"](owner))
        try:
            received = await asyncio.wait_for(owner.audio_in_queue.get(), timeout=1.0)
            self.assertEqual(received, first_word)
            self.assertFalse(owner._interrupted)
            owner.interrupt.assert_called_once()
            owner.set_speaking.assert_called_once_with(True)
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task


if __name__ == "__main__":
    unittest.main()
