"""Exact provider model identifiers offered to account chat."""
from dataclasses import dataclass

DEFAULT_MODEL = "DeepSeek-V4.1-Flash-1017"


@dataclass(frozen=True)
class Model:
    id: str
    label: str
    tier: str = "standard"
    available: bool = True


CATALOG = {model.id: model for model in (
    Model(DEFAULT_MODEL, "DeepSeek V4.1"),
    Model("GLM-5.3-flash", "GLM-5.3 Flash"),
    Model("hy4", "HY4"),
    Model("claude-sonnet-5", "Claude Sonnet 5", "pro"),
    Model("claude-opus-5-5", "Claude Opus 5.5", "pro"),
    Model("gpt-6.2", "GPT-6.2", "pro", available=False),
    Model("gemini-neon", "Gemini Neon", "pro", available=False),
)}
