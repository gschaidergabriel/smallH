from dataclasses import dataclass, field
import json, os, re, threading, time
from pathlib import Path
from smallh.memory.redact import _redact

PROFIL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


@dataclass
class Profil:
    profil_id: str
    name: str
    rolle: str
    system: str
    klasse: str = "allgemein"
    modelle: list = field(default_factory=list)
    params: dict = field(default_factory=dict)
    persona_ref: str | None = None
    version: int = 1
    erstellt: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {
            "profil_id": self.profil_id,
            "name": _redact(self.name),
            "rolle": self.rolle,
            "system": _redact(self.system),
            "klasse": self.klasse,
            "modelle": list(self.modelle),
            "params": dict(self.params),
            "persona_ref": self.persona_ref,
            "version": self.version,
            "erstellt": self.erstellt,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Profil":
        pid = d.get("profil_id", "")
        if not PROFIL_ID_RE.match(pid):
            raise ValueError(f"invalid profil_id: {pid}")
        name = d.get("name", "")
        system = d.get("system", "")
        if not isinstance(name, str):
            name = ""
        if not isinstance(system, str):
            system = ""
        return cls(
            profil_id=pid,
            name=_redact(name) if name else name,
            rolle=d.get("rolle", "unknown"),
            system=_redact(system) if system else system,
            klasse=d.get("klasse", "allgemein"),
            modelle=list(d.get("modelle", [])),
            params=d.get("params", {}),
            persona_ref=d.get("persona_ref"),
            version=d.get("version", 1),
            erstellt=d.get("erstellt", time.time()),
        )


def _pruefe_id(profil_id: str) -> None:
    if not PROFIL_ID_RE.match(profil_id or ""):
        raise ValueError(f"invalid profil_id: {profil_id!r}")


def _pfad(root: Path, profil_id: str) -> Path:
    _pruefe_id(profil_id)
    return Path(root) / "profile" / f"{profil_id}.json"


def speichern(root: Path, p: Profil) -> Path:
    """Write the profile atomically to <root>/profile/<id>.json."""
    ziel = _pfad(root, p.profil_id)
    ziel.parent.mkdir(parents=True, exist_ok=True)
    tmp = ziel.with_name(ziel.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(p.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(ziel)
    return ziel


def laden(root: Path, profil_id: str) -> Profil:
    ziel = _pfad(root, profil_id)
    if not ziel.exists():
        raise FileNotFoundError(ziel)
    return Profil.from_dict(json.loads(ziel.read_text(encoding="utf-8")))


def liste(root: Path) -> list[Profil]:
    ordner = Path(root) / "profile"
    if not ordner.is_dir():
        return []
    return [laden(root, f.stem) for f in sorted(ordner.glob("*.json")) if PROFIL_ID_RE.match(f.stem)]


def loeschen(root: Path, profil_id: str) -> bool:
    ziel = _pfad(root, profil_id)
    if ziel.exists():
        ziel.unlink()
        return True
    return False


_SCHLUSS = "Answer concretely. If you are unsure say so. Never invent file names, numbers or API names."
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]")


def _bereinigt(zeile: str) -> str:
    return re.sub(r"\s+", " ", _EMOJI.sub("", zeile.replace("#", "").replace("*", ""))).strip()


def _digest(text: str) -> str:
    zeilen = text.splitlines()
    titel = next((_bereinigt(z) for z in zeilen if z.lstrip().startswith("#") and _bereinigt(z)), "")
    start = next((i for i, z in enumerate(zeilen) if re.search(r"mission|identity|role", z, re.I)), None)
    saetze: list[str] = []
    if start is not None:
        block = []
        for z in zeilen[start:]:
            if block and not z.strip():
                break
            block.append(z)
        for z in block:
            if z.lstrip().startswith(("- ", "* ")):
                if _bereinigt(z.lstrip()[1:]):
                    saetze.append(_bereinigt(z.lstrip()[1:]))
            else:
                saetze += [s.strip() + "." for s in re.split(r"(?<=[.!?])\s+", _bereinigt(z)) if s.strip()]
    return " ".join(x for x in [titel, *saetze[:3]] if x)[:900].strip()


def minimal(rolle: str, persona_text: str | None = None, klasse: str = "allgemein",
            persona_ref: str | None = None, profil_id: str | None = None) -> Profil:
    """Smallest usable profile: role, a short persona digest and a fixed closing line."""
    pid = profil_id or re.sub(r"[^a-z0-9]+", "-", rolle.lower()).strip("-")[:40] or "profil"
    _pruefe_id(pid)
    digest = _digest(persona_text) if persona_text else ""
    system = " ".join(x for x in [f"You are {rolle}.", digest, _SCHLUSS] if x)
    return Profil(profil_id=pid, name=rolle, rolle=rolle, system=system, klasse=klasse,
                  persona_ref=persona_ref)
