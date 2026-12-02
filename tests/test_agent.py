"""Behaviour tests for smallh.agents (profiles, agent learning, selector bridge). No network."""
import json
import random
import re
import threading
from types import SimpleNamespace

import pytest

from smallh.agents import Agent, minimal, speichern, laden, liste
from smallh.agents import wahl
from smallh.agents.profil import Profil

KEY = "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2"


class Fake:
    """Scripted connector: replies[i] is (text, finish_reason) or an Exception; thread-safe."""

    def __init__(self, replies):
        self.replies, self.calls, self.lock = list(replies), [], threading.Lock()

    def complete(self, messages, *, model=None, params=None):
        with self.lock:
            self.calls.append({"messages": messages, "model": model, "params": params})
            r = self.replies[min(len(self.calls) - 1, len(self.replies) - 1)]
        if isinstance(r, Exception):
            raise r
        return SimpleNamespace(reply=SimpleNamespace(text=r[0], finish_reason=r[1]), model=model or "auto")


def ok(text="fine"):
    return (text, "stop")


def agent(tmp_path, **kw):
    return Agent(tmp_path, minimal("Tester"), **kw)


def test_profil_roundtrip_invalid_id_and_digest(tmp_path):
    p = minimal("Chef Boss", persona_text="# Chef\n## Mission 🚀\n**Lead** the team. Ship things. Be kind. Extra.\n\nOther")
    speichern(tmp_path, p)
    assert laden(tmp_path, p.profil_id) == p
    assert [x.profil_id for x in liste(tmp_path)] == [p.profil_id]
    assert p.profil_id == "chef-boss"
    assert len(p.system) <= 1100 and not re.search(r"[#*]|[^\x00-\x7f]", p.system)
    assert p.system.startswith("You are Chef Boss.") and p.system.endswith("Never invent file names, numbers or API names.")
    assert "Lead the team" in p.system and "Extra" not in p.system
    with pytest.raises(ValueError):
        speichern(tmp_path, Profil("../x", "n", "r", "s"))
    with pytest.raises(FileNotFoundError):
        laden(tmp_path, "gibtsnicht")


def test_agents_have_own_id_and_database(tmp_path):
    a, b = agent(tmp_path), agent(tmp_path)
    assert a.agent_id != b.agent_id and a.agent_db != b.agent_db
    a.lektion("x", "only agent a knows this lesson")
    assert b.lektionen_fuer("only agent lesson") == [] and a.lektionen_fuer("only agent lesson")


def test_reopen_keeps_lessons_and_model_stats(tmp_path):
    a = agent(tmp_path)
    a.lektion("x", "remember the migration backup")
    a.ausfuehren(Fake([ok()]), "task", modelle=["m1"])
    b = Agent(tmp_path, minimal("Tester"), agent_id=a.agent_id)
    assert b.lektionen_fuer("migration backup") == ["remember the migration backup"]
    assert b.eignung("allgemein") == (2 / 3, 1)
    assert b.statistik()["agent_id"] == a.agent_id


def test_lesson_dedupe_adds_weight_and_cap_is_200(tmp_path):
    a = agent(tmp_path)
    a.lektion("x", "same   text\nagain", 1.0)
    a.lektion("x", "same text again", 2.0)
    with a._db() as con:
        assert con.execute("SELECT COUNT(*), MAX(gewicht) FROM lektionen").fetchone() == (1, 2.0)
    for i in range(230):
        a.lektion("x", f"lesson number {i}", 0.1 + (5 if i < 3 else 0))
    assert a.statistik()["lektionen"] == 200
    assert {"lesson number 0", "lesson number 1", "lesson number 2"} <= set(a.lektionen_fuer("zzz", n=5))


def test_secrets_never_reach_the_database_files(tmp_path):
    a = agent(tmp_path)
    a.lektion("x", f"leak {KEY} and password: hunter2hunter2")
    a.ausfuehren(Fake([RuntimeError(f"boom {KEY}")]), f"use {KEY}", max_versuche=1)
    blob = b"".join(f.read_bytes() for f in a.dir.glob("agent.db*"))
    assert KEY.encode() not in blob and b"hunter2hunter2" not in blob


def test_bandit_prefers_the_model_that_works_and_is_seeded(tmp_path):
    a = agent(tmp_path)
    for _ in range(8):
        a.ausfuehren(Fake([ok()]), "t", modelle=["good"])
        a.ausfuehren(Fake([RuntimeError("x")]), "t", modelle=["bad"], max_versuche=1)
    first = [a.modell_reihenfolge("allgemein", ["bad", "good"], random.Random(s))[0] for s in range(200)]
    assert first.count("good") > 180
    assert a.modell_reihenfolge("allgemein", ["bad", "good"], random.Random(7)) == a.modell_reihenfolge("allgemein", ["bad", "good"], random.Random(7))


def test_failed_check_retries_with_feedback_and_learns_a_solution(tmp_path):
    a = agent(tmp_path)
    c = Fake([ok("wrong"), ok("right")])
    res = a.ausfuehren(c, "do it", pruefer=lambda t: (t == "right", "expected right"))
    assert (res.ok, res.versuche, res.geprueft, res.text) == (True, 2, True, "right")
    assert "Previous attempt failed: expected right" in c.calls[1]["messages"][1]["content"]
    assert "Previous attempt failed" not in c.calls[0]["messages"][1]["content"]
    assert any("solved after: expected right" in t for t in a.lektionen_fuer("expected right", 9))
    assert res.sekunden >= 0 and res.lauf_id > 0


def test_truncated_reply_raises_the_token_cap_for_that_model(tmp_path):
    a = agent(tmp_path)
    c = Fake([("cut", "length"), ok()])
    a.ausfuehren(c, "t", modelle=["m"], pruefer=lambda t: (t == "fine", "need fine"))
    assert c.calls[0]["params"]["max_tokens"] == 2000 and c.calls[1]["params"]["max_tokens"] == 3000
    assert a.max_tokens_fuer("m") == 3000 and a.max_tokens_fuer("other") == 2000


def test_connector_error_and_empty_reply_are_failed_attempts(tmp_path):
    a = agent(tmp_path)
    r1 = a.ausfuehren(Fake([RuntimeError("all models failed")]), "t", max_versuche=2)
    r2 = a.ausfuehren(Fake([ok("   ")]), "t", max_versuche=1)
    assert (r1.ok, r1.versuche) == (False, 2) and "RuntimeError: all models failed" in r1.beleg
    assert (r2.ok, r2.beleg) == (False, "empty reply")
    assert a.statistik()["fail"] == 3 and a.eignung("allgemein") == (1 / 5, 3)


def test_lessons_reach_the_next_system_prompt(tmp_path):
    a = agent(tmp_path)
    a.lektion("x", "always check the backup first")
    c = Fake([ok()])
    a.ausfuehren(c, "migration needs a backup check")
    system = c.calls[0]["messages"][0]["content"]
    assert system.startswith(a.profil.system) and "Lessons from earlier runs (apply them):\n- always check the backup first" in system


def test_inheritance_copies_half_weight_and_counts_new(tmp_path):
    a, b = agent(tmp_path), agent(tmp_path)
    a.lektion("x", "heavy lesson", 4.0)
    a.lektion("x", "light lesson", 1.0)
    assert b.erbe_von(a, n=1) == 1 and b.erbe_von(a, n=1) == 0
    with b._db() as con:
        assert con.execute("SELECT text, gewicht FROM lektionen").fetchall() == [("heavy lesson", 2.0)]


def test_ten_agents_work_at_the_same_time_without_mixing(tmp_path):
    agents = [agent(tmp_path) for _ in range(10)]
    barrier, fehler = threading.Barrier(10), []

    def lauf(i, a):
        try:
            barrier.wait(timeout=10)
            for n in range(5):
                a.ausfuehren(Fake([ok(f"r{i}")]), f"job {n}")
                a.lektion("x", f"agent {i} lesson {n}")
        except Exception as exc:  # noqa: BLE001
            fehler.append(repr(exc))

    ts = [threading.Thread(target=lauf, args=(i, a)) for i, a in enumerate(agents)]
    [t.start() for t in ts]
    [t.join(60) for t in ts]
    assert fehler == [] and len({a.agent_id for a in agents}) == 10
    for i, a in enumerate(agents):
        assert a.statistik()["laeufe"] == 5 and a.statistik()["lektionen"] == 5
        assert all(f"agent {i} " in t for t in a.lektionen_fuer("lesson", 9))


def test_wahl_builds_commands_parses_json_and_reports_missing_binary(tmp_path, monkeypatch):
    exe = tmp_path / "smallh-pick"
    exe.write_text("")
    monkeypatch.setenv("SMALLH_PICK", str(exe))
    seen = []

    def runner(out):
        def run(cmd, timeout):
            seen.append(cmd)
            return 0, out, ""
        return run

    hits = wahl.waehle("fix sql", k=2, klasse="code", team=True, stats=tmp_path / "s.json",
                       runner=runner(json.dumps({"treffer": [{"id": "a/b", "score": 1.0}]})))
    assert hits == [{"id": "a/b", "score": 1.0}]
    assert seen[0] == [str(exe), "pick", "--task", "fix sql", "-k", "2", "--json", "--klasse", "code", "--team", "--stats", str(tmp_path / "s.json")]
    assert wahl.zeige("a/b", runner=runner(json.dumps({"profil": {"id": "a/b"}}))) == {"id": "a/b"}
    assert seen[1] == [str(exe), "zeige", "--id", "a/b", "--json"]
    wahl.melde("a/b", "code", False, runner=runner(""))
    assert seen[2] == [str(exe), "outcome", "--profil", "a/b", "--klasse", "code", "--fail"]
    with pytest.raises(RuntimeError, match="exit|boom"):
        wahl.waehle("x", runner=lambda c, t: (2, "", f"boom {KEY}"))
    monkeypatch.setenv("SMALLH_PICK", str(tmp_path / "nope"))
    with pytest.raises(wahl.PickFehlt):
        wahl.waehle("x")
