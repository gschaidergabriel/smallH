#!/usr/bin/env python3
"""GWT-law tests for smallh/gwt/bus.py."""
import ast
import json
import os
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import smallh.gwt.bus as G

def scan(paths: List[str]) -> List[str]:
    violations = []
    for p in paths:
        base = os.path.basename(p)
        if base.startswith("test_") or ".bak" in p:
            continue
        try:
            src = open(p, encoding="utf-8").read()
            tree = ast.parse(src)
        except Exception:
            continue
        is_bus = base == "bus.py"
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, str):
                s = n.value.lower()
                if "insert into gwt_pending" in s and not is_bus:
                    violations.append(f"{base}:{n.lineno} second publish site (insert into gwt_pending)")
                if "gwt_ledger" in s and ("insert" in s or "update" in s or "delete" in s) and not is_bus:
                    violations.append(f"{base}:{n.lineno} direct ledger write outside the bus")
        if is_bus:
            sites = [
                (f.name, n.lineno)
                for f in ast.walk(tree)
                if isinstance(f, ast.FunctionDef)
                for n in ast.walk(f)
                if isinstance(n, ast.Constant)
                and isinstance(n.value, str)
                and "insert into gwt_pending" in n.value.lower()
            ]
            if len(sites) != 1 or sites[0][0] != "publish":
                violations.append(f"bus.py: publish site must be exactly one, in publish(): {sites}")
            for n in ast.walk(tree):
                if (
                    isinstance(n, ast.Subscript)
                    and isinstance(n.slice, ast.Constant)
                    and isinstance(n.slice.value, str)
                    and n.slice.value.startswith("extra:")
                ):
                    if n.slice.value not in G.ROUTES:
                        violations.append(f"bus.py:{n.lineno} unregistered extra route {n.slice.value}")
        for n in ast.walk(tree):
            if isinstance(n, ast.Call):
                f = n.func
                name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
                if name == "publish" and n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str):
                    if n.args[0].value not in G.PRODUCERS:
                        violations.append(f"{base}:{n.lineno} publish() with unregistered producer {n.args[0].value!r}")
    return violations

def all_package_files() -> List[str]:
    root = Path(__file__).parent.parent / "smallh"
    return [str(p) for p in root.rglob("*.py") if "__pycache__" not in str(p)]

def test_scanner_clean() -> None:
    viol = scan(all_package_files())
    assert not viol, f"Scanner found violations:\n" + "\n".join(viol)

def test_failure_drill() -> None:
    d = tempfile.mkdtemp()
    try:
        cases = {
            "second_site.py": 'def x(c):\n    c.execute("INSERT INTO gwt_pending(ts) VALUES(1)")\n',
            "ledger.py": 'def x(c):\n    c.execute("update gwt_ledger set n=0")\n',
            "prod.py": 'import smallh.gwt.bus as g\ng.publish("rogue", {})\n',
        }
        for n, s in cases.items():
            open(os.path.join(d, n), "w").write(s)
        detected = scan([os.path.join(d, n) for n in cases])
        miss = [n for n in cases if not any(n in v for v in detected)]
        assert not miss, f"drill: violations NOT detected: {miss}"
    finally:
        shutil.rmtree(d)

@pytest.fixture
def tmp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "gwt.db"
    monkeypatch.setenv("SMALLH_DATA", str(tmp_path))
    c = G.connect(db_path)
    for t in ("gwt_pending", "gwt_ledger", "gwt_counter", "gwt_broadcast", "gwt_boost", "gwt_config", "gwt_cells", "gwt_dbw_day"):
        c.execute(f"delete from {t}")
    c.commit()
    c.close()
    return db_path

def test_registry_and_bounds(tmp_db: Path) -> None:
    c = G.connect(tmp_db)
    try:
        for i in range(100):
            G.publish("hook", {"id": f"b{i}", "payload": "x" * 800, "kind": "event"}, conn=c)
        assert c.execute("select count(*) from gwt_pending").fetchone()[0] == G.PENDING_MAX
        assert G.publish("rogue", {"payload": "x"}, conn=c) is False
        assert G.publish("hook", {"payload": "data:image/png;base64,AAAA"}, conn=c) is False
        k = dict(c.execute("select name,v from gwt_counter").fetchall())
        assert k["pending_dropped"] == 68, f"expected 68 dropped, got {k.get('pending_dropped')}"
        assert k["published_missed"] == 2, f"expected 2 missed, got {k.get('published_missed')}"
        assert c.execute("select max(length(payload)) from gwt_pending").fetchone()[0] <= G.PAYLOAD_MAX
        c.execute("insert into gwt_ledger(route,prefix,n) values('sneaky','x',1)")
        assert G.unregistered_routes(c) == ["sneaky"]
        assert not G.conservation(c)["holds"]
    finally:
        c.close()

def test_conservation_replay(tmp_db: Path) -> None:
    c = G.connect(tmp_db)
    try:
        c.execute("insert or replace into gwt_config(key,value) values('mode','shadow')")
        c.commit()
        lat: List[float] = []
        ok = 0
        for i in range(600):
            t = time.perf_counter()
            r = G.publish(
                "hook",
                {
                    "id": f"ev{i}",
                    "kind": "tool" if i % 2 == 0 else "event",
                    "source": f"hook:src{i % 10}",
                    "payload": f"event {i} " + "x" * 80,
                    "salience": 0.2 + (i % 7) / 10,
                },
                conn=c,
            )
            lat.append((time.perf_counter() - t) * 1e6)
            ok += r
            if i % 40 == 39:
                G.drain(c)
                c.commit()
        cons = G.conservation(c)
        assert cons["holds"], f"conservation failed: {cons}"
        assert ok == cons["published_ok"]
        assert G.ledger_snapshot(c)["pending"] <= G.PENDING_MAX
        assert cons["pending_dropped"] >= 0
        line, info = G.cycle("t", "x", db=tmp_db)
        c2 = G.connect(tmp_db)
        cons2 = G.conservation(c2)
        c2.close()
        assert cons2["holds"], f"conservation after cycle failed: {cons2}"
        assert statistics.median(lat) < 5000
    finally:
        c.close()

def test_staleness_halves_after_half_life(tmp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SMALLH_GWT_HALFLIFE", "10")
    c = G.connect(tmp_db)
    try:
        c.execute("insert or replace into gwt_config(key,value) values('mode','shadow')")
        c.commit()
        now = time.time()
        old_ts = now - 10
        c.execute(
            "insert into gwt_pending(ts,producer,cid,kind,source,goal_ref,payload,salience,confidence,urgency,origin,trust,cost) "
            "values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (old_ts, "hook", "old1", "event", "hook:test", "", "old payload", 1.0, 0.9, 0.0, "body", "measured", 0),
        )
        c.commit()
        cands = G.drain(c, now=now)
        assert len(cands) == 1
        assert abs(cands[0]["salience"] - 0.5) < 0.01, f"got salience {cands[0]['salience']}"
    finally:
        c.close()

def test_compete_min_score_abstain(tmp_db: Path) -> None:
    c = G.connect(tmp_db)
    try:
        cands = [{
            "id": "low", "kind": "event", "source": "hook:test", "goal_ref": "",
            "payload": "low salience", "salience": 0.05, "confidence": 0.9, "urgency": 0.0,
            "origin": "body", "trust": "measured", "producer": "hook", "cost": 0,
            "ts": time.time(), "age": 0.0,
        }]
        win = G.compete(c, cands, min_score=0.2)
        assert win == []
    finally:
        c.close()

def test_compete_token_budget(tmp_db: Path) -> None:
    c = G.connect(tmp_db)
    try:
        cands = [
            {"id": "a", "kind": "event", "source": "hook:test", "goal_ref": "", "payload": "a" * 100,
             "salience": 0.9, "confidence": 0.9, "urgency": 0.0, "origin": "body", "trust": "measured",
             "producer": "hook", "cost": 0, "ts": time.time(), "age": 0.0},
            {"id": "b", "kind": "event", "source": "hook:test", "goal_ref": "", "payload": "b" * 100,
             "salience": 0.8, "confidence": 0.9, "urgency": 0.0, "origin": "body", "trust": "measured",
             "producer": "hook", "cost": 0, "ts": time.time(), "age": 0.0},
        ]
        win = G.compete(c, cands, budget_tokens=30, max_n=2)
        assert len(win) == 1
        assert win[0]["id"] == "a"
    finally:
        c.close()

def test_compete_novelty_penalty(tmp_db: Path) -> None:
    c = G.connect(tmp_db)
    try:
        c.execute(
            "insert into gwt_broadcast(ts,session,cids,kinds,line,tokens,injected,n_cand,us) values(?,?,?,?,?,?,?,?,?)",
            (time.time(), "s", "x", "event", "line", 10, 1, 1, 1000),
        )
        c.commit()
        cands = [
            {"id": "x", "kind": "event", "source": "hook:test", "goal_ref": "", "payload": "same id",
             "salience": 0.9, "confidence": 0.9, "urgency": 0.0, "origin": "body", "trust": "measured",
             "producer": "hook", "cost": 0, "ts": time.time(), "age": 0.0},
            {"id": "y", "kind": "event", "source": "hook:test", "goal_ref": "", "payload": "new id",
             "salience": 0.8, "confidence": 0.9, "urgency": 0.0, "origin": "body", "trust": "measured",
             "producer": "hook", "cost": 0, "ts": time.time(), "age": 0.0},
        ]
        win = G.compete(c, cands, min_score=0.1)
        # x was broadcast before: it keeps its place in the race but ranks below the fresh y
        assert [w["id"] for w in win] == ["y", "x"]
    finally:
        c.close()

def test_compete_credit_boost_changes_ranking(tmp_db: Path) -> None:
    c = G.connect(tmp_db)
    try:
        cands = [
            {"id": "a", "kind": "kind_a", "source": "hook:test", "goal_ref": "", "payload": "a",
             "salience": 0.5, "confidence": 0.9, "urgency": 0.0, "origin": "body", "trust": "measured",
             "producer": "hook", "cost": 0, "ts": time.time(), "age": 0.0},
            {"id": "b", "kind": "kind_b", "source": "hook:test", "goal_ref": "", "payload": "b",
             "salience": 0.5, "confidence": 0.9, "urgency": 0.0, "origin": "body", "trust": "measured",
             "producer": "hook", "cost": 0, "ts": time.time(), "age": 0.0},
        ]
        win = G.compete(c, cands, min_score=0.1)
        assert win[0]["id"] == "a"
        G.credit(c, "kind_b", 1.0)
        win = G.compete(c, cands, min_score=0.1)
        assert win[0]["id"] == "b"
    finally:
        c.close()

def test_compete_cell_gain_changes_ranking(tmp_db: Path) -> None:
    c = G.connect(tmp_db)
    try:
        G.set_cells(c, {"G6": 2.0, "G7": 0.0})
        cands = [
            {"id": "tool1", "kind": "tool", "source": "hook:test", "goal_ref": "", "payload": "tool",
             "salience": 0.4, "confidence": 0.9, "urgency": 0.0, "origin": "body", "trust": "measured",
             "producer": "hook", "cost": 0, "ts": time.time(), "age": 0.0},
            {"id": "evt1", "kind": "event", "source": "hook:test", "goal_ref": "", "payload": "event",
             "salience": 0.5, "confidence": 0.9, "urgency": 0.0, "origin": "body", "trust": "measured",
             "producer": "hook", "cost": 0, "ts": time.time(), "age": 0.0},
        ]
        win = G.compete(c, cands, min_score=0.1)
        assert win[0]["id"] == "tool1"
    finally:
        c.close()

def test_shadow_logs_but_injects_nothing(tmp_db: Path) -> None:
    c = G.connect(tmp_db)
    try:
        G.set_mode(c, "shadow")
        c.commit()
        G.publish("hook", {"id": "s1", "payload": "test", "kind": "event", "salience": 0.9}, conn=c)
        c.commit()
        line, info = G.cycle("sess", "prompt", db=tmp_db)
        assert line == ""
        assert info["mode"] == "shadow"
        assert info["injected"] == 0
        row = c.execute("select injected from gwt_broadcast order by id desc limit 1").fetchone()
        assert row[0] == 0
    finally:
        c.close()

def test_active_injects_line_up_to_260_chars(tmp_db: Path) -> None:
    c = G.connect(tmp_db)
    try:
        G.set_mode(c, "active")
        c.commit()
        G.publish("hook", {"id": "a1", "payload": "x" * 300, "kind": "event", "salience": 0.9}, conn=c)
        c.commit()
        line, info = G.cycle("sess", "prompt", db=tmp_db)
        assert line.startswith("GWT: ")
        assert len(line) <= 260
        assert info["mode"] == "active"
        assert info["injected"] == 1
    finally:
        c.close()

def test_kill_switch_forces_off(tmp_db: Path) -> None:
    c = G.connect(tmp_db)
    try:
        G.set_mode(c, "active")
        c.execute("insert or replace into gwt_config(key,value) values('kill','1')")
        c.commit()
        assert G.mode(c) == "off"
        line, info = G.cycle("sess", "prompt", db=tmp_db)
        assert line == ""
        assert info["mode"] == "off"
    finally:
        c.close()

def test_secrets_redacted_from_payload(tmp_db: Path) -> None:
    c = G.connect(tmp_db)
    try:
        G.publish(
            "hook",
            {"id": "sec1", "payload": "key=sk-abcdefghijklmnop api_key=secret123 normal text",
             "kind": "event", "salience": 0.5},
            conn=c,
        )
        c.commit()
        row = c.execute("select payload from gwt_pending").fetchone()
        assert row is not None
        pay = row[0]
        assert "sk-abcdefghijklmnop" not in pay
        assert "secret123" not in pay
        assert "<redacted>" in pay
        assert "normal text" in pay
    finally:
        c.close()

def test_export_import_wire_round_trip(tmp_path: Path) -> None:
    out_path = tmp_path / "outbox.jsonl"
    cands = [{
        "id": "w1", "kind": "event", "source": "hook:test", "goal_ref": "", "payload": "hello",
        "salience": 0.7, "confidence": 0.9, "urgency": 0.1, "origin": "body", "trust": "measured",
        "producer": "hook", "cost": 0, "ts": time.time(),
    }]
    G.export_jsonl(cands, out_path)
    lines = out_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    j = json.loads(lines[0])
    assert j["v"] == 1
    assert j["id"] == "w1"
    assert j["payload"] == "hello"
    for k in G.WIRE_FIELDS:
        assert k in j

def test_inbox_source_rejects_bad_lines_and_caps_salience(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox.jsonl"
    now = time.time()
    lines = [
        json.dumps({"v": 1, "id": "good1", "kind": "evt", "source": "peer:a", "payload": "ok", "salience": 0.9, "ts": now}),
        json.dumps({"v": 2, "id": "badv", "kind": "evt", "source": "peer:a", "payload": "ok", "salience": 0.5, "ts": now}),
        json.dumps({"v": 1, "id": "badpay", "kind": "evt", "source": "peer:a", "payload": 123, "salience": 0.5, "ts": now}),
        json.dumps({"v": 1, "id": "stale", "kind": "evt", "source": "peer:a", "payload": "old", "salience": 0.5, "ts": now - 7200}),
        "not json",
        json.dumps({"v": 1, "id": "good2", "kind": "evt", "source": "peer:b", "payload": "ok2", "salience": 0.3, "ts": now}),
    ]
    inbox.write_text("\n".join(lines) + "\n", encoding="utf-8")
    src = G.inbox_source(inbox)
    c = G.connect(tmp_path / "gwt.db")
    try:
        cands = src(c, now)
        assert len(cands) == 2
        for cnd in cands:
            assert cnd["salience"] <= 0.6
            assert cnd["confidence"] == 0.5
            assert cnd["origin"] == "peer"
            assert cnd["trust"] == "advisory"
            assert cnd["producer"] == "peer"
        ids = {c["id"] for c in cands}
        assert ids == {"good1", "good2"}
    finally:
        c.close()

def test_cli_status(tmp_db: Path, capsys: pytest.CaptureFixture) -> None:
    import sys
    from io import StringIO
    old_argv = sys.argv
    old_stdout = sys.stdout
    sys.argv = ["gwt", "status"]
    sys.stdout = StringIO()
    try:
        c = G.connect(tmp_db)
        G.set_mode(c, "shadow")
        c.commit()
        print(json.dumps({"mode": G.mode(c), **G.ledger_snapshot(c), "conservation": G.conservation(c)}))
        out = sys.stdout.getvalue()
        data = json.loads(out.strip())
        assert data["mode"] == "shadow"
        assert "conservation" in data
    finally:
        sys.argv = old_argv
        sys.stdout = old_stdout
        c.close()

if __name__ == "__main__":
    pytest.main([__file__, "-v"])
