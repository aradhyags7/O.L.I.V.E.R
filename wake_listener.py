"""Windows sign-in listener for the local "Hey Jarvis" model."""
from __future__ import annotations

import ctypes
from contextlib import contextmanager
from functools import cache
from hashlib import sha256
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading
import time


ROOT = Path(__file__).resolve().parent
INSTALL_ID = sha256(str(ROOT).casefold().encode()).hexdigest()[:12]
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = f"JARVIS_WakeListener_{INSTALL_ID}"
WAKE_ARGUMENT = "--wake-word-launch"
LOG = logging.getLogger("jarvis.wake_listener")


@cache
def _kernel():
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.OpenMutexW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.OpenMutexW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    return kernel


def _name(component: str) -> str:
    return rf"Local\JARVIS_{INSTALL_ID}_{component}"


@contextmanager
def process_marker(component: str):
    """An exclusive marker disappears automatically when its process exits."""
    if sys.platform != "win32":
        yield True
        return
    kernel = _kernel()
    ctypes.set_last_error(0)
    handle = kernel.CreateMutexW(None, False, _name(component))
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        kernel.CloseHandle(handle)
        yield False
        return
    try:
        yield True
    finally:
        kernel.CloseHandle(handle)


def marker_exists(component: str) -> bool:
    if sys.platform != "win32":
        return False
    kernel = _kernel()
    handle = kernel.OpenMutexW(0x00100000, False, _name(component))  # SYNCHRONIZE
    if not handle:
        return False
    kernel.CloseHandle(handle)
    return True


def wait_for_microphone() -> None:
    deadline = time.monotonic() + 5
    while marker_exists("microphone"):
        if time.monotonic() >= deadline:
            raise RuntimeError("The background wake listener could not release the microphone.")
        time.sleep(0.05)


def is_enabled() -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, RUN_NAME)
    except FileNotFoundError:
        return False
    return True


def _pythonw() -> str:
    exe = Path(sys.executable)
    return str(exe.with_name("pythonw.exe") if exe.with_name("pythonw.exe").is_file() else exe)


def _spawn(script: Path, *args: str) -> subprocess.Popen:
    return subprocess.Popen([_pythonw(), str(script), *args], cwd=ROOT,
                            creationflags=subprocess.CREATE_NO_WINDOW)


def set_enabled(enabled: bool) -> None:
    """Set the current user's Windows sign-in preference and start listening now."""
    if sys.platform != "win32":
        raise RuntimeError("Launching by wake word is available on Windows.")
    import winreg

    if enabled:
        from core.wake_word import is_ready
        from memory.config_manager import get_wake_word_enabled

        if not get_wake_word_enabled() or not is_ready():
            raise RuntimeError("Turn on Wake word and finish downloading its model first.")
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            command = subprocess.list2cmdline([_pythonw(), str(Path(__file__).resolve())])
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, command)
        try:
            if not marker_exists("listener"):
                child = _spawn(Path(__file__).resolve())
                deadline = time.monotonic() + 4
                while not marker_exists("listener"):
                    if child.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError("The background wake listener did not start.")
                    time.sleep(0.05)
        except Exception:
            set_enabled(False)
            raise
    else:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, RUN_NAME)
        except FileNotFoundError:
            pass


def _listen(detector, wake: threading.Event, device_name: str) -> bool:
    import sounddevice as sd
    from core import audio_devices
    from core.wake_word import SAMPLE_RATE
    from memory.config_manager import get_input_device, get_wake_word_enabled

    device = audio_devices.resolve(device_name, "input")
    with process_marker("microphone") as acquired:
        if not acquired or marker_exists("app") or not is_enabled() or not get_wake_word_enabled():
            return False
        detector.reset()
        wake.clear()
        last_audio = time.monotonic()

        def feed(data, frames, timing, status):
            nonlocal last_audio
            last_audio = time.monotonic()
            detector.feed(data)

        def open_stream(selected):
            return sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16",
                                  blocksize=1280, device=selected, callback=feed)

        try:
            stream = open_stream(device)
        except sd.PortAudioError:
            if device is None:
                raise
            LOG.warning("Selected input unavailable. Trying the Windows default microphone.")
            stream = open_stream(None)
        with stream, process_marker("ready"):
            LOG.info("Listening locally for Hey Jarvis.")
            next_settings_check = 0.0
            while True:
                detected = wake.wait(0.15)
                if marker_exists("app"):
                    return False
                now = time.monotonic()
                if detected or now >= next_settings_check:
                    if (not is_enabled() or not get_wake_word_enabled()
                            or get_input_device() != device_name):
                        return False
                    next_settings_check = now + 1
                if detected:
                    return True
                if not stream.active or now - last_audio > 3:
                    raise RuntimeError("No microphone frames. Retrying the input device.")


def run() -> None:
    import sounddevice as sd
    from core.wake_word import WakeWordDetector
    from memory.config_manager import get_input_device, get_wake_word_enabled

    wake = threading.Event()
    detector = WakeWordDetector(wake.set, logger=LOG.info)
    child = None
    try:
        while is_enabled():
            if child is not None:
                if child.poll() is None:
                    time.sleep(0.4)
                    continue
                LOG.info("JARVIS exited with code %s.", child.returncode)
                child = None
            if marker_exists("app") or not get_wake_word_enabled():
                time.sleep(0.4)
                continue
            try:
                if not detector.ready and not detector.start():
                    time.sleep(5)
                    continue
                if (_listen(detector, wake, get_input_device()) and is_enabled()
                        and get_wake_word_enabled() and not marker_exists("app")):
                    child = _spawn(ROOT / "main.py", WAKE_ARGUMENT)
                    LOG.info("Wake phrase detected. Started JARVIS (process %s).", child.pid)
            except (OSError, RuntimeError, sd.PortAudioError) as exc:
                LOG.warning("Wake listener: %s", exc)
                time.sleep(3)
    finally:
        detector.stop()


if __name__ == "__main__" and sys.platform == "win32":
    from logging.handlers import RotatingFileHandler

    log_dir = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "JARVIS"
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(log_dir / "wake-listener.log", maxBytes=128_000,
                                  backupCount=1, encoding="utf-8")
    logging.basicConfig(handlers=[handler], level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    with process_marker("listener") as acquired:
        if acquired:
            try:
                run()
            except Exception:
                LOG.exception("Background wake listener exited.")
                raise
