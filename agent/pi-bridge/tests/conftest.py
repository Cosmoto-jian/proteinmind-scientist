from pathlib import Path

import pytest

from runner import Settings


@pytest.fixture
def settings(tmp_path):
    return Settings(
        account_db=tmp_path / "chat.db",
        bridge_token="tok",
        pi_web_run=str(Path(__file__).parent / "fake_pi.sh"),
        sudo_path="",
        pi_user="piagent",
        session_dir=Path("/tmp"),
        max_message_chars=4000,
        run_timeout=5,
        max_concurrency=2,
        model_proxy_url="http://127.0.0.1:9200",
    )