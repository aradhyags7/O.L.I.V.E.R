"""Bounded PCM playback with silence while idle and sample-accurate receipts.

The device callback copies samples only. Analysis, UI work and echo features run
in the producer loop, from start notices stamped against the DAC clock.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math
import queue
import threading
import time


@dataclass(frozen=True)
class PlaybackStart:
    metadata: object
    at: float
    epoch: int


class PlaybackBuffer:
    def __init__(self, sample_rate=24000, channels=1, capacity_seconds=0.40,
                 prebuffer_seconds=0.08, startup_timeout=0.12):
        self.bytes_per_frame = channels * 2
        self.bytes_per_second = sample_rate * self.bytes_per_frame
        self.capacity = int(capacity_seconds * sample_rate) * self.bytes_per_frame
        self.prebuffer = int(prebuffer_seconds * sample_rate) * self.bytes_per_frame
        self.startup_timeout = startup_timeout
        self._lock = threading.Lock()
        self._chunks = deque()
        self._starts = queue.SimpleQueue()
        self._size = 0
        self._epoch = 0
        self._started = False
        self._first_queued = None
        self._finished = False
        self._audible_until = 0.0
        self.underflows = 0

    @property
    def epoch(self):
        with self._lock:
            return self._epoch

    def try_put(self, pcm: bytes, metadata=None, epoch=None, now=None) -> bool:
        """False means backpressure or a canceled producer, never dropped PCM."""
        if not pcm or len(pcm) % self.bytes_per_frame:
            raise ValueError("Playback PCM must contain complete nonempty int16 frames.")
        if len(pcm) > self.capacity:
            raise ValueError("PCM chunk exceeds the playback buffer capacity.")
        with self._lock:
            if epoch is not None and epoch != self._epoch:
                return False
            if self._size + len(pcm) > self.capacity:
                return False
            if not self._chunks and not self._started:
                self._first_queued = time.monotonic() if now is None else now
            self._chunks.append([bytes(pcm), 0, metadata, self._epoch])
            self._size += len(pcm)
            self._finished = False
            return True

    def finish(self):
        """Release even a one-syllable reply which is smaller than prebuffer."""
        with self._lock:
            self._finished = True

    def clear(self):
        with self._lock:
            self._epoch += 1
            self._chunks.clear()
            self._size = 0
            self._first_queued = None
            self._started = False
            self._finished = False
            self._audible_until = 0.0
            while True:
                try:
                    self._starts.get_nowait()
                except queue.Empty:
                    break

    def drained(self, now=None):
        now = time.time() if now is None else now
        with self._lock:
            return self._size == 0 and now >= self._audible_until

    def take_starts(self):
        result = []
        while True:
            try:
                item = self._starts.get_nowait()
            except queue.Empty:
                return result
            if item.epoch == self.epoch:
                result.append(item)

    def render(self, outdata, frames, dac_delay=0.0, *, now=None, monotonic=None):
        """Fill *every* output byte, including silence before/after a reply.

        No FFTs, Qt calls, logging, network, sleeps or file work in this callback.
        The short lock protects only deque pointers and byte copies.
        """
        now = time.time() if now is None else now
        monotonic = time.monotonic() if monotonic is None else monotonic
        dac_delay = max(0.0, min(1.0, dac_delay)) if math.isfinite(dac_delay) else 0.0
        size = frames * self.bytes_per_frame
        outdata[:] = bytes(size)
        with self._lock:
            if not self._chunks:
                self._started = False
                return
            waited = monotonic - (self._first_queued if self._first_queued is not None else monotonic)
            if not self._started and self._size < self.prebuffer and not self._finished and waited < self.startup_timeout:
                return
            self._started = True
            offset = 0
            while offset < size and self._chunks:
                chunk = self._chunks[0]
                pcm, pos, metadata, epoch = chunk
                if pos == 0:
                    self._starts.put(PlaybackStart(metadata, now + dac_delay + offset / self.bytes_per_second, epoch))
                count = min(len(pcm) - pos, size - offset)
                outdata[offset:offset + count] = pcm[pos:pos + count]
                chunk[1] += count
                offset += count
                self._size -= count
                if chunk[1] == len(pcm):
                    self._chunks.popleft()
            if offset:
                self._audible_until = max(self._audible_until, now + dac_delay + offset / self.bytes_per_second)
            if offset < size and not self._finished:
                self.underflows += 1
                self._started = False
                self._first_queued = None


async def run_output(owner, *, sd, sample_rate, channels, resolve_device,
                     output_name, analyze, level, viseme_hop):
    """The app's sole playback loop, shared by Live and the local pipeline."""
    import asyncio
    import numpy as np

    playback = PlaybackBuffer(sample_rate, channels)
    owner._playback = playback
    errors = []

    def callback(outdata, frames, time_info, status):
        try:
            delay = float(time_info.outputBufferDacTime - time_info.currentTime)
            playback.render(outdata, frames, delay)
        except Exception as error:
            outdata[:] = bytes(frames * channels * 2)
            if not errors:
                errors.append(type(error).__name__ + ": " + str(error)[:160])

    def open_stream(device):
        stream = sd.RawOutputStream(samplerate=sample_rate, channels=channels,
                                    dtype="int16", blocksize=0, device=device,
                                    callback=callback, prime_output_buffers_using_stream_callback=True)
        try:
            stream.start()
        except Exception:
            stream.close()
            raise
        return stream

    device = resolve_device(output_name, "output")
    try:
        stream = open_stream(device)
    except Exception:
        if device is None:
            owner._playback = None
            raise
        owner.ui.write_log(f"SYS: Speaker '{output_name}' unavailable — using system default.")
        try:
            stream = open_stream(None)
        except Exception:
            owner._playback = None
            raise
    try:
        try:
            latency = float(getattr(stream, "latency", 0.0) or 0.0)
        except (TypeError, ValueError):
            latency = 0.0
        if 0.0 < latency < 1.0:
            owner._out_latency = latency
        print(f"[JARVIS] Continuous output, {owner._out_latency * 1000:.0f} ms device latency")
        epoch = playback.epoch

        def deliver_starts():
            for notice in playback.take_starts():
                if notice.epoch != playback.epoch or owner._interrupted:
                    continue
                # Tools may temporarily display THINKING/LISTENING while PCM
                # is still queued. Actual output reasserts SPEAKING, as the old
                # per-write loop did, without rewinding the speech schedule.
                owner.set_speaking(True)
                meta = notice.metadata or {}
                frames, pcm = meta.get("frames"), meta.get("pcm")
                if frames:
                    owner.ui.push_visemes(frames, viseme_hop, notice.at)
                    owner._out_level = max(f[0] for f in frames)
                elif pcm is not None:
                    owner._out_level = level(pcm)
                    owner.ui.set_audio_level(owner._out_level)
                if pcm is not None:
                    owner._echo.note_output(pcm, sample_rate, owner._out_level)
                owner._play_cursor = notice.at + meta.get("duration", 0.0)

        while True:
            if errors:
                raise RuntimeError("Audio callback failed: " + errors[0])
            if not getattr(stream, "active", True):
                raise RuntimeError("The audio output device stopped unexpectedly.")
            if epoch != playback.epoch:
                # Clear hardware-buffered speech as well as application PCM.
                await asyncio.to_thread(stream.abort)
                await asyncio.to_thread(stream.start)
                epoch = playback.epoch
            deliver_starts()
            done = owner._turn_done_event
            if done and done.is_set() and owner.audio_in_queue.empty():
                playback.finish()
                if playback.drained():
                    if owner._is_speaking:
                        owner.set_speaking(False)
                    done.clear()
                    owner.ui.reply_finished(owner._turn_completed_at)
            try:
                chunk = await asyncio.wait_for(owner.audio_in_queue.get(), timeout=0.02)
            except asyncio.TimeoutError:
                continue
            if owner._interrupted:
                continue
            batch_epoch = playback.epoch
            batch = bytearray(chunk)
            while len(batch) < 9600 and not owner.audio_in_queue.empty():
                batch.extend(owner.audio_in_queue.get_nowait())
            pcm = np.frombuffer(bytes(batch), dtype="<i2")
            frames = None
            try:
                frames = analyze(pcm, sr=sample_rate)
                if frames:
                    frames = owner._visemes.frames(frames, viseme_hop)
            except Exception as error:
                # Cosmetic analysis never owns, trims or discards audio.
                print(f"[JARVIS] Mouth analysis unavailable: {type(error).__name__}")
            metadata = {"frames": frames, "pcm": pcm, "duration": len(batch) / playback.bytes_per_second}
            while not playback.try_put(bytes(batch), metadata, batch_epoch):
                if batch_epoch != playback.epoch or owner._interrupted:
                    break
                deliver_starts()
                await asyncio.sleep(0.005)
            else:
                if not owner._is_speaking:
                    owner.set_speaking(True)
    finally:
        playback.clear()
        owner._playback = None
        owner.set_speaking(False)
        try:
            await asyncio.to_thread(stream.abort)
        finally:
            await asyncio.to_thread(stream.close)
