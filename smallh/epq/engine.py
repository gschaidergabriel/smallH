#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""engine.py (smallH port of ~/.claude/hooks/gefuehl/claude_gefuehl.py, sha256 of source in docs/epq-port-notes.md) - Gefuehlsschicht fuer Claude-Code-Sitzungen (Hook + CLI).

FUNKTIONALER ZUSTAND, KEIN BEWUSSTSEINSANSPRUCH. Gemessene interne Groessen (E-PQ-Vektoren,
Stimmungspuffer, tonisches/phasisches Dopamin) aendern sich nach Fehlern, Erfolgen und
Rueckmeldungen und werden als eine kompakte Zeile in den Kontext gelegt, damit sich das
Verhalten aendert. Mehr ist es nicht.

Aufruf:  python3 -I claude_gefuehl.py hook            (Hook-JSON auf stdin; Exit-Code IMMER 0)
         python3 -I claude_gefuehl.py zustand | ereignis <kind> | selftest | reset --ja

Hygiene: Aus Prompts und Tool-Ausgaben wird NICHTS gespeichert ausser Ereignisarten
(ereignisse.json: nur {t, kind, sid8}). Einzige Ausnahme: eine per CLI mitgegebene --notiz,
die vorher mit _SECRET gescrubbt wird. Ein Zustand fuer alle gleichzeitigen Sitzungen.
"""
import json
import os
import re
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_ENV = "SMALLH_EPQ_DIR"
LABEL = "funktionaler Zustand, kein Bewusstseinsanspruch"

MOOD_HALF_LIFE = 2 * 3600.0       # Stimmungspuffer -> 0
VECTOR_HALF_LIFE = 24 * 3600.0    # Vektoren -> HOMEOSTATIC_TARGETS
RELAX_MIN_DT = 30.0               # kleinere Luecken werden nicht einzeln relaxiert (multiplikativ, kein Verlust)
ABSENCE_S = 6 * 3600.0
RECOVERY_WINDOW = 600.0
OK_EPQ_EVERY = 5                  # EPQ tool_success hoechstens bei jedem 5. Erfolg
RING_MAX = 50
LINE_MAX = 450
MAX_PROMPT = 800
HEARTBEAT_S = 1800.0          # stille Zeile: spaetestens alle 30 min eine (kurze) Zeile
EMIT_MOOD_DELTA = 0.10        # ... oder wenn die Stimmung seit der letzten Zeile so weit gewandert ist
EMIT_TONIC_DELTA = 0.05       # ... oder das tonische Dopamin
BALANCED_TOOL_GAP_S = 600.0   # Werkzeug-Zeile bei Haltung == R_NONE (Fehler/recovery): hoechstens alle 10 min
SAME_HALTUNG_GAP_S = 300.0    # tool_success/test_pass bei unveraenderter Haltung != R_NONE: nur alle 5 min erneut
MIN_SELFTEST_TESTS = 100

_SECRET = re.compile(r"(rpa_[A-Za-z0-9]{16,}|sk-[A-Za-z0-9_-]{20,}|gsk_[A-Za-z0-9]{16,}|nvapi-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|Bearer\s+[A-Za-z0-9._~+/=-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)")


def _scrub(text):
    """Notizen duerfen nie Geheimnisse behalten (Regex wie in auto_compact_350k.py)."""
    return _SECRET.sub("[GEHEIMNIS-ENTFERNT]", text)


# ---------------------------------------------------------------- Module laden (hermetisch)
_MODS = {}


def _load(name, fname):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, fname))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def mods():
    """(epq, dopamin) - lazy, damit ein Ladefehler im Hook nie den Exit-Code beruehrt."""
    if not _MODS:
        _MODS["dop"] = _load("gefuehl_dopamin", "dopamin.py")
        _MODS["epq"] = _load("gefuehl_epq", "epq.py")
    return _MODS["epq"], _MODS["dop"]


def themen_mod():
    """themen.py lazy (Ladefehler duerfen den Hook nie beruehren)."""
    if "thm" not in _MODS:
        _MODS["thm"] = _load("gefuehl_themen", "themen.py")
    return _MODS["thm"]


def emo_mod():
    if "emo" not in _MODS:
        _MODS["emo"] = _load("gefuehl_emotionen", "emotionen.py")
    return _MODS["emo"]


EMO_REPEAT_S = 1800.0            # gleiche Emotion hoechstens alle 30 min erneut (und nur ab 0.5)
CHAR_EMIT_GAP_S = 6 * 3600.0     # Charakter-Zeile hoechstens alle 6 h
CHAR_MIN_DRIFT = 0.05            # und erst, wenn ein Setpoint mindestens so weit vom Anker liegt


def default_state_dir():
    d = os.environ.get(STATE_ENV)
    if d:
        return d
    base = os.environ.get("SMALLH_DATA") or os.path.join(os.path.expanduser("~"), ".local", "share", "smallh")
    return os.path.join(base, "epq")


def _sid8(session_id):
    s = re.sub(r"[^A-Za-z0-9_-]", "", session_id) if isinstance(session_id, str) else ""
    return s[:8] or "-"


def _ts(stamp):
    """EPQ-Zeitstempel '%Y-%m-%dT%H:%M:%SZ' -> epoch (0.0 bei Fehler)."""
    try:
        return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except Exception:
        return 0.0


# ---------------------------------------------------------------- Klassifikation (Prompt)
_SKIP_PREFIXES = ("<task-notification>", "<system-reminder>", "[Request interrupted")
_NEG = re.compile(r"(falsch|stimmt nicht|nicht richtig|warum hast du|schon wieder|\bwrong\b|not what i\b|that should not happen|quatsch|unsinn|\bmist\b)")
_NEG_FIRST_WORD = re.compile(r"^\W*(stopp?|nein)\b")
_NEG_STOP_SHORT = re.compile(r"\bstopp?\b")
_POS_STRONG = re.compile(r"\b(super|perfekt|danke|prima|gut gemacht|thanks|thank you|great|well done|nice work)\b")
_POS_WEAK = re.compile(r"\b(genau|top|klasse|toll|exactly)\b")
_POS_WEAK_FIRST = re.compile(r"^\W*(genau|top|klasse|toll|exactly)\b")
_NEGATION_BEFORE = re.compile(r"\b(nicht|kein\w*|not|never|isn't|wasn't|no)\s+(?:\w+\s+)?$")


def _positive_hit(head, rx):
    for m in rx.finditer(head):
        if not _NEGATION_BEFORE.search(head[:m.start()]):
            return True
    return False


def classify(prompt):
    """'positive' | 'negative' | 'neutral' | 'skip' (Stichwort-Heuristik DE+EN, bewusst grob)."""
    if not isinstance(prompt, str):
        return "neutral"
    p = prompt.strip()
    if not p:
        return "neutral"
    if len(p) > MAX_PROMPT or p.startswith(_SKIP_PREFIXES):
        return "skip"
    low = p.lower()
    head_neg = low[:300]
    if _NEG.search(head_neg):
        return "negative"
    m = _NEG_FIRST_WORD.match(low)
    if m and (m.group(1).startswith("stop") or len(p) <= 200):
        return "negative"
    if len(p) <= 60 and _NEG_STOP_SHORT.search(low):
        return "negative"
    head = low[:160]
    if _positive_hit(head, _POS_STRONG):
        return "positive"
    if "?" not in head and (len(p) <= 60 or _POS_WEAK_FIRST.match(head)) and _positive_hit(head, _POS_WEAK):
        return "positive"
    return "neutral"


# ---------------------------------------------------------------- Testausgabe erkennen
_TEST_CMD = re.compile(r"\b(pytest|py\.test|unittest|nosetests|tox|jest|vitest|mocha|go test|cargo test|npm (?:run )?test|yarn test|pnpm test|make test|run_cases|selftest)\b")
_NOT_TEST_CMD = re.compile(r"\s*(grep|egrep|rg|cat|echo|head|tail|less|sed|awk|ls|find|git)\b")
_PYTEST_SUM = re.compile(r"\b\d+ (?:passed|failed|errors?)\b[^\n]*\bin \d+(?:\.\d+)?s\b")
_UNITTEST_RAN = re.compile(r"^Ran \d+ tests? in [\d.]+s", re.M)
_FAIL = re.compile(r"(\b[1-9]\d* (?:failed|errors?)\b|\bFAILED\b|\bFAILURES\b|^ERROR\b|Traceback \(most recent call last\))", re.M)
_PASS = re.compile(r"(\b[1-9]\d* passed\b|^OK\b)", re.M)


def detect_test(command, text):
    """'pass' | 'fail' | None. Nur wenn Befehl oder Ausgabe nach pytest/unittest aussieht."""
    text = text or ""
    if len(text) > 22000:
        text = text[:2000] + "\n" + text[-20000:]
    cmd = command if isinstance(command, str) else ""
    by_cmd = bool(_TEST_CMD.search(cmd)) and not _NOT_TEST_CMD.match(cmd)
    if not (by_cmd or _PYTEST_SUM.search(text) or _UNITTEST_RAN.search(text)):
        return None
    if _FAIL.search(text):
        return "fail"
    if _PASS.search(text):
        return "pass"
    return None


# ---------------------------------------------------------------- Haltung (deterministisch)
R_VIGIL = "Vor jeder Erfolgsmeldung messen, kleinere Schritte, Fehler zuerst nennen."
R_DAMP = "Gedaempft: nicht in Aktionismus fluechten, Ursache klaeren, dann ein Schritt."
R_CORR = "Gabriel hat korrigiert: kurz, direkt, erst Korrektur, Rest danach."
R_GOOD = "Laeuft gut: trotzdem Belege vor Behauptung."
R_ASK = "Bei unklarem Auftrag fragen statt raten."
R_NONE = "ausgeglichen: normal weiterarbeiten."


def haltung_parts(mood, vigilance, autonomy, tonic, streak, correction_recent):
    out = []
    if vigilance > 0.5 or streak >= 2:
        out.append(R_VIGIL)
    if mood < -0.3 or tonic < 0.35:
        out.append(R_DAMP)
    if correction_recent:
        out.append(R_CORR)
    if tonic > 0.65 and mood > 0.2:
        out.append(R_GOOD)
    if autonomy < -0.3:
        out.append(R_ASK)
    return out or [R_NONE]


_RULE_ID = {R_VIGIL: "V", R_DAMP: "D", R_CORR: "C", R_GOOD: "G", R_ASK: "A", R_NONE: "-"}


def haltung_key(parts):
    """Kurzschluessel der angezeigten Haltung (die ersten zwei Regeln), z.B. 'V+C'."""
    return "+".join(_RULE_ID[p] for p in parts[:2])


def haltung(mood, vigilance, autonomy, tonic, streak, correction_recent):
    return " ".join(haltung_parts(mood, vigilance, autonomy, tonic, streak, correction_recent)[:2])


MOOD_DE = {"cheerful": "heiter", "content": "zufrieden", "neutral": "neutral",
           "slightly annoyed": "leicht veraergert", "a bit stressed": "angespannt"}


def build_line(mood_word, mood, tonic, last_channel, last_rpe, vec, streak, correction_recent):
    parts = haltung_parts(mood, vec["vigilance"], vec["autonomy"], tonic, streak, correction_recent)
    _, dop = mods()
    head = ("[Befinden | %s] Stimmung %s (%+.2f) | Dopamin tonisch %.2f %s, letzter Reiz %s RPE %+.2f | "
            "Praez %+.2f Risiko %+.2f Empathie %+.2f Auton %+.2f Wachs %+.2f -> Haltung: "
            % (LABEL, MOOD_DE.get(mood_word, mood_word), mood, tonic, dop.motivation_label(tonic),
               last_channel or "-", last_rpe, vec["precision"], vec["risk"], vec["empathy"],
               vec["autonomy"], vec["vigilance"]))
    for n in (2, 1):
        line = head + " ".join(parts[:n])
        if len(line) <= LINE_MAX:
            return line
    return line[:LINE_MAX]


def build_short_line(mood, tonic):
    """Kurzform fuer den ausgeglichenen Fall (nur Heartbeat/Drift): <= 160 Zeichen."""
    return "[Befinden | %s] ausgeglichen: Stimmung %+.2f, Dopamin %.2f" % (LABEL, mood, tonic)


# ---------------------------------------------------------------- E-PQ lazy relaxieren
def relax_epq(epq_obj, now, min_dt=RELAX_MIN_DT):
    """Stimmung (HWZ 2 h) -> 0, Vektoren (HWZ 24 h) -> Setpoints (Anker + Drift), aus der Zeit seit
    last_interaction bzw. der letzten Relaxation. Nutzt EPQ._lock/_state, aendert epq.py nicht."""
    epq_mod, _ = mods()
    with epq_obj._lock:
        st = epq_obj._state
        ref = max(_ts(st.get("last_interaction")), float(st.get("gefuehl_relaxed_at") or 0.0))
        dt = now - ref
        if dt < min_dt:
            return False
        st["mood_buffer"] = st["mood_buffer"] * 0.5 ** (dt / MOOD_HALF_LIFE)
        f = 0.5 ** (dt / VECTOR_HALF_LIFE)
        sps = st.get("setpoints") or {}
        for name, anchor in epq_mod.HOMEOSTATIC_TARGETS.items():
            target = sps.get(name, anchor)          # character drift: relax toward the slowly moving set-point, not the fixed anchor
            key = name + "_val"
            cur = st["vectors"][key]
            st["vectors"][key] = target + (cur - target) * f
        st["gefuehl_relaxed_at"] = float(now)
        epq_obj._write_locked(st)
    return True


# ---------------------------------------------------------------- Transaktion / Kontext
_DEFAULT = object()
# Dopamin-Kanal -> (E-PQ-Ereignis, Sentiment); tool_success zusaetzlich gedrosselt (jeder 5.)
CHANNEL_EPQ = {
    "user_correction": ("negative_feedback", "negative"),
    "user_praise": ("positive_feedback", "positive"),
    "tool_failure": ("tool_failure", "neutral"),
    "test_fail": ("task_failure", "neutral"),
    "test_pass": ("task_success", "neutral"),
    "recovery": ("task_success", "neutral"),
    "tool_success": ("tool_success", "neutral"),
    "goal_completed": ("task_success", "positive"),
    "verified": ("self_technical", "neutral"),
    "claim_refuted": ("task_failure", "negative"),
}
# Selbstbericht (CLI): kind -> (Dopamin-Kanal oder None, E-PQ-Ereignis oder None, Sentiment)
SELF_KINDS = {
    "goal_completed": ("goal_completed", "task_success", "positive"),
    "verified": ("verified", "self_technical", "neutral"),
    "claim_refuted": ("claim_refuted", "task_failure", "negative"),
    "self_uncertain": (None, "self_uncertain", "neutral"),
    "self_confident": (None, "self_confident", "neutral"),
    "task_failure": (None, "task_failure", "neutral"),
    "task_success": (None, "task_success", "neutral"),
}


class Ctx:
    def __init__(self, sdir, now, sid8, touch=True):
        self.epq_mod, self.dop_mod = mods()
        self.sdir, self.now, self.sid8, self.touch = sdir, float(now), sid8, touch
        self.dpath = os.path.join(sdir, "dopamin.json")
        self.epath = os.path.join(sdir, "epq.json")
        self.evpath = os.path.join(sdir, "ereignisse.json")
        self.dop = self.dop_mod.load_state(self.dpath, self.now)
        self.seen_before = float(self.dop.get("seen", 0.0))
        self.epq_existed = os.path.exists(self.epath)
        self.epq = self.epq_mod.EPQ(path=self.epath, clock=lambda: datetime.fromtimestamp(self.now, timezone.utc))
        self.new_events = []
        self.dop_mod.advance(self.dop, self.now)
        relax_epq(self.epq, self.now)
        self.thm = themen_mod().Themen(os.path.join(sdir, "themen.json"), clock=lambda: self.now)
        try:
            self.thm.link_world(self.now)        # Weltmodell (SWM) nur lesen; hoechstens 1x/60 s
        except Exception:
            pass

    # -- E-PQ
    def fire_epq(self, event, data=None, sentiment="neutral"):
        chain = self.dop["epq_chain"]
        self.epq._chain = {k: [datetime.fromtimestamp(t, timezone.utc) for t in v if self.now - t < 60]
                           for k, v in chain.items() if isinstance(v, list)}
        r = self.epq.process_event(event, data, sentiment)
        self.dop["epq_chain"] = {k: [round(t.timestamp(), 3) for t in v if self.now - t.timestamp() < 60]
                                 for k, v in self.epq._chain.items() if v}
        self.dop["epq_calls"] += 1
        return r

    # -- Ereignisring
    def log_event(self, kind, note=None):
        e = {"t": round(self.now, 3), "kind": kind, "sid8": self.sid8}
        if note:
            e["note"] = _scrub(str(note))[:120]
        self.new_events.append(e)

    # -- Sitzung (Fehlerserie je Sitzung)
    def session(self, sid8=None):
        sid8 = sid8 or self.sid8
        s = self.dop["sessions"].setdefault(sid8, {"streak": 0, "fail_t": 0.0})
        return s

    def streak_now(self, sid8=None):
        s = self.dop["sessions"].get(sid8 or self.sid8)
        if not s or self.now - s.get("fail_t", 0.0) > RECOVERY_WINDOW:
            return 0
        return int(s.get("streak", 0))

    def correction_recent(self):
        lt = self.dop["last_t"]
        c = lt.get("user_correction", 0.0)
        return c > 0 and 0 <= self.now - c <= RECOVERY_WINDOW and lt.get("user_praise", 0.0) < c

    # -- Reiz verarbeiten
    def react(self, channel, epq=_DEFAULT):
        res = self.dop_mod.reward(self.dop, channel, self.now, epq_fire=self.fire_epq)
        spec = CHANNEL_EPQ.get(channel) if epq is _DEFAULT else epq
        fired = False
        if spec:
            if channel == "tool_success" and epq is _DEFAULT:
                self.dop["ok_count"] += 1
                fired = self.dop["ok_count"] % OK_EPQ_EVERY == 0
            else:
                fired = True
            if fired:
                self.fire_epq(spec[0], None, spec[1])
        if channel != "tool_success" or fired:
            self.log_event(channel)
        res["epq_event"] = spec[0] if (spec and fired) else None
        return res

    # -- Anzeige
    def line(self):
        c = self.epq.context()
        return build_line(c["mood"], c["mood_value"], self.dop["tonic"], self.dop["last_channel"],
                          self.dop["last_rpe"], c["vectors"], self.streak_now(), self.correction_recent())

    # -- stille Zeile: nur ausgeben, wenn es etwas zu sagen gibt
    def haltung_parts(self):
        c = self.epq.context()
        v = c["vectors"]
        return haltung_parts(c["mood_value"], v["vigilance"], v["autonomy"], self.dop["tonic"],
                             self.streak_now(), self.correction_recent())

    def haltung_active(self):
        return self.haltung_parts() != [R_NONE]

    def drifted(self):
        """Heartbeat (>= 1800 s seit der letzten Zeile, oder noch nie eine) oder Drift von Stimmung/Tonic."""
        e = self.dop.get("emit") or {}
        t = e.get("t")
        if not t or self.now - t >= HEARTBEAT_S:
            return True
        mood = self.epq.context()["mood_value"]
        return (abs(mood - e.get("mood", 0.0)) >= EMIT_MOOD_DELTA
                or abs(self.dop["tonic"] - e.get("tonic", 0.5)) >= EMIT_TONIC_DELTA)

    def since_emit(self):
        t = (self.dop.get("emit") or {}).get("t")
        return float("inf") if not t else self.now - t

    def haltung_changed(self, parts):
        """Anderer Haltungsschluessel als bei der letzten Zeile (oder Zeile schon laenger her)."""
        return (haltung_key(parts) != (self.dop.get("emit") or {}).get("h")
                or self.since_emit() >= SAME_HALTUNG_GAP_S)

    def _mark_emitted(self):
        c = self.epq.context()
        v = c["vectors"]
        parts = haltung_parts(c["mood_value"], v["vigilance"], v["autonomy"], self.dop["tonic"],
                              self.streak_now(), self.correction_recent())
        self.dop["emit"] = {"t": round(self.now, 3), "mood": round(c["mood_value"], 4),
                            "tonic": round(self.dop["tonic"], 4), "h": haltung_key(parts)}

    def emotionen(self):
        """Appraisal aus dem gemessenen Zustand -> {emotion: (intensitaet, anlass)}."""
        c = self.epq.context()
        v = c["vectors"]
        lt = self.dop["last_t"]
        praise_t = lt.get("user_praise", 0.0)
        praise = praise_t > 0 and 0 <= self.now - praise_t <= RECOVERY_WINDOW and lt.get("user_correction", 0.0) < praise_t
        return emo_mod().appraise(c["mood_value"], v["vigilance"], v["autonomy"], self.dop["tonic"], self.dop["last_rpe"],
                                  self.dop["last_channel"], self.streak_now(), self.correction_recent(), praise,
                                  self.thm.top_topic(self.now), self.thm.world_surprise(self.now))

    def extras(self, force_themen=False):
        """Zusatzzeilen: Themengefuehl (nur wenn stark UND geaendert) und Charakter (selten, nur bei echter Drift)."""
        out = []
        try:
            emo = self.emotionen()
            k = emo_mod().key(emo)
            top = max((i for i, _w in emo.values()), default=0.0)
            if k and (k != self.thm.d.get("emo_key") or (self.now - float(self.thm.d.get("emo_t", 0.0)) >= EMO_REPEAT_S and top >= 0.5)):
                el = emo_mod().line(emo)
                if el:
                    out.append("[Befinden | %s] %s" % (LABEL, el))
                    self.thm.d["emo_key"], self.thm.d["emo_t"] = k, self.now
                    n = self.thm.d.setdefault("emo_n", {})
                    n[k.split(":")[0]] = n.get(k.split(":")[0], 0) + 1
            elif not k:
                self.thm.d["emo_key"] = ""          # Emotion abgeklungen: naechste gleiche darf wieder ausgegeben werden
        except Exception:
            pass
        try:
            if force_themen or self.thm.notable(self.now):
                tl = self.thm.line(3, self.now)
                if tl:
                    out.append("[Befinden | %s] %s" % (LABEL, tl))
                    self.thm.mark_emitted(self.now)
            ch = self.epq.charakter()
            if ch["max_abs_drift"] >= CHAR_MIN_DRIFT and self.now - float(self.thm.d.get("char_emit_t", 0.0)) >= CHAR_EMIT_GAP_S:
                out.append("[Befinden | %s] %s" % (LABEL, ch["text"]))
                self.thm.d["char_emit_t"] = self.now
        except Exception:
            pass
        return out

    def emit_full(self):
        self._mark_emitted()
        return "\n".join([self.line()] + self.extras())

    def emit_short(self):
        self._mark_emitted()
        return "\n".join([build_short_line(self.dop["emit"]["mood"], self.dop["emit"]["tonic"])] + self.extras())

    def commit(self):
        if self.touch:
            self.dop["seen"] = self.now
        sessions = self.dop["sessions"]
        keep = sorted(sessions.items(), key=lambda kv: kv[1].get("fail_t", 0.0), reverse=True)[:12]
        self.dop["sessions"] = {k: v for k, v in keep if self.now - v.get("fail_t", 0.0) < 6 * 3600}
        self.dop_mod.save_state(self.dpath, self.dop)
        try:
            self.thm.save()
        except Exception:
            pass
        if self.new_events:
            ring = []
            try:
                with open(self.evpath, "r", encoding="utf-8") as f:
                    ring = json.load(f)
                if not isinstance(ring, list):
                    ring = []
            except Exception:
                ring = []
            ring = (ring + self.new_events)[-RING_MAX:]
            self.dop_mod.write_json_atomic(self.evpath, ring)
        for p in (self.dpath, self.epath, self.evpath, self.thm.path):
            try:
                os.chmod(p, 0o600)
            except OSError:
                pass


@contextmanager
def transaction(sdir, now, sid8="cli", touch=True):
    _, dop = mods()
    os.makedirs(sdir, mode=0o700, exist_ok=True)
    with dop.file_lock(os.path.join(sdir, "gefuehl.lock")):
        ctx = Ctx(sdir, now, sid8, touch)
        yield ctx
        ctx.commit()


# ---------------------------------------------------------------- Hook-Handler
# ---------------------------------------------------------------- Nutzersignal (Schritt 1, Schatten)
# 2026-11-07: jede Rueckmeldung des Nutzers als EIN Ereignis in unified.db f2_nutzer_signal (nur Art, Hash,
# Laengenklasse; NIE Text). Quelle fuer das Nutzermodell (grid_antrieb/nutzermodell.py). Fail-open, kein Einfluss
# auf die Zeile. Schalter: star_konfig 'grid.antrieb.nutzer_signal' (off|shadow, Default shadow), Kill-Datei
# ~/.claude/star/GRID_ANTRIEB_OFF. smallH port: opt-in via SMALLH_SIGNAL_DB, never the host unified.db by default.
SIGNAL_DDL = ("CREATE TABLE IF NOT EXISTS f2_nutzer_signal(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, "
              "nutzer TEXT NOT NULL DEFAULT 'gabriel', art TEXT NOT NULL, dimension_hint TEXT, sitzung8 TEXT, "
              "kontext_tag TEXT, text_hash TEXT, quelle TEXT NOT NULL DEFAULT 'gefuehl_hook', "
              "schema TEXT NOT NULL DEFAULT 'F2_NUTZER_SIGNAL/v1')",
              "CREATE INDEX IF NOT EXISTS ix_nutzer_signal_ts ON f2_nutzer_signal(ts)")
_STOPP = re.compile(r"^\W*stopp?\b|\bstopp?\b")


def signal_art(prompt, kind):
    """'abbruch' | 'stopp' | 'korrektur' | 'lob' | None (rein, ohne Seiteneffekt)."""
    if not isinstance(prompt, str):
        return None
    p = prompt.strip()
    if p.startswith("[Request interrupted"):
        return "abbruch"
    if kind == "negative":
        low = p.lower()
        if len(p) <= 200 and (low.lstrip(" \t\n.,!?-").startswith("stop") or (len(p) <= 60 and _STOPP.search(low))):
            return "stopp"
        return "korrektur"
    if kind == "positive":
        return "lob"
    return None


def _signal_db_path(sdir=None):
    """smallH port: the user-signal DB is OPT-IN (SMALLH_SIGNAL_DB; GEFUEHL_SIGNAL_DB kept for the old tests).
    The donor wrote to the host's unified.db by default; a standalone smallH must never do that."""
    p = os.environ.get("SMALLH_SIGNAL_DB") or os.environ.get("GEFUEHL_SIGNAL_DB")
    return p or None


def log_nutzer_signal(prompt, kind, sid8, now, sdir=None):
    """Schreibt hoechstens eine Zeile; gibt die Art zurueck oder None. Nie eine Ausnahme nach aussen."""
    try:
        art = signal_art(prompt, kind)
        if not art:
            return None
        if os.path.exists(os.path.join(os.path.expanduser("~"), ".claude", "star", "GRID_ANTRIEB_OFF")):
            return None
        path = _signal_db_path(sdir)
        if not path or not os.path.exists(path):
            return None
        import sqlite3
        import hashlib
        n = len(prompt.strip())
        tag = "kurz" if n <= 60 else ("mittel" if n <= 300 else "lang")
        h = hashlib.sha256(prompt.strip().lower().encode("utf-8", "replace")).hexdigest()[:16]
        con = sqlite3.connect(path, timeout=0.4)
        try:
            con.execute("pragma busy_timeout=400")
            r = con.execute("SELECT wert FROM star_konfig WHERE schluessel='grid.antrieb.nutzer_signal'").fetchone()
            if r and str(r[0]).lower() == "off":
                return None
            for d in SIGNAL_DDL:
                con.execute(d)
            nutzer = (os.environ.get("FRANKENSTEIN_NUTZER") or "gabriel").strip().lower()[:40] or "gabriel"
            con.execute("INSERT INTO f2_nutzer_signal(ts,nutzer,art,sitzung8,kontext_tag,text_hash) VALUES(?,?,?,?,?,?)",
                        (round(float(now), 3), nutzer, art, sid8, tag, h))
            con.commit()
        finally:
            con.close()
        return art
    except Exception:
        return None


def _on_prompt(ctx, data):
    """Basiszeile + Bindungszeile (nur bei Stance-Wechsel, 2026-11-28; Fehler schlucken, nie blockieren)."""
    base = _on_prompt_base(ctx, data)
    bz = _bindung(ctx, data.get("prompt"), classify(data.get("prompt")))
    return "\n".join(x for x in (base, bz) if x) or None


def _bindung(ctx, prompt, kind):
    """Bindung zum Owner (geteilt mit dem frank-brain-Sprachpfad): Prompt buchen, Tonzeile nur wenn sich die Stance aendert."""
    try:
        if kind == "skip" or _signal_db_path(ctx.sdir) is None:
            return None          # Tests/Sonderlaeufe: nie in die echte DB
        import importlib.util as _iu
        os.environ.setdefault("FRANK_BEZ_TIMEOUT", "1.5")
        bz_path = os.environ.get("FRANK_BEZIEHUNG_PY")          # smallH port: bond module is opt-in, no host default path
        if not bz_path:
            return None
        spec = _iu.spec_from_file_location("beziehung_hook", bz_path)
        m = _iu.module_from_spec(spec)
        spec.loader.exec_module(m)
        res = m.record("owner", prompt, now=ctx.now, fire_epq=False)
        if kind == "neutral" and res["kind"] in ("insult", "warmth"):
            ctx.react("user_correction" if res["kind"] == "insult" else "user_praise")
        t = m.tone("owner", now=ctx.now, care=(res["kind"] == "care"))
        p = os.path.join(ctx.sdir, "bindung.json")
        last = json.load(open(p)).get("stance") if os.path.exists(p) else None
        if t["stance"] == last:
            return None
        with open(p, "w") as f:
            json.dump({"stance": t["stance"]}, f)
        return "Bindung (owner): " + t["hint"]
    except Exception:
        return None


def _on_prompt_base(ctx, data):
    """Zeile nur bei: Haltung != R_NONE, Feedback in diesem Prompt, Heartbeat oder Drift (sonst still)."""
    kind = classify(data.get("prompt"))
    log_nutzer_signal(data.get("prompt"), kind, ctx.sid8, ctx.now, ctx.sdir)
    if kind == "negative":
        ctx.react("user_correction")
    elif kind == "positive":
        ctx.react("user_praise")
    if kind in ("negative", "positive") or ctx.haltung_active():
        return ctx.emit_full()
    if ctx.drifted():
        return ctx.emit_short()
    ex = ctx.extras()
    return "\n".join(ex) if ex else None


def _on_session_start(ctx, data):
    last = ctx.seen_before
    if ctx.epq_existed:          # ein frisch erzeugter EPQ-Zustand kennt nur "jetzt", nicht die echte Abwesenheit
        last = max(last, _ts(ctx.epq.state().get("last_interaction")))
    if last > 0 and ctx.now - last > ABSENCE_S:
        ctx.fire_epq("return_after_absence", None, "neutral")
        ctx.log_event("return_after_absence")
    return ctx.emit_full()          # SessionStart: immer eine Zeile


def _tool_text(data):
    resp = data.get("tool_response")
    if isinstance(resp, str):
        return resp
    if isinstance(resp, dict):
        return "\n".join(v for v in (resp.get(k) for k in ("stdout", "stderr", "output", "content", "text"))
                         if isinstance(v, str))
    return ""


def _failed_in_success_shape(resp):
    """PostToolUse-Variante mit Exit-Info im tool_response (die Doku nennt sie nicht, wir tolerieren sie)."""
    if isinstance(resp, dict):
        for k in ("exit_code", "exitCode", "returncode", "returnCode"):
            v = resp.get(k)
            if isinstance(v, int) and not isinstance(v, bool) and v != 0:
                return True
        return resp.get("is_error") is True or resp.get("isError") is True
    if isinstance(resp, str):
        return re.match(r"\s*Exit code [1-9]", resp) is not None
    return False


def _on_tool(ctx, data, failed):
    resp = data.get("tool_response")
    if failed and data.get("is_interrupt") is True:
        return None
    if not failed and isinstance(resp, dict) and resp.get("interrupted") is True:
        return None
    if not failed and _failed_in_success_shape(resp):
        failed = True
    err = data.get("error")
    text = err if (failed and isinstance(err, str)) else _tool_text(data)
    tool = data.get("tool_name") if isinstance(data.get("tool_name"), str) else ""
    ti = data.get("tool_input")
    cmd = ti.get("command") if isinstance(ti, dict) and isinstance(ti.get("command"), str) else ""
    is_bash = tool == "Bash"
    if failed and is_bash and text.strip() == "Exit code 1":
        return None     # grep/diff/test ohne Ausgabe: kein echter Fehler
    test = detect_test(cmd, text) if is_bash else None
    try:
        ctx.thm.tool_event(tool or "unbekannt", failed or test == "fail", test, data.get("cwd") if isinstance(data.get("cwd"), str) else None, ctx.now)
    except Exception:
        pass
    sess = ctx.session()
    now = ctx.now

    if failed or test == "fail":
        if now - sess.get("fail_t", 0.0) > RECOVERY_WINDOW:
            sess["streak"] = 0
        sess["streak"] += 1
        sess["fail_t"] = now
        ctx.react("test_fail" if test == "fail" else "tool_failure")
        recovered = None
    else:
        recovered = sess.get("streak", 0) >= 1 and now - sess.get("fail_t", 0.0) <= RECOVERY_WINDOW
        if test == "pass":
            ctx.react("test_pass")
        if recovered:
            ctx.react("recovery")
        elif test != "pass":
            ctx.react("tool_success")
        sess["streak"] = 0
    parts = ctx.haltung_parts()
    active = parts != [R_NONE]
    if recovered is None or recovered:
        # Fehler, fehlgeschlagener Test, recovery: bei aktiver Haltung immer, sonst mit Mindestabstand
        notable = active or ctx.since_emit() >= BALANCED_TOOL_GAP_S
    else:
        # tool_success/test_pass: nur bei aktiver Haltung, und dann nur wenn sie sich geaendert hat
        notable = active and ctx.haltung_changed(parts)
    return ctx.emit_full() if notable else None      # Themengefuehle haengen nur an ohnehin faelligen Zeilen / Prompts, nie eigene Zeile nach Tool-Ereignissen


HANDLED = ("UserPromptSubmit", "SessionStart", "PostToolUse", "PostToolUseFailure")


def process_hook(data, state_dir=None, now=None):
    """Verarbeitet ein Hook-Event; gibt den JSON-String fuer stdout zurueck oder None.
    Wirft bei Fehlern (Aufrufer hook_main schluckt alles und beendet mit 0)."""
    if not isinstance(data, dict):
        return None
    ev = data.get("hook_event_name")
    if ev not in HANDLED:
        return None
    sdir = state_dir or default_state_dir()
    now = time.time() if now is None else float(now)
    with transaction(sdir, now, _sid8(data.get("session_id"))) as ctx:
        if ev == "UserPromptSubmit":
            text = _on_prompt(ctx, data)
        elif ev == "SessionStart":
            text = _on_session_start(ctx, data)
        else:
            text = _on_tool(ctx, data, failed=(ev == "PostToolUseFailure"))
    if not text:
        return None
    return json.dumps({"hookSpecificOutput": {"hookEventName": ev, "additionalContext": text}})


def hook_main(stdin=None, stdout=None, state_dir=None, now=None):
    """Hook-Einstieg: schluckt JEDEN Fehler, schreibt hoechstens gueltiges Hook-JSON, Exit 0."""
    try:
        raw = (stdin if stdin is not None else sys.stdin).read(2000000)
        out = process_hook(json.loads(raw), state_dir, now)
        if out:
            w = stdout if stdout is not None else sys.stdout
            w.write(out + "\n")
            w.flush()
    except BaseException:
        pass
    return 0


# ---------------------------------------------------------------- CLI
def render_zustand(ctx):
    c = ctx.epq.context()
    v = c["vectors"]
    d = ctx.dop
    now = ctx.now
    lines = ["Gefuehlsschicht (%s)" % LABEL,
             "Stimmung   : %s (%+.3f)" % (MOOD_DE.get(c["mood"], c["mood"]), c["mood_value"]),
             "E-PQ       : Praez %+.3f  Risiko %+.3f  Empathie %+.3f  Auton %+.3f  Wachs %+.3f  (rev %d, Alter %d d)"
             % (v["precision"], v["risk"], v["empathy"], v["autonomy"], v["vigilance"],
                ctx.epq.state()["revision"], c["age_days"]),
             "Temperament: %s" % c["temperament"],
             "Dopamin    : tonisch %.3f (%s), Opponent-Akkumulator %.3f, Ereignisse %d, E-PQ-Aufrufe %d"
             % (d["tonic"], ctx.dop_mod.motivation_label(d["tonic"]), d["opp"], d["total"], d["epq_calls"]),
             "Letzter Reiz: %s  RPE %+.3f  phasisch %+.3f" % (d["last_channel"] or "-", d["last_rpe"], d["last_phasic"]),
             "Erwartung  : " + (", ".join("%s=%.2f" % kv for kv in sorted(d["pred"].items())) or "-"),
             "Habituation: " + (", ".join("%s=%.2f" % (k, ctx.dop_mod.current_hab(d, k, now))
                                           for k in sorted(d["hab"])) or "-"),
             "Fehlerserien: " + (", ".join("%s=%d" % (k, ctx.streak_now(k)) for k in sorted(d["sessions"])) or "-"),
             "Haltung    : " + haltung(c["mood_value"], v["vigilance"], v["autonomy"], d["tonic"],
                                       max([ctx.streak_now(k) for k in d["sessions"]] or [0]), ctx.correction_recent())]
    lines.append("Emotionen  : " + (", ".join("%s %.2f" % (emo_mod().NAMES_DE[n], i) for i, n, _w in emo_mod().dominant(ctx.emotionen(), 3)) or "keine ueber der Schwelle (ruhig)"))
    lines.append(ctx.epq.charakter()["text"])
    lines.append("Themen     : " + (ctx.thm.line(3, now) or "kein starkes Themengefuehl"))
    try:
        with open(ctx.evpath, "r", encoding="utf-8") as f:
            ring = json.load(f)
        lines.append("Letzte Ereignisse (%d im Ring): " % len(ring)
                     + ", ".join("%s@%s" % (e.get("kind"), e.get("sid8")) for e in ring[-10:]))
    except Exception:
        lines.append("Letzte Ereignisse: -")
    return "\n".join(lines)


def run_selftest():
    import tempfile
    import unittest
    tpath = os.path.join(HERE, "tests", "test_gefuehl.py")
    if not os.path.isfile(tpath):
        print("SELFTEST FEHLER: tests/test_gefuehl.py fehlt")
        return 1
    import importlib.util
    with tempfile.TemporaryDirectory() as tmp:
        os.environ[STATE_ENV] = tmp
        spec = importlib.util.spec_from_file_location("test_gefuehl", tpath)
        tm = importlib.util.module_from_spec(spec)
        sys.modules["test_gefuehl"] = tm
        spec.loader.exec_module(tm)
        suite = unittest.defaultTestLoader.loadTestsFromModule(tm)
        res = unittest.TextTestRunner(stream=sys.stderr, verbosity=1).run(suite)
    ok = res.wasSuccessful() and not res.skipped and not res.expectedFailures and res.testsRun >= MIN_SELFTEST_TESTS
    if ok:
        print("SELFTEST OK (%d Tests)" % res.testsRun)
        return 0
    print("SELFTEST FEHLER: %d Tests, %d Fehler, %d Failures, %d uebersprungen (Minimum %d Tests)"
          % (res.testsRun, len(res.errors), len(res.failures), len(res.skipped), MIN_SELFTEST_TESTS))
    return 1


def cli(argv, now=None, state_dir=None):
    import argparse
    ap = argparse.ArgumentParser(prog="claude_gefuehl.py", description="Gefuehlsschicht (%s)" % LABEL)
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("hook", help="Hook-Modus (JSON auf stdin)")
    sub.add_parser("zustand", help="Zustand lesbar ausgeben")
    e = sub.add_parser("ereignis", help="Selbstbericht")
    e.add_argument("kind", choices=sorted(SELF_KINDS))
    e.add_argument("--sentiment", choices=("positive", "negative", "neutral"))
    e.add_argument("--notiz", default=None, help="kurze Notiz (wird gescrubbt, max. 120 Zeichen)")
    sub.add_parser("selftest", help="Unit-Tests ausfuehren")
    ch = sub.add_parser("charakter", help="Anker, Setpoints, Drift und Tonzeile zeigen")
    ch.add_argument("--anker", action="store_true", help="Setpoints auf die Anker zuruecksetzen (mit --ja)")
    ch.add_argument("--ja", action="store_true")
    sub.add_parser("gefuehle", help="alle Emotionsintensitaeten (Wut, Angst, Freude ...) mit Anlass zeigen")
    sub.add_parser("themen", help="staerkste Themengefuehle (Weltmodell-gekoppelt) zeigen")
    rs = sub.add_parser("restore", help="Identity-Snapshot wiederherstellen (Standard: juengster Golden)")
    rs.add_argument("--index", type=int, default=None)
    rs.add_argument("--ja", action="store_true")
    sub.add_parser("snapshot", help="manuellen Identity-Snapshot anlegen")
    r = sub.add_parser("reset", help="Zustand loeschen")
    r.add_argument("--ja", action="store_true")
    try:
        a = ap.parse_args(argv)
    except SystemExit as ex:
        return int(ex.code or 0)
    sdir = state_dir or default_state_dir()
    now = time.time() if now is None else float(now)
    if a.cmd == "zustand":
        with transaction(sdir, now, "cli", touch=False) as ctx:
            print(render_zustand(ctx))
        return 0
    if a.cmd == "ereignis":
        ch, ev, sent = SELF_KINDS[a.kind]
        with transaction(sdir, now, "cli") as ctx:
            if ch:
                res = ctx.react(ch, epq=(ev, a.sentiment or sent) if ev else None)
                msg = "Dopamin %s: RPE %+.2f phasisch %+.2f" % (ch, res["rpe"], res["phasic"])
            else:
                ctx.fire_epq(ev, None, a.sentiment or sent)
                ctx.log_event(a.kind)
                msg = "E-PQ %s" % ev
            if a.notiz and ctx.new_events:
                ctx.new_events[-1]["note"] = _scrub(a.notiz)[:120]
            print("ereignis %s verbucht (%s)" % (a.kind, msg))
            print(ctx.line())
        return 0
    if a.cmd == "charakter":
        with transaction(sdir, now, "cli", touch=False) as ctx:
            if a.anker:
                if not a.ja:
                    print("setzt die Setpoints auf die Anker zurueck (Vektoren bleiben). Zur Bestaetigung: charakter --anker --ja")
                    return 2
                ctx.epq.reset_character()
            c = ctx.epq.charakter()
            for k in c["anchor"]:
                print("%-10s Anker %+.3f  Setpoint %+.3f  Drift %+.3f" % (k, c["anchor"][k], c["setpoints"][k], c["drift"][k]))
            print(c["text"])
        return 0
    if a.cmd == "gefuehle":
        with transaction(sdir, now, "cli", touch=False) as ctx:
            emo = ctx.emotionen()
            for n, (i, why) in sorted(emo.items(), key=lambda kv: -kv[1][0]):
                print("%-18s %.2f %s  (%s)" % (emo_mod().NAMES_DE[n], i, "#" * int(round(i * 20)), why))
            print(emo_mod().line(emo) or "keine Emotion ueber der Schwelle (%.2f): ruhig" % emo_mod().THRESHOLD)
        return 0
    if a.cmd == "themen":
        with transaction(sdir, now, "cli", touch=False) as ctx:
            top = ctx.thm.strongest(10, now)
            if not top:
                print("kein starkes Themengefuehl")
            for _s, name, t in top:
                print("%-28s %-14s v%+.2f a%.2f vertraut %.2f Konf %s n=%d" % (
                    name, themen_mod().label(t["valence"], t["arousal"]), t["valence"], t["arousal"], t["familiarity"],
                    "?" if t.get("confidence") is None else "%.2f" % t["confidence"], t["n"]))
        return 0
    if a.cmd == "restore":
        if not a.ja:
            print("stellt Vektoren + Setpoints aus einem Snapshot wieder her. Zur Bestaetigung: restore --ja [--index N]")
            return 2
        with transaction(sdir, now, "cli", touch=False) as ctx:
            lab = ctx.epq.restore(a.index)
        print("wiederhergestellt: %s" % lab if lab is not None else "kein passender Snapshot")
        return 0 if lab is not None else 1
    if a.cmd == "snapshot":
        with transaction(sdir, now, "cli", touch=False) as ctx:
            ctx.epq.snapshot("manual")
        print("Snapshot angelegt")
        return 0
    if a.cmd == "selftest":
        return run_selftest()
    if a.cmd == "reset":
        if not a.ja:
            print("reset loescht den gesamten Gefuehlszustand. Zur Bestaetigung: reset --ja")
            return 2
        n = 0
        for name in ("epq.json", "dopamin.json", "ereignisse.json", "themen.json"):
            try:
                os.unlink(os.path.join(sdir, name))
                n += 1
            except FileNotFoundError:
                pass
        print("Zustand zurueckgesetzt (%d Dateien entfernt)" % n)
        return 0
    ap.print_help()
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "hook":
        return hook_main()
    return cli(argv)


if __name__ == "__main__":
    sys.exit(main())
