"""Detect a new utterance while a temporary result is visible."""

import time


class PresentationMic:
    """Event-loop-owned onset detector. Tokens bind mic evidence to one result."""

    def __init__(self):
        self.buffer = bytearray()
        self.last_seen = 0.0
        self.reset(None)

    def reset(self, key):
        self.key = key
        self.claimed = False
        self.speech_bytes = 0
        self.prefix = b""
        self.buffer.clear()
        self.hint_until = 0.0
        self.low = 1.0
        self.high = 0.0

    def observe(self, token, source, block, level, *, over_output, spoken, minimum_samples,
                confirmed_tail=False):
        """Return (onset, buffered PCM). Listening audio is already streamed."""
        key = (token, source, over_output)
        now = time.monotonic()
        if key != self.key or now - self.last_seen > 0.35:
            if self.key and self.key[0] == token and self.claimed:
                return False, b""
            self.reset(key)
        self.last_seen = now
        if self.claimed:
            return False, b""
        if not over_output:
            # Require an onset or a changing envelope. A fan that was
            # already running as the result appeared has level but no onset.
            if not spoken:
                self.low, self.high = level, level
            self.low = min(self.low, level)
            self.high = max(self.high, level)
            onset = confirmed_tail or self.high > self.low * 1.25 + 0.02
            if spoken and onset:
                self.hint_until = now + 2.0
        if not spoken:
            self.speech_bytes = 0
            self.buffer.clear()
            self.prefix = block if over_output else b""
            return False, b""
        self.speech_bytes += len(block)
        if over_output:
            self.buffer.extend(block)
        if self.speech_bytes < minimum_samples * 2 or (not over_output and not onset):
            return False, b""
        self.claimed = True
        first = self.prefix + self.buffer
        self.buffer.clear()
        return True, first

    def corroborate(self, token):
        """A quiet or very short follow-up transcribed while its result is visible."""
        if (not token or self.claimed or not self.key or self.key[0] != token
                or self.key[2] or time.monotonic() > self.hint_until):
            return False
        self.claimed = True
        return True
