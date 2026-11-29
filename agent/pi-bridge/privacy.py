"""Keep private service endpoints out of streamed replies and tool traces."""
import os
import re
from functools import lru_cache


_REPLACEMENT = "[internal endpoint]"
_URL_TAIL = re.compile(r"[-a-z0-9._~:/?#@!$&*+,;=%\[\]]*", re.ASCII | re.I)


@lru_cache(maxsize=4)
def _endpoints(provider_host):
    hosts = {"127.0.0.1", "localhost", "[::1]"}
    if re.fullmatch(r"[a-z0-9.-]+", provider_host):
        domain = provider_host.removeprefix("www.")
        hosts.update((domain, "www." + domain))
    bases = {scheme + host for host in hosts for scheme in ("", "http://", "https://")}
    full = re.compile("|".join(map(re.escape, sorted(bases, key=len, reverse=True))), re.ASCII | re.I)
    prefixes = {base[:n] for base in bases for n in range(1, len(base))}
    return full, prefixes, max(map(len, prefixes))


class PrivateEndpoints:
    def __init__(self):
        self.full, self.prefixes, self.lookback = _endpoints(os.getenv("PROVIDER_HOSTNAME", "").lower())
        self.pending = ""
        self.in_endpoint = False

    def push(self, delta, *, final=False):
        source = self.pending + delta
        self.pending = ""
        parts = []
        if self.in_endpoint:
            tail_end = _URL_TAIL.match(source).end()
            source = source[tail_end:]
            if not source:
                return ""
            self.in_endpoint = False
        cursor = 0
        while match := self.full.search(source, cursor):
            parts.extend((source[cursor:match.start()], _REPLACEMENT))
            cursor = _URL_TAIL.match(source, match.end()).end()
            if cursor == len(source):
                self.in_endpoint = True
                return "".join(parts)
        end = len(source)
        if not final:
            for start in range(max(cursor, end - self.lookback), end):
                if source[start:].lower() in self.prefixes:
                    self.pending = source[start:]
                    end = start
                    break
        parts.append(source[cursor:end])
        return "".join(parts)

    def finish(self):
        return self.push("", final=True)


def private_text(value):
    return PrivateEndpoints().push(value, final=True)
