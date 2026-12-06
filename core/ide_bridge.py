"""Authenticated loopback client for the JARVIS VS Code extension.

No editor keystrokes, Qt widgets, browser access or model calls. Each VS Code
window publishes its own short-lived connection file. Requests always name
the project so a second editor window cannot receive another project's edit.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import threading
import time
from pathlib import Path


class IDEError(RuntimeError):
    pass


def session_dir() -> Path:
    return Path(os.environ.get("JARVIS_IDE_SESSION_DIR") or Path.home() / ".jarvis" / "ide" / "sessions")


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def sessions() -> list[dict]:
    available = []
    try:
        files = list(session_dir().glob("*.json"))
    except OSError:
        return []
    for file in files[:64]:
        try:
            if file.is_symlink() or file.stat().st_size > 32768:
                continue
            value = json.loads(file.read_text(encoding="utf-8"))
            if (value.get("protocol") != 1 or not isinstance(value.get("port"), int)
                    or not 1 <= value["port"] <= 65535
                    or not isinstance(value.get("token"), str) or len(value["token"]) < 32
                    or not isinstance(value.get("folders"), list)
                    or not isinstance(value.get("lastFocus", 0), (int, float))
                    or not 0 <= time.time() - float(value.get("heartbeat", 0)) < 20):
                continue
            available.append(value)
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    return sorted(available, key=lambda item: item.get("lastFocus", 0), reverse=True)


class Client:
    def __init__(self, connection: dict, workspace: Path):
        self.connection = connection
        self.workspace = workspace.resolve()

    def request(self, operation: str, **params) -> dict:
        connection = http.client.HTTPConnection("127.0.0.1", self.connection["port"], timeout=8 if operation in ("apply", "save") else 3)
        try:
            payload = json.dumps({"operation": operation, "workspace": str(self.workspace), **params})
            connection.request("POST", "/rpc", body=payload.encode("utf-8"), headers={
                "Authorization": "Bearer " + self.connection["token"],
                "Content-Type": "application/json", "Connection": "close",
            })
            response = connection.getresponse()
            raw = response.read(1_100_001)
            if len(raw) > 1_100_000:
                raise IDEError("The IDE response exceeded its size limit.")
            result = json.loads(raw)
            if response.status != 200 or not result.get("ok"):
                raise IDEError(str(result.get("error") or "The IDE rejected the request.")[:500])
            data = result.get("result")
            if not isinstance(data, dict):
                raise IDEError("The IDE returned an invalid result.")
            return data
        except IDEError:
            raise
        except (OSError, ValueError, TypeError, http.client.HTTPException) as error:
            raise IDEError("The IDE result is unavailable; the operation is unconfirmed and was not repeated or retried on disk.") from error
        finally:
            connection.close()


def connect(workspace: str | Path = "", *, required: bool = True) -> Client | None:
    wanted = Path(workspace).expanduser().resolve() if workspace else None
    candidates = []
    for value in sessions():
        for folder in value["folders"]:
            if not isinstance(folder, str):
                continue
            root = Path(folder).resolve()
            if wanted is None or _inside(wanted, root):
                candidates.append((value, wanted or root))
    if not candidates:
        if required:
            raise IDEError("No connected VS Code project. Open a project in VS Code with JARVIS IDE Bridge enabled.")
        return None
    # A recently focused window is authoritative. With no focus evidence and
    # multiple projects, guessing could edit the wrong folder.
    if wanted is None:
        top = candidates[0][0].get("lastFocus", 0)
        tied = {str(root) for value, root in candidates if value.get("lastFocus", 0) == top}
        if len(tied) != 1:
            raise IDEError("Several IDE projects are connected; name the project to use.")
    value, root = candidates[0]
    client = Client(value, root)
    client.request("status")  # stale session files never grant apparent access
    return client


def public_sessions() -> list[dict]:
    """Connection facts for the model, with credentials deliberately excluded."""
    return [{"folders": item["folders"], "focused": bool(item.get("focused")),
             "last_focus": item.get("lastFocus", 0)} for item in sessions()]


_LOCK = threading.RLock()


class ProjectWrites:
    """Compare-before-write plus dirty-buffer checks for existing coding jobs.

    If an IDE was connected when the job began, losing it fails closed. There
    is no silent switch to disk writes that could overwrite unsaved work.
    """
    def __init__(self, folder: Path, originals: dict[str, str]):
        self.folder = folder.resolve()
        self.client = connect(self.folder, required=False)
        self.expected = {}
        for rel in originals:
            target = self.path(rel)
            raw = target.read_bytes()
            # Do not associate an old planning snapshot with the hash of a
            # newly changed file. _scan decodes the original bytes unchanged.
            if raw.decode("utf-8") != originals[rel]:
                raise IDEError(f"{rel} changed while the project was read; no coding edits were started.")
            self.expected[rel] = hashlib.sha256(raw).hexdigest()
        if self.client:
            state = self.client.request("status")
            if state.get("dirty"):
                raise IDEError("The project has unsaved editor files; save or finish those edits before the coding job.")

    def path(self, rel: str) -> Path:
        target = (self.folder / rel).resolve()
        if not _inside(target, self.folder) or target == self.folder:
            raise IDEError("A coding edit points outside the selected project.")
        return target

    def write(self, rel: str, text: str) -> str:
        with _LOCK:
            target = self.path(rel)
            digest = hashlib.sha256(target.read_bytes()).hexdigest() if target.exists() else None
            if digest != self.expected.get(rel):
                raise IDEError(f"{rel} changed since it was read; kept the newer file untouched.")
            if self.client:
                result = self.client.request("apply", edits=[{
                    "path": str(target), "text": text, "expected_disk_hash": digest,
                    "require_clean": True,
                }], save=True)
                if not result.get("saved"):
                    raise IDEError("The IDE applied an edit but did not confirm it was saved; inspect the editor state.")
                text = target.read_bytes().decode("utf-8")
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8", newline="")
            self.expected[rel] = hashlib.sha256(target.read_bytes()).hexdigest()
            return text

    def remove_created(self, rel: str) -> None:
        with _LOCK:
            target = self.path(rel)
            current = hashlib.sha256(target.read_bytes()).hexdigest() if target.exists() else None
            if not current or current != self.expected.get(rel):
                raise IDEError(f"{rel} has newer changes; undo did not delete it.")
            if self.client:
                self.client.request("delete_created", path=str(target), expected_disk_hash=current)
            else:
                target.unlink()
            self.expected.pop(rel, None)
