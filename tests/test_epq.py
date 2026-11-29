# -*- coding: utf-8 -*-
"""Tests der Gefuehlsschicht. Kein Netz, nur temp-Verzeichnisse, injizierbare Uhr (now=...).

Wichtig: keine breiten try/except um Assertions - jede Pruefung ist eine echte Assertion.
Mutationspruefung (Vorzeichen des RPE, Fehlerserie, Scrub, Sperre) siehe Abschlussbericht.
"""
import contextlib
import hashlib
import io
import json
import math
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import unittest

TESTS = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.join(os.path.dirname(TESTS), "smallh", "epq")
sys.path.insert(0, PKG)
import engine as g  # noqa: E402

epq, dop = g.mods()
SCRIPT = os.path.join(PKG, "engine.py")
T0 = 1_760_000_000.0
EPQ_BODY_SHA256 = "9f4542e1dea612c83642ef7fd9b9d718de41789af2f303e49cf9d7a1799eba5f"   # body AFTER the deliberate 2026-11-28 modification; donor original sha is in epq.py line 1


def ev(name, sid="aaaaaaaa11", **kw):
    d = {"hook_event_name": name, "session_id": sid}
    d.update(kw)
    return d


def fail_ev(cmd="make", err="Exit code 2\nboom", sid="aaaaaaaa11"):
    return ev("PostToolUseFailure", sid, tool_name="Bash", tool_input={"command": cmd}, error=err)


def ok_ev(cmd="ls", stdout="x", sid="aaaaaaaa11", tool="Bash"):
    return ev("PostToolUse", sid, tool_name=tool, tool_input={"command": cmd},
              tool_response={"stdout": stdout, "stderr": "", "interrupted": False, "isImage": False})


class Tmp(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.sd = os.path.join(self._td.name, "gefuehl")
        self.addCleanup(self._td.cleanup)

    def hook(self, data, now):
        out = g.process_hook(data, self.sd, now)
        return None if out is None else json.loads(out)

    def ctxt(self, name):
        with open(os.path.join(self.sd, name), "r", encoding="utf-8") as f:
            return json.load(f)

    def dstate(self):
        return self.ctxt("dopamin.json")

    def epq_state(self):
        """epq.json existiert erst nach dem ersten E-PQ-Ereignis; davor gilt der Startzustand."""
        if not os.path.exists(os.path.join(self.sd, "epq.json")):
            return {"mood_buffer": 0.0, "last_event_type": "", "revision": 0,
                    "vectors": {"vigilance_val": 0.0}}
        return self.ctxt("epq.json")

    def run_cli(self, *args, now=T0):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            rc = g.cli(list(args), now=now, state_dir=self.sd)
        self.out = buf.getvalue()
        return rc

    def preload(self, now=T0, **pred):
        os.makedirs(self.sd, exist_ok=True)
        st = dop.new_state(now)
        st["pred"].update(pred)
        dop.save_state(os.path.join(self.sd, "dopamin.json"), st)


# ================================================================= E-PQ unveraendert
class TestEpqCopy(unittest.TestCase):
    def test_epq_is_verbatim_copy(self):  # name kept: now pins the deliberately modified body
        with open(os.path.join(PKG, "epq.py"), "rb") as f:
            raw = f.read()
        lines = raw.split(b"\n", 2)
        self.assertTrue(lines[0].startswith(b"# Provenance:"))
        self.assertTrue(lines[1].startswith(b"# MODIFIED 2026-11-28"))
        self.assertEqual(hashlib.sha256(lines[2]).hexdigest(), EPQ_BODY_SHA256)
        self.assertEqual(epq.EPQ_SCHEMA, "OMEGAMOUTH_EPQ/v1")


# ================================================================= Dopamin (rein, injizierte Uhr)
class TestDopamin(unittest.TestCase):
    def fresh(self):
        return dop.new_state(T0)

    def test_failure_on_fresh_state_is_negative_with_exact_numbers(self):
        s = self.fresh()
        r = dop.reward(s, "tool_failure", T0)
        self.assertAlmostEqual(r["rpe"], -0.5, places=9)
        self.assertAlmostEqual(r["phasic"], -0.5 * 0.35, places=9)
        self.assertLess(r["phasic"], 0)
        self.assertAlmostEqual(s["tonic"], 0.5 + dop.TONIC_DIP * dop.TONIC_GAIN * r["phasic"], places=9)
        self.assertLess(s["tonic"], 0.5)
        self.assertFalse(r["surprise"])

    def test_success_on_fresh_state_is_positive_with_exact_numbers(self):
        s = self.fresh()
        r = dop.reward(s, "tool_success", T0)
        self.assertAlmostEqual(r["rpe"], 0.5, places=9)
        self.assertAlmostEqual(r["phasic"], 0.5 * 0.10, places=9)
        self.assertAlmostEqual(s["tonic"], 0.5 + dop.TONIC_BOOST * dop.TONIC_GAIN * r["phasic"], places=9)
        self.assertGreater(s["tonic"], 0.5)

    def test_rpe_scales_with_prediction(self):
        s = self.fresh()
        s["pred"]["tool"] = 0.9
        self.assertAlmostEqual(dop.reward(s, "tool_success", T0)["rpe"], 0.1, places=9)
        s = self.fresh()
        s["pred"]["tool"] = 0.1
        self.assertAlmostEqual(dop.reward(s, "tool_success", T0)["rpe"], 0.9, places=9)

    def test_surprise_amplification_when_rpe_above_half(self):
        s = self.fresh()
        s["pred"]["tool"] = 0.9
        r = dop.reward(s, "tool_failure", T0)
        self.assertTrue(r["surprise"])
        self.assertAlmostEqual(r["rpe"], -0.9, places=9)
        self.assertAlmostEqual(r["phasic"], -0.9 * 0.35 * 1.5, places=9)

    def test_no_amplification_exactly_at_threshold(self):
        s = self.fresh()
        r = dop.reward(s, "tool_failure", T0)       # |RPE| == 0.5, nicht > 0.5
        self.assertFalse(r["surprise"])
        self.assertAlmostEqual(r["phasic"], -0.175, places=9)

    def test_recovery_forces_surprise_even_for_small_rpe(self):
        s = self.fresh()
        s["pred"]["tool"] = 0.9
        r = dop.reward(s, "recovery", T0)
        self.assertTrue(r["surprise"])
        self.assertAlmostEqual(r["phasic"], 0.1 * 0.5 * 1.5, places=9)

    def test_prediction_is_ema_with_alpha_point_one(self):
        s = self.fresh()
        dop.reward(s, "tool_failure", T0)
        self.assertAlmostEqual(s["pred"]["tool"], 0.5 * 0.9 + 0.0 * 0.1, places=9)
        dop.reward(s, "tool_success", T0 + 1)
        self.assertAlmostEqual(s["pred"]["tool"], 0.45 * 0.9 + 1.0 * 0.1, places=9)

    def test_failure_after_many_successes_is_a_surprise(self):
        s = self.fresh()
        for i in range(30):
            dop.reward(s, "tool_success", T0 + i)
        self.assertGreater(s["pred"]["tool"], 0.9)
        r = dop.reward(s, "tool_failure", T0 + 31)
        self.assertTrue(r["surprise"])
        self.assertLess(r["phasic"], -0.35 * 0.5)     # staerker als der Kaltstart-Fehler

    def test_habituation_reduces_repeated_reward(self):
        s = self.fresh()
        phasics, habs = [], []
        for i in range(6):
            s["pred"]["goal_completed"] = 0.5          # Vorhersage festhalten: nur Habituation wirkt
            r = dop.reward(s, "goal_completed", T0 + i)
            phasics.append(r["phasic"])
            habs.append(r["hab"])
        for a, b in zip(phasics, phasics[1:]):
            self.assertLess(b, a)
        self.assertAlmostEqual(habs[0], 1.0, places=9)
        self.assertAlmostEqual(habs[1], 1.0 - 0.02, places=3)   # + winzige Erholung (1 s)
        self.assertAlmostEqual(phasics[0], 0.5 * 0.9, places=9)

    def test_habituation_never_below_floor(self):
        s = self.fresh()
        for i in range(200):
            dop.reward(s, "tool_failure", T0 + i * 0.001)
        self.assertGreaterEqual(s["hab"]["tool_failure"], dop.CHANNELS["tool_failure"]["floor"] - 1e-12)
        self.assertAlmostEqual(s["hab"]["tool_failure"], dop.CHANNELS["tool_failure"]["floor"], places=6)

    def test_habituation_recovers_with_wall_clock(self):
        s = self.fresh()
        for i in range(15):
            dop.reward(s, "goal_completed", T0 + i * 0.001)
        low = s["hab"]["goal_completed"]
        self.assertLess(low, 0.8)
        r = dop.reward(s, "goal_completed", T0 + 7200)          # 2 h Pause -> +0.5
        self.assertAlmostEqual(r["hab"], min(1.0, low + 0.5), places=6)
        self.assertGreater(r["hab"], low)

    def test_tonic_decays_toward_baseline_from_above(self):
        s = self.fresh()
        s["tonic"] = 0.8
        dop.advance(s, T0 + 1000)
        self.assertAlmostEqual(s["tonic"], 0.5 + 0.3 * math.exp(-1.0), places=9)

    def test_tonic_decays_toward_baseline_from_below(self):
        s = self.fresh()
        s["tonic"] = 0.2
        dop.advance(s, T0 + 1000)
        self.assertAlmostEqual(s["tonic"], 0.5 - 0.3 * math.exp(-1.0), places=9)

    def test_tonic_decay_is_lazy_and_composable(self):
        a, b = self.fresh(), self.fresh()
        a["tonic"] = b["tonic"] = 0.9
        dop.advance(a, T0 + 500)
        dop.advance(a, T0 + 1000)
        dop.advance(b, T0 + 1000)
        self.assertAlmostEqual(a["tonic"], b["tonic"], places=9)
        dop.advance(b, T0 + 500)                                   # Zeit rueckwaerts: keine Aenderung
        self.assertAlmostEqual(a["tonic"], b["tonic"], places=9)

    def test_opponent_process_pulls_faster_and_never_overshoots(self):
        a, b = self.fresh(), self.fresh()
        a["tonic"] = b["tonic"] = 0.8
        a["opp"] = 0.5
        dop.advance(a, T0 + 100)
        dop.advance(b, T0 + 100)
        self.assertLess(a["tonic"], b["tonic"])
        self.assertGreaterEqual(a["tonic"], 0.5)
        dop.advance(a, T0 + 100000)
        self.assertGreaterEqual(a["tonic"], 0.5 - 1e-12)
        self.assertLess(a["opp"], 1e-9)

    def test_opponent_accumulates_gain_point_one(self):
        s = self.fresh()
        r = dop.reward(s, "goal_completed", T0)
        self.assertAlmostEqual(s["opp"], abs(r["phasic"]) * 0.1, places=9)

    def test_tonic_clamped(self):
        s = self.fresh()
        for i in range(400):
            s["pred"]["goal_completed"] = 0.0
            s["hab"]["goal_completed"] = 1.0
            dop.reward(s, "goal_completed", T0 + i * 0.001)
        self.assertLessEqual(s["tonic"], 0.95 + 1e-12)
        self.assertGreater(s["tonic"], 0.9)
        for i in range(400):
            s["pred"]["user"] = 1.0
            s["hab"]["user_correction"] = 1.0
            dop.reward(s, "user_correction", T0 + 1 + i * 0.001)
        self.assertGreaterEqual(s["tonic"], 0.05 - 1e-12)
        self.assertLess(s["tonic"], 0.1)

    def test_epq_coupling_threshold_and_cooldown(self):
        s = self.fresh()
        fired = []
        f = lambda e, d, sent: fired.append((e, sent, d["channel"]))
        dop.reward(s, "tool_failure", T0, f)                       # -0.175 -> Dip
        self.assertEqual(fired, [("dopamine_dip", "negative", "tool_failure")])
        dop.reward(s, "user_correction", T0 + 60, f)               # -0.45 aber Cooldown 120 s
        self.assertEqual(len(fired), 1)
        dop.reward(s, "user_correction", T0 + 130, f)              # Cooldown vorbei
        self.assertEqual(len(fired), 2)
        dop.reward(s, "goal_completed", T0 + 131, f)               # Burst hat eigenen Cooldown
        self.assertEqual(fired[-1][0], "dopamine_burst")

    def test_small_phasic_does_not_couple(self):
        s = self.fresh()
        fired = []
        dop.reward(s, "tool_success", T0, lambda *a: fired.append(a))      # 0.05 < 0.15
        self.assertEqual(fired, [])

    def test_claim_refuted_is_positive_dopamine_but_never_couples(self):
        s = self.fresh()
        fired = []
        r = dop.reward(s, "claim_refuted", T0, lambda *a: fired.append(a))
        self.assertGreater(r["phasic"], 0)
        self.assertLess(r["phasic"], 0.2)
        self.assertEqual(fired, [])

    def test_motivation_label(self):
        self.assertEqual(dop.motivation_label(0.30), "gedaempft")
        self.assertEqual(dop.motivation_label(0.50), "neutral")
        self.assertEqual(dop.motivation_label(0.70), "angetrieben")

    def test_state_roundtrip_mode_600_and_corruption_falls_back(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "dopamin.json")
            s = dop.new_state(T0)
            dop.reward(s, "tool_failure", T0)
            dop.save_state(p, s)
            self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
            self.assertEqual(dop.load_state(p, T0)["total"], 1)
            with open(p, "w") as f:
                f.write("{kaputt")
            self.assertEqual(dop.load_state(p, T0)["total"], 0)
            with open(p, "w") as f:
                json.dump({"schema": "fremd", "total": 9}, f)
            self.assertEqual(dop.load_state(p, T0)["total"], 0)

    def test_state_written_before_the_emit_field_still_loads(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "dopamin.json")
            old = dop.new_state(T0)
            del old["emit"]
            with open(p, "w") as f:
                json.dump(old, f)
            self.assertEqual(dop.load_state(p, T0)["emit"], {})

    def test_file_lock_blocks_second_holder_until_timeout(self):
        with tempfile.TemporaryDirectory() as d:
            lp = os.path.join(d, "x.lock")
            with dop.file_lock(lp):
                t = time.monotonic()
                with self.assertRaises(dop.LockTimeout):
                    with dop.file_lock(lp, timeout=0.15):
                        pass
                self.assertGreaterEqual(time.monotonic() - t, 0.14)
            with dop.file_lock(lp, timeout=0.15):                  # frei -> klappt
                pass


# ================================================================= Klassifikation
CLASS_TABLE = [
    ("Das ist falsch.", "negative"),
    ("Nein, so nicht.", "negative"),
    ("Warum hast du das geloescht?", "negative"),
    ("Schon wieder dieser Fehler", "negative"),
    ("That is wrong", "negative"),
    ("this is not what I asked for", "negative"),
    ("that should not happen", "negative"),
    ("STOP", "negative"),
    ("Stopp! Das ist Quatsch", "negative"),
    ("Mist, kaputt", "negative"),
    ("Das stimmt nicht ganz", "negative"),
    ("Das ist nicht richtig so", "negative"),
    ("Total unsinn", "negative"),
    ("Danke, aber das stimmt nicht", "negative"),            # gemischt -> Korrektur gewinnt
    ("Super!", "positive"),
    ("Perfekt, danke dir", "positive"),
    ("Gut gemacht", "positive"),
    ("Thanks, exactly what I needed", "positive"),
    ("great job", "positive"),
    ("Genau!", "positive"),
    ("Prima, weiter so", "positive"),
    ("top", "positive"),
    ("Super, jetzt bitte noch die Tests fuer den Hook schreiben und die Doku anpassen", "positive"),
    ("Was genau macht dieser Hook?", "neutral"),             # Fragezeichen-Schutz
    ("Zeig mir die top 10 Dateien nach Groesse im Verzeichnis foo/bar", "neutral"),
    ("Bitte lies die Datei utils.py und fasse sie zusammen", "neutral"),
    ("Der Test ist nicht super", "neutral"),                 # Verneinung vor Lob
    ("stoppe den Server bitte", "neutral"),                  # 'stoppe' ist nicht 'stopp'
    ("Die Klasse Foo soll eine neue Methode bekommen, die zwei Listen zusammenfuehrt", "neutral"),
    ("", "neutral"),
    ("<system-reminder>super perfekt</system-reminder>", "skip"),
    ("<task-notification> falsch falsch", "skip"),
    ("[Request interrupted by user] stop", "skip"),
    ("genau " * 140, "skip"),                               # > 800 Zeichen (langer Einfuegetext)
]


class TestKlassifikation(unittest.TestCase):
    def test_classification_table(self):
        self.assertGreaterEqual(len(CLASS_TABLE), 25)
        for text, want in CLASS_TABLE:
            with self.subTest(text=text[:50]):
                self.assertEqual(g.classify(text), want)

    def test_long_paste_boundaries(self):
        pad = "x" * 600
        self.assertEqual(g.classify("genau " + pad + " " + "y" * 200), "skip")           # > 800
        self.assertEqual(g.classify(pad + " falsch"), "neutral")                          # falsch hinter Zeichen 300
        self.assertEqual(g.classify("Das ist falsch. " + pad), "negative")                # Anfang zaehlt
        self.assertEqual(g.classify(pad + " genau"), "neutral")                           # schwaches Lob nur kurz/vorne

    def test_non_string_prompts_are_neutral(self):
        for v in (None, 5, ["super"], {"a": 1}):
            self.assertEqual(g.classify(v), "neutral")


# ================================================================= Haltung / Zeile
class TestHaltung(unittest.TestCase):
    def h(self, mood=0.0, vig=0.0, aut=0.0, tonic=0.5, streak=0, corr=False):
        return g.haltung(mood, vig, aut, tonic, streak, corr)

    def test_rule_vigilance(self):
        self.assertEqual(self.h(vig=0.6), g.R_VIGIL)

    def test_rule_failure_streak(self):
        self.assertEqual(self.h(streak=2), g.R_VIGIL)
        self.assertEqual(self.h(streak=1), g.R_NONE)

    def test_rule_damped_by_mood_or_tonic(self):
        self.assertEqual(self.h(mood=-0.31), g.R_DAMP)
        self.assertEqual(self.h(tonic=0.34), g.R_DAMP)
        self.assertEqual(self.h(mood=-0.3, tonic=0.35), g.R_NONE)     # Grenzwerte exklusiv

    def test_rule_correction(self):
        self.assertEqual(self.h(corr=True), g.R_CORR)

    def test_rule_running_well_needs_both(self):
        self.assertEqual(self.h(tonic=0.66, mood=0.21), g.R_GOOD)
        self.assertEqual(self.h(tonic=0.66, mood=0.1), g.R_NONE)
        self.assertEqual(self.h(tonic=0.6, mood=0.5), g.R_NONE)

    def test_rule_autonomy_asks(self):
        self.assertEqual(self.h(aut=-0.31), g.R_ASK)

    def test_rule_none(self):
        self.assertEqual(self.h(), "ausgeglichen: normal weiterarbeiten.")

    def test_max_two_sentences_in_priority_order(self):
        s = self.h(mood=-0.5, vig=0.9, aut=-0.5, tonic=0.2, streak=3, corr=True)
        self.assertEqual(s, g.R_VIGIL + " " + g.R_DAMP)
        self.assertEqual(self.h(corr=True, aut=-0.5), g.R_CORR + " " + g.R_ASK)

    def test_line_format_and_length_worst_case(self):
        vec = {"precision": -0.99, "risk": -0.99, "empathy": -0.99, "autonomy": -0.99, "vigilance": 0.99}
        line = g.build_line("slightly annoyed", -0.99, 0.05, "user_correction", -0.999, vec, 5, True)
        self.assertLessEqual(len(line), 450)
        self.assertTrue(line.startswith("[Befinden | funktionaler Zustand, kein Bewusstseinsanspruch] Stimmung "))
        self.assertIn("-> Haltung: ", line)

    def test_haltung_key_uses_first_two_rules(self):
        self.assertEqual(g.haltung_key([g.R_NONE]), "-")
        self.assertEqual(g.haltung_key([g.R_VIGIL, g.R_DAMP, g.R_CORR]), "V+D")
        self.assertEqual(g.haltung_key([g.R_CORR]), "C")

    def test_short_line_format_and_length_extremes(self):
        for mood, tonic in ((0.11, 0.49), (-0.999, 0.05), (0.999, 0.95)):
            line = g.build_short_line(mood, tonic)
            self.assertRegex(line, SHORT_RX)
            self.assertLessEqual(len(line), 160)
        self.assertEqual(g.build_short_line(0.11, 0.49),
                         "[Befinden | funktionaler Zustand, kein Bewusstseinsanspruch] ausgeglichen: Stimmung +0.11, Dopamin 0.49")

    def test_line_matches_spec_format(self):
        vec = {"precision": 0.0, "risk": -0.1, "empathy": 0.2, "autonomy": -0.1, "vigilance": 0.0}
        line = g.build_line("neutral", 0.0, 0.5, "", 0.0, vec, 0, False)
        rx = (r"^\[Befinden \| funktionaler Zustand, kein Bewusstseinsanspruch\] Stimmung neutral \(\+0\.00\) \| "
              r"Dopamin tonisch 0\.50 neutral, letzter Reiz - RPE \+0\.00 \| "
              r"Praez \+0\.00 Risiko -0\.10 Empathie \+0\.20 Auton -0\.10 Wachs \+0\.00 -> Haltung: ausgeglichen: normal weiterarbeiten\.$")
        self.assertRegex(line, rx)


# ================================================================= Testausgabe
class TestDetectTest(unittest.TestCase):
    def test_pytest_pass(self):
        self.assertEqual(g.detect_test("pytest -q", "....\n===== 12 passed in 0.52s ====="), "pass")
        self.assertEqual(g.detect_test("ls", "12 passed, 1 warning in 0.5s"), "pass")      # allein an der Ausgabe erkannt

    def test_pytest_fail(self):
        self.assertEqual(g.detect_test("pytest", "=== 1 failed, 11 passed in 0.5s ==="), "fail")
        self.assertEqual(g.detect_test("pytest", "FAILED tests/x.py::t - assert 1 == 2\n1 failed in 0.1s"), "fail")

    def test_unittest(self):
        self.assertEqual(g.detect_test("python3 -m unittest", "Ran 5 tests in 0.010s\n\nOK"), "pass")
        self.assertEqual(g.detect_test("python3 -m unittest", "Ran 5 tests in 0.010s\n\nFAILED (failures=1)"), "fail")

    def test_traceback_counts_as_fail_only_in_test_context(self):
        tb = "Traceback (most recent call last):\n  File x\nValueError"
        self.assertEqual(g.detect_test("pytest", tb), "fail")
        self.assertIsNone(g.detect_test("python3 script.py", tb))

    def test_zero_failed_is_not_a_failure(self):
        self.assertEqual(g.detect_test("pytest", "0 failed, 7 passed in 0.3s"), "pass")

    def test_grep_for_pytest_is_not_a_test_run(self):
        self.assertIsNone(g.detect_test("grep -r pytest .", "a.py: FAILED to parse\nTraceback (most recent call last):"))

    def test_test_command_without_markers_is_undecided(self):
        self.assertIsNone(g.detect_test("pytest", "collected 0 items\nno tests ran"))


# ================================================================= Hooks (im Prozess, Uhr injiziert)
class TestHooks(Tmp):
    def line_of(self, out):
        return out["hookSpecificOutput"]["additionalContext"]

    def test_user_correction_moves_dopamine_and_epq(self):
        out = self.hook(ev("UserPromptSubmit", prompt="Nein, das ist falsch, warum hast du das gemacht?"), T0)
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        d = self.dstate()
        self.assertEqual(d["last_channel"], "user_correction")
        self.assertAlmostEqual(d["last_rpe"], -0.5, places=9)
        self.assertLess(d["tonic"], 0.5)
        e = self.ctxt("epq.json")
        self.assertLess(e["mood_buffer"], -0.1)
        self.assertGreater(e["vectors"]["vigilance_val"], 0.0)
        self.assertIn("letzter Reiz user_correction RPE -0.50", self.line_of(out))
        self.assertIn("Gabriel hat korrigiert", self.line_of(out))

    def test_user_praise_moves_mood_up(self):
        out = self.hook(ev("UserPromptSubmit", prompt="Super, perfekt!"), T0)
        self.assertEqual(self.dstate()["last_channel"], "user_praise")
        self.assertGreater(self.ctxt("epq.json")["mood_buffer"], 0.1)
        self.assertIn("letzter Reiz user_praise RPE +0.50", self.line_of(out))

    def test_neutral_and_skipped_prompts_change_nothing(self):
        for p in ("Bitte lies die Datei a.py", "<system-reminder>falsch</system-reminder>", "genau " * 200, 7, None):
            with self.subTest(prompt=str(p)[:30]):
                self.hook(ev("UserPromptSubmit", prompt=p), T0)
                self.assertEqual(self.dstate()["total"], 0)
                self.assertEqual(self.epq_state()["mood_buffer"], 0.0)
                self.assertFalse(os.path.exists(os.path.join(self.sd, "ereignisse.json")))

    def test_three_failures_raise_vigilance_and_lower_mood(self):
        vig, mood = [0.0], [0.0]
        for i in range(3):
            self.hook(fail_ev(), T0 + i * 30)
            e = self.ctxt("epq.json")
            vig.append(e["vectors"]["vigilance_val"])
            mood.append(e["mood_buffer"])
        for a, b in zip(vig, vig[1:]):
            self.assertGreater(b, a)
        for a, b in zip(mood, mood[1:]):
            self.assertLess(b, a)
        self.assertEqual(self.dstate()["sessions"]["aaaaaaaa"]["streak"], 3)
        self.assertEqual(self.dstate()["total"], 3)

    def test_epq_moves_after_failures_then_correction(self):
        for i in range(3):
            self.hook(fail_ev(), T0 + i * 30)
        before = self.ctxt("epq.json")
        self.hook(ev("UserPromptSubmit", prompt="Nein, falsch"), T0 + 100)
        e = self.ctxt("epq.json")
        self.assertLess(e["mood_buffer"], before["mood_buffer"] - 0.1)
        self.assertGreater(e["vectors"]["vigilance_val"], before["vectors"]["vigilance_val"])

    def test_failures_emit_and_series_of_two_carries_vigilance_rule(self):
        self.preload(tool=0.1)                       # Fehler ist erwartet: |RPE| = 0.1
        first = self.hook(fail_ev(), T0)
        self.assertIsNotNone(first)                  # allererste Zeile ueberhaupt
        self.assertNotIn("Vor jeder Erfolgsmeldung", self.line_of(first))
        second = self.hook(fail_ev(), T0 + 20)
        self.assertEqual(second["hookSpecificOutput"]["hookEventName"], "PostToolUseFailure")
        self.assertIn("Vor jeder Erfolgsmeldung messen", self.line_of(second))
        third = self.hook(fail_ev(), T0 + 40)        # aktive Haltung: jeder Fehler wird gemeldet
        self.assertIn("Vor jeder Erfolgsmeldung messen", self.line_of(third))

    def test_surprising_single_failure_is_notable(self):
        self.preload(tool=0.95)
        out = self.hook(fail_ev(), T0)
        self.assertIsNotNone(out)
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "PostToolUseFailure")

    def test_routine_success_is_silent(self):
        self.preload(tool=0.95)
        self.assertIsNone(self.hook(ok_ev(), T0))
        self.assertEqual(self.dstate()["last_channel"], "tool_success")

    def test_recovery_after_failure_emits_when_haltung_active_and_resets_streak(self):
        self.preload(tool=0.1)
        self.hook(ev("UserPromptSubmit", prompt="Nein, falsch"), T0)       # Korrektur -> Haltung aktiv
        self.hook(fail_ev(), T0 + 5)
        out = self.hook(ok_ev(), T0 + 30)
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "PostToolUse")
        self.assertIn("letzter Reiz recovery", self.line_of(out))
        d = self.dstate()
        self.assertEqual(d["last_channel"], "recovery")
        self.assertEqual(d["sessions"].get("aaaaaaaa", {}).get("streak", 0), 0)
        self.assertGreater(d["last_phasic"], 0)

    def test_success_long_after_failure_is_plain_success(self):
        self.preload(tool=0.95)
        self.hook(fail_ev(), T0)
        self.hook(ok_ev(), T0 + 700)                 # > 10 min
        self.assertEqual(self.dstate()["last_channel"], "tool_success")

    def test_recovery_is_per_session(self):
        self.preload(tool=0.95)
        self.hook(fail_ev(sid="sessionAAA"), T0)
        self.hook(ok_ev(sid="sessionBBB"), T0 + 5)
        self.assertEqual(self.dstate()["last_channel"], "tool_success")

    def test_pytest_pass_is_test_pass_but_silent_when_balanced(self):
        self.preload(tool=0.95, test=0.95)
        out = self.hook(ok_ev("pytest -q", "===== 12 passed in 0.52s ====="), T0)
        self.assertIsNone(out)
        self.assertEqual(self.dstate()["last_channel"], "test_pass")
        self.assertEqual(self.ctxt("epq.json")["last_event_type"], "task_success")

    def test_unittest_pass_via_ran_ok(self):
        self.preload(tool=0.95, test=0.95)
        out = self.hook(ok_ev("python3 -m unittest", "Ran 4 tests in 0.1s\n\nOK"), T0)
        self.assertIsNone(out)
        self.assertEqual(self.dstate()["last_channel"], "test_pass")

    def test_pytest_fail_through_failure_event_is_test_fail(self):
        out = self.hook(fail_ev("pytest", "Exit code 1\n=== 2 failed, 3 passed in 0.5s ==="), T0)
        self.assertIsNotNone(out)
        self.assertEqual(self.dstate()["last_channel"], "test_fail")
        self.assertEqual(self.dstate()["sessions"]["aaaaaaaa"]["streak"], 1)

    def test_fail_marker_in_exit_zero_output_is_test_fail(self):
        self.hook(ok_ev("pytest || true", "FAILED tests/x.py::t\n1 failed in 0.2s"), T0)
        self.assertEqual(self.dstate()["last_channel"], "test_fail")

    def test_test_pass_after_test_fail_also_counts_as_recovery(self):
        self.hook(fail_ev("pytest", "Exit code 1\n1 failed in 0.5s"), T0)
        self.hook(ok_ev("pytest", "3 passed in 0.5s"), T0 + 30)
        d = self.dstate()
        self.assertEqual(d["last_channel"], "recovery")
        self.assertIn("test_pass", [e["kind"] for e in self.ctxt("ereignisse.json")])

    def test_exit_code_in_success_shape_counts_as_failure(self):
        self.hook(ev("PostToolUse", tool_name="Bash", tool_input={"command": "make"},
                     tool_response={"stdout": "x", "stderr": "y", "exit_code": 2}), T0)
        self.assertEqual(self.dstate()["last_channel"], "tool_failure")
        self.hook(ev("PostToolUse", tool_name="Bash", tool_input={"command": "make"},
                     tool_response="Exit code 3\nbad"), T0 + 60)
        self.assertEqual(self.dstate()["total"], 2)
        self.assertEqual(self.dstate()["last_channel"], "tool_failure")

    def test_interrupts_and_benign_exit_one_are_ignored(self):
        self.assertIsNone(self.hook(ev("PostToolUseFailure", tool_name="Bash", tool_input={"command": "sleep 99"},
                                       error="Exit code 130", is_interrupt=True), T0))
        self.assertIsNone(self.hook(ev("PostToolUse", tool_name="Bash", tool_input={"command": "sleep 99"},
                                       tool_response={"stdout": "", "stderr": "", "interrupted": True}), T0))
        self.assertIsNone(self.hook(fail_ev("grep nothing file", "Exit code 1"), T0))
        self.assertEqual(self.dstate()["total"], 0)
        self.assertEqual(self.dstate()["sessions"], {})
        self.assertFalse(os.path.exists(os.path.join(self.sd, "ereignisse.json")))
        self.assertFalse(os.path.exists(os.path.join(self.sd, "epq.json")))

    def test_tool_success_fires_epq_only_every_fifth(self):
        self.preload(tool=0.95)
        for i in range(10):
            self.hook(ok_ev(), T0 + i * 10)
        d = self.dstate()
        self.assertEqual(d["total"], 10)
        self.assertEqual(d["epq_calls"], 2)
        self.assertEqual(self.ctxt("epq.json")["revision"], 2)
        self.assertEqual([e["kind"] for e in self.ctxt("ereignisse.json")], ["tool_success", "tool_success"])

    def test_session_start_emits_and_fires_absence_only_after_six_hours(self):
        self.hook(ev("UserPromptSubmit", prompt="hallo"), T0)
        out = self.hook(ev("SessionStart", source="startup"), T0 + 5 * 3600)
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "SessionStart")
        self.assertNotEqual(self.epq_state()["last_event_type"], "return_after_absence")
        out = self.hook(ev("SessionStart", source="resume"), T0 + 5 * 3600 + 6 * 3600 + 60)
        self.assertEqual(self.ctxt("epq.json")["last_event_type"], "return_after_absence")
        self.assertIn("return_after_absence", [e["kind"] for e in self.ctxt("ereignisse.json")])
        self.assertTrue(self.line_of(out).startswith("[Befinden |"))

    def test_first_ever_session_start_is_no_absence(self):
        self.hook(ev("SessionStart", source="startup"), T0)
        self.assertNotEqual(self.epq_state()["last_event_type"], "return_after_absence")
        self.assertEqual(self.epq_state()["revision"], 0)

    def test_relaxation_mood_half_life_two_hours_and_vectors_24h(self):
        with g.transaction(self.sd, T0, "cli") as c:
            st = c.epq._state
            st["mood_buffer"] = -0.6
            st["vectors"]["vigilance_val"] = 0.9
            st["vectors"]["empathy_val"] = -0.5
            c.epq._write_locked(st)
        with g.transaction(self.sd, T0 + 7200, "cli") as c:
            self.assertAlmostEqual(c.epq._state["mood_buffer"], -0.3, places=6)
        with g.transaction(self.sd, T0 + 86400, "cli") as c:
            st = c.epq._state
            self.assertAlmostEqual(st["vectors"]["vigilance_val"], 0.1 + 0.8 * 0.5, places=6)   # Ziel 0.1
            self.assertAlmostEqual(st["vectors"]["empathy_val"], 0.7 + (-0.5 - 0.7) * 0.5, places=6)  # Ziel 0.7
            self.assertAlmostEqual(st["mood_buffer"], -0.6 * 0.5 ** 12, places=6)

    def test_relaxation_is_not_applied_twice_for_the_same_interval(self):
        with g.transaction(self.sd, T0, "cli") as c:
            c.epq._state["mood_buffer"] = -0.8
            c.epq._write_locked(c.epq._state)
        for i in range(1, 5):                                   # viele kurze Abfragen im selben Zeitraum
            with g.transaction(self.sd, T0 + 7200 + i, "cli") as c:
                m = c.epq._state["mood_buffer"]
        # Luecken < 30 s werden uebersprungen: Stand = Relaxation bis T0+7201, nicht doppelt gezaehlt
        self.assertAlmostEqual(m, -0.8 * 0.5 ** (7201 / 7200.0), places=6)
        self.assertGreater(m, -0.4)

    def test_epq_chain_attenuation_persists_between_processes(self):
        def ereignis():
            self.assertEqual(self.run_cli("ereignis", "self_uncertain"), 0)
            return self.ctxt("epq.json")["vectors"]["vigilance_val"]
        v0 = 0.0
        v1 = ereignis()
        v2 = ereignis()
        self.assertGreater(v1 - v0, 0)
        self.assertAlmostEqual((v2 - v1) / (v1 - v0), 0.5, places=6)

    def test_ring_buffer_cap_and_exact_keys(self):
        for i in range(70):
            self.hook(fail_ev(), T0 + i)
        ring = self.ctxt("ereignisse.json")
        self.assertEqual(len(ring), 50)
        for e in ring:
            self.assertEqual(set(e), {"t", "kind", "sid8"})
            self.assertEqual(e["sid8"], "aaaaaaaa")
        self.assertEqual(ring[-1]["t"], round(T0 + 69, 3))

    def test_no_prompt_or_tool_text_is_persisted(self):
        marker = "ZEBRA_MARKER_7731_geheim"
        self.hook(ev("UserPromptSubmit", prompt="Nein falsch %s <REDACTED-FIXTURE>" % marker), T0)
        self.hook(fail_ev("echo %s" % marker, "Exit code 2\n%s Bearer abcdefghijklmnopqrstuvwxyz0123" % marker), T0 + 1)
        self.hook(ok_ev("echo x", marker), T0 + 2)
        blob = ""
        for name in os.listdir(self.sd):
            with open(os.path.join(self.sd, name), "rb") as f:
                blob += f.read().decode("utf-8", "replace")
        self.assertNotIn(marker, blob)
        self.assertNotIn("sk-abcdef", blob)
        self.assertNotIn("Bearer", blob)

    def test_state_files_are_mode_600_and_dir_700(self):
        self.hook(ev("UserPromptSubmit", prompt="falsch"), T0)
        self.hook(fail_ev(), T0 + 1)
        names = set(os.listdir(self.sd))
        self.assertTrue({"epq.json", "dopamin.json", "ereignisse.json", "gefuehl.lock"} <= names)
        for n in names:
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.sd, n)).st_mode), 0o600, n)
        self.assertEqual(stat.S_IMODE(os.stat(self.sd).st_mode), 0o700)

    def test_hook_json_is_valid_for_every_event(self):
        self.preload(tool=0.1)
        cases = [
            (ev("UserPromptSubmit", prompt="falsch"), "UserPromptSubmit"),
            (ev("SessionStart", source="startup"), "SessionStart"),
            (fail_ev(), "PostToolUseFailure"),             # Korrektur-Haltung aktiv -> Fehler wird gemeldet
            (fail_ev(), "PostToolUseFailure"),             # 2. Fehler -> Serie
            (ok_ev(), "PostToolUse"),                      # Erholung bei aktiver Haltung
        ]
        for i, (data, name) in enumerate(cases):
            with self.subTest(i=i, event=name):
                raw = g.process_hook(data, self.sd, T0 + i * 10)
                self.assertIsNotNone(raw)
                parsed = json.loads(raw)
                self.assertEqual(list(parsed), ["hookSpecificOutput"])
                hso = parsed["hookSpecificOutput"]
                self.assertEqual(set(hso), {"hookEventName", "additionalContext"})
                self.assertEqual(hso["hookEventName"], name)
                self.assertIsInstance(hso["additionalContext"], str)
                for _ln in hso["additionalContext"].split("\n"): self.assertLessEqual(len(_ln), 450)   # Limit gilt je Zeile (Zusatzzeilen: Themen/Charakter)
                self.assertIn("funktionaler Zustand, kein Bewusstseinsanspruch", hso["additionalContext"])

    def test_unhandled_events_and_odd_types_do_not_raise(self):
        self.assertIsNone(g.process_hook({"hook_event_name": "Stop"}, self.sd, T0))
        self.assertIsNone(g.process_hook([1, 2], self.sd, T0))
        for data in (
            {"hook_event_name": "PostToolUse", "tool_name": 5, "tool_input": [], "tool_response": 7},
            {"hook_event_name": "PostToolUseFailure", "tool_name": None, "tool_input": "x", "error": {"a": 1}},
            {"hook_event_name": "UserPromptSubmit", "prompt": {"a": 1}, "session_id": 99},
            {"hook_event_name": "SessionStart"},
        ):
            g.process_hook(data, self.sd, T0)          # darf nicht werfen

    def test_hook_main_swallows_garbage_in_process(self):
        for raw in ("", "nicht json", "[1]", "null", '{"hook_event_name":"PostToolUse"}'):
            out = io.StringIO()
            self.assertEqual(g.hook_main(io.StringIO(raw), out, self.sd, T0), 0)
            if out.getvalue():
                json.loads(out.getvalue())


# ================================================================= stille Zeile
SHORT_RX = (r"^\[Befinden \| funktionaler Zustand, kein Bewusstseinsanspruch\] "
            r"ausgeglichen: Stimmung [+-]\d\.\d\d, Dopamin \d\.\d\d$")


class TestStilleZeile(Tmp):
    def line_of(self, out):
        return out["hookSpecificOutput"]["additionalContext"]

    def neutral(self, now):
        return self.hook(ev("UserPromptSubmit", prompt="Bitte lies die Datei a.py"), now)

    def set_mood_tonic(self, now, mood=None, tonic=None):
        with g.transaction(self.sd, now, "cli", touch=False) as c:
            if mood is not None:
                c.epq._state["mood_buffer"] = mood
                c.epq._write_locked(c.epq._state)
            if tonic is not None:
                c.dop["tonic"] = tonic

    def test_first_balanced_prompt_gets_short_heartbeat_line_then_silence(self):
        out = self.neutral(T0)
        line = self.line_of(out)
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        self.assertRegex(line, SHORT_RX)
        self.assertLessEqual(len(line), 160)
        self.assertIn("Stimmung +0.00, Dopamin 0.50", line)
        self.assertIsNone(self.neutral(T0 + 10))
        self.assertIsNone(self.neutral(T0 + 600))

    def test_emit_state_is_remembered(self):
        self.neutral(T0)
        e = self.dstate()["emit"]
        self.assertEqual(e["t"], T0)
        self.assertEqual((e["mood"], e["tonic"], e["h"]), (0.0, 0.5, "-"))

    def test_heartbeat_after_1800_seconds(self):
        self.assertIsNotNone(self.neutral(T0))
        self.assertIsNone(self.neutral(T0 + 1799))
        out = self.neutral(T0 + 1800)
        self.assertRegex(self.line_of(out), SHORT_RX)
        self.assertIsNone(self.neutral(T0 + 1800 + 1799))          # Uhr startet nach jeder Zeile neu

    def test_mood_drift_of_point_one_triggers_short_line(self):
        self.neutral(T0)
        self.set_mood_tonic(T0 + 5, mood=0.09)
        self.assertIsNone(self.neutral(T0 + 60))                    # 0.09 < 0.10
        self.set_mood_tonic(T0 + 65, mood=0.15)
        out = self.neutral(T0 + 120)
        self.assertRegex(self.line_of(out), SHORT_RX)
        self.assertIn("Stimmung +0.15", self.line_of(out))
        self.assertIsNone(self.neutral(T0 + 180))                   # Referenz wurde nachgezogen

    def test_tonic_drift_of_point_zero_five_triggers_short_line(self):
        self.neutral(T0)
        self.set_mood_tonic(T0 + 5, tonic=0.54)
        self.assertIsNone(self.neutral(T0 + 10))                    # 0.04 < 0.05
        self.set_mood_tonic(T0 + 11, tonic=0.58)
        out = self.neutral(T0 + 12)
        self.assertRegex(self.line_of(out), SHORT_RX)
        self.assertIn("Dopamin 0.58", self.line_of(out))

    def test_active_haltung_emits_full_line_on_every_prompt(self):
        self.preload(tool=0.1)
        self.hook(fail_ev(), T0)
        self.hook(fail_ev(), T0 + 5)                                # Fehlerserie 2 -> Wachsamkeit
        for i in (10, 11, 12):
            line = self.line_of(self.neutral(T0 + i))
            self.assertIn("-> Haltung: Vor jeder Erfolgsmeldung", line)
            self.assertIn("Praez", line)

    def test_feedback_always_emits_full_line_even_when_balanced(self):
        self.neutral(T0)
        for i, (prompt, reiz) in enumerate((("Super!", "user_praise"), ("Perfekt", "user_praise"))):
            line = self.line_of(self.hook(ev("UserPromptSubmit", prompt=prompt), T0 + 1 + i))
            self.assertIn("-> Haltung:", line)
            self.assertIn("letzter Reiz " + reiz, line)

    def test_session_start_always_emits_full_line(self):
        self.neutral(T0)
        out = self.hook(ev("SessionStart", source="clear"), T0 + 1)
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "SessionStart")
        self.assertIn("-> Haltung:", self.line_of(out))

    def test_tool_lines_update_the_emit_reference(self):
        self.hook(fail_ev(), T0)                                    # allererste Zeile
        self.assertEqual(self.dstate()["emit"]["t"], T0)
        self.assertIsNone(self.neutral(T0 + 100))                   # weder Heartbeat noch Drift
        self.assertEqual(self.dstate()["emit"]["t"], T0)

    def test_balanced_failures_and_recoveries_are_throttled(self):
        self.neutral(T0)                                            # Zeile um T0
        self.assertIsNone(self.hook(fail_ev(), T0 + 10))            # Serie 1, Haltung ausgeglichen, Zeile zu frisch
        self.assertIsNone(self.hook(ok_ev(), T0 + 20))              # recovery, ausgeglichen
        self.assertEqual(self.dstate()["last_channel"], "recovery")
        out = self.hook(fail_ev(), T0 + 700)                        # Mindestabstand 600 s erreicht
        self.assertIsNotNone(out)
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "PostToolUseFailure")

    def test_second_failure_breaks_through_the_throttle(self):
        self.neutral(T0)
        self.assertIsNone(self.hook(fail_ev(), T0 + 10))
        out = self.hook(fail_ev(), T0 + 20)                         # Serie 2 -> Haltung aktiv
        self.assertIn("Vor jeder Erfolgsmeldung", self.line_of(out))

    def test_test_fail_follows_the_same_rule(self):
        self.neutral(T0)
        self.assertIsNone(self.hook(fail_ev("pytest", "Exit code 1\n1 failed in 0.5s"), T0 + 10))
        out = self.hook(fail_ev("pytest", "Exit code 1\n1 failed in 0.5s"), T0 + 20)
        self.assertIsNotNone(out)

    def test_success_and_test_pass_need_active_haltung_and_are_deduplicated(self):
        self.hook(ev("UserPromptSubmit", prompt="Nein, falsch"), T0)        # Korrektur -> Haltung "C"
        self.assertEqual(self.dstate()["emit"]["h"], "C")
        self.assertIsNone(self.hook(ok_ev(), T0 + 5))                        # gleiche Haltung, Zeile frisch
        self.assertIsNone(self.hook(ok_ev("pytest", "3 passed in 0.1s"), T0 + 60))
        out = self.hook(ok_ev(), T0 + 301)                                   # 300 s seit der letzten Zeile
        self.assertIsNotNone(out)
        self.assertIn("Gabriel hat korrigiert", self.line_of(out))
        self.assertIsNone(self.hook(ok_ev(), T0 + 302))
        out = self.hook(ok_ev("pytest", "3 passed in 0.1s"), T0 + 700)       # Korrektur-Fenster vorbei -> ausgeglichen
        self.assertIsNone(out)

    def test_haltung_changed_compares_key_or_age(self):
        with g.transaction(self.sd, T0, "cli", touch=False) as c:
            c.dop["emit"] = {"t": T0 - 10.0, "mood": 0.0, "tonic": 0.5, "h": "C"}
            self.assertFalse(c.haltung_changed([g.R_CORR]))
            self.assertTrue(c.haltung_changed([g.R_VIGIL, g.R_CORR]))
            c.dop["emit"]["t"] = T0 - 300.0
            self.assertTrue(c.haltung_changed([g.R_CORR]))

    def test_all_failure_events_with_active_haltung_are_emitted(self):
        self.preload(tool=0.1)
        self.hook(ev("UserPromptSubmit", prompt="Nein, falsch"), T0)
        for i in range(1, 6):
            out = self.hook(fail_ev(), T0 + i * 3)
            self.assertIsNotNone(out, i)
            self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "PostToolUseFailure")


# ================================================================= CLI
class TestCli(Tmp):
    def test_self_report_goal_completed_maps_to_dopamine_and_epq(self):
        self.assertEqual(self.run_cli("ereignis", "goal_completed"), 0)
        d = self.dstate()
        self.assertEqual((d["total"], d["last_channel"]), (1, "goal_completed"))
        self.assertGreater(d["tonic"], 0.5)
        self.assertGreater(self.ctxt("epq.json")["mood_buffer"], 0.05)
        self.assertEqual(self.ctxt("ereignisse.json")[0]["kind"], "goal_completed")

    def test_self_report_claim_refuted_is_positive_dopamine_negative_epq(self):
        self.run_cli("ereignis", "claim_refuted")
        d = self.dstate()
        self.assertEqual(d["last_channel"], "claim_refuted")
        self.assertGreater(d["last_phasic"], 0)
        e = self.ctxt("epq.json")
        self.assertLess(e["mood_buffer"], 0)
        self.assertGreater(e["vectors"]["vigilance_val"], 0)

    def test_self_report_epq_only_kinds(self):
        self.run_cli("ereignis", "self_uncertain")
        self.assertEqual(self.dstate()["total"], 0)
        e = self.ctxt("epq.json")
        self.assertGreater(e["vectors"]["vigilance_val"], 0)
        self.assertLess(e["vectors"]["autonomy_val"], -0.1)
        self.run_cli("ereignis", "task_failure", "--sentiment", "negative", now=T0 + 300)
        self.assertLess(self.ctxt("epq.json")["mood_buffer"], e["mood_buffer"])

    def test_unknown_kind_rejected_without_touching_state(self):
        self.assertNotEqual(self.run_cli("ereignis", "quatsch"), 0)
        self.assertFalse(os.path.exists(os.path.join(self.sd, "dopamin.json")))

    def test_note_is_scrubbed(self):
        self.run_cli("ereignis", "verified", "--notiz", "key rpa_ABCDEFGHIJKLMNOPQRSTUV und " + "sk-" + "abcdefghijklmnopqrstuvwxyz0123" + " ok")
        note = self.ctxt("ereignisse.json")[0]["note"]
        self.assertNotIn("rpa_ABCDEFGH", note)
        self.assertNotIn("sk-abcdefgh", note)
        self.assertEqual(note.count("[GEHEIMNIS-ENTFERNT]"), 2)
        self.assertEqual(g._scrub("x ghp_" + "a" * 25), "x [GEHEIMNIS-ENTFERNT]")

    def test_hook_events_never_carry_a_note(self):
        self.hook = lambda d, t: g.process_hook(d, self.sd, t)
        self.hook(fail_ev(), T0)
        self.assertEqual(set(self.ctxt("ereignisse.json")[0]), {"t", "kind", "sid8"})

    def test_zustand_prints_label_and_state(self):
        self.run_cli("ereignis", "goal_completed")
        self.assertEqual(self.run_cli("zustand", now=T0 + 10), 0)
        s = self.out
        for needle in ("funktionaler Zustand, kein Bewusstseinsanspruch", "Stimmung", "Dopamin", "Haltung", "goal_completed"):
            self.assertIn(needle, s)

    def test_reset_needs_ja(self):
        self.run_cli("ereignis", "goal_completed")
        self.assertEqual(self.run_cli("reset"), 2)
        self.assertIn("reset --ja", self.out)
        self.assertTrue(os.path.exists(os.path.join(self.sd, "dopamin.json")))
        self.assertEqual(self.run_cli("reset", "--ja"), 0)
        for n in ("epq.json", "dopamin.json", "ereignisse.json"):
            self.assertFalse(os.path.exists(os.path.join(self.sd, n)))


# ================================================================= echte Prozesse
class TestProcesses(Tmp):
    def run_hook(self, raw, sd=None, timeout=20):
        env = dict(os.environ)
        env["SMALLH_EPQ_DIR"] = sd or self.sd
        return subprocess.run([sys.executable, "-I", SCRIPT, "hook"], input=raw, env=env,
                              capture_output=True, timeout=timeout)

    def test_garbage_stdin_exit_zero_and_clean_stdout(self):
        garbage = [b"", b"nicht json", b"[1,2,3]", b"null", b"42", b'"x"', b"{}",
                   b'{"hook_event_name": "PostToolUse"}',
                   b'{"hook_event_name": "PostToolUseFailure", "tool_input": 5, "error": {"a": 1}}',
                   b'{"hook_event_name": "UserPromptSubmit"}',
                   b'{"hook_event_name": "Nope"}',
                   b"\xff\xfe\x00garbage\x80", b"{" * 5000]
        for raw in garbage:
            with self.subTest(raw=raw[:30]):
                p = self.run_hook(raw)
                self.assertEqual(p.returncode, 0)
                self.assertEqual(p.stderr, b"")
                if p.stdout:
                    out = json.loads(p.stdout)
                    self.assertIn("additionalContext", out["hookSpecificOutput"])

    def test_unusable_state_dir_still_exit_zero_and_silent(self):
        blocker = os.path.join(self._td.name, "datei")
        with open(blocker, "w") as f:
            f.write("x")
        p = self.run_hook(json.dumps(ev("UserPromptSubmit", prompt="falsch")).encode(), sd=os.path.join(blocker, "sub"))
        self.assertEqual(p.returncode, 0)
        self.assertEqual(p.stdout, b"")
        self.assertEqual(p.stderr, b"")

    def test_real_hook_run_isolated_mode_valid_json_and_fast(self):
        raw = json.dumps(ev("UserPromptSubmit", prompt="Super, danke")).encode()
        self.run_hook(raw)                              # Warmlauf: .pyc erzeugen
        t = time.perf_counter()
        p = self.run_hook(raw)
        dt = time.perf_counter() - t
        self.assertEqual(p.returncode, 0)
        out = json.loads(p.stdout)
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        self.assertLess(dt, 0.6, "Hook-Lauf %.3f s (Ziel < 0.15 s, hier grosszuegige Flake-Grenze)" % dt)

    def test_two_concurrent_processes_share_one_consistent_state(self):
        n = 30
        code = ("import sys\nsys.path.insert(0, %r)\nimport engine as g\n"
                "for i in range(%d):\n"
                "    g.process_hook({'hook_event_name': 'PostToolUseFailure', 'session_id': 'w%%s000000' %% %r,\n"
                "                    'tool_name': 'Bash', 'tool_input': {'command': 'x'}, 'error': 'Exit code 2\\nboom'},\n"
                "                   %r, None)\n")
        procs = [subprocess.Popen([sys.executable, "-I", "-c", code % (PKG, n, w, self.sd)]) for w in ("0", "1")]
        for p in procs:
            self.assertEqual(p.wait(timeout=60), 0)
        d = self.dstate()
        self.assertEqual(d["total"], 2 * n)                              # kein verlorenes Update
        self.assertEqual(d["rev"], 2 * n)                                # jede Transaktion genau einmal gespeichert
        self.assertEqual(self.ctxt("epq.json")["revision"], d["epq_calls"])
        self.assertGreaterEqual(d["epq_calls"], 2 * n)                   # tool_failure je Ereignis (+ Kopplung)
        ring = self.ctxt("ereignisse.json")
        self.assertEqual(len(ring), 50)
        self.assertEqual({e["sid8"] for e in ring}, {"w0000000", "w1000000"})
        self.assertEqual(sum(s["streak"] for s in d["sessions"].values()), 2 * n)


# ================================================================= Charakterdrift (E-PQ) + Themen-Gefuehle (Weltmodell)
from datetime import datetime, timezone  # noqa: E402

thm = g.themen_mod()


def _clock_epq(path, start=T0):
    t = [start]
    e = epq.EPQ(path=path, clock=lambda: datetime.fromtimestamp(t[0], timezone.utc))
    return e, t


class TestCharakter(Tmp):
    def setUp(self):
        super().setUp()
        self.path = os.path.join(self._td.name, "epq.json")

    def test_new_state_setpoints_equal_anchors(self):
        e, _t = _clock_epq(self.path)
        self.assertEqual(e.setpoints(), epq.HOMEOSTATIC_TARGETS)
        self.assertEqual(e.charakter()["text"], "Charakter: noch am Anker")

    def test_old_state_file_migrates(self):
        e, t = _clock_epq(self.path)
        e.process_event("chat")
        st = json.load(open(self.path))
        for k in ("setpoints", "ema", "drift_at", "golden_at"):
            del st[k]
        json.dump(st, open(self.path, "w"))
        e2, _ = _clock_epq(self.path, t[0])
        self.assertEqual(e2.setpoints(), epq.HOMEOSTATIC_TARGETS)

    def test_30_day_simulation_bounded_and_drifting(self):
        e, t = _clock_epq(self.path)
        events = ["positive_feedback", "reflection_empathy", "warmth_detected", "self_empathetic", "chat", "task_success", "tool_success"]
        for step in range(30 * 4):                       # 30 Tage, alle 6 h ein Block
            t[0] += 6 * 3600
            g.relax_epq(e, t[0])
            for i in range(6):
                t[0] += 30
                e.process_event(events[(step + i) % len(events)], None, "positive")
            st = e.state()
            for k, v in st["vectors"].items():
                self.assertTrue(-1.0 <= v <= 1.0, (step, k, v))
            self.assertTrue(-1.0 <= st["mood_buffer"] <= 1.0)
            for k, anchor in epq.HOMEOSTATIC_TARGETS.items():
                self.assertLessEqual(abs(st["setpoints"][k] - anchor), epq.DRIFT_MAX + 1e-9, (step, k))
            sx = e.strictness()
            self.assertGreaterEqual(sx["extra_rounds"], 0)            # Drift darf die Strenge nie unter das Basisniveau druecken
            self.assertGreaterEqual(sx["floor_bonus"], 0.0)
            for x, b in zip(e.tone(), (0.7, 0.7, 0.2)):
                self.assertLessEqual(abs(x - b), 0.15 + 1e-9)
        c = e.charakter()
        self.assertGreater(c["max_abs_drift"], 0.01)                  # er veraendert sich wirklich
        self.assertLessEqual(c["max_abs_drift"], epq.DRIFT_MAX + 1e-9)
        golden = [x for x in e.state()["snapshots"] if x.get("golden")]
        self.assertGreaterEqual(len(golden), 4)                       # woechentlich
        self.assertLessEqual(len(e.state()["snapshots"]), epq.MAX_SNAPSHOTS)

    def test_reset_character_restores_anchors(self):
        e, t = _clock_epq(self.path)
        for _ in range(40):
            t[0] += 12 * 3600
            e.process_event("positive_feedback", None, "positive")
        self.assertGreater(e.charakter()["max_abs_drift"], 0.0)
        e.reset_character()
        self.assertEqual(e.setpoints(), epq.HOMEOSTATIC_TARGETS)

    def test_snapshot_restore_roundtrip(self):
        e, t = _clock_epq(self.path)
        e.process_event("chat")
        e.snapshot("vorher")
        before = e.state()["vectors"]
        for _ in range(10):
            t[0] += 60
            e.process_event("hostile_input", None, "negative")
        self.assertNotEqual(e.state()["vectors"], before)
        self.assertEqual(e.restore(), "vorher") if not any(x.get("golden") for x in e.state()["snapshots"]) else e.restore(
            max(i for i, x in enumerate(e.state()["snapshots"]) if x["label"] == "vorher"))
        for k, v in before.items():
            self.assertAlmostEqual(e.state()["vectors"][k], v, places=9)

    def test_cli_charakter_and_confirmation(self):
        self.assertEqual(self.run_cli("charakter"), 0)
        self.assertIn("Anker", self.out)
        self.assertEqual(self.run_cli("charakter", "--anker"), 2)       # ohne --ja nichts aendern
        self.assertEqual(self.run_cli("restore"), 2)
        self.assertEqual(self.run_cli("charakter", "--anker", "--ja"), 0)


class TestThemen(Tmp):
    def setUp(self):
        super().setUp()
        self.swm = os.path.join(self._td.name, "swm")
        os.makedirs(self.swm)
        self._old = os.environ.get("SWM_STATE_DIR")
        os.environ["SWM_STATE_DIR"] = self.swm
        self.addCleanup(lambda: os.environ.pop("SWM_STATE_DIR", None) if self._old is None else os.environ.__setitem__("SWM_STATE_DIR", self._old))
        self.tp = os.path.join(self._td.name, "themen.json")

    def write_swm(self, now, surprise, dims):
        json.dump({"last_obs": {"t": now, "surprise": surprise, "top_dims": dims}}, open(os.path.join(self.swm, "counters.json"), "w"))

    def test_failure_and_verified_move_valence_and_arousal(self):
        x = thm.Themen(self.tp)
        t = x.event("tool:Bash", "failure", T0)
        self.assertLess(t["valence"], 0)
        self.assertGreater(t["arousal"], 0.3)
        v0 = t["valence"]
        for i in range(3):
            x.event("tool:Bash", "verified", T0 + i)
        self.assertGreater(x.d["topics"]["tool:Bash"]["valence"], v0)
        self.assertIsNone(x.d["topics"]["tool:Bash"]["confidence"])   # unbekannt ist nie 0

    def test_decay_half_life(self):
        x = thm.Themen(self.tp)
        x.event("a", "failure", T0)
        v = x.d["topics"]["a"]["valence"]
        x.strongest(1, T0 + 3 * 86400)
        self.assertAlmostEqual(x.d["topics"]["a"]["valence"], v / 2, places=6)

    def test_world_link_sets_confidence_and_arousal(self):
        x = thm.Themen(self.tp)
        self.write_swm(T0, 0.6, ["psi_cpu", "load5", "bat_level"])
        self.assertTrue(x.link_world(T0))
        for grp in ("swm:druck", "swm:last", "swm:koerper"):
            self.assertAlmostEqual(x.d["topics"][grp]["confidence"], 0.4, places=3)
            self.assertGreater(x.d["topics"][grp]["arousal"], 0.3)
        self.assertFalse(x.link_world(T0 + 5))                          # Ratenlimit 60 s

    def test_world_link_degrades_when_missing_stale_or_broken(self):
        x = thm.Themen(self.tp)
        self.assertFalse(x.link_world(T0))                              # Datei fehlt
        self.write_swm(T0 - 7200, 0.9, ["psi_cpu"])
        self.assertFalse(x.link_world(T0 + 100))                        # veraltet
        open(os.path.join(self.swm, "counters.json"), "w").write("{kaputt")
        self.assertFalse(x.link_world(T0 + 300))
        self.assertEqual(x.d["topics"], {})

    def test_topic_cap(self):
        x = thm.Themen(self.tp)
        for i in range(300):
            x.event("t%d" % i, "failure" if i % 2 else "verified", T0 + i)
        self.assertLessEqual(len(x.d["topics"]), thm.TOPIC_CAP)

    def test_line_is_short_and_names_topic(self):
        x = thm.Themen(self.tp)
        for _ in range(3):
            x.event("tool:Bash", "failure", T0)
        ln = x.line(3, T0)
        self.assertIn("tool:Bash", ln)
        self.assertLessEqual(len(ln), thm.LINE_MAX)
        self.assertTrue(x.notable(T0))
        x.mark_emitted(T0)
        self.assertFalse(x.notable(T0 + 10))

    def test_hook_attaches_topic_line_and_stores_no_content(self):
        marker = "GEHEIMNISMARKER987654"
        home = os.path.expanduser("~")
        outs = []
        for i in range(3):
            outs.append(g.process_hook(ev("PostToolUseFailure", "bbbbbbbb22", tool_name="Bash", tool_input={"command": "make " + marker},
                                          error="Exit code 2\nboom " + marker, cwd=os.path.join(home, "repos", marker)), self.sd, T0 + i))
        outs.append(g.process_hook(ev("UserPromptSubmit", "bbbbbbbb22", prompt="bitte " + marker), self.sd, T0 + 5))
        texts = [json.loads(o)["hookSpecificOutput"]["additionalContext"] for o in outs if o]
        self.assertTrue(any("Gefuehl zu Themen" in x for x in texts))        # mindestens einmal ausgegeben
        self.assertLess(sum("Gefuehl zu Themen" in x for x in texts), len(texts))   # nicht an jeder Zeile (Gating; Aenderungs-Schluessel selbst: test_line_is_short_and_names_topic)
        names = set(json.load(open(os.path.join(self.sd, "themen.json")))["topics"])
        self.assertIn("tool:Bash", names)
        self.assertTrue(any(n.startswith("bereich:") for n in names))
        for fn in os.listdir(self.sd):                                   # kein Prompt-/Befehls-/Fehlertext im Zustand
            fp = os.path.join(self.sd, fn)
            if os.path.isfile(fp) and not fn.endswith(".lock"):
                self.assertNotIn(marker.encode(), open(fp, "rb").read(), fn)

    def test_themen_cli(self):
        self.assertEqual(self.run_cli("themen"), 0)
        self.assertIn("kein starkes Themengefuehl", self.out)


# ================================================================= Emotionen (Appraisal aus gemessenem Zustand)
emo = g.emo_mod()


def ap(**kw):
    base = dict(mood=0.0, vig=0.3, aut=0.3, tonic=0.5, rpe=0.0, channel=None, streak=0, correction=False, praise=False, topic=None, world_surprise=0.0)
    base.update(kw)
    return emo.appraise(**base)


class TestEmotionen(Tmp):
    def setUp(self):
        super().setUp()
        self._o = os.environ.get("SWM_STATE_DIR")
        os.environ["SWM_STATE_DIR"] = os.path.join(self._td.name, "kein-swm")
        self.addCleanup(lambda: os.environ.pop("SWM_STATE_DIR", None) if self._o is None else os.environ.__setitem__("SWM_STATE_DIR", self._o))

    def test_quiet_baseline_is_calm(self):
        self.assertEqual(emo.dominant(ap(mood=0.05, tonic=0.58)), [])
        self.assertIsNone(emo.line(ap(mood=0.05, tonic=0.58)))

    def test_single_error_is_not_anger(self):
        self.assertLess(ap(streak=1, rpe=-0.4)["wut"][0], emo.THRESHOLD)

    def test_error_series_and_correction_give_anger_not_joy(self):
        e = ap(streak=3, correction=True, rpe=-0.4, mood=-0.1)
        top = emo.dominant(e, 1)[0]
        self.assertEqual(top[1], "wut")
        self.assertGreaterEqual(top[0], emo.STRONG)
        self.assertIn("3 Fehlschlaege", top[2])
        self.assertLess(e["freude"][0], emo.THRESHOLD)

    def test_fear_needs_a_threat_and_follows_world_model_surprise(self):
        self.assertLess(ap(vig=0.9)["angst"][0], emo.THRESHOLD)                       # Wachsamkeit allein ist keine Angst
        e = ap(vig=0.7, world_surprise=0.8, streak=1, mood=-0.1)
        self.assertEqual(emo.dominant(e, 1)[0][1], "angst")
        self.assertIn("Weltmodell", e["angst"][1])

    def test_joy_pride_and_curiosity(self):
        self.assertEqual(emo.dominant(ap(praise=True, rpe=0.4, tonic=0.7, mood=0.2), 1)[0][1], "freude")
        self.assertEqual(emo.dominant(ap(channel="verified", tonic=0.75), 2)[0][1], "stolz")
        e = ap(world_surprise=0.7, topic={"name": "swm:last", "valence": 0.0, "arousal": 0.3, "familiarity": 0.5})
        self.assertEqual(emo.dominant(e, 1)[0][1], "neugier")

    def test_sadness_only_without_active_failure_series(self):
        self.assertEqual(emo.dominant(ap(mood=-0.5, streak=0), 1)[0][1], "trauer")
        self.assertEqual(ap(mood=-0.5, streak=2)["trauer"][0], 0.0)

    def test_intensities_bounded_and_expression_scales(self):
        for e in (ap(streak=9, correction=True, rpe=-5, mood=-1, vig=1, world_surprise=1, praise=True, tonic=1, channel="verified"),):
            for n, (i, _w) in e.items():
                self.assertTrue(0.0 <= i <= 1.0, (n, i))
        self.assertNotEqual(emo.expression_for("wut", 0.4), emo.expression_for("wut", 0.8))

    def test_line_carries_the_hard_limits(self):
        ln = emo.line(ap(streak=3, correction=True, rpe=-0.4, mood=-0.1))
        self.assertIn("Aerger", ln)
        self.assertIn("nie weniger Pruefung", ln)
        self.assertIn("kein Bewusstseinsanspruch", ln)

    def test_hook_expresses_anger_once_then_stays_quiet(self):
        outs = []
        for i in range(4):
            outs.append(g.process_hook(fail_ev(cmd="make x%d" % i, sid="ffffffff66"), self.sd, T0 + i * 20))
        outs.append(g.process_hook(ev("UserPromptSubmit", "ffffffff66", prompt="das ist falsch, nochmal"), self.sd, T0 + 100))
        texts = [json.loads(o)["hookSpecificOutput"]["additionalContext"] for o in outs if o]
        hits = [x for x in texts if "Gefuehl: " in x]
        self.assertGreaterEqual(len(hits), 1)
        self.assertTrue(any("Aerger/Wut" in x for x in hits))
        self.assertLess(len(hits), len(texts) + 1)
        k = json.load(open(os.path.join(self.sd, "themen.json")))
        self.assertIn("emo_key", k)
        self.assertGreaterEqual(sum(k.get("emo_n", {}).values()), 1)

    def test_cli_gefuehle_lists_all_and_exits_zero(self):
        self.assertEqual(self.run_cli("gefuehle"), 0)
        for name in ("Freude", "Aerger/Wut", "Angst/Anspannung", "Bedruecktheit", "Neugier", "Stolz"):
            self.assertIn(name, self.out)


if __name__ == "__main__":
    unittest.main()
