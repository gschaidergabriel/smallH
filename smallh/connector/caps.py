"""smallh.connector.caps - dynamic per-model output-token cap and timeout learner (stdlib only).

Problem: a fixed ``max_tokens`` (3000) truncates long answers, while a blindly huge one is rejected or
eats a provider's tokens-per-minute budget. Limits differ per model and change over time (models are
retired, limits are raised). This module therefore LEARNS them and re-adjusts continuously:

* first use of a (provider, model): ``plan`` discovers the limit - provider ``/models`` metadata first,
  else one tiny probe request with an absurd ``max_tokens`` whose 400 message states the limit;
* every later call: ``learn`` reads the response and corrects the entry at once (limit messages,
  tokens-per-minute messages, HTTP 410 end-of-life, measured generation speed);
* entries expire after TTL_S and are re-discovered on the next use, so raised/lowered limits are noticed.

effective cap = min(model max output, context - estimated input - SAFETY, tpm - input - SAFETY), floor MIN_OUT.
Honest limits: provider messages are parsed with regexes (unknown wording -> no learning, the default
applies); a provider that silently clamps gives no number (``probe-accepted`` entries fall back to
context or ACCEPT_FALLBACK); speed is a coarse tokens/second estimate including network time.
Secrets: the API key is only used for the discovery request and is never stored, logged or returned."""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

DEFAULT_OUT = 3000
DEFAULT_TIMEOUT = 60
MAX_TIMEOUT = 600
SAFETY = 256
MIN_OUT = 256
TTL_S = 7 * 86400
NEG_TTL_S = 300
DEAD_TTL_S = 7 * 86400
NOTFOUND_TTL_S = 86400
PROBE_TOKENS = 10_000_000
ACCEPT_FALLBACK = 131072
DEFAULT_TPS = 30.0
CTX_KEYS = ("context_window", "max_context_length", "context_length", "max_model_len")
OUT_KEYS = ("max_completion_tokens", "max_output_tokens")

Transport = Callable[[str, str, dict, Optional[bytes], float], "tuple[int, str]"]


def default_path() -> Path:
    if os.environ.get("MODELCAPS_DB"):
        return Path(os.environ["MODELCAPS_DB"]).expanduser()
    base = os.environ.get("SMALLH_DATA")
    return (Path(base) if base else Path.home() / ".local/share/smallh") / "modelcaps.json"


def urllib_transport(method: str, url: str, headers: dict, body: Optional[bytes], timeout: float) -> "tuple[int, str]":
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # network error, timeout
        return 0, str(e)[:120]


def _num(s: str) -> int:
    return int(re.sub(r"[,_ ]", "", s))


def parse_limit(text: str) -> Optional[tuple]:
    """('tpm', limit, requested) | ('ctx', n) | ('out', n) | None, from a provider error text."""
    t = re.sub(r"\s+", " ", text or "")
    m = re.search(r"tokens per minute \(TPM\): Limit (\d[\d,]*), Requested (\d[\d,]*)", t, re.I)
    if m:
        return ("tpm", _num(m.group(1)), _num(m.group(2)))
    m = re.search(r"maximum context (?:length|window)(?: of| is)?[^0-9]{0,30}?(\d[\d,_]*)", t, re.I) or \
        re.search(r"context (?:length|window) (?:is|of|limit)[^0-9]{0,20}(\d[\d,_]*)", t, re.I)
    if m:
        return ("ctx", _num(m.group(1)))
    m = re.search(r"max(?:imum)?(?:[_ ]completion)?[_ ]tokens[^0-9]{0,70}?(?:exceed|greater than|more than|less than or equal to|<=|at most|"
                  r"maximum(?: value)?(?: of| is)?|limit(?: is)?|up to)[^0-9]{0,20}(\d[\d,_]*)", t, re.I)
    if m:
        return ("out", _num(m.group(1)))
    m = re.search(r"(?:at most|no more than|maximum of|up to)\s+(\d[\d,_]*)\s+(?:completion |output )?tokens", t, re.I)
    if m:
        return ("out", _num(m.group(1)))
    return None


@dataclass
class Plan:
    max_tokens: int
    timeout: int
    known: bool
    dead: bool
    src: str

    def __str__(self) -> str:
        return "DEAD" if self.dead else "%d %d" % (self.max_tokens, self.timeout)


class Caps:
    def __init__(self, path: Optional[Path] = None, transport: Optional[Transport] = None, clock: Callable[[], float] = time.time):
        self.path = Path(path) if path else default_path()
        self.transport = transport or urllib_transport
        self.clock = clock
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- storage
    def _load(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, d: dict) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".caps-")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(d, f, indent=1, sort_keys=True)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except OSError:
            pass  # fail-open: caps are an optimisation, never a reason to break a call

    @staticmethod
    def key(provider: str, model: str) -> str:
        return "%s/%s" % (provider, model)

    def entry(self, provider: str, model: str) -> Optional[dict]:
        return self._load().get(self.key(provider, model))

    def _update(self, provider: str, model: str, **kw) -> dict:
        with self._lock:
            d = self._load()
            e = d.setdefault(self.key(provider, model), {})
            e.update(kw)
            e["updated"] = self.clock()
            self._save(d)
            return e

    # ---------------------------------------------------------------- discovery
    def discover(self, provider: str, model: str, chat_url: str, api_key: str) -> dict:
        """Find the limits of a model (metadata, else one probe). Stores and returns the entry; transient failures are negative-cached."""
        base = re.sub(r"/chat/completions/?$", "", chat_url.rstrip("/"))
        hdr = {"Authorization": "Bearer " + api_key, "Content-Type": "application/json", "User-Agent": "smallh-caps/1"}
        now = self.clock()
        ctx = out = None
        st, txt = self.transport("GET", base + "/models", hdr, None, 30)
        if st == 200:
            try:
                for item in json.loads(txt).get("data", []):
                    if item.get("id") == model:
                        tp = item.get("top_provider") or {}
                        for k in CTX_KEYS:
                            v = item.get(k) or tp.get(k)
                            if isinstance(v, int) and v > 0:
                                ctx = ctx or v
                        for k in OUT_KEYS:
                            v = item.get(k) or tp.get(k)
                            if isinstance(v, int) and v > 0:
                                out = out or v
                        break
            except (ValueError, AttributeError):
                pass
        src = "metadata" if (ctx or out) else "probe"
        if not out:
            body = json.dumps({"model": model, "messages": [{"role": "user", "content": "Reply with the single word PONG"}],
                               "max_tokens": PROBE_TOKENS}).encode()
            st, txt = self.transport("POST", base + "/chat/completions", hdr, body, 60)
            if st == 410:
                return self._update(provider, model, dead=now + DEAD_TTL_S, src="eol", checked=now)
            if st == 404:
                return self._update(provider, model, dead=now + NOTFOUND_TTL_S, src="notfound", checked=now)
            if st == 400:
                lim = parse_limit(txt)
                if lim and lim[0] == "out":
                    out = lim[1]
                elif lim and lim[0] == "ctx":
                    ctx = ctx or lim[1]
                src = "probe"
            elif 200 <= st < 300:
                out = ctx or ACCEPT_FALLBACK
                src = "probe-accepted"
            elif not (ctx or out):  # 401/402/403/429/5xx/network: says nothing about the model, retry later
                return self._update(provider, model, retry_after=now + NEG_TTL_S, src="transient")
        return self._update(provider, model, max_out=out, ctx=ctx, src=src, checked=now, dead=None, retry_after=None)

    # ---------------------------------------------------------------- planning
    @staticmethod
    def effective(e: dict, est_in: int) -> int:
        cap = e.get("max_out") or None
        if e.get("ctx"):
            c = e["ctx"] - est_in - SAFETY
            cap = c if cap is None else min(cap, c)
        if e.get("tpm"):
            c = e["tpm"] - est_in - SAFETY
            cap = c if cap is None else min(cap, c)
        return max(MIN_OUT, cap) if cap is not None else DEFAULT_OUT

    def plan(self, provider: str, model: str, chat_url: str = "", est_in: int = 0, api_key: str = "") -> Plan:
        env_cap = os.environ.get("ASK_MAX_TOKENS")
        if os.environ.get("MODELCAPS") == "off":
            return Plan(int(env_cap or DEFAULT_OUT), DEFAULT_TIMEOUT, False, False, "off")
        now = self.clock()
        e = self.entry(provider, model)
        stale = (not e) or (e.get("src") == "transient" and now >= e.get("retry_after", 0)) or \
                (e.get("src") not in ("transient", "eol", "notfound") and now - e.get("checked", 0) > TTL_S) or \
                (e.get("dead") and now >= e["dead"])
        if stale and chat_url and api_key:
            e = self.discover(provider, model, chat_url, api_key)
        if not e:
            return Plan(int(env_cap or DEFAULT_OUT), DEFAULT_TIMEOUT, False, False, "default")
        if e.get("dead") and now < e["dead"]:
            return Plan(0, 0, True, True, e.get("src", "dead"))
        known = bool(e.get("max_out") or e.get("ctx") or e.get("tpm"))
        cap = self.effective(e, est_in)
        if env_cap:
            cap = min(int(env_cap), cap) if known else int(env_cap)
        expect = int(os.environ.get("ASK_EXPECT_OUT", "4000"))
        tps = e.get("tps") or DEFAULT_TPS
        timeout = int(min(MAX_TIMEOUT, max(DEFAULT_TIMEOUT, 30 + min(cap, expect) / tps)))
        return Plan(cap, timeout, known, False, e.get("src", "default"))

    # ---------------------------------------------------------------- learning
    def learn(self, provider: str, model: str, status: int, body_text: str, elapsed_ms: int, requested: int, est_in: int = 0) -> Optional[int]:
        """Feed one response back. Returns a corrected max_tokens worth ONE immediate retry, else None."""
        now = self.clock()
        if 200 <= status < 300:
            try:
                d = json.loads(body_text)
                comp = int((d.get("usage") or {}).get("completion_tokens") or 0)
            except (ValueError, AttributeError, TypeError):
                return None
            e = self.entry(provider, model) or {}
            kw = {"ok_max": max(int(e.get("ok_max", 0)), int(requested)), "n": int(e.get("n", 0)) + 1}
            if comp >= 64 and elapsed_ms >= 1000:
                tps = comp / (elapsed_ms / 1000.0)
                kw["tps"] = round(0.7 * e["tps"] + 0.3 * tps, 2) if e.get("tps") else round(tps, 2)
            self._update(provider, model, **kw)
            return None
        if status == 410:
            self._update(provider, model, dead=now + DEAD_TTL_S, src="eol", checked=now)
            return None
        lim = parse_limit(body_text) if status in (400, 413, 422, 429) else None
        if not lim:
            return None
        if lim[0] == "tpm":
            in_tokens = max(0, lim[2] - requested)
            self._update(provider, model, tpm=lim[1], checked=now)
            new = lim[1] - in_tokens - SAFETY
        elif lim[0] == "ctx":
            self._update(provider, model, ctx=lim[1], checked=now)
            new = lim[1] - est_in - SAFETY
        else:
            self._update(provider, model, max_out=lim[1], checked=now)
            new = lim[1]
        return new if MIN_OUT <= new < requested else None


def main(argv: Optional[list] = None) -> int:
    """CLI used by ask.sh. plan PROVIDER MODEL CHAT_URL EST_IN (key in env MODELCAPS_KEY) -> 'max_tokens timeout' | DEAD.
    learn PROVIDER MODEL STATUS REQUESTED ELAPSED_MS EST_IN (response on stdin) -> corrected max_tokens | '-'. Fail-open."""
    a = sys.argv[1:] if argv is None else argv
    try:
        c = Caps()
        if a[0] == "plan":
            p = c.plan(a[1], a[2], a[3], int(a[4]), os.environ.get("MODELCAPS_KEY", ""))
            print(p)
        elif a[0] == "learn":
            r = c.learn(a[1], a[2], int(a[3]), sys.stdin.read(), int(a[5]), int(a[4]), int(a[6]) if len(a) > 6 else 0)
            print(r if r else "-")
        else:
            return 2
    except Exception:
        print("%d %d" % (DEFAULT_OUT, DEFAULT_TIMEOUT) if a and a[0] == "plan" else "-")
    return 0


if __name__ == "__main__":
    sys.exit(main())
