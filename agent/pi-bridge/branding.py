"""Render the assistant's public identity without changing scientific uses of Pi."""
import re


PUBLIC_NAME = "ProteinMind Agent"
_GAP = r"[\s_*`~‐‑–—-]{0,12}"
_ALIAS = re.compile(
    rf"(?<![a-z0-9_])pi{_GAP}(?:(?:coding{_GAP})?agents?(?![a-z0-9_])|智能体|助手|代理)",
    re.ASCII | re.IGNORECASE,
)
_SELF = re.compile(r"(?<![a-z0-9_])pi(?![a-z0-9_])", re.ASCII | re.IGNORECASE)
_INTRO = re.compile(r"(?:\bI am|\bI['’]m|\bmy name is|\byou can call me|我是|我叫|我的名字是)\s*[*`]*$", re.I)
_START = re.compile(r"(?<![a-z0-9_])p(?=i|$)", re.ASCII | re.I)
_SEPARATORS = re.compile(r"[\s_*`~‐‑–—-]+")
_NAMES = ("piagents", "picodingagents", "pi智能体", "pi助手", "pi代理")


def _render(text, start, end):
    # Only emitted characters go downstream. Previous raw text supplies word boundaries.
    def identity(match):
        if match.group("alias") or _INTRO.search(text[max(0, match.start() - 64):match.start()]):
            return PUBLIC_NAME
        return match[0]

    parts = []
    for match in _IDENTITY.finditer(text, start, end):
        parts.extend((text[start:match.start()], identity(match)))
        start = match.end()
    parts.append(text[start:end])
    return "".join(parts)


_IDENTITY = re.compile(rf"(?P<alias>{_ALIAS.pattern})|{_SELF.pattern}", _ALIAS.flags)


class PublicReply:
    def __init__(self):
        self.context = ""
        self.pending = ""

    def push(self, delta, *, final=False):
        source = self.context + self.pending + delta
        start, end = len(self.context), len(source)
        if not final:
            # Hold only a suffix that could still turn into an agent name.
            # Two 12-character separator runs plus the longest alias fit within 48.
            for candidate in _START.finditer(source, max(start, end - 48)):
                candidate_at = candidate.start()
                suffix = _SEPARATORS.sub("", source[candidate_at:]).lower()
                if any(name.startswith(suffix) for name in _NAMES):
                    end = candidate_at
                    break
        output = _render(source, start, end)
        self.pending = source[end:]
        self.context = source[max(0, end - 64):end]
        return output

    def finish(self):
        return self.push("", final=True)


def public_text(text):
    return PublicReply().push(text, final=True)
