"""Tests for the dynamic cap learner (smallh.connector.caps): discovery, planning, learning, expiry, persistence, secrecy."""
import json
import os
import stat

import pytest

from smallh.connector import caps as C

CHAT = "https://api.example.test/v1/chat/completions"
KEY = "test-key-SECRET-123"


class Fake:
    """scripted transport: routes[(method, path-suffix)] -> (status, text) or list of them (consumed in order)."""

    def __init__(self, routes=None):
        self.routes = routes or {}
        self.calls = []

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url, headers, body))
        key = (method, "models" if url.endswith("/models") else "chat")
        r = self.routes.get(key, (0, "no route"))
        if isinstance(r, list):
            r = r.pop(0) if len(r) > 1 else r[0]
        return r


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def models(**kw):
    return (200, json.dumps({"data": [dict({"id": "m1"}, **kw), {"id": "other", "max_completion_tokens": 1}]}))


@pytest.fixture
def mk(tmp_path):
    def make(fake, clock=None):
        return C.Caps(path=tmp_path / "caps.json", transport=fake, clock=clock or Clock())
    return make


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ("ASK_MAX_TOKENS", "ASK_EXPECT_OUT", "MODELCAPS", "MODELCAPS_DB", "SMALLH_DATA"):
        monkeypatch.delenv(k, raising=False)


# ------------------------------------------------------------------ parse_limit (real provider wording measured 2026-11-30 + common forms)
@pytest.mark.parametrize("text,expected", [
    ("Validation: Max tokens must not exceed 1048576, got 10000000", ("out", 1048576)),
    ("This model's maximum context length is 8192 tokens. However, you requested 12000 tokens (3000 in the messages, 9000 in the completion).", ("ctx", 8192)),
    ("Request too large for model `x` in organization `o` on tokens per minute (TPM): Limit 8000, Requested 12345, please reduce", ("tpm", 8000, 12345)),
    ("max_tokens is too large: 10000000. This model supports at most 4096 completion tokens", ("out", 4096)),
    ("max_tokens must be <= 16,384", ("out", 16384)),
    ("Insufficient Balance", None),
    ("", None),
])
def test_parse_limit(text, expected):
    assert C.parse_limit(text) == expected


# ------------------------------------------------------------------ discovery
def test_metadata_gives_limits_without_probe(mk):
    f = Fake({("GET", "models"): models(context_window=131072, max_completion_tokens=65536)})
    c = mk(f)
    p = c.plan("groq", "m1", CHAT, 1000, KEY)
    assert (p.max_tokens, p.known, p.src) == (65536, True, "metadata")
    assert [m for m, *_ in f.calls] == ["GET"]  # no probe needed


def test_effective_cap_is_context_minus_input(mk):
    f = Fake({("GET", "models"): models(context_window=4096, max_completion_tokens=4096)})
    p = mk(f).plan("groq", "m1", CHAT, 1000, KEY)
    assert p.max_tokens == 4096 - 1000 - C.SAFETY


def test_cap_floor(mk):
    f = Fake({("GET", "models"): models(context_window=4096, max_completion_tokens=4096)})
    assert mk(f).plan("groq", "m1", CHAT, 4090, KEY).max_tokens == C.MIN_OUT


def test_probe_reads_limit_from_error(mk):
    f = Fake({("GET", "models"): (404, "x"), ("POST", "chat"): (400, '{"message":"Validation: Max tokens must not exceed 1048576, got 10000000"}')})
    p = mk(f).plan("nvidia", "m1", CHAT, 100, KEY)
    assert (p.max_tokens, p.src) == (1048576, "probe")
    post = [c for c in f.calls if c[0] == "POST"][0]
    assert json.loads(post[3])["max_tokens"] == C.PROBE_TOKENS


def test_probe_accepted_falls_back(mk):
    f = Fake({("GET", "models"): (404, ""), ("POST", "chat"): (200, "{}")})
    p = mk(f).plan("x", "m1", CHAT, 100, KEY)
    assert (p.max_tokens, p.src) == (C.ACCEPT_FALLBACK, "probe-accepted")


def test_probe_accepted_uses_context_when_known(mk):
    f = Fake({("GET", "models"): models(context_window=200000), ("POST", "chat"): (200, "{}")})
    assert mk(f).plan("x", "m1", CHAT, 1000, KEY).max_tokens == 200000 - 1000 - C.SAFETY


def test_eol_410_marks_dead_and_stays_dead(mk):
    clock = Clock()
    f = Fake({("GET", "models"): (404, ""), ("POST", "chat"): (410, '{"title":"Gone"}')})
    c = mk(f, clock)
    p = c.plan("nvidia", "m1", CHAT, 10, KEY)
    assert p.dead and str(p) == "DEAD"
    n = len(f.calls)
    assert c.plan("nvidia", "m1", CHAT, 10, KEY).dead and len(f.calls) == n  # cached, no new request
    clock.t += C.DEAD_TTL_S + 1
    f.routes[("POST", "chat")] = (400, "Max tokens must not exceed 5000")
    p2 = c.plan("nvidia", "m1", CHAT, 10, KEY)  # model came back: re-discovered
    assert not p2.dead and p2.max_tokens == 5000


@pytest.mark.parametrize("status", [401, 402, 403, 429, 500, 0])
def test_transient_failures_are_not_cached_as_facts(mk, status):
    clock = Clock()
    f = Fake({("GET", "models"): (status, ""), ("POST", "chat"): (status, "nope")})
    c = mk(f, clock)
    p = c.plan("x", "m1", CHAT, 10, KEY)
    assert (p.max_tokens, p.known, p.dead) == (C.DEFAULT_OUT, False, False)
    n = len(f.calls)
    c.plan("x", "m1", CHAT, 10, KEY)
    assert len(f.calls) == n  # negative cache: no hammering within NEG_TTL_S
    clock.t += C.NEG_TTL_S + 1
    f.routes = {("GET", "models"): models(max_completion_tokens=777), ("POST", "chat"): (200, "{}")}
    assert c.plan("x", "m1", CHAT, 10, KEY).max_tokens == 777


# ------------------------------------------------------------------ re-adjusting
def test_known_model_is_not_rediscovered_until_ttl(mk):
    clock = Clock()
    f = Fake({("GET", "models"): models(max_completion_tokens=1000)})
    c = mk(f, clock)
    c.plan("p", "m1", CHAT, 0, KEY)
    c.plan("p", "m1", CHAT, 0, KEY)
    assert len(f.calls) == 1
    clock.t += C.TTL_S + 1
    f.routes[("GET", "models")] = models(max_completion_tokens=2000)
    assert c.plan("p", "m1", CHAT, 0, KEY).max_tokens == 2000  # provider raised the limit: noticed


def test_new_model_triggers_discovery_separately(mk):
    f = Fake({("GET", "models"): models(max_completion_tokens=1000)})
    c = mk(f)
    c.plan("p", "m1", CHAT, 0, KEY)
    f.routes[("GET", "models")] = (200, json.dumps({"data": [{"id": "m2", "max_completion_tokens": 50000}]}))
    assert c.plan("p", "m2", CHAT, 0, KEY).max_tokens == 50000
    assert c.plan("p", "m1", CHAT, 0, KEY).max_tokens == 1000


def test_learn_limit_error_lowers_cap_and_returns_retry(mk):
    c = mk(Fake({("GET", "models"): models(max_completion_tokens=100000)}))
    assert c.plan("p", "m1", CHAT, 0, KEY).max_tokens == 100000
    retry = c.learn("p", "m1", 400, "max_tokens must be <= 8192", 300, 100000)
    assert retry == 8192
    assert c.plan("p", "m1").max_tokens == 8192


def test_learn_context_error_uses_input_estimate(mk):
    c = mk(Fake({("GET", "models"): models(max_completion_tokens=100000)}))
    c.plan("p", "m1", CHAT, 0, KEY)
    retry = c.learn("p", "m1", 400, "This model's maximum context length is 8192 tokens. However you requested 20000", 300, 20000, est_in=3000)
    assert retry == 8192 - 3000 - C.SAFETY
    assert c.entry("p", "m1")["ctx"] == 8192


def test_learn_tpm_message_caps_future_requests(mk):
    c = mk(Fake({("GET", "models"): models(context_window=131072, max_completion_tokens=65536)}))
    c.plan("groq", "m1", CHAT, 2000, KEY)
    msg = "Request too large for model `m1` on tokens per minute (TPM): Limit 8000, Requested 67536"
    retry = c.learn("groq", "m1", 413, msg, 200, 65536, est_in=2000)
    assert retry == 8000 - 2000 - C.SAFETY
    assert c.plan("groq", "m1", CHAT, 2000, KEY).max_tokens == 8000 - 2000 - C.SAFETY


def test_learn_no_retry_when_not_smaller_or_too_small(mk):
    c = mk(Fake({("GET", "models"): models(max_completion_tokens=100)}))
    c.plan("p", "m1", CHAT, 0, KEY)
    assert c.learn("p", "m1", 400, "max_tokens must be <= 5000", 1, 100) is None  # larger than requested
    assert c.learn("p", "m1", 400, "max_tokens must be <= 10", 1, 100) is None  # below MIN_OUT: cannot fit
    assert c.learn("p", "m1", 500, "boom", 1, 100) is None
    assert c.learn("p", "m1", 400, "nothing parseable", 1, 100) is None


def test_learn_410_marks_dead(mk):
    c = mk(Fake({("GET", "models"): models(max_completion_tokens=100)}))
    c.plan("p", "m1", CHAT, 0, KEY)
    c.learn("p", "m1", 410, '{"title":"Gone"}', 5, 100)
    assert c.plan("p", "m1").dead


def test_learn_success_tracks_speed_ema(mk):
    c = mk(Fake({("GET", "models"): models(max_completion_tokens=100000)}))
    c.plan("p", "m1", CHAT, 0, KEY)
    body = json.dumps({"usage": {"completion_tokens": 1000}})
    c.learn("p", "m1", 200, body, 10_000, 5000)  # 100 tok/s
    assert c.entry("p", "m1")["tps"] == 100.0
    c.learn("p", "m1", 200, json.dumps({"usage": {"completion_tokens": 500}}), 10_000, 5000)  # 50 tok/s
    assert c.entry("p", "m1")["tps"] == pytest.approx(0.7 * 100 + 0.3 * 50)
    assert c.entry("p", "m1")["n"] == 2 and c.entry("p", "m1")["ok_max"] == 5000
    c.learn("p", "m1", 200, json.dumps({"usage": {"completion_tokens": 10}}), 10_000, 5000)  # too few tokens: no speed update
    assert c.entry("p", "m1")["tps"] == pytest.approx(85.0)
    assert c.learn("p", "m1", 200, "not json", 1, 1) is None


# ------------------------------------------------------------------ plan details
def test_timeout_scales_with_speed_and_expected_output(mk, monkeypatch):
    c = mk(Fake({("GET", "models"): models(max_completion_tokens=100000)}))
    assert c.plan("p", "m1", CHAT, 0, KEY).timeout == 30 + 4000 // 30  # default tps 30, expect 4000
    c.learn("p", "m1", 200, json.dumps({"usage": {"completion_tokens": 2000}}), 10_000, 5000)  # 200 tok/s
    assert c.plan("p", "m1").timeout == 60  # floor
    monkeypatch.setenv("ASK_EXPECT_OUT", "60000")
    assert c.plan("p", "m1").timeout == 330
    monkeypatch.setenv("ASK_EXPECT_OUT", "10000000")
    assert c.plan("p", "m1").timeout == 530  # min(cap 100000, expect 1e7) / 200 tok/s + 30


def test_env_override_is_clamped_to_known_limit_but_wins_for_unknown(mk, monkeypatch):
    c = mk(Fake({("GET", "models"): models(max_completion_tokens=5000)}))
    monkeypatch.setenv("ASK_MAX_TOKENS", "20000")
    assert c.plan("p", "m1", CHAT, 0, KEY).max_tokens == 5000
    monkeypatch.setenv("ASK_MAX_TOKENS", "2000")
    assert c.plan("p", "m1", CHAT, 0, KEY).max_tokens == 2000
    c2 = mk(Fake({("GET", "models"): (500, ""), ("POST", "chat"): (500, "")}))
    monkeypatch.setenv("ASK_MAX_TOKENS", "9000")
    assert c2.plan("q", "m9", CHAT, 0, KEY).max_tokens == 9000


def test_kill_switch(mk, monkeypatch):
    f = Fake()
    monkeypatch.setenv("MODELCAPS", "off")
    p = mk(f).plan("p", "m1", CHAT, 0, KEY)
    assert (p.max_tokens, p.src) == (C.DEFAULT_OUT, "off") and f.calls == []


def test_plan_without_key_never_calls_network(mk):
    f = Fake()
    p = mk(f).plan("p", "m1", CHAT, 0, "")
    assert (p.max_tokens, p.known) == (C.DEFAULT_OUT, False) and f.calls == []


# ------------------------------------------------------------------ persistence, robustness, secrecy
def test_persistence_between_instances_and_file_mode(tmp_path):
    f = Fake({("GET", "models"): models(max_completion_tokens=1234)})
    C.Caps(path=tmp_path / "c.json", transport=f).plan("p", "m1", CHAT, 0, KEY)
    f2 = Fake()
    assert C.Caps(path=tmp_path / "c.json", transport=f2).plan("p", "m1", CHAT, 0, KEY).max_tokens == 1234 and f2.calls == []
    assert stat.S_IMODE(os.stat(tmp_path / "c.json").st_mode) == 0o600


def test_corrupt_cache_is_treated_as_empty(tmp_path):
    (tmp_path / "c.json").write_text("{not json")
    f = Fake({("GET", "models"): models(max_completion_tokens=4242)})
    assert C.Caps(path=tmp_path / "c.json", transport=f).plan("p", "m1", CHAT, 0, KEY).max_tokens == 4242


def test_unwritable_cache_is_fail_open(tmp_path):
    f = Fake({("GET", "models"): models(max_completion_tokens=4242)})
    c = C.Caps(path=tmp_path / "file" / "sub" / "c.json", transport=f)
    (tmp_path / "file").write_text("x")  # parent is a file: mkdir fails
    assert c.plan("p", "m1", CHAT, 0, KEY).max_tokens in (4242, C.DEFAULT_OUT)


def test_key_is_sent_only_as_bearer_and_never_stored(tmp_path):
    f = Fake({("GET", "models"): models(max_completion_tokens=10), ("POST", "chat"): (400, "Max tokens must not exceed 10")})
    c = C.Caps(path=tmp_path / "c.json", transport=f)
    p = c.plan("p", "m1", CHAT, 0, KEY)
    for _, url, hdr, body in f.calls:
        assert KEY not in url and (body is None or KEY.encode() not in body)
        assert hdr["Authorization"] == "Bearer " + KEY
    assert KEY not in (tmp_path / "c.json").read_text() and KEY not in repr(p) and KEY not in str(p)


def test_default_path_follows_env(monkeypatch, tmp_path):
    monkeypatch.setenv("SMALLH_DATA", str(tmp_path))
    assert C.default_path() == tmp_path / "modelcaps.json"
    monkeypatch.setenv("MODELCAPS_DB", str(tmp_path / "x.json"))
    assert C.default_path() == tmp_path / "x.json"


# ------------------------------------------------------------------ CLI as used by ask.sh
def test_cli_learn_and_plan_cached(tmp_path, monkeypatch, capsys):
    import io
    monkeypatch.setenv("MODELCAPS_DB", str(tmp_path / "c.json"))
    c = C.Caps(path=tmp_path / "c.json", transport=Fake({("GET", "models"): models(max_completion_tokens=50000)}))
    c.plan("p", "m1", CHAT, 0, KEY)
    assert C.main(["plan", "p", "m1", CHAT, "100"]) == 0
    assert capsys.readouterr().out.split() == ["50000", "163"]  # 30 + 4000/30
    monkeypatch.setattr("sys.stdin", io.StringIO("max_tokens must be <= 9000"))
    assert C.main(["learn", "p", "m1", "400", "50000", "100", "100"]) == 0
    assert capsys.readouterr().out.strip() == "9000"
    monkeypatch.setattr("sys.stdin", io.StringIO("whatever"))
    C.main(["learn", "p", "m1", "500", "9000", "100", "100"])
    assert capsys.readouterr().out.strip() == "-"


def test_cli_fail_open_prints_defaults(monkeypatch, capsys):
    monkeypatch.setattr(C, "Caps", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert C.main(["plan", "p", "m", "u", "0"]) == 0
    assert capsys.readouterr().out.strip() == "3000 60"
