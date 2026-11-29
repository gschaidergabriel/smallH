# -*- coding: utf-8 -*-
"""themen.py - Gefuehle pro Thema, gekoppelt an das Weltmodell (SWM).

FUNKTIONALER ZUSTAND, KEIN BEWUSSTSEINSANSPRUCH. Zu jedem Thema (Werkzeug, Arbeitsbereich, Koerper-Dimensionsgruppe des SWM)
werden vier gemessene Groessen gefuehrt, nicht nur ein Konfidenzwert:
  valence    [-1,1]  gut/schlecht gelaufen (Fehler -> runter, verifizierter Erfolg -> hoch)
  arousal    [0,1]   Erregung/Aufmerksamkeit (Fehler und SWM-Ueberraschung -> hoch, Erfolg beruhigt)
  familiarity[0,1]   wie oft schon erlebt (waechst mit n, zerfaellt langsam)
  confidence [0,1]|None  aus dem Weltmodell (1 - Ueberraschung), None = unbekannt (nie 0)
Das SWM wird NUR GELESEN (counters.json -> last_obs): kein Schreiben, kein Netz, kein Geheimnis.
Hygiene: es werden nur Themen-NAMEN gespeichert (tool:Bash, bereich:repos, swm:last/psi ...), nie Prompt-, Datei- oder Tool-Inhalte.
"""
import json
import os
import re
import time

SCHEMA = "GEFUEHL_THEMEN/v1"
TOPIC_CAP = 200
VAL_HALF_LIFE = 3 * 86400.0         # Valenz/Erregung -> neutral
FAM_HALF_LIFE = 10 * 86400.0        # Vertrautheit zerfaellt langsamer
SWM_FRESH_S = 1800.0
SWM_MIN_GAP_S = 60.0
LINE_MAX = 160
SALIENCE_MIN = 0.35                 # darunter wird kein Themengefuehl ausgegeben
_NAME = re.compile(r"[^A-Za-z0-9_.:/-]")

# SWM-Bus-Dimensionsname -> Themengruppe (Praefix-Match auf bus.NAMES, siehe swm/bus.py)
SWM_GROUPS = (
    ("load", "swm:last"), ("cpu", "swm:last"), ("runq", "swm:last"), ("ctx", "swm:last"), ("proc", "swm:last"), ("thread", "swm:last"),
    ("iowait", "swm:druck"), ("steal", "swm:last"), ("cached", "swm:speicher"), ("stick", "swm:koerper"),
    ("psi", "swm:druck"), ("mem", "swm:speicher"), ("swap", "swm:speicher"), ("dirty", "swm:speicher"),
    ("disk", "swm:platte"), ("root", "swm:platte"), ("bat", "swm:koerper"), ("therm", "swm:koerper"), ("net", "swm:koerper"),
    ("unit", "swm:koerper"), ("removable", "swm:koerper"), ("room", "swm:raum"), ("tool", "swm:raum"), ("err", "swm:raum"),
    ("user", "swm:raum"), ("g", "swm:grid"), ("strain", "swm:grid"),
)


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def clean_name(name, cap=40):
    return _NAME.sub("_", str(name))[:cap] or "unbekannt"


def group_of(dim_name):
    d = str(dim_name).lower()
    for pre, grp in SWM_GROUPS:
        if d.startswith(pre):
            return grp
    return "swm:sonstiges"


def area_of(cwd, home=None):
    """grober Arbeitsbereich: erste Verzeichnisebene unter $HOME (generisch, keine Dateinamen, keine Inhalte)."""
    home = home or os.path.expanduser("~")
    try:
        rel = os.path.relpath(str(cwd), home)
    except ValueError:
        return None
    if rel.startswith("..") or rel == ".":
        return "bereich:home" if rel == "." else "bereich:extern"
    return "bereich:" + clean_name(rel.split(os.sep)[0], 24)


def swm_dir():
    return os.environ.get("SWM_STATE_DIR") or os.path.join(os.path.expanduser("~"), ".local", "share", "swm")


def read_swm(now, d=None):
    """Weltmodell lesend: {'surprise','top_dims','t'} aus counters.json/last_obs, oder None (fehlt/alt/kaputt). Nie schreiben."""
    try:
        with open(os.path.join(d or swm_dir(), "counters.json"), "r", encoding="utf-8") as f:
            c = json.load(f)
        o = c.get("last_obs")
        t = float(o["t"])
        if not (0 <= now - t <= SWM_FRESH_S):
            return None
        return {"surprise": _clamp(float(o["surprise"]), 0.0, 1.0), "top_dims": [str(x) for x in (o.get("top_dims") or [])][:5], "t": t}
    except Exception:
        return None


def label(v, a):
    if v > 0.25:
        return "begeistert" if a >= 0.55 else "zuversichtlich"
    if v < -0.25:
        return "unruhig" if a >= 0.5 else "bedrueckt"
    return "gespannt" if a >= 0.6 else "ruhig"


def salience(t):
    return abs(t["valence"]) * 0.6 + t["arousal"] * 0.4


class Themen:
    def __init__(self, path, clock=None):
        self.path = path
        self.clock = clock or time.time
        self.d = {"schema": SCHEMA, "topics": {}, "swm_t": 0.0, "emit_key": "", "emit_t": 0.0, "char_emit_t": 0.0}
        try:
            with open(path, "r", encoding="utf-8") as f:
                x = json.load(f)
            if isinstance(x, dict) and x.get("schema") == SCHEMA and isinstance(x.get("topics"), dict):
                self.d.update(x)
        except Exception:
            pass

    # ---- Zerfall
    def _decay(self, t, now):
        dt = max(0.0, now - float(t.get("ts", now)))
        if dt > 0:
            f = 0.5 ** (dt / VAL_HALF_LIFE)
            t["valence"] *= f
            t["arousal"] *= f
            t["familiarity"] *= 0.5 ** (dt / FAM_HALF_LIFE)
        t["ts"] = now

    def _get(self, name, now):
        name = clean_name(name)
        t = self.d["topics"].get(name)
        if t is None:
            t = {"valence": 0.0, "arousal": 0.1, "familiarity": 0.0, "confidence": None, "n": 0, "ts": now}
            self.d["topics"][name] = t
            self._evict()
        self._decay(t, now)
        return t

    def _evict(self):
        tp = self.d["topics"]
        while len(tp) > TOPIC_CAP:
            weakest = min(tp, key=lambda k: (salience(tp[k]) + tp[k]["familiarity"] * 0.2, tp[k]["ts"]))
            del tp[weakest]

    # ---- Ereignisse
    def event(self, topic, kind, now=None):
        """kind: failure | success | verified | refuted | surprise(x)"""
        now = self.clock() if now is None else now
        t = self._get(topic, now)
        t["n"] += 1
        t["familiarity"] = _clamp(t["familiarity"] + (1.0 - t["familiarity"]) * 0.08, 0.0, 1.0)
        fam_damp = 1.0 - 0.5 * t["familiarity"]          # vertraute Themen sind stabiler
        if kind == "failure":
            t["valence"] -= 0.35 * fam_damp
            t["arousal"] += 0.30
        elif kind == "refuted":
            t["valence"] -= 0.45 * fam_damp
            t["arousal"] += 0.35
        elif kind == "verified":
            t["valence"] += 0.25 * fam_damp
            t["arousal"] -= 0.15
        elif kind == "success":
            t["valence"] += 0.08 * fam_damp
            t["arousal"] -= 0.05
        t["valence"] = _clamp(t["valence"], -1.0, 1.0)
        t["arousal"] = _clamp(t["arousal"], 0.0, 1.0)
        return t

    def tool_event(self, tool, failed, test=None, cwd=None, now=None):
        kind = "failure" if (failed or test == "fail") else ("verified" if test == "pass" else "success")
        names = ["tool:" + clean_name(tool, 30)]
        a = area_of(cwd) if cwd else None
        if a:
            names.append(a)
        for n in names:
            self.event(n, kind, now)

    # ---- Weltmodell-Kopplung
    def link_world(self, now=None, d=None):
        """SWM-Ueberraschung -> Erregung der betroffenen Koerper-/Last-Themen; Konfidenz = 1 - Ueberraschung. Hoechstens 1x/60 s."""
        now = self.clock() if now is None else now
        if now - float(self.d.get("swm_t", 0.0)) < SWM_MIN_GAP_S:
            return False
        self.d["swm_t"] = now
        obs = read_swm(now, d)
        if obs is None:
            return False
        groups = sorted({group_of(x) for x in obs["top_dims"]}) or []
        for g in groups:
            t = self._get(g, now)
            t["confidence"] = round(1.0 - obs["surprise"], 3)
            t["conf_t"] = now
            if obs["surprise"] >= 0.25:
                t["arousal"] = _clamp(t["arousal"] + 0.4 * obs["surprise"], 0.0, 1.0)
                t["valence"] = _clamp(t["valence"] - 0.15 * obs["surprise"], -1.0, 1.0)
            t["n"] += 1
        return True

    def world_surprise(self, now=None):
        """staerkste frische Weltmodell-Ueberraschung (1 - Konfidenz) ueber die swm:*-Themen; 0.0 wenn unbekannt/veraltet."""
        now = self.clock() if now is None else now
        best = 0.0
        for name, t in self.d["topics"].items():
            if name.startswith("swm:") and t.get("confidence") is not None and 0 <= now - float(t.get("conf_t", 0.0)) <= SWM_FRESH_S:
                best = max(best, 1.0 - float(t["confidence"]))
        return best

    def top_topic(self, now=None):
        s = self.strongest(1, now)
        if not s:
            return None
        _x, name, t = s[0]
        return {"name": name, "valence": t["valence"], "arousal": t["arousal"], "familiarity": t["familiarity"], "confidence": t.get("confidence")}

    # ---- Anzeige
    def strongest(self, k=3, now=None):
        now = self.clock() if now is None else now
        out = []
        for name, t in self.d["topics"].items():
            self._decay(t, now)
            if salience(t) >= SALIENCE_MIN:
                out.append((salience(t), name, t))
        out.sort(key=lambda x: -x[0])
        return out[:k]

    def line(self, max_topics=3, now=None):
        parts = []
        for _s, name, t in self.strongest(max_topics, now):
            c = "Konf %.2f" % t["confidence"] if t.get("confidence") is not None else "Konf ?"
            parts.append("%s: %s (v%+.1f a%.1f %s)" % (name, label(t["valence"], t["arousal"]), t["valence"], t["arousal"], c))
        if not parts:
            return None
        line = "Gefuehl zu Themen: " + "; ".join(parts)
        while len(line) > LINE_MAX and len(parts) > 1:
            parts.pop()
            line = "Gefuehl zu Themen: " + "; ".join(parts)
        return line[:LINE_MAX]

    def key(self, now=None):
        s = self.strongest(3, now)
        return "|".join("%s=%s" % (n, label(t["valence"], t["arousal"])) for _x, n, t in s)

    def notable(self, now=None, gap=600.0):
        """Themengefuehl ausgeben, wenn es stark ist UND sich seit der letzten Ausgabe geaendert hat (oder lange her)."""
        now = self.clock() if now is None else now
        k = self.key(now)
        if not k:
            return False
        return k != self.d.get("emit_key") or now - float(self.d.get("emit_t", 0.0)) >= 3 * 3600.0 and now - float(self.d.get("emit_t", 0.0)) >= gap

    def mark_emitted(self, now=None):
        now = self.clock() if now is None else now
        self.d["emit_key"] = self.key(now)
        self.d["emit_t"] = now

    def save(self):
        d = os.path.dirname(self.path)
        if d:
            os.makedirs(d, mode=0o700, exist_ok=True)
        tmp = self.path + ".tmp.%d" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.d, f, separators=(",", ":"), ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)
