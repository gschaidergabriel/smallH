"""Regression tests for connector robustness blind spots (empty replies, timeouts, total budget, error bodies, truncation)."""
from __future__ import annotations

import json
import socket

import pytest

from smallh.connector.pool import AllFailed, Connector


def _reply(text: str, finish: str = "stop", model: str = "m") -> bytes:
    return json.dumps({"model": model, "choices": [{"message": {"content": text}, "finish_reason": finish}],
                       "usage": {"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12}}).encode()


def _conn(transport, total_timeout=0, clock=None, keys=("K1", "K2", "K3")):
    cfg = {"defaults": {"mode": "failover", "timeout": 10, "total_timeout": total_timeout},
           "providers": [{"name": "p", "kind": "openai", "base_url": "http://x", "keys": {"env": list(keys)},
                          "models": [{"id": "m-a", "weight": 2.0}, {"id": "m-b", "weight": 1.0}]}]}
    kw = {"clock": clock} if clock else {}
    return Connector(cfg, environ={k: f"secret-{k}" for k in keys}, transport=transport, sleep=lambda s: None, **kw)


def _model(req) -> str:
    return json.loads(req.body)["model"]


MSG = [{"role": "user", "content": "hi"}]


def test_empty_reply_is_failure_and_falls_through_to_next_model():
    calls = []

    def t(req, timeout):
        calls.append(_model(req))
        return 200, {}, _reply("" if _model(req) == "m-a" else "real answer")

    res = _conn(t).complete(MSG)
    assert res.reply.text == "real answer" and res.model == "m-b"
    assert [a.kind for a in res.attempts] == ["empty", "success"]
    assert calls.count("m-a") == 1  # other keys are not wasted on a model that answers empty


def test_timeout_is_classified_and_skips_remaining_keys_of_that_model():
    def t(req, timeout):
        if _model(req) == "m-a":
            raise TimeoutError("read timed out")
        return 200, {}, _reply("ok")

    res = _conn(t).complete(MSG)
    assert [(a.model, a.kind) for a in res.attempts] == [("m-a", "timeout"), ("m-b", "success")]


def test_dns_failure_is_distinguished_from_generic_network_error():
    def t(req, timeout):
        raise socket.gaierror("name not known")

    with pytest.raises(AllFailed) as e:
        _conn(t).complete(MSG)
    assert {a.kind for a in e.value.attempts} == {"dns"}


def test_total_budget_stops_failover_instead_of_burning_timeout_per_key():
    now = [0.0]

    def t(req, timeout):
        now[0] += 600  # every attempt "hangs" for 600 s then drops the connection
        raise ConnectionResetError("reset")

    with pytest.raises(AllFailed) as e:
        _conn(t, total_timeout=1000, clock=lambda: now[0]).complete(MSG)
    assert len(e.value.attempts) == 2  # without the budget it tries every key of every model


def test_error_body_is_kept_for_diagnosis_but_secrets_are_scrubbed():
    def t(req, timeout):
        return 400, {}, b'{"error": "max_tokens must be <= 8192, got 99999", "echo": "Bearer sk-abcdefghijklmnopqrstuvwx"}'

    with pytest.raises(AllFailed) as e:
        _conn(t).complete(MSG, model="m-a")
    body = e.value.attempts[0].body
    assert "max_tokens must be <= 8192" in body and "sk-abcdefghijklmnopqrstuvwx" not in body


def test_complete_full_continues_a_reply_cut_by_the_token_limit():
    seen = []

    def t(req, timeout):
        seen.append(json.loads(req.body)["messages"])
        return 200, {}, _reply("first part, " if len(seen) == 1 else "second part", "length" if len(seen) == 1 else "stop")

    res = _conn(t).complete_full(MSG)
    assert res.reply.text == "first part, second part" and res.reply.finish_reason == "stop"
    assert seen[1][-2] == {"role": "assistant", "content": "first part, "}  # continuation carries the partial text
