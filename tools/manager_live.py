#!/usr/bin/env python3
"""Live check: the agent Manager against the real smallH Connector (NVIDIA free pool).

Keys are read from ~/.last-resort/keys.env into this process only; nothing secret is printed.
Usage: python3 tools/manager_live.py [workdir]
"""
import os
import re
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smallh.agents.einbetten import Einbetter  # noqa: E402
from smallh.agents.manager import Manager  # noqa: E402
from smallh.connector.pool import Connector  # noqa: E402

MODEL = os.environ.get("LIVE_MODEL", "nvidia/nemotron-3.5-bolt-e4b")
TASKS = [  # (task, word the answer must contain)
    ("Explain in two sentences why a SQL index speeds up a lookup.", "index"),
    ("Give three concrete SEO improvements for a landing page as a numbered list.", "1"),
    ("What is the difference between a mutex and a semaphore? Max 3 sentences.", "mutex"),
    ("Name two risks of storing API keys in a git repository and one mitigation.", "git"),
    ("Review this Python line for bugs: def f(x=[]): x.append(1); return x", "default"),
    ("Write a one-paragraph incident summary template for a production outage.", "incident"),
    ("Explain a Beta prior for a success rate in Bayesian updating, in 3 sentences.", "beta"),
    ("List 3 test cases for a function that parses ISO 8601 dates.", "date"),
    ("Suggest 3 headlines for the pricing page of a developer tool.", "1"),
    ("Explain DNS caching and the TTL value in two sentences.", "ttl"),
]


def keys() -> dict[str, str]:
    out = {}
    for line in (Path.home() / ".last-resort" / "keys.env").read_text().splitlines():
        m = re.match(r"(NVIDIA\d*_API_KEY)=(.+)$", line.strip())
        if m:
            out[m.group(1)] = m.group(2).strip().strip("\"'")
    return out


def main() -> int:
    env = keys()
    config = {"defaults": {"mode": "failover", "timeout": 90, "wait_for_key_s": 20, "total_timeout": 120},
              "providers": [{"name": "nvidia", "kind": "openai", "base_url": "https://integrate.api.nvidia.com/v1",
                             "keys": {"env": sorted(env)},
                             "models": [{"id": MODEL, "tags": [], "weight": 1.0, "max_concurrency": 0, "params": {}}]}]}
    conn = Connector(config, environ=env)
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="manager-live-"))
    mgr = Manager(root, modelle=[MODEL], einbetten=Einbetter(env).anfrage)
    t0 = time.monotonic()
    for runde in (1, 2):
        before = mgr.status()["agenten"]
        res = mgr.laufen(conn, [(t, "allgemein") for t, _ in TASKS], max_versuche=2,
                         pruefer=None)
        checks = [(r.ok and w in r.text.lower()) for r, (_, w) in zip(res, TASKS)]
        print(f"round {runde}: ok={sum(r.ok for r in res)}/10 content_ok={sum(checks)}/10 "
              f"agents {before}->{mgr.status()['agenten']} secs={time.monotonic() - t0:.1f}")
        for r, (t, _) in zip(res, TASKS):
            print(f"  {r.agent_id[:8]} ok={r.ok} tries={r.versuche} {r.sekunden:5.1f}s {t[:44]!r} -> {r.text[:50]!r}")
    print("status:", mgr.status(), "| root:", root)
    return 0


if __name__ == "__main__":
    sys.exit(main())
