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


def run(session_id, model, *, command="/usr/local/bin/pi-web-run",
        models_path="/home/piagent/.pi/agent/models.json"):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", session_id):
        return 2
    # Pi supports fuzzy CLI model matches. Require an exact installed entry before launch.
    with open(models_path, encoding="utf-8") as handle:
        models = json.load(handle)["providers"]["local"]["models"]
    if not any(entry["id"] == model for entry in models):
        return 2
    line = sys.stdin.buffer.readline(64002)
    if not line.endswith(b"\n"):
        return 2
    payload = json.loads(line)
    if isinstance(payload, dict):
        prompt, context = payload.get("message"), payload.get("workspace_context")
    else:
        prompt, context = payload, ""
    if not isinstance(prompt, str) or not 1 <= len(prompt) <= 4000:
        return 2
    if not isinstance(context, str) or len(context) > 6000:
        return 2

    stopped = False

    def stop(_sig, _frame):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    with (tempfile.TemporaryFile() as input_file, tempfile.TemporaryFile() as workspace_file,
          selectors.DefaultSelector() as selector):
        input_file.write(prompt.encode())
        input_file.seek(0)
        selector.register(sys.stdin, selectors.EVENT_READ)
        env = dict(os.environ)
        env.pop("PM_WORKSPACE_CONTEXT_FD", None)
        fds = ()
        if context:
            workspace_file.write(context.encode())
            workspace_file.seek(0)
            fds = (workspace_file.fileno(),)
            env["PM_WORKSPACE_CONTEXT_FD"] = str(fds[0])
        proc = subprocess.Popen([command, session_id, model], stdin=input_file, start_new_session=True,
                                env=env, pass_fds=fds)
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
    sys.exit(run(*sys.argv[1:]) if len(sys.argv) == 3 else 2)
