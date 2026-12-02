"""Agent manager: up to N agents at once, each with its own id and database.

The persona for a task comes from the Rust selector (`smallh-pick`). An agent that already carries
that persona and is free is reused; if all are busy a new one is forked from the best (it inherits
lessons); if none exists a new one is created from a minimal profile. One authority per fact:
ranking lives in Rust, per-agent learning in agent.db, who-exists-and-what-ran in manager.db.
"""
from __future__ import annotations

import re
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from smallh.agents import wahl
from smallh.agents.agent import Agent, Ergebnis
from smallh.agents.profil import PROFIL_ID_RE, Profil, laden, minimal, speichern

MAX_PARALLEL = 10
EIGNUNG_MIN = 0.4  # an agent with >= 3 runs below this is not reused for the class
ALLGEMEIN = "generalist"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS agenten(agent_id TEXT PRIMARY KEY, profil_id TEXT, persona_ref TEXT,
  eltern TEXT, erstellt REAL);
CREATE TABLE IF NOT EXISTS einsaetze(id INTEGER PRIMARY KEY, ts REAL, agent_id TEXT, persona_ref TEXT,
  klasse TEXT, ok INT, sek REAL, aufgabe TEXT);
"""


def _profil_id(persona_ref: str) -> str:
    pid = re.sub(r"[^a-z0-9]+", "-", persona_ref.lower()).strip("-")[:60] or ALLGEMEIN
    return pid if PROFIL_ID_RE.match(pid) else ALLGEMEIN


class Manager:
    def __init__(self, root: Path, modelle: list[str] | None = None, max_parallel: int = MAX_PARALLEL,
                 waehle=wahl.waehle, zeige=wahl.zeige, melde=wahl.melde, einbetten=None) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.modelle, self.max_parallel = list(modelle or []), max_parallel
        self._waehle, self._zeige, self._melde, self._einbetten = waehle, zeige, melde, einbetten
        self.stats = self.root / "persona-stats.json"
        self.db = self.root / "manager.db"
        self._lock, self._belegt, self._melde_fehler, self._dicht_fehler = threading.Lock(), set(), 0, 0
        with self._con() as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript(_SCHEMA)

    @contextmanager
    def _con(self) -> Iterator[sqlite3.Connection]:
        con = sqlite3.connect(str(self.db), timeout=30)
        try:
            yield con
            con.commit()
        finally:
            con.close()

    # ---- persona and agent choice ---------------------------------------
    def _persona(self, aufgabe: str, klasse: str) -> str:
        """Best persona id for the task; the generalist when the selector has nothing, abstains or fails."""
        vektor = None
        if self._einbetten:
            try:
                vektor = self._einbetten(aufgabe)
            except (RuntimeError, OSError):
                self._dicht_fehler += 1  # lexical ranking still works
        for v in ([vektor, None] if vektor is not None else [None]):
            try:
                treffer = self._waehle(aufgabe, k=1, klasse=klasse, stats=self.stats,
                                       **({} if v is None else {"vektor": v}))
            except (RuntimeError, OSError):
                continue  # e.g. no persona vectors on this machine: retry lexically, else generalist
            return treffer[0]["id"] if treffer else ALLGEMEIN
        return ALLGEMEIN

    def _profil(self, persona_ref: str, klasse: str) -> Profil:
        pid = _profil_id(persona_ref)
        try:
            return laden(self.root, pid)
        except FileNotFoundError:
            pass
        if persona_ref == ALLGEMEIN:
            p = minimal("a careful generalist", klasse=klasse, profil_id=pid)
        else:
            d = self._zeige(persona_ref)
            p = minimal(d.get("name") or persona_ref, persona_text=d.get("text"), klasse=klasse,
                        persona_ref=persona_ref, profil_id=pid)
        p.modelle = list(self.modelle)
        speichern(self.root, p)
        return p

    def _anmelden(self, a: Agent, eltern: str | None) -> None:
        with self._con() as con:
            con.execute("INSERT OR IGNORE INTO agenten VALUES(?,?,?,?,?)",
                        (a.agent_id, a.profil.profil_id, a.profil.persona_ref or ALLGEMEIN, eltern, time.time()))

    def _beanspruche(self, persona_ref: str, klasse: str) -> Agent:
        """A free agent for the persona (best fitness), else a fork of the best busy one, else a new one."""
        profil = self._profil(persona_ref, klasse)
        with self._lock:
            with self._con() as con:
                ids = [r[0] for r in con.execute("SELECT agent_id FROM agenten WHERE persona_ref=? "
                                                 "ORDER BY erstellt", (persona_ref,))]
            agenten = [Agent(self.root, profil, agent_id=i) for i in ids]
            bewertet = sorted(((a.eignung(klasse), a) for a in agenten), key=lambda t: -t[0][0])
            brauchbar = [(e, a) for e, a in bewertet if not (e[1] >= 3 and e[0] < EIGNUNG_MIN)]
            frei = next((a for _, a in brauchbar if a.agent_id not in self._belegt), None)
            if frei is None:
                bester = brauchbar[0][1] if brauchbar else None
                frei = Agent(self.root, profil, eltern=bester.agent_id if bester else None)
                if bester:
                    frei.erbe_von(bester)
                self._anmelden(frei, bester.agent_id if bester else None)
            self._belegt.add(frei.agent_id)
            return frei

    # ---- running ----------------------------------------------------------
    def einsatz(self, connector, aufgabe: str, klasse: str = "allgemein", **kw) -> Ergebnis:
        persona_ref = self._persona(aufgabe, klasse)
        agent = self._beanspruche(persona_ref, klasse)
        try:
            res = agent.ausfuehren(connector, aufgabe, klasse, **kw)
        finally:
            with self._lock:
                self._belegt.discard(agent.agent_id)
        with self._con() as con:
            con.execute("INSERT INTO einsaetze(ts, agent_id, persona_ref, klasse, ok, sek, aufgabe) "
                        "VALUES(?,?,?,?,?,?,?)", (time.time(), agent.agent_id, persona_ref, klasse,
                                                  int(res.ok), res.sekunden, aufgabe[:300]))
        if persona_ref != ALLGEMEIN:
            try:
                self._melde(persona_ref, klasse, res.ok, stats=self.stats)
            except (RuntimeError, OSError):
                self._melde_fehler += 1
        return res

    def laufen(self, connector, aufgaben: list, **kw) -> list[Ergebnis]:
        """Run tasks (str or (str, klasse)) with at most max_parallel agents at the same time."""
        def eins(a):
            text, klasse = (a, "allgemein") if isinstance(a, str) else a
            return self.einsatz(connector, text, klasse, **kw)
        with ThreadPoolExecutor(max_workers=self.max_parallel) as pool:
            return list(pool.map(eins, aufgaben))

    def status(self) -> dict:
        with self._con() as con:
            n_agenten = con.execute("SELECT COUNT(*) FROM agenten").fetchone()[0]
            einsaetze, ok = con.execute("SELECT COUNT(*), COALESCE(SUM(ok),0) FROM einsaetze").fetchone()
        with self._lock:
            aktiv = len(self._belegt)
        return {"max_parallel": self.max_parallel, "aktiv": aktiv, "agenten": n_agenten,
                "einsaetze": einsaetze, "ok": ok, "melde_fehler": self._melde_fehler,
                "einbett_fehler": self._dicht_fehler}
