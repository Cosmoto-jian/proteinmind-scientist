import pytest

from app import Settings


@pytest.fixture
def settings(tmp_path):
    return Settings(
        autodl_api_key="test-key",
        autodl_base_url="https://upstream.test/v1",
        autodl_model="DeepSeek-V4.1-Flash-1017",
        token_limit=1000,
        request_limit=10,
        usage_path=tmp_path / "usage.json",
        client_key="pi-local-client-key",
    )