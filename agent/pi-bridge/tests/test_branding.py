import pytest
from branding import PublicReply


@pytest.mark.parametrize(("raw", "expected"), [
    ("我是 Pi Agent，你好。", "我是 ProteinMind Agent，你好。"),
    ("I am Pi. My runtime is the PI coding agent.", "I am ProteinMind Agent. My runtime is the ProteinMind Agent."),
    ("当前是 Pi** **Agent。", "当前是 ProteinMind Agent。"),
    ("由pi智能体提供。", "由ProteinMind Agent提供。"),
    ("Pi-agent and piagent!", "ProteinMind Agent and ProteinMind Agent!"),
    ("Phosphate (Pi), protein pI, π, pi = 3.14159, API agents, pi agentic.", "Phosphate (Pi), protein pI, π, pi = 3.14159, API agents, pi agentic."),
    ("I am ProteinMind Agent.", "I am ProteinMind Agent."),
])
def test_identity_across_all_chunk_boundaries(raw, expected):
    for split in range(len(raw)+1):
        stream = PublicReply()
        assert stream.push(raw[:split])+stream.push(raw[split:])+stream.finish() == expected
    stream = PublicReply()
    assert "".join(stream.push(c) for c in raw)+stream.finish() == expected


def test_stream_never_emits_a_partial_alias_and_flushes_plain_text_immediately():
    stream = PublicReply()
    assert stream.push("Hello! P") == "Hello! "
    assert stream.push("i co") == ""
    assert stream.push("ding Agen") == ""
    assert stream.push("t。") == "ProteinMind Agent。"
    assert stream.push("结果。") == "结果。"


def test_private_endpoints_never_appear_at_any_stream_boundary(monkeypatch):
    from privacy import PrivateEndpoints

    monkeypatch.setenv("PROVIDER_HOSTNAME", "relay.private.example")
    raw = ("A https://relay.private.example/v1?q=hidden next http://127.0.0.1:9200/v1 "
           "then RELAY.PRIVATE.EXAMPLE。 https://www.rcsb.org/structure/4AKE")
    expected = ("A [internal endpoint] next [internal endpoint] then [internal endpoint]。 "
                "https://www.rcsb.org/structure/4AKE")
    for split in range(len(raw) + 1):
        stream = PrivateEndpoints()
        assert stream.push(raw[:split]) + stream.push(raw[split:]) + stream.finish() == expected
    stream = PrivateEndpoints()
    assert "".join(stream.push(c) for c in raw) + stream.finish() == expected
