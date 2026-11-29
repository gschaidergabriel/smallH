# -*- coding: utf-8 -*-
"""dopamin.py - kompakter Port der Semantik von services/nucleus_accumbens.py (Frank).

Funktionaler Zustand, kein Bewusstseinsanspruch: reine Arithmetik ueber Zeitstempel,
kein Daemon, kein Netz. Alles Zeitabhaengige (tonische Rueckkehr, Opponent-Process,
Habituation-Erholung) wird LAZY aus der Wanduhr-Differenz beim Laden berechnet.

Portierte Semantik (nicht die 1000 Zeilen):
  * phasisches Dopamin = RPE * Kanalstaerke * Habituation (* 1.5 bei Ueberraschung)
  * RPE = outcome - vorhergesagte Belohnung; outcome 1.0 Erfolg / 0.0 Misserfolg;
    Vorhersage = EMA (alpha 0.1) ueber die Outcomes der Kanalgruppe (siehe unten)
  * Ueberraschung: |RPE| > 0.5 -> Faktor 1.5 (Kanal "recovery" erzwingt sie)
  * Habituation je Kanal (rate/floor), erholt sich mit der Wanduhr (0.5 pro Stunde Pause)
  * tonisch: Basis 0.5, Rueckkehr exp(-dt/1000 s), +0.02/-0.015 aus phasisch, Clamp [0.05, 0.95]
  * Opponent-Process: Akkumulator += |phasisch|*0.1, Zerfall tau 300 s, zieht tonisch zur Basis
  * Kopplung an E-PQ: |phasisch| > 0.15 -> dopamine_burst / dopamine_dip, Cooldown 120 s je Art

Bewusste Abweichungen vom Original (alle hier dokumentiert):
  * Die Vorhersage (EMA) liegt je KANALGRUPPE (tool, test, user, ...), nicht je Einzelkanal:
    tool_success und tool_failure teilen eine Erwartung. Nur so ist ein Fehlschlag nach vielen
    Erfolgen ueberhaupt eine Ueberraschung (|RPE| > 0.5); mit getrennten Vorhersagen koennte
    |RPE| bei Outcomes 0/1 und Start 0.5 nie ueber 0.5 steigen.
  * TONIC_GAIN = 5: Claude Code erzeugt pro Stunde weit weniger Belohnungsereignisse als
    Franks Daemon; ohne Gain bliebe der tonische Pegel praktisch bei 0.50 stehen.
"""
from __future__ import annotations

import fcntl
import json
import math
import os
import tempfile
import time
from contextlib import contextmanager

SCHEMA = "GEFUEHL_DOPAMIN/v1"

TONIC_BASELINE = 0.5
TONIC_TAU = 1000.0          # s, Rueckkehr zur Basis (lazy, aus Zeitstempeln)
TONIC_MIN = 0.05
TONIC_MAX = 0.95
TONIC_BOOST = 0.02          # aus positivem phasischem Signal
TONIC_DIP = 0.015           # aus negativem phasischem Signal
TONIC_GAIN = 5.0            # siehe Modul-Docstring (Abweichung)
OPP_TAU = 300.0             # s
OPP_GAIN = 0.1
OPP_PULL = 0.001            # Zug zur Basis je s und Akkumulator-Einheit (wie Original)
RPE_ALPHA = 0.1
SURPRISE_AMP = 1.5
SURPRISE_THRESHOLD = 0.5
PRED_INIT = 0.5
HAB_RECOVERY_PER_HOUR = 0.5  # Erholung der Habituation pro Stunde Pause (max. +0.5, wie Original)
EPQ_THRESHOLD = 0.15
EPQ_COOLDOWN = 120.0

# outcome 1.0 = Erfolg/positiv, 0.0 = Misserfolg/negativ. scale = Kanalstaerke.
CHANNELS = {
    "tool_success":    {"outcome": 1.0, "scale": 0.10, "rate": 0.02, "floor": 0.30, "group": "tool"},
    "tool_failure":    {"outcome": 0.0, "scale": 0.35, "rate": 0.03, "floor": 0.40, "group": "tool"},
    "test_pass":       {"outcome": 1.0, "scale": 0.50, "rate": 0.05, "floor": 0.30, "group": "test"},
    "test_fail":       {"outcome": 0.0, "scale": 0.60, "rate": 0.03, "floor": 0.40, "group": "test"},
    "recovery":        {"outcome": 1.0, "scale": 0.50, "rate": 0.05, "floor": 0.30, "group": "tool", "surprise": True},
    "goal_completed":  {"outcome": 1.0, "scale": 0.90, "rate": 0.02, "floor": 0.35, "group": "goal_completed"},
    "verified":        {"outcome": 1.0, "scale": 0.50, "rate": 0.04, "floor": 0.25, "group": "verified"},
    "claim_refuted":   {"outcome": 1.0, "scale": 0.30, "rate": 0.02, "floor": 0.25, "group": "claim_refuted", "couple": False},
    "user_praise":     {"outcome": 1.0, "scale": 0.70, "rate": 0.04, "floor": 0.30, "group": "user"},
    "user_correction": {"outcome": 0.0, "scale": 0.90, "rate": 0.02, "floor": 0.50, "group": "user"},
}


class LockTimeout(Exception):
    """Sperrdatei nicht rechtzeitig erhalten."""


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def new_state(now):
    return {
        "schema": SCHEMA, "rev": 0, "t": float(now),
        "tonic": TONIC_BASELINE, "opp": 0.0,
        "pred": {}, "hab": {}, "last_t": {}, "last_epq": {},
        "total": 0, "last_channel": "", "last_rpe": 0.0, "last_phasic": 0.0,
        "sessions": {}, "ok_count": 0, "epq_calls": 0, "epq_chain": {}, "seen": 0.0,
        "emit": {},     # letzte ausgegebene Befinden-Zeile: {"t", "mood", "tonic"} (stille Zeile)
    }


def write_json_atomic(path, obj):
    """tempfile + os.replace, chmod 600 (auch fuer den temp-Pfad, bevor er sichtbar wird)."""
    d = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, separators=(",", ":"))
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_state(path, now):
    """Laedt den Zustand; fehlend/kaputt/fremdes Schema -> frischer Zustand."""
    st = None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and data.get("schema") == SCHEMA:
            st = data
    except Exception:
        st = None
    base = new_state(now)
    if st is None:
        return base
    for k, v in base.items():
        if k not in st or type(st[k]) is not type(v):
            if isinstance(v, float) and isinstance(st.get(k), int) and not isinstance(st.get(k), bool):
                st[k] = float(st[k])
            else:
                st[k] = v
    return st


def save_state(path, state):
    state["rev"] = int(state.get("rev", 0)) + 1
    write_json_atomic(path, state)


@contextmanager
def file_lock(lock_path, timeout=1.5):
    """Exklusive flock auf einer Schwesterdatei; wartet bis timeout, sonst LockTimeout."""
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            os.chmod(lock_path, 0o600)
        except OSError:
            pass
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise LockTimeout(lock_path)
                time.sleep(0.004)
        try:
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
    finally:
        os.close(fd)


def advance(state, now):
    """Lazy-Zeitfortschritt: tonische Rueckkehr + Opponent-Process aus der Wanduhr-Differenz.

    Kein Daemon: wird bei jedem Laden mit dem aktuellen now aufgerufen.
    """
    dt = now - float(state.get("t", now))
    if dt <= 0:
        return state
    d = state["tonic"] - TONIC_BASELINE
    d *= math.exp(-dt / TONIC_TAU)
    acc = state.get("opp", 0.0)
    if acc > 1e-9 and abs(d) > 1e-9:
        pull = OPP_PULL * acc * OPP_TAU * (1.0 - math.exp(-dt / OPP_TAU))
        d = math.copysign(max(0.0, abs(d) - pull), d)   # zieht zur Basis, ueberschwingt nie
    state["opp"] = acc * math.exp(-dt / OPP_TAU)
    state["tonic"] = clamp(TONIC_BASELINE + d, TONIC_MIN, TONIC_MAX)
    state["t"] = float(now)
    return state


def current_hab(state, channel, now):
    """Habituation inkl. Erholung seit dem letzten Reiz dieses Kanals (nur Anzeige/Rechnung)."""
    hab = state["hab"].get(channel, 1.0)
    last = state["last_t"].get(channel, 0.0)
    if last > 0 and now > last:
        hab = min(1.0, hab + min(1.0, (now - last) / 3600.0) * HAB_RECOVERY_PER_HOUR)
    return hab


def reward(state, channel, now, epq_fire=None):
    """Verarbeitet einen Reiz. Gibt dict mit rpe/phasic/hab/tonic/... zurueck.

    epq_fire(event, data, sentiment) wird bei |phasisch| > 0.15 (Cooldown je Art) gerufen.
    """
    cfg = CHANNELS[channel]
    advance(state, now)
    tonic_before = state["tonic"]

    hab = current_hab(state, channel, now)
    effective = cfg["scale"] * hab
    state["hab"][channel] = max(cfg["floor"], hab - cfg["rate"])
    state["last_t"][channel] = float(now)

    group = cfg["group"]
    pred = state["pred"].get(group, PRED_INIT)
    rpe = cfg["outcome"] - pred
    state["pred"][group] = pred * (1.0 - RPE_ALPHA) + cfg["outcome"] * RPE_ALPHA

    surprise = bool(cfg.get("surprise")) or abs(rpe) > SURPRISE_THRESHOLD
    phasic = clamp(rpe * effective * (SURPRISE_AMP if surprise else 1.0), -1.0, 1.0)

    tonic = state["tonic"]
    if phasic > 0:
        tonic += TONIC_BOOST * TONIC_GAIN * phasic
    elif phasic < 0:
        tonic += TONIC_DIP * TONIC_GAIN * phasic
    state["tonic"] = clamp(tonic, TONIC_MIN, TONIC_MAX)
    state["opp"] = state.get("opp", 0.0) + abs(phasic) * OPP_GAIN

    state["total"] += 1
    state["last_channel"] = channel
    state["last_rpe"] = rpe
    state["last_phasic"] = phasic

    fired = []
    if cfg.get("couple", True) and abs(phasic) > EPQ_THRESHOLD and epq_fire is not None:
        kind = "dopamine_burst" if phasic > 0 else "dopamine_dip"
        last = state["last_epq"].get(kind)
        if last is None or now - last >= EPQ_COOLDOWN:
            epq_fire(kind, {"intensity": round(min(1.0, abs(phasic)), 3), "channel": channel},
                     "positive" if phasic > 0 else "negative")
            state["last_epq"][kind] = float(now)
            fired.append(kind)

    return {"channel": channel, "rpe": rpe, "phasic": phasic, "hab": hab, "pred_before": pred,
            "surprise": surprise, "tonic_before": tonic_before, "tonic": state["tonic"],
            "epq": fired}


def motivation_label(tonic):
    if tonic >= 0.60:
        return "angetrieben"
    if tonic <= 0.40:
        return "gedaempft"
    return "neutral"
