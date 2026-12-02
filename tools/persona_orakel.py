#!/usr/bin/env python3
"""Oracle for persona choice on general software questions: hit / abstain / wrong per split.
Usage: persona_orakel.py SPLIT|all [--dicht] [-v]
--dicht fuses query embeddings (needs persona vectors, see persona_embed.py). Labels: `ok` written before the
new personas existed, plus the optional third field added for them; a hit is a top-1 in either.
Sets dev/holdout/frisch/final were seen while tuning; `neu` was written before the lexicon and embeddings."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from smallh.agents import wahl  # noqa: E402
from smallh.agents.einbetten import Einbetter  # noqa: E402
from tools.manager_live import keys  # noqa: E402


def main() -> None:
    cases = json.loads((ROOT / "tests" / "data" / "persona_allgemein.json").read_text())
    namen = list(cases) if sys.argv[1] == "all" else [sys.argv[1]]
    emb = Einbetter(keys()) if "--dicht" in sys.argv else None
    gesamt = [0, 0, 0]
    for name in namen:
        z = [0, 0, 0]  # hit, abstain, wrong
        for task, ok, *nach in cases[name]:
            erlaubt = set(ok.split()) | set(nach[0].split() if nach else [])
            got = wahl.waehle(task, k=3, stats=Path("/tmp/orakel-leer.json"),
                              vektor=emb.anfrage(task) if emb else None)
            ids = [g["id"].rsplit("/", 1)[-1] for g in got]
            z[1 if not ids else 0 if ids[0] in erlaubt else 2] += 1
            if "-v" in sys.argv:
                print(("-- " if not ids else "OK " if ids[0] in erlaubt else "XX "), task[:60], ids[:2])
        print(f"{name}: hit {z[0]} abstain {z[1]} wrong {z[2]} of {sum(z)}")
        gesamt = [a + b for a, b in zip(gesamt, z)]
    print(f"total: hit {gesamt[0]} abstain {gesamt[1]} wrong {gesamt[2]} of {sum(gesamt)}")


main()
