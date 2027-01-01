"""Small, local per-window controls shared by short-lived skill commands."""

import fcntl
import json
import os
import stat
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path


class Stopped(RuntimeError):
    pass


class WindowControl:
    """A stop remains in force until resume. Old in-flight work stays stopped."""

    def __init__(self, pid, window_id):
        self.pid, self.wid = int(pid), int(window_id)
        if min(self.pid, self.wid) < 1:
            raise ValueError("Invalid process or window.")
        self.directory = Path(tempfile.gettempdir()) / f"agy-desktop-{os.getuid()}"
        self.directory.mkdir(mode=0o700, exist_ok=True)
        info = self.directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError("Cannot use an insecure Desktop control directory.")
        self.base = self.directory / f"{self.pid}.{self.wid}"
        self.epoch = self._read("control").get("epoch", 0)

    def _path(self, kind):
        return self.base.parent / f"{self.base.name}.{kind}"

    def _read(self, kind):
        try:
            with self._path(kind).open() as f:
                body = json.load(f)
        except FileNotFoundError:
            return {}
        if not isinstance(body, dict):
            raise TypeError("Invalid local window control state.")
        return body

    def _write(self, kind, body):
        with tempfile.NamedTemporaryFile(mode="w", dir=self.directory, delete=False) as f:
            json.dump(body, f)
        os.replace(f.name, self._path(kind))

    def stop(self):
        self._write("control", {"stopped": True, "epoch": time.time_ns()})

    def resume(self):
        self._write("control", {"stopped": False, "epoch": time.time_ns()})

    def stopped(self):
        state = self._read("control")
        return state.get("stopped", False) or state.get("epoch", 0) != self.epoch

    def check(self):
        if self.stopped():
            raise Stopped("Stopped by the user. Do not resume or retry without a new user request.")

    def wait(self, seconds):
        end = time.monotonic() + seconds
        while True:
            self.check()
            remaining = end - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(.075, remaining))

    @contextmanager
    def exclusive(self):
        """Serialize mutations in the same app. Different apps can proceed."""
        path = self.directory / f"{self.pid}.lock"
        with os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError("Another command is operating this app. Observe again when it finishes.") from exc
            self.check()
            yield

    def record(self, tool, point):
        # Never store window titles, selectors, captures, key names or text.
        self._write("pointer", {"tool": tool, "point": point, "time": time.time()})

    def last_action(self):
        data = self._read("pointer")
        return data if time.time() - data.get("time", 0) < 8 else None


def control(pid, window_id):
    return WindowControl(pid, window_id)
