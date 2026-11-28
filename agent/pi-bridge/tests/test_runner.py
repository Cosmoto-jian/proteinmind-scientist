import pytest

from runner import build_command, redact, run_pi


@pytest.mark.asyncio
async def test_run_pi_maps_events(settings):
    events = [e async for e in run_pi(settings, "sess-1", "hello")]
    assert [e["event"] for e in events] == [
        "status",
        "text",
        "tool",
        "tool",
        "usage",
        "done",
    ]
    assert events[0]["data"]["message"] == "thinking"
    assert events[1]["data"]["delta"] == "hi"
    assert events[2]["data"] == {
        "phase": "start",
        "name": "bash",
        "summary": "ppb-api GET /api/health",
    }
    assert events[3]["data"]["phase"] == "end"
    assert events[3]["data"]["ok"] is True
    assert events[3]["data"]["duration_ms"] == 5
    assert events[4]["data"] == {
        "input_tokens": 3,
        "output_tokens": 2,
        "cost": 0.01,
    }
    assert events[5]["data"] == {"ok": True}


def test_build_command_never_includes_message(settings):
    settings.sudo_path = "/usr/bin/sudo"
    cmd = build_command(settings, "sess-1")
    assert cmd == [
        "/usr/bin/sudo",
        "-u",
        "piagent",
        "--",
        settings.pi_web_run,
        "--supervised",
        "sess-1",
    ]
    assert "hello" not in " ".join(cmd)


@pytest.mark.asyncio
async def test_timeout_yields_error(settings, tmp_path):
    settings.pi_web_run = str(tmp_path / "slow.sh")
    (tmp_path / "slow.sh").write_text("#!/bin/bash\nread -r p\nsleep 2\n")
    (tmp_path / "slow.sh").chmod(0o755)
    settings.run_timeout = 0.2
    events = [e async for e in run_pi(settings, "sess-1", "hello")]
    assert events[-1] == {"event": "done", "data": {"ok": False}}
    assert events[-2]["event"] == "error"
    assert events[-2]["data"]["code"] == "TIMEOUT"


@pytest.mark.asyncio
async def test_nonzero_exit_yields_error(settings, tmp_path):
    settings.pi_web_run = str(tmp_path / "fail.sh")
    (tmp_path / "fail.sh").write_text(
        "#!/bin/bash\nread -r p\necho '{\"type\":\"message_update\","
        "\"assistantMessageEvent\":{\"type\":\"text_delta\",\"delta\":\"x\"}}'\n"
        "exit 3\n"
    )
    (tmp_path / "fail.sh").chmod(0o755)
    events = [e async for e in run_pi(settings, "sess-1", "hello")]
    assert events[-1] == {"event": "done", "data": {"ok": False}}
    assert events[-2]["event"] == "error"
    assert events[-2]["data"]["code"] == "RUN_FAILED"


def test_redact_hides_credentials():
    text = "curl -u user:pass -H 'Authorization: Bearer abc' sk-123"
    out = redact(text)
    assert "user:pass" not in out
    assert "abc" not in out
    assert "sk-123" not in out

@pytest.mark.asyncio
async def test_budget_message_end_beats_settled_success(settings, tmp_path):
    script = tmp_path / "pi"
    script.write_text("""#!/bin/sh
cat >/dev/null
echo '{"type":"message_end","message":{"role":"assistant","stopReason":"error","errorMessage":"429 daily budget exhausted","usage":{"cost":{"total":0}}}}'
echo '{"type":"agent_settled","aborted":false}'
""")
    script.chmod(0o755)
    settings.pi_web_run = str(script)
    events = [e async for e in run_pi(settings, "s", "hi")]
    assert [e["event"] for e in events] == ["usage", "error", "done"]
    assert events[1]["data"]["code"] == "BUDGET_EXHAUSTED"
    assert events[2]["data"] == {"ok": False}


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_mode", ["cancel", "disconnect"])
async def test_supervisor_reaps_term_resistant_tool(settings, tmp_path, stop_mode):
    import asyncio
    import os
    import sys
    from pathlib import Path

    runner_dir = Path(__file__).resolve().parents[1]
    fake_sudo = tmp_path / "sudo"
    fake_sudo.write_text('#!/bin/sh\nshift 3\nexec "$@"\n')
    fake_sudo.chmod(0o755)
    fake_pi = tmp_path / "direct"
    fake_pi.write_text(f"""#!{sys.executable}
import json, os, signal, sys, time
from pathlib import Path
assert sys.stdin.read() == "multi\\nline"
if os.fork() == 0:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    time.sleep(2.5)
    Path({str(tmp_path / "leaked")!r}).touch()
    os._exit(0)
print(json.dumps({{"type":"agent_start"}}), flush=True)
time.sleep(10)
""")
    fake_pi.chmod(0o755)
    wrapper = tmp_path / "wrapper"
    wrapper.write_text(f"""#!{sys.executable}
import runpy, sys
assert sys.argv[1] == "--supervised"
sys.exit(runpy.run_path({str(runner_dir/"pi-supervise.py")!r})["run"](sys.argv[2], {str(fake_pi)!r}))
""")
    wrapper.chmod(0o755)
    settings.pi_web_run = str(wrapper)
    settings.sudo_path = str(fake_sudo)
    canceled = asyncio.Event()
    rows = run_pi(settings, "sample", "multi\nline", canceled)
    assert (await anext(rows))["event"] == "status"
    if stop_mode == "cancel":
        canceled.set()
        assert [e async for e in rows] == [{"event":"done","data":{"ok":False,"aborted":True}}]
    else:
        await rows.aclose()
    await asyncio.sleep(2.6)
    assert not (tmp_path / "leaked").exists()

def test_output_limit_is_reported_even_when_only_reasoning_was_generated():
    from runner import map_event

    events = map_event({"type": "message_end", "message": {
        "role": "assistant", "stopReason": "length", "content": [],
        "usage": {"output": 8192},
    }})
    assert [e["event"] for e in events] == ["usage", "error"]
    assert events[-1]["data"]["code"] == "OUTPUT_LIMIT"
