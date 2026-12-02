#!/usr/bin/env python3
"""Build the persona embedding matrix that smallh-pick uses for dense support.

Usage: persona_embed.py [OUT]   (default ~/.local/share/smallh/persona-vektoren.json)
Texts come from `smallh-pick texte` (one authority); keys from ~/.last-resort/keys.env, in this process only.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smallh.agents import wahl  # noqa: E402
from smallh.agents.einbetten import Einbetter  # noqa: E402
from tools.manager_live import keys  # noqa: E402


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home() / ".local/share/smallh/persona-vektoren.json"
    texte = json.loads(subprocess.run([str(wahl.binary()), "texte"], capture_output=True, text=True,
                                      check=True).stdout)["texte"]
    emb = Einbetter(keys())
    vek = emb.passagen([t["text"] for t in texte])
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"modell": emb.modell, "ids": [t["id"] for t in texte],
                               "v": [[round(x, 5) for x in v] for v in vek]}))
    tmp.replace(out)
    print(f"{len(vek)} vectors of dim {len(vek[0])} -> {out} ({out.stat().st_size // 1024} KiB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
