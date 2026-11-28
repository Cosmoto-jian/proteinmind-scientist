"""Run as piagent. EOF on the bridge pipe cancels the entire run's process group."""
import json
import os
import re
import selectors
import signal
import subprocess
import sys
import tempfile
import time


def run(session_id, command="/usr/local/bin/pi-web-run"):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", session_id):
        return 2
    line = sys.stdin.buffer.readline(32002)
    if not line.endswith(b"\n"):
        return 2
    prompt = json.loads(line)
    if not isinstance(prompt, str) or not 1 <= len(prompt) <= 4000:
        return 2

    stopped = False

    def stop(_sig, _frame):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    with tempfile.TemporaryFile() as input_file, selectors.DefaultSelector() as selector:
        input_file.write(prompt.encode())
        input_file.seek(0)
        selector.register(sys.stdin, selectors.EVENT_READ)
        proc = subprocess.Popen([command, session_id], stdin=input_file, start_new_session=True)
        try:
            while proc.poll() is None and not stopped:
                if selector.select(0.1):
                    break
        finally:
            # Even a normally exited leader may leave tool subprocesses behind.
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                deadline = time.monotonic() + 1
                while time.monotonic() < deadline:
                    proc.poll()
                    os.killpg(proc.pid, 0)
                    time.sleep(0.05)
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
        return proc.returncode if proc.returncode >= 0 else 128 - proc.returncode


if __name__ == "__main__":
    sys.exit(run(sys.argv[1]))
