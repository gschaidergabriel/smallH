"""Bridge to the Rust persona selector `smallh-pick`. There is no Python ranking: one authority."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Callable

from smallh.memory.redact import _redact

Runner = Callable[[list[str], float], tuple[int, str, str]]


class PickFehlt(RuntimeError):
    """The smallh-pick binary cannot be located."""


def binary() -> Path:
    """SMALLH_PICK if set (it must exist), else rust/target/{release,debug}/smallh-pick of the repo."""
    env = os.environ.get("SMALLH_PICK")
    if env:
        if Path(env).exists():
            return Path(env)
        raise PickFehlt(f"SMALLH_PICK points to a missing file: {env}")
    repo = Path(__file__).resolve().parents[2]
    for profil in ("release", "debug"):
        kandidat = repo / "rust" / "target" / profil / "smallh-pick"
        if kandidat.exists():
            return kandidat
    raise PickFehlt("smallh-pick binary not found (build it: cargo build -p smallh-persona --release)")


def _subprocess(cmd: list[str], timeout: float) -> tuple[int, str, str]:
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    return p.returncode, p.stdout, p.stderr


def _laufe(args: list[str], runner: Runner | None, timeout: float) -> str:
    """Run the binary; non-zero exit -> RuntimeError with redacted stderr; return stdout."""
    cmd = [str(binary()), *args]
    code, aus, fehler = (runner or _subprocess)(cmd, timeout)
    if code != 0:
        raise RuntimeError(_redact(fehler.strip())[:500] or f"smallh-pick exit {code}")
    return aus


def _json(text: str) -> dict:
    try:
        wert = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"smallh-pick returned invalid JSON: {exc}") from exc
    if not isinstance(wert, dict):
        raise RuntimeError("smallh-pick returned JSON that is not an object")
    return wert


def waehle(text: str, k: int = 3, klasse: str | None = None, team: bool = False,
           stats: Path | None = None, timeout: float = 20.0, runner: Runner | None = None,
           vektor: list[float] | None = None) -> list[dict]:
    """Rank profiles for a task; returns [{id,name,bereich,score,bm25,semantik,prior,gruende}].

    With a query embedding the selector fuses it with the persona vectors and returns nothing when its
    lexical winner is not backed by them (the caller then uses a generalist)."""
    if vektor is None:
        return _waehle_mit(text, k, klasse, team, stats, timeout, runner, None)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(vektor, f)
    try:
        return _waehle_mit(text, k, klasse, team, stats, timeout, runner, f.name)
    finally:
        os.unlink(f.name)


def _waehle_mit(text, k, klasse, team, stats, timeout, runner, vektor_datei) -> list[dict]:
    args = ["pick", "--task", text, "-k", str(k), "--json"]
    if vektor_datei:
        args += ["--vektor", vektor_datei]
    if klasse:
        args += ["--klasse", klasse]
    if team:
        args.append("--team")
    if stats is not None:
        args += ["--stats", str(stats)]
    return _json(_laufe(args, runner, timeout)).get("treffer", [])


def zeige(profil_id: str, timeout: float = 20.0, runner: Runner | None = None) -> dict:
    """The full profile for an id; KeyError when unknown."""
    try:
        aus = _laufe(["zeige", "--id", profil_id, "--json"], runner, timeout)
    except RuntimeError as exc:
        if "unbekannt" in str(exc).lower() or "unknown" in str(exc).lower():
            raise KeyError(profil_id) from exc
        raise
    profil = _json(aus).get("profil")
    if not isinstance(profil, dict):
        raise KeyError(profil_id)
    return profil


def melde(profil_id: str, klasse: str, ok: bool, stats: Path | None = None,
          timeout: float = 20.0, runner: Runner | None = None) -> None:
    """Report an outcome so the selector's per-profile, per-class prior learns."""
    args = ["outcome", "--profil", profil_id, "--klasse", klasse, "--ok" if ok else "--fail"]
    if stats is not None:
        args += ["--stats", str(stats)]
    _laufe(args, runner, timeout)
