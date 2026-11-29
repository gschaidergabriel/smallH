#!/usr/bin/env python3
"""golden.py - deterministic reference vectors from the Python implementation, consumed by the Rust port's tests.
usage: python tools/golden.py [--out golden]   (re-running must give byte-identical files: determinism is itself a gate)"""
import argparse, json, os, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np
from smallh.memory.embed import HashEncoder
from smallh.connector import caps as C

TEXTS = ["", " ", "a", "hello world", "Hello, World!", "the quick brown fox jumps over the lazy dog", "car automobile vehicle",
         "naive Bayes classifier", "Ünïcödé tëxt with ümlauts and ß", "日本語のテキスト と English mixed", "emoji 😀 test 🚀 here", "snake_case and CamelCase and kebab-case",
         "numbers 12345 and 3.14159 and 1e10", "tabs\tand\nnewlines\r\nhere", "repeat repeat repeat repeat", "A" * 300, "x y z " * 40,
         "API key = sk-test-123 should be just words", "path/to/some/file.py:42", "memory graph claims confidence decay forgetting protection",
         "Привет мир", "مرحبا بالعالم", "αβγ δέλτα", "co-operate re-enter e-mail", "O'Brien's dog doesn't bark", "UPPER lower MiXeD", "__init__ _private __dunder__",
         "short", "two words", "a b", "cafe\u0301 combining", "\u0939\u093f\u0928\u094d\u0926\u0940 devanagari", "\u0663\u0664 arabic-indic digits \u00b2 superscript \u2160 roman", "ǅ titlecase İstanbul ΑΣ final", "ab cd ef gh ij kl mn op qr st uv wx yz"]


def gold_hash():
    enc = HashEncoder()
    out = []
    for t in TEXTS:
        v = enc.encode(t)
        out.append({"text": t, "norm": round(float(np.linalg.norm(v)), 6), "vec": [float(x) for x in v.tolist()]})
    batch = enc.encode(TEXTS[:5])
    return {"dim": 384, "name": enc.name, "cases": out, "batch_shape": list(batch.shape)}


PARSE = ["Validation: Max tokens must not exceed 1048576, got 10000000",
         "This model's maximum context length is 8192 tokens. However, you requested 12000 tokens (3000 in the messages, 9000 in the completion).",
         "Request too large for model `x` in organization `o` on tokens per minute (TPM): Limit 8000, Requested 12345, please reduce",
         "max_tokens is too large: 10000000. This model supports at most 4096 completion tokens", "max_tokens must be <= 16,384",
         "Insufficient Balance", "", "context length is 131072", "max_completion_tokens must be less than or equal to 65536",
         "The maximum context window of 262,144 tokens", "Maximum tokens: up to 2048 output tokens", "rate limit", "Limit 8000 Requested 9000"]


class Fake:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append([method, "models" if url.endswith("/models") else "chat"])
        r = self.routes.get(("models" if url.endswith("/models") else "chat") + ":" + method, [0, "no route"])
        return int(r[0]), str(r[1])


def models(**kw):
    return [200, json.dumps({"data": [dict({"id": "m1"}, **kw), {"id": "other", "max_completion_tokens": 1}]})]


def run_scenario(sc):
    """sc: {"name","env","steps":[{op, ...}]} -> adds expected outputs. Fresh cache file per scenario."""
    os.environ.pop("ASK_MAX_TOKENS", None); os.environ.pop("ASK_EXPECT_OUT", None); os.environ.pop("MODELCAPS", None)
    for k, v in sc.get("env", {}).items():
        os.environ[k] = v
    tmp = Path(tempfile.mkdtemp()) / "caps.json"
    t = [1_000_000.0]
    fake = Fake({})
    c = C.Caps(path=tmp, transport=fake, clock=lambda: t[0])
    outs = []
    for st in sc["steps"]:
        op = st["op"]
        if op == "routes":
            fake.routes = {k: v for k, v in st["routes"].items()}
            fake.calls.clear(); outs.append(None)
        elif op == "advance":
            t[0] += st["seconds"]; outs.append(None)
        elif op == "plan":
            n0 = len(fake.calls)
            p = c.plan(st["provider"], st["model"], st.get("chat_url", "https://api.example.test/v1/chat/completions"), st.get("est_in", 0), st.get("key", "test-key"))
            outs.append({"max_tokens": p.max_tokens, "timeout": p.timeout, "known": p.known, "dead": p.dead, "src": p.src, "calls": len(fake.calls) - n0})
        elif op == "learn":
            r = c.learn(st["provider"], st["model"], st["status"], st["body"], st["elapsed_ms"], st["requested"], st.get("est_in", 0))
            outs.append({"retry": r})
        elif op == "entry":
            e = c.entry(st["provider"], st["model"]) or {}
            outs.append({k: e.get(k) for k in ("max_out", "ctx", "tpm", "src", "tps", "n", "ok_max", "dead", "retry_after", "checked")})
    for k in sc.get("env", {}):
        os.environ.pop(k, None)
    return dict(sc, expected=outs)


def scenarios():
    P = lambda m="m1", p="p", **k: dict(op="plan", provider=p, model=m, **k)
    L = lambda **k: dict(op="learn", provider="p", model="m1", **k)
    E = lambda: dict(op="entry", provider="p", model="m1")
    R = lambda **r: dict(op="routes", routes=r)
    S = []
    S.append({"name": "metadata_limits", "steps": [R(**{"models:GET": models(context_window=131072, max_completion_tokens=65536)}), P(est_in=1000), E(), P(est_in=1000)]})
    S.append({"name": "context_minus_input", "steps": [R(**{"models:GET": models(context_window=4096, max_completion_tokens=4096)}), P(est_in=1000), P(est_in=4090)]})
    S.append({"name": "probe_error_limit", "steps": [R(**{"models:GET": [404, "x"], "chat:POST": [400, '{"message":"Validation: Max tokens must not exceed 1048576, got 10000000"}']}), P(est_in=100), E()]})
    S.append({"name": "probe_accepted", "steps": [R(**{"models:GET": [404, ""], "chat:POST": [200, "{}"]}), P(est_in=100)]})
    S.append({"name": "probe_accepted_ctx", "steps": [R(**{"models:GET": models(context_window=200000), "chat:POST": [200, "{}"]}), P(est_in=1000)]})
    S.append({"name": "eol_dead_then_back", "steps": [R(**{"models:GET": [404, ""], "chat:POST": [410, '{"title":"Gone"}']}), P(est_in=10), P(est_in=10),
                                                         dict(op="advance", seconds=C.DEAD_TTL_S + 1), R(**{"models:GET": [404, ""], "chat:POST": [400, "Max tokens must not exceed 5000"]}), P(est_in=10)]})
    for st in (401, 402, 403, 429, 500, 0):
        S.append({"name": "transient_%d" % st, "steps": [R(**{"models:GET": [st, ""], "chat:POST": [st, "nope"]}), P(est_in=10), P(est_in=10), dict(op="advance", seconds=C.NEG_TTL_S + 1),
                                                           R(**{"models:GET": models(max_completion_tokens=7777), "chat:POST": [200, "{}"]}), P(est_in=10)]})
    S.append({"name": "ttl_rediscovery", "steps": [R(**{"models:GET": models(max_completion_tokens=1000)}), P(), P(), dict(op="advance", seconds=C.TTL_S + 1),
                                                    R(**{"models:GET": models(max_completion_tokens=2000)}), P()]})
    S.append({"name": "learn_limit_error", "steps": [R(**{"models:GET": models(max_completion_tokens=100000)}), P(), L(status=400, body="max_tokens must be <= 8192", elapsed_ms=300, requested=100000), P(), E()]})
    S.append({"name": "learn_ctx_error", "steps": [R(**{"models:GET": models(max_completion_tokens=100000)}), P(),
                                                    L(status=400, body="This model's maximum context length is 8192 tokens. However you requested 20000", elapsed_ms=300, requested=20000, est_in=3000), E()]})
    S.append({"name": "learn_tpm", "steps": [R(**{"models:GET": models(context_window=131072, max_completion_tokens=65536)}), P(est_in=2000),
                                              L(status=413, body="Request too large for model `m1` on tokens per minute (TPM): Limit 8000, Requested 67536", elapsed_ms=200, requested=65536, est_in=2000),
                                              P(est_in=2000), E()]})
    S.append({"name": "learn_no_retry", "steps": [R(**{"models:GET": models(max_completion_tokens=100)}), P(), L(status=400, body="max_tokens must be <= 5000", elapsed_ms=1, requested=100),
                                                   L(status=400, body="max_tokens must be <= 10", elapsed_ms=1, requested=100), L(status=500, body="boom", elapsed_ms=1, requested=100),
                                                   L(status=400, body="nothing parseable", elapsed_ms=1, requested=100)]})
    S.append({"name": "learn_410", "steps": [R(**{"models:GET": models(max_completion_tokens=100)}), P(), L(status=410, body='{"title":"Gone"}', elapsed_ms=5, requested=100), P()]})
    S.append({"name": "learn_speed_ema", "steps": [R(**{"models:GET": models(max_completion_tokens=100000)}), P(),
                                                    L(status=200, body=json.dumps({"usage": {"completion_tokens": 1000}}), elapsed_ms=10000, requested=5000), E(), P(),
                                                    L(status=200, body=json.dumps({"usage": {"completion_tokens": 500}}), elapsed_ms=10000, requested=5000), E(),
                                                    L(status=200, body=json.dumps({"usage": {"completion_tokens": 10}}), elapsed_ms=10000, requested=5000), E(),
                                                    L(status=200, body="not json", elapsed_ms=1, requested=1), P()]})
    S.append({"name": "env_clamp_known", "env": {"ASK_MAX_TOKENS": "20000"}, "steps": [R(**{"models:GET": models(max_completion_tokens=5000)}), P()]})
    S.append({"name": "env_lower_known", "env": {"ASK_MAX_TOKENS": "2000"}, "steps": [R(**{"models:GET": models(max_completion_tokens=5000)}), P()]})
    S.append({"name": "env_unknown", "env": {"ASK_MAX_TOKENS": "9000"}, "steps": [R(**{"models:GET": [500, ""], "chat:POST": [500, ""]}), P(m="m9", p="q")]})
    S.append({"name": "expect_out_timeout", "env": {"ASK_EXPECT_OUT": "60000"}, "steps": [R(**{"models:GET": models(max_completion_tokens=100000)}), P(),
                                                                                        L(status=200, body=json.dumps({"usage": {"completion_tokens": 2000}}), elapsed_ms=10000, requested=5000), P()]})
    S.append({"name": "kill_switch", "env": {"MODELCAPS": "off"}, "steps": [R(**{"models:GET": models(max_completion_tokens=5000)}), P()]})
    S.append({"name": "no_key_no_network", "steps": [R(**{"models:GET": models(max_completion_tokens=5000)}), P(key="")]})
    return S


def gold_caps():
    return {"parse_limit": [{"text": t, "expected": C.parse_limit(t)} for t in PARSE],
            "constants": {k: getattr(C, k) for k in ("DEFAULT_OUT", "DEFAULT_TIMEOUT", "MAX_TIMEOUT", "SAFETY", "MIN_OUT", "TTL_S", "NEG_TTL_S", "DEAD_TTL_S", "NOTFOUND_TTL_S", "PROBE_TOKENS", "ACCEPT_FALLBACK", "DEFAULT_TPS")},
            "scenarios": [run_scenario(s) for s in scenarios()]}


# ---------------------------------------------------------------- connector: keys
def _inf(x):
    return "inf" if x == float("inf") else round(x, 6)


def run_keys_scenario(sc):
    from smallh.connector.keys import KeyPool
    t = [1000.0]
    pool = KeyPool.from_spec("p", sc["spec"], environ=sc["environ"], clock=lambda: t[0])
    held = {}
    outs = []
    for st in sc["steps"]:
        op = st["op"]
        if op == "acquire":
            k = pool.acquire()
            if k is not None:
                held[k.name] = k
            outs.append(k.name if k else None)
        elif op == "release":
            pool.release(held[st["name"]], st["status"], st.get("retry_after"))
            outs.append(None)
        elif op == "advance":
            t[0] += st["seconds"]; outs.append(None)
        elif op == "wait_time":
            outs.append(_inf(pool.wait_time()))
        elif op == "status":
            outs.append([dict(x, cooldown_left=round(x["cooldown_left"], 6)) for x in pool.status()])
    return dict(sc, expected=outs, missing=pool.missing, ids=[x["id"] for x in pool.status()])


def keys_scenarios():
    env3 = {"K_A": "secret-a", "K_B": "secret-b", "K_C": "secret-c", "UNRELATED": "x"}
    A = lambda: {"op": "acquire"}
    R = lambda n, s, ra=None: {"op": "release", "name": n, "status": s, "retry_after": ra}
    W = {"op": "wait_time"}
    ST = {"op": "status"}
    ADV = lambda s: {"op": "advance", "seconds": s}
    sp = {"env": ["K_C", "K_A", "K_B"]}
    S = []
    S.append({"name": "rotation_lru", "spec": sp, "environ": env3, "steps": [A(), A(), A(), A(), W, R("K_A", 200), ADV(5), R("K_B", 200), ADV(5), A(), A(), ST]})
    S.append({"name": "429_exponential_and_clamp", "spec": sp, "environ": env3, "steps": [A(), R("K_A", 429), ST, W, ADV(1), A(), ADV(2), A(), R("K_A", 429), ST, ADV(100), A(), R("K_A", 429, 50.0), ST, R("K_B", 429, 9999.0), ST]})
    S.append({"name": "429_many_in_a_row", "spec": {"env": ["K_A"]}, "environ": env3, "steps": sum([[A(), R("K_A", 429), ADV(400)] for _ in range(10)], []) + [ST]})
    S.append({"name": "auth_kills_key", "spec": sp, "environ": env3, "steps": [A(), R("K_A", 401), A(), R("K_B", 403), A(), W, R("K_C", 401), W, ST, A()]})
    S.append({"name": "5xx_and_network_backoff", "spec": {"env": ["K_A"]}, "environ": env3, "steps": sum([[A(), R("K_A", 503 if i % 2 else 0), ST, ADV(100)] for i in range(6)], [])})
    S.append({"name": "other_4xx_no_cooldown", "spec": {"env": ["K_A"]}, "environ": env3, "steps": [A(), R("K_A", 400), ST, A(), R("K_A", 302), ST, A(), R("K_A", 404), A(), W]})
    S.append({"name": "success_clears_cooldown", "spec": {"env": ["K_A"]}, "environ": env3, "steps": [A(), R("K_A", 429), ST, ADV(3), A(), R("K_A", 200), ST, A(), R("K_A", 500), A(), W]})
    S.append({"name": "double_release_floor", "spec": {"env": ["K_A"]}, "environ": env3, "steps": [A(), R("K_A", 200), R("K_A", 200), ST, A(), A()]})
    S.append({"name": "all_cooling_wait_min", "spec": sp, "environ": env3, "steps": [A(), A(), A(), R("K_A", 429), R("K_B", 500), R("K_C", 429, 40.0), W, ADV(3), W, ADV(100), W]})
    S.append({"name": "no_keys", "spec": {"env": ["NOPE"]}, "environ": env3, "steps": [A(), W, ST]})
    S.append({"name": "glob_and_dedupe", "spec": {"env": ["K_A"], "env_glob": ["K_*", "UNREL*"]}, "environ": env3, "steps": [ST, A(), A(), A(), A()]})
    S.append({"name": "empty_and_missing_values", "spec": {"env": ["K_A", "EMPTY", "ABSENT"]}, "environ": dict(env3, EMPTY=""), "steps": [ST]})
    return S


DOTENV = """# comment
K_ONE=one-val
export K_TWO = 'two-val'
  K_THREE="three-val"
K_FOUR=
K_NOEQ
K_QUOTE_MISMATCH="abc'
export  K_EXP = spaced value 
=nameless
K_EQ=a=b=c
K_SHORTQ="
"""


def gold_keys():
    from smallh.connector.keys import KeyPool
    out = {"scenarios": [run_keys_scenario(s) for s in keys_scenarios()], "dotenv": DOTENV}
    cases = []
    allnames = ["K_ONE", "K_TWO", "K_THREE", "K_FOUR", "K_NOEQ", "K_QUOTE_MISMATCH", "K_EXP", "K_EQ", "K_SHORTQ", "K_ENV_ONLY", "K_BOTH"]
    import tempfile
    d = Path(tempfile.mkdtemp()) / ".env"
    d.write_text(DOTENV + "K_BOTH=from-file\n", encoding="utf-8")
    for env in ({"K_ENV_ONLY": "e1", "K_BOTH": "from-env", "K_FOUR": "env-wins-over-empty-file"}, {"K_ENV_ONLY": "e1", "K_FOUR": ""}):
        for spec in ({"env": allnames, "file": str(d)}, {"env_glob": ["K_*"], "file": str(d)}, {"env": ["K_ONE", "NOPE"], "file": str(d) + ".absent"}):
            pool = KeyPool.from_spec("prov", spec, environ=env)
            cases.append({"env": env, "spec": dict(spec, file=("@FILE@" if spec.get("file") == str(d) else "@ABSENT@")) if "file" in spec else spec, "file_present": spec.get("file") == str(d),
                          "ids": [x["id"] for x in pool.status()], "fingerprints": [x["fingerprint"] for x in pool.status()], "missing": pool.missing})
    out["from_spec"] = cases
    return out


# ---------------------------------------------------------------- connector: providers
def gold_providers():
    from smallh.connector import providers as P
    M1 = [{"role": "user", "content": "hi"}]
    M2 = [{"role": "system", "content": "be brief"}, {"role": "user", "content": "q1"}, {"role": "assistant", "content": "a1"}, {"role": "user", "content": "q2"}, {"role": "tool", "content": "dropped?"}]
    M3 = [{"role": "system", "content": "s1"}, {"role": "system", "content": "s2"}, {"role": "user", "content": "ünï 日本"}]
    PARAMS = [{}, {"max_tokens": 100}, {"max_tokens": 100, "temperature": 0.2, "top_p": 0.9, "stop": ["x", "y"], "seed": 7}, {"temperature": None, "stop": "END", "seed": 0, "max_tokens": None}, {"unknown": 1, "temperature": 0}]
    builds = []
    for name, ad in P.ADAPTERS.items():
        for base in ("https://api.example.test", "https://api.example.test/", "https://api.example.test/v1", "https://api.example.test/v1/"):
            for msgs in (M1, M2, M3, []):
                for prm in PARAMS:
                    r = ad.build(base, "model-x", msgs, prm, "SECRET-TOKEN")
                    builds.append({"adapter": name, "base_url": base, "model": "model-x", "messages": msgs, "params": prm, "secret": "SECRET-TOKEN",
                                   "expected": {"url": r.url, "method": r.method, "headers": r.headers, "body": json.loads(r.body.decode())}})
    ok = lambda o: json.dumps(o)
    parses = []
    def add(name, status, headers, body):
        ad = P.ADAPTERS[name]
        b = body.encode() if isinstance(body, str) else body
        try:
            r = ad.parse(status, headers, b)
            exp = {"ok": {"text": r.text, "model": r.model, "usage": r.usage, "finish_reason": r.finish_reason, "status": r.status}}
        except P.ProviderError as e:
            exp = {"err": {"kind": e.kind, "status": e.status, "retry_after": e.retry_after}}
        parses.append({"adapter": name, "status": status, "headers": headers, "body": body if isinstance(body, str) else body.decode(), "expected": exp})
    oa = lambda **k: ok(dict({"model": "m", "choices": [{"message": {"content": "hello"}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}}, **k))
    add("openai", 200, {}, oa())
    add("openai", 200, {}, oa(choices=[{"message": {"content": [{"type": "text", "text": "a"}, {"type": "image", "text": "no"}, {"type": "text", "text": "b"}, {"type": "text"}]}}]))
    add("openai", 200, {}, oa(choices=[{"message": {"content": None}}]))
    add("openai", 200, {}, oa(choices=[{"message": {}}]))
    add("openai", 200, {}, oa(choices=[{"message": {"content": 42}}]))
    add("openai", 200, {}, oa(choices=[]))
    add("openai", 200, {}, oa(choices=[{}]))
    add("openai", 200, {}, ok({"choices": [{"message": {"content": "x"}}]}))
    add("openai", 200, {}, ok({"choices": [{"message": {"content": "x"}}], "usage": {"prompt_tokens": None, "completion_tokens": 2.9, "total_tokens": "5"}}))
    add("openai", 200, {}, "not json")
    add("openai", 200, {}, "[]")
    add("openai", 200, {}, ok({"choices": "nope"}))
    for st in (400, 401, 403, 404, 429, 500, 502, 503, 0, 302, 100):
        add("openai", st, {}, "{}")
    add("openai", 429, {"Retry-After": "7.5"}, "{}")
    add("openai", 429, {"retry-after": "12"}, "{}")
    add("openai", 503, {"RETRY-AFTER": "abc"}, "{}")
    add("openai", 429, {"X-Other": "1", "Retry-After": "3"}, "{}")
    add("openai", 201, {}, oa())
    add("anthropic", 200, {}, ok({"model": "claude-x", "content": [{"type": "text", "text": "A"}, {"type": "tool_use", "text": "no"}, {"type": "text", "text": "B"}], "usage": {"input_tokens": 5, "output_tokens": 6}, "stop_reason": "end_turn"}))
    add("anthropic", 200, {}, ok({"model": "claude-x", "content": [], "usage": {}}))
    add("anthropic", 200, {}, ok({"content": [], "usage": {}}))
    add("anthropic", 200, {}, ok({"model": "c", "usage": {}}))
    add("anthropic", 200, {}, ok({"model": "c", "content": []}))
    add("anthropic", 200, {}, "{bad")
    add("anthropic", 529, {"retry-after": "2"}, "{}")
    add("anthropic", 401, {}, "{}")
    add("gemini", 200, {}, ok({"candidates": [{"content": {"parts": [{"text": "G1"}, {"text": "G2"}, {}]}, "finishReason": "STOP"}], "modelVersion": "gem-1", "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 2, "totalTokenCount": 3}}))
    add("gemini", 200, {}, ok({"candidates": [{}]}))
    add("gemini", 200, {}, ok({"candidates": []}))
    add("gemini", 200, {}, ok({}))
    add("gemini", 200, {}, "oops")
    add("gemini", 429, {"Retry-After": "1"}, "{}")
    add("gemini", 400, {}, "{}")
    return {"builds": builds, "parses": parses}


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--out", default="golden"); a = ap.parse_args()
    out = Path(a.out); out.mkdir(exist_ok=True)
    for name, data in (("hash", gold_hash()), ("caps", gold_caps()), ("keys", gold_keys()), ("providers", gold_providers())):
        (out / (name + ".json")).write_text(json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
        print(name, (out / (name + ".json")).stat().st_size, "bytes")


if __name__ == "__main__":
    main()
