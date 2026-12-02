"""Behaviour tests for smallh.agents.manager: parallel agents, persona choice, reuse, fork, learning."""
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest

from smallh.agents import Agent, wahl
from smallh.agents.manager import Manager


class Conn:
    """Connector that answers fine; optional barrier proves simultaneous work, counter measures peak."""

    def __init__(self, barrier=None, pause=0.0):
        self.barrier, self.pause = barrier, pause
        self.lock, self.now, self.peak = threading.Lock(), 0, 0

    def complete(self, messages, *, model=None, params=None):
        with self.lock:
            self.now += 1
            self.peak = max(self.peak, self.now)
        try:
            if self.barrier:
                self.barrier.wait(timeout=10)
            time.sleep(self.pause)
            return SimpleNamespace(reply=SimpleNamespace(text="done", finish_reason="stop"), model="m")
        finally:
            with self.lock:
                self.now -= 1


def pick(mapping):
    """Fake selector: first keyword found in the task decides the persona id; records outcomes."""
    log = []

    def waehle(text, k=3, klasse=None, team=False, stats=None, **_):
        for wort, pid in mapping.items():
            if wort in text:
                return [{"id": pid}]
        return []

    def zeige(pid, **_):
        return {"name": pid.split("/")[-1].replace("-", " ").title(), "text": f"# {pid}\n## Mission\nDo {pid} work well."}

    def melde(pid, klasse, ok, stats=None, **_):
        log.append((pid, klasse, ok, stats))

    return waehle, zeige, melde, log


def manager(tmp_path, mapping=None, **kw):
    w, z, m, log = pick(mapping or {"sql": "eng/db", "seo": "mkt/seo"})
    return Manager(tmp_path, waehle=w, zeige=z, melde=m, **kw), log


def agent_ids(tmp_path):
    with sqlite3.connect(tmp_path / "manager.db") as con:
        return [r[0] for r in con.execute("SELECT agent_id FROM agenten ORDER BY erstellt")]


def test_ten_agents_work_simultaneously_each_with_own_id_and_database(tmp_path):
    mgr, _ = manager(tmp_path)
    res = mgr.laufen(Conn(barrier=threading.Barrier(10)), [f"sql task {i}" for i in range(10)])
    assert all(r.ok for r in res)
    ids = {r.agent_id for r in res}
    assert len(ids) == 10 and len(agent_ids(tmp_path)) == 10
    assert all((tmp_path / "agenten" / i / "agent.db").exists() for i in ids)
    assert mgr.status()["einsaetze"] == 10 and mgr.status()["aktiv"] == 0


def test_never_more_than_max_parallel_at_once(tmp_path):
    mgr, _ = manager(tmp_path, max_parallel=3)
    conn = Conn(barrier=threading.Barrier(3), pause=0.3)  # waves of 3 prove >= 3; the peak proves <= 3
    assert all(r.ok for r in mgr.laufen(conn, [f"sql task {i}" for i in range(9)]))
    assert conn.peak == 3


def test_persona_follows_the_use_case_and_the_profile_records_it(tmp_path):
    mgr, _ = manager(tmp_path)
    a, b = mgr.laufen(Conn(), ["tune this sql", "improve seo of the page"])
    assert a.agent_id != b.agent_id
    with sqlite3.connect(tmp_path / "manager.db") as con:
        refs = dict(con.execute("SELECT agent_id, persona_ref FROM einsaetze"))
    assert refs == {a.agent_id: "eng/db", b.agent_id: "mkt/seo"}
    assert (tmp_path / "profile" / "eng-db.json").exists() and "Do eng/db work" in (tmp_path / "profile" / "eng-db.json").read_text()


def test_a_free_agent_with_the_fitting_persona_is_reused_also_after_restart(tmp_path):
    mgr, _ = manager(tmp_path)
    first = mgr.einsatz(Conn(), "sql one")
    again = Manager(tmp_path, waehle=pick({"sql": "eng/db"})[0], zeige=pick({})[1], melde=pick({})[2]).einsatz(Conn(), "sql two")
    assert again.agent_id == first.agent_id and len(agent_ids(tmp_path)) == 1
    assert Agent(tmp_path, mgr._profil("eng/db", "allgemein"), agent_id=first.agent_id).statistik()["laeufe"] == 2


def test_a_busy_persona_forks_a_new_agent_that_inherits_the_lessons(tmp_path):
    mgr, _ = manager(tmp_path)
    first = mgr.einsatz(Conn(), "sql one")
    Agent(tmp_path, mgr._profil("eng/db", "allgemein"), agent_id=first.agent_id).lektion("fehler", "always add an index")
    a, b = mgr.laufen(Conn(barrier=threading.Barrier(2)), ["sql two", "sql three"])
    assert len({first.agent_id, a.agent_id, b.agent_id}) == 2 and len(agent_ids(tmp_path)) == 2
    fork = next(i for i in (a.agent_id, b.agent_id) if i != first.agent_id)
    assert "always add an index" in Agent(tmp_path, mgr._profil("eng/db", "allgemein"), agent_id=fork).lektionen_fuer("index")


def test_an_agent_that_keeps_failing_a_class_is_not_reused_for_it(tmp_path):
    mgr, _ = manager(tmp_path)
    bad = mgr.einsatz(Conn(), "sql one", "code", pruefer=lambda t: (False, "wrong"), max_versuche=3)
    nxt = mgr.einsatz(Conn(), "sql two", "code")
    assert not bad.ok and nxt.agent_id != bad.agent_id


def test_outcomes_flow_back_to_the_selector_with_the_stats_file(tmp_path):
    mgr, log = manager(tmp_path)
    mgr.einsatz(Conn(), "sql one", "code")
    mgr.einsatz(Conn(), "sql two", "code", pruefer=lambda t: (False, "no"), max_versuche=1)
    assert log == [("eng/db", "code", True, tmp_path / "persona-stats.json"), ("eng/db", "code", False, tmp_path / "persona-stats.json")]


def test_selector_failure_falls_back_to_the_generalist_and_still_works(tmp_path):
    def kaputt(*a, **k):
        raise RuntimeError("selector down")

    mgr = Manager(tmp_path, waehle=kaputt, zeige=kaputt, melde=kaputt)
    res = mgr.einsatz(Conn(), "anything")
    assert res.ok and (tmp_path / "profile" / "generalist.json").exists() and mgr.status()["melde_fehler"] == 0


def test_a_failing_outcome_report_is_counted_and_does_not_fail_the_task(tmp_path):
    w, z, _, _ = pick({"sql": "eng/db"})

    def kaputt(*a, **k):
        raise RuntimeError("stats locked")

    mgr = Manager(tmp_path, waehle=w, zeige=z, melde=kaputt)
    assert mgr.einsatz(Conn(), "sql one").ok and mgr.status()["melde_fehler"] == 1


def test_real_selector_binary_chooses_a_database_persona_for_a_sql_task(tmp_path):
    try:
        wahl.binary()
    except wahl.PickFehlt:
        pytest.skip("smallh-pick not built")
    mgr = Manager(tmp_path)
    res = mgr.einsatz(Conn(), "Optimize slow SQL queries and indexes of our Postgres database", "code")
    with sqlite3.connect(tmp_path / "manager.db") as con:
        ref = con.execute("SELECT persona_ref FROM einsaetze WHERE agent_id=?", (res.agent_id,)).fetchone()[0]
    assert res.ok and "database" in ref
    assert (tmp_path / "persona-stats.json").exists()


def selector(log, abstain=False, needs_vectors=False):
    """Fake selector that records the query vector it received; can abstain or fail when vectors are missing."""
    def waehle(text, k=3, klasse=None, team=False, stats=None, vektor=None, **_):
        log.append(vektor)
        if vektor is not None and needs_vectors:
            raise RuntimeError("no persona vectors")
        return [] if vektor is not None and abstain else [{"id": "eng/db"}]
    return waehle


def refs(tmp_path):
    with sqlite3.connect(tmp_path / "manager.db") as con:
        return [r[0] for r in con.execute("SELECT persona_ref FROM einsaetze ORDER BY id")]


def test_the_query_embedding_reaches_the_selector_and_an_abstaining_selector_means_the_generalist(tmp_path):
    log = []
    _, z, m, _ = pick({})
    mgr = Manager(tmp_path, waehle=selector(log, abstain=True), zeige=z, melde=m, einbetten=lambda t: [1.0, 2.0])
    assert mgr.einsatz(Conn(), "anything unusual").ok
    assert log == [[1.0, 2.0]] and refs(tmp_path) == ["generalist"]


def test_without_persona_vectors_the_manager_retries_lexically_instead_of_dropping_to_the_generalist(tmp_path):
    log = []
    _, z, m, _ = pick({})
    mgr = Manager(tmp_path, waehle=selector(log, needs_vectors=True), zeige=z, melde=m, einbetten=lambda t: [1.0])
    assert mgr.einsatz(Conn(), "sql one").ok
    assert log == [[1.0], None] and refs(tmp_path) == ["eng/db"]


def test_a_failing_embedder_is_counted_and_selection_stays_lexical(tmp_path):
    log = []
    _, z, m, _ = pick({})

    def kaputt(text):
        raise RuntimeError("embedding failed on every key: HTTP 429")

    mgr = Manager(tmp_path, waehle=selector(log), zeige=z, melde=m, einbetten=kaputt)
    assert mgr.einsatz(Conn(), "sql one").ok
    assert log == [None] and mgr.status()["einbett_fehler"] == 1 and refs(tmp_path) == ["eng/db"]
