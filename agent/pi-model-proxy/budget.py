from __future__ import annotations

import fcntl
import json
import os
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ = timezone(timedelta(hours=8))


def _today():
    return datetime.now(TZ).date().isoformat()


class Budget:
    def __init__(self, path: Path | str, token_limit: int, request_limit: int):
        self.path = Path(path)
        self.token_limit = token_limit
        self.request_limit = request_limit

    @contextmanager
    def _locked(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                state = json.loads(self.path.read_text())
            except FileNotFoundError:
                state = None
            if state is None or state["date"] != _today():
                state = {"date": _today(), "tokens": 0, "requests": 0}
            yield state

    def _write(self, state):
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name, suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as handle:
                json.dump(state, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
        finally:
            Path(tmp).unlink(missing_ok=True)

    def available(self):
        with self._locked() as state:
            return state["requests"] < self.request_limit and state["tokens"] < self.token_limit

    def reserve(self, prompt_bound, requested_output):
        with self._locked() as state:
            available = self.token_limit - state["tokens"] - prompt_bound
            if state["requests"] >= self.request_limit or available < 1:
                return None
            output = min(available, requested_output)
            reserved = prompt_bound + output
            state["tokens"] += reserved
            state["requests"] += 1
            self._write(state)
            return state["date"], reserved, output

    def settle(self, reservation, tokens):
        date, reserved, _ = reservation
        with self._locked() as state:
            if state["date"] == date:
                state["tokens"] += max(tokens, 0) - reserved
                self._write(state)
