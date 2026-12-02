"""A persistent, self-learning agent: own id, own SQLite file, bandit over models, lessons, caps."""
from __future__ import annotations

import random
import re
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from clay.identitaet import praegen
from smallh.agents.profil import Profil
from smallh.memory.redact import _redact

MAX_TOKENS_START, MAX_TOKENS_CEIL = 2000, 16000
LEKTIONEN_MAX = 200
LEKTION_ZEICHEN = 300
LEKTIONEN_BLOCK_ZEICHEN = 800
PROFIL_BONUS = 0.15
TRIVIAL_BELEGE = {"", "ungeprueft", "empty reply"}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS laeufe(id INTEGER PRIMARY KEY, ts REAL, aufgabe TEXT, klasse TEXT,
  modell TEXT, ok INT, geprueft INT, sek REAL, beleg TEXT);
CREATE TABLE IF NOT EXISTS lektionen(id INTEGER PRIMARY KEY, ts REAL, art TEXT,
  text TEXT UNIQUE, gewicht REAL);
CREATE TABLE IF NOT EXISTS modelle(modell TEXT, klasse TEXT, ok INT, fail INT, sek_summe REAL,
  PRIMARY KEY(modell, klasse));
CREATE TABLE IF NOT EXISTS caps(modell TEXT PRIMARY KEY, max_tokens INT);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
"""


@dataclass
class Ergebnis:
    ok: bool
    text: str
    modell: str | None
    sekunden: float
    versuche: int
    beleg: str
    lauf_id: int
    geprueft: bool
    agent_id: str


def _normal(text: str, grenze: int) -> str:
    """Redact, collapse whitespace, cut."""
    return re.sub(r"\s+", " ", _redact(text or "")).strip()[:grenze]


class Agent:
    """One agent = one id = one directory = one agent.db; threads never share a connection."""

    def __init__(self, root: Path, profil: Profil, agent_id: str | None = None,
                 register: Path | None = None, eltern: str | None = None) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.profil = profil
        self.register = Path(register) if register else self.root / "register.db"
        self.agent_id = agent_id or praegen("FORK" if eltern else "ORIGIN", eltern=eltern,
                                            pfad=str(self.register))
        self.dir = self.root / "agenten" / self.agent_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.agent_db = self.dir / "agent.db"
        with self._db() as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript(_SCHEMA)
            con.execute("INSERT OR IGNORE INTO kv VALUES('agent_id', ?)", (self.agent_id,))
            con.execute("INSERT OR IGNORE INTO kv VALUES('erstellt', ?)", (str(time.time()),))
            con.execute("INSERT OR REPLACE INTO kv VALUES('profil_id', ?)", (profil.profil_id,))

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        """A fresh connection per operation (timeout 30 s); commits on success, always closes."""
        con = sqlite3.connect(str(self.agent_db), timeout=30)
        try:
            yield con
            con.commit()
        finally:
            con.close()

    # ---- model bandit -------------------------------------------------
    def modell_reihenfolge(self, klasse: str, kandidaten: list[str | None],
                           rng: random.Random | None = None) -> list[str | None]:
        """Thompson sampling over (ok, fail), damped by mean seconds; preferred models get a bonus."""
        rng = rng or random.Random()
        with self._db() as con:
            stat = {m: (ok, fail, sek) for m, ok, fail, sek in con.execute(
                "SELECT modell, ok, fail, sek_summe FROM modelle WHERE klasse=?", (klasse,))}
        werte = []
        for pos, kand in enumerate(kandidaten):
            ok, fail, sek = stat.get(kand or "auto", (0, 0, 0.0))
            mittel = sek / (ok + fail) if ok + fail else 1.0
            wert = rng.betavariate(1 + ok, 1 + fail) / (1 + mittel / 60.0)
            if kand in self.profil.modelle:
                wert += PROFIL_BONUS
            werte.append((-wert, pos, kand))
        return [k for _, _, k in sorted(werte, key=lambda t: (t[0], t[1]))]

    # ---- lessons ------------------------------------------------------
    def lektion(self, art: str, text: str, gewicht: float = 1.0) -> None:
        """Store a lesson; the same text again adds half its weight; at most 200 are kept."""
        text = _normal(text, LEKTION_ZEICHEN)
        if not text:
            return
        with self._db() as con:
            con.execute(
                "INSERT INTO lektionen(ts, art, text, gewicht) VALUES(?,?,?,?) "
                "ON CONFLICT(text) DO UPDATE SET gewicht = gewicht + ? * 0.5, ts = excluded.ts",
                (time.time(), art, text, gewicht, gewicht))
            con.execute(
                "DELETE FROM lektionen WHERE id NOT IN "
                "(SELECT id FROM lektionen ORDER BY gewicht DESC, ts DESC, id DESC LIMIT ?)",
                (LEKTIONEN_MAX,))

    def lektionen_fuer(self, aufgabe: str, n: int = 5) -> list[str]:
        """Lessons ranked by weight * (1 + shared words of length >= 4); newer wins ties."""
        worte = set(re.findall(r"[a-z0-9]{4,}", aufgabe.lower()))
        with self._db() as con:
            zeilen = con.execute("SELECT text, gewicht, ts FROM lektionen").fetchall()
        rang = sorted(zeilen, key=lambda z: (z[1] * (1 + len(worte & set(re.findall(
            r"[a-z0-9]{4,}", z[0].lower())))), z[2]), reverse=True)
        return [z[0] for z in rang[:n]]

    def erbe_von(self, anderer: "Agent", n: int = 10) -> int:
        """Take the n heaviest lessons of another agent at half weight; return how many were new."""
        with anderer._db() as fremd:
            top = fremd.execute("SELECT text, gewicht FROM lektionen ORDER BY gewicht DESC, ts DESC "
                                "LIMIT ?", (n,)).fetchall()
        neu = 0
        with self._db() as con:
            for text, gewicht in top:
                if con.execute("SELECT 1 FROM lektionen WHERE text=?", (text,)).fetchone():
                    continue
                con.execute("INSERT INTO lektionen(ts, art, text, gewicht) VALUES(?,?,?,?)",
                            (time.time(), "erbe", text, gewicht * 0.5))
                neu += 1
        return neu

    # ---- caps and fitness ---------------------------------------------
    def max_tokens_fuer(self, modell: str | None) -> int:
        with self._db() as con:
            zeile = con.execute("SELECT max_tokens FROM caps WHERE modell=?",
                                (modell or "auto",)).fetchone()
        return zeile[0] if zeile else MAX_TOKENS_START

    def eignung(self, klasse: str) -> tuple[float, int]:
        """((1+ok)/(2+ok+fail), ok+fail) over all models of the class."""
        with self._db() as con:
            ok, fail = con.execute("SELECT COALESCE(SUM(ok),0), COALESCE(SUM(fail),0) "
                                   "FROM modelle WHERE klasse=?", (klasse,)).fetchone()
        return ((1 + ok) / (2 + ok + fail), ok + fail) if ok + fail else (0.5, 0)

    # ---- running ------------------------------------------------------
    def _buche(self, aufgabe: str, klasse: str, schluessel: str, modell: str, ok: bool,
               geprueft: bool, sek: float, beleg: str, laenge: bool) -> int:
        with self._db() as con:
            lauf_id = con.execute(
                "INSERT INTO laeufe(ts, aufgabe, klasse, modell, ok, geprueft, sek, beleg) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (time.time(), _normal(aufgabe, LEKTION_ZEICHEN), klasse, modell, int(ok),
                 int(geprueft), sek, _normal(beleg, LEKTION_ZEICHEN))).lastrowid
            con.execute(
                "INSERT INTO modelle VALUES(?,?,?,?,?) ON CONFLICT(modell, klasse) DO UPDATE SET "
                "ok = ok + excluded.ok, fail = fail + excluded.fail, "
                "sek_summe = sek_summe + excluded.sek_summe",
                (schluessel, klasse, int(ok), int(not ok), sek))
            if laenge:
                alt = con.execute("SELECT max_tokens FROM caps WHERE modell=?",
                                  (schluessel,)).fetchone()
                neu = min(int((alt[0] if alt else MAX_TOKENS_START) * 1.5), MAX_TOKENS_CEIL)
                con.execute("INSERT OR REPLACE INTO caps VALUES(?,?)", (schluessel, neu))
        return lauf_id

    def _system(self, aufgabe: str) -> str:
        zeilen, laenge = [], 0
        for text in self.lektionen_fuer(aufgabe, n=20):
            if laenge + len(text) + 3 > LEKTIONEN_BLOCK_ZEICHEN:
                break
            zeilen.append(f"- {text}")
            laenge += len(text) + 3
        block = "\n\nLessons from earlier runs (apply them):\n" + "\n".join(zeilen) if zeilen else ""
        return self.profil.system + block

    def ausfuehren(self, connector, aufgabe: str, klasse: str | None = None,
                   modelle: list[str] | None = None, pruefer=None, max_versuche: int = 3,
                   rng: random.Random | None = None, params: dict | None = None) -> Ergebnis:
        """Up to max_versuche attempts; learns from every attempt; returns the first ok one."""
        klasse = klasse or self.profil.klasse
        kandidaten = list(modelle or self.profil.modelle or [None])
        reihe = self.modell_reihenfolge(klasse, kandidaten, rng)
        system = self._system(aufgabe)
        start = time.monotonic()
        fehlschlaege: list[str] = []
        letzte: Ergebnis | None = None
        for i in range(max(1, max_versuche)):
            modell = reihe[i % len(reihe)]
            schluessel = modell or "auto"
            user = aufgabe + "".join(f"\nPrevious attempt failed: {b}" for b in fehlschlaege)
            aufruf = {"max_tokens": self.max_tokens_fuer(modell)}
            aufruf.update({k: v for k, v in self.profil.params.items() if k != "max_tokens"})
            aufruf.update(params or {})
            t0 = time.monotonic()
            text, gewaehlt, laenge = "", schluessel, False
            try:
                res = connector.complete([{"role": "system", "content": system},
                                          {"role": "user", "content": user}],
                                         model=modell, params=aufruf)
                text = res.reply.text or ""
                gewaehlt = getattr(res, "model", None) or schluessel
                laenge = res.reply.finish_reason == "length"
                if not text.strip():
                    ok, beleg = False, "empty reply"
                elif pruefer is not None:
                    ok, beleg = pruefer(text)
                else:
                    ok, beleg = True, "ungeprueft"
            except Exception as exc:  # noqa: BLE001 - any connector failure is a failed attempt
                ok, beleg = False, f"{type(exc).__name__}: {exc}"
            beleg = _normal(beleg, LEKTION_ZEICHEN)
            lauf_id = self._buche(aufgabe, klasse, schluessel, gewaehlt, ok, pruefer is not None,
                                  time.monotonic() - t0, beleg, laenge)
            if not ok and beleg not in TRIVIAL_BELEGE:
                self.lektion("fehler", f"{klasse}: {beleg}")
            if not ok:
                fehlschlaege.append(beleg)
            if ok and fehlschlaege:
                self.lektion("loesung", f"{klasse}: solved after: {fehlschlaege[0]}")
            letzte = Ergebnis(ok, text if ok or text.strip() else "", gewaehlt, 0.0, i + 1, beleg,
                              lauf_id, pruefer is not None, self.agent_id)
            if ok:
                break
        assert letzte is not None
        letzte.sekunden = time.monotonic() - start
        return letzte

    def statistik(self) -> dict:
        with self._db() as con:
            ok, fail = con.execute("SELECT COALESCE(SUM(ok),0), COUNT(*) - COALESCE(SUM(ok),0) "
                                   "FROM laeufe").fetchone()
            lektionen = con.execute("SELECT COUNT(*) FROM lektionen").fetchone()[0]
            kv = dict(con.execute("SELECT k, v FROM kv"))
        return {"agent_id": kv.get("agent_id", self.agent_id), "profil_id": kv.get("profil_id", ""),
                "laeufe": ok + fail, "ok": ok, "fail": fail, "lektionen": lektionen}
