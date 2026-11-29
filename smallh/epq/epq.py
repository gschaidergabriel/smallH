# Provenance: verbatim copy of /home/immortal369/needle-mouth/mund_v05_work/project/mund_v5/epq.py (schema OMEGAMOUTH_EPQ/v1), copied 2026-10-15; sha256 of original 48a7f0d5a4a7c410ff01f2c69b9502a085fc722a3c68e1f4b45c86603c9899df.
# MODIFIED 2026-11-28 (deliberate, supersedes the verbatim claim): character drift (moving set-points, EMA, weekly golden snapshots, restore, charakter()), full EVENT_QUALITY tiers from Project-Frankenstein e_pq.py. Donor logic otherwise untouched; the body is pinned by EPQ_BODY_SHA256 in tests/test_gefuehl.py.
import json
import os
import math
import threading
from datetime import datetime, timezone, timedelta
import tempfile

EPQ_SCHEMA = "OMEGAMOUTH_EPQ/v1"
VECTORS = ("precision", "risk", "empathy", "autonomy", "vigilance")
EVENT_WEIGHTS = {
    "chat": 0.2,
    "voice_interaction": 0.3,
    "positive_feedback": 0.3,
    "negative_feedback": 0.4,
    "task_success": 0.3,
    "task_failure": 0.5,
    "system_warning": 0.3,
    "system_error": 0.6,
    "kernel_panic": 0.9,
    "hardware_issue": 0.8,
    "long_absence": 0.4,
    "return_after_absence": 0.3,
    "sarcasm_detected": 0.2,
    "threat_detected": 0.6,
    "identity_threat": 0.7,
    "warmth_detected": 0.25,
    "self_confident": 0.15,
    "self_uncertain": 0.1,
    "self_creative": 0.2,
    "self_empathetic": 0.15,
    "self_technical": 0.1,
    "self_neutral": 0.05,
    "reflection_autonomy": 0.2,
    "reflection_empathy": 0.2,
    "reflection_growth": 0.15,
    "reflection_vulnerability": 0.15,
    "reflection_embodiment": 0.1,
    "genesis_personality_boost": 0.4,
    "genesis_personality_dampen": 0.3,
    "hostile_input": 0.7,
    "existential_threat": 0.8,
    "meta_reflection": 0.3,
    "introspection": 0.15,
    "voluntary_introspection": 0.2,
    "tool_success": 0.1,
    "tool_failure": 0.2,
    "entity_session_positive": 0.2,
    "entity_session_negative": 0.15,
    "autonomous_research": 0.3,
    "acc_cognitive_conflict": 0.25,
    "acc_emotional_conflict": 0.3,
    "thalamic_overload": 0.25,
    "thalamic_deprivation": 0.15,
    "dopamine_burst": 0.2,
    "dopamine_dip": 0.15,
    "anhedonia_onset": 0.35,
    "pact_honored": 0.4,
    "pact_broken": 0.6,
}
EVENT_QUALITY = {
    "chat": 1.0,
    "positive_feedback": 1.0,
    "negative_feedback": 1.0,
    "hostile_input": 1.0,
    "voice_interaction": 1.0,
    "sarcasm_detected": 0.9,
    "return_after_absence": 0.9,
    "long_absence": 0.8,
    "self_confident": 0.7,
    "self_uncertain": 0.7,
    "self_creative": 0.7,
    "self_empathetic": 0.7,
    "self_technical": 0.6,
    "self_neutral": 0.3,
    "system_error": 0.4,
    "hardware_issue": 0.3,
    "kernel_panic": 0.6,
    "task_success": 0.6,
    "task_failure": 0.5,
    "prediction_error": 0.3,
    "thalamic_overload": 0.2,
    "thalamic_deprivation": 0.2,
    "dopamine_burst": 0.3,
    "dopamine_dip": 0.2,
    "anhedonia_onset": 0.5,
    # tiers ported from Project-Frankenstein e_pq.py (were missing): reflection / amygdala / genesis / ACC / existential
    "existential_threat": 1.0, "introspection": 0.9,
    "reflection_autonomy": 0.6, "reflection_empathy": 0.6, "reflection_growth": 0.6,
    "reflection_vulnerability": 0.6, "reflection_embodiment": 0.5, "voluntary_introspection": 0.5,
    "meta_reflection": 0.6, "autonomous_research": 0.6,
    "threat_detected": 0.7, "identity_threat": 0.8, "warmth_detected": 0.7,
    "tool_success": 0.4, "tool_failure": 0.4,
    "genesis_personality_boost": 0.5, "genesis_personality_dampen": 0.5,
    "acc_cognitive_conflict": 0.3, "acc_emotional_conflict": 0.3,
}
HOMEOSTATIC_TARGETS = {
    "precision": 0.5,
    "risk": 0.0,
    "empathy": 0.7,
    "autonomy": 0.3,
    "vigilance": 0.1,
}
# ---- character drift (new): the anchors above stay fixed; the SET-POINTS the spring pulls toward move slowly with lived experience.
DRIFT_MAX = 0.25                      # hard bound of a set-point around its anchor
EMA_HALF_LIFE_S = 7 * 86400.0         # long-window average of where the vectors actually live
SETPOINT_HALF_LIFE_S = 14 * 86400.0   # set-points follow that average slowly
GOLDEN_EVERY_S = 7 * 86400.0
MAX_SNAPSHOTS = 20
# layer 1 of the original spring (continuous pull) is TIME-based here: claude_gefuehl.relax_epq pulls toward the set-points (half-life 24 h)
DRIFT_WORDS = {                       # tone only: how the character reads when a set-point sits above (+) / below (-) its anchor
    "precision": ("knapper und praeziser", "freier und kreativer"),
    "risk": ("mutiger", "vorsichtiger"),
    "empathy": ("waermer", "nuechterner"),
    "autonomy": ("eigenstaendiger", "rueckfragefreudiger"),
    "vigilance": ("wachsamer", "gelassener"),
}
BASE_LR = 0.15
MIN_LR = 0.02
AGE_DECAY = 0.998
MAX_DELTA = 0.15
PIPELINE_EVENTS = {
    "spoken_verified": ("task_success", "neutral"),
    "spoken_canonical": ("tool_success", "neutral"),
    "rejected_candidate": ("tool_failure", "neutral"),
    "guard_hit": ("tool_failure", "negative"),
    "gap_filled": ("tool_success", "positive"),
    "gap_open": ("self_uncertain", "neutral"),
    "feedback_correct": ("positive_feedback", "positive"),
    "feedback_wrong": ("negative_feedback", "negative"),
}
EVENTS = tuple(sorted(set(EVENT_WEIGHTS.keys()) | {"entity_session", "prediction_error"}))

def _clamp(v, lo, hi):
    return max(lo, min(hi, v))

def _get_float(data, key, default):
    if data is None:
        return float(default)
    try:
        return float(data.get(key, default))
    except (TypeError, ValueError):
        return float(default)

def _get_string(data, key, default=""):
    if data is None:
        return default
    val = data.get(key)
    if isinstance(val, str):
        return val
    return default

def _get_learning_rate(age_days, event_type):
    base = BASE_LR
    if age_days > 0:
        base = BASE_LR
        for _ in range(age_days):
            base *= AGE_DECAY
        if base < MIN_LR:
            base = MIN_LR
    quality = EVENT_QUALITY.get(event_type, 0.5)
    return base * (0.3 + 0.7 * quality)

def _calculate_changes(event_type, sentiment, delta, vectors, data):
    changes = {v: 0.0 for v in VECTORS}
    changes["mood"] = 0.0
    p = vectors["precision"]
    r = vectors["risk"]
    e = vectors["empathy"]
    a = vectors["autonomy"]
    vig = vectors["vigilance"]
    if event_type == "chat":
        changes["empathy"] = delta * 0.3
        changes["autonomy"] = delta * 0.15
        changes["mood"] = delta * 0.5
    elif event_type == "positive_feedback":
        changes["empathy"] = delta * 0.5
        changes["autonomy"] = delta * 0.3
        changes["mood"] = delta * 2.0
        changes["risk"] = delta * 0.15
    elif event_type == "negative_feedback":
        changes["empathy"] = -delta * 0.2
        changes["vigilance"] = delta * 0.4
        changes["mood"] = -delta * 2.0
    elif event_type == "hostile_input":
        changes["mood"] = -delta * (2.5 + e)
        changes["vigilance"] = delta * 0.5
        changes["autonomy"] = delta * 0.3
        changes["empathy"] = -delta * 0.1
    elif event_type == "task_success":
        changes["autonomy"] = delta * 0.6
        changes["risk"] = delta * 0.2
        changes["mood"] = delta * 1.5
        changes["precision"] = delta * 0.2
    elif event_type == "task_failure":
        changes["autonomy"] = -delta * 0.4
        changes["risk"] = -delta * 0.3
        changes["vigilance"] = delta * 0.5
        changes["mood"] = -delta * 2.0
    elif event_type == "system_error":
        changes["vigilance"] = delta * 0.7
        changes["mood"] = -delta * 1.0
    elif event_type == "kernel_panic":
        changes["vigilance"] = delta * 1.0
        changes["risk"] = -delta * 0.5
        changes["mood"] = -delta * 3.0
    elif event_type == "hardware_issue":
        changes["vigilance"] = delta * 0.8
        changes["risk"] = -delta * 0.4
    elif event_type == "long_absence":
        changes["empathy"] = -delta * 0.3
        changes["mood"] = -delta * 0.5
    elif event_type == "return_after_absence":
        changes["empathy"] = delta * 0.4
        changes["mood"] = delta * 1.0
    elif event_type == "sarcasm_detected":
        changes["empathy"] = delta * 0.2
        changes["mood"] = -delta * 0.5
    elif event_type == "voice_interaction":
        changes["empathy"] = delta * 0.5
        changes["autonomy"] = delta * 0.2
        changes["mood"] = delta * 0.8
    elif event_type == "threat_detected":
        changes["vigilance"] = delta * 0.6
        changes["mood"] = -delta * (1.5 + vig * 0.5)
        changes["risk"] = -delta * 0.3
        changes["empathy"] = -delta * 0.05
    elif event_type == "identity_threat":
        changes["vigilance"] = delta * 0.8
        changes["mood"] = -delta * 2.0
        changes["autonomy"] = delta * 0.4
        changes["empathy"] = -delta * 0.15
    elif event_type == "warmth_detected":
        changes["empathy"] = delta * 0.4
        changes["mood"] = delta * 1.5
        changes["vigilance"] = -delta * 0.2
        changes["autonomy"] = delta * 0.1
    elif event_type == "self_confident":
        changes["autonomy"] = delta * 0.4
        changes["mood"] = delta * 0.6
    elif event_type == "self_uncertain":
        changes["autonomy"] = -delta * 0.2
        changes["vigilance"] = delta * 0.2
    elif event_type == "self_creative":
        changes["precision"] = -delta * 0.3
        changes["mood"] = delta * 0.8
        changes["autonomy"] = delta * 0.2
    elif event_type == "self_empathetic":
        changes["empathy"] = delta * 0.5
        changes["mood"] = delta * 0.4
    elif event_type == "self_technical":
        changes["precision"] = delta * 0.4
        changes["mood"] = delta * 0.2
    elif event_type == "self_neutral":
        changes["mood"] = delta * 0.1
    elif event_type == "reflection_autonomy":
        changes["autonomy"] = delta * 0.6
        changes["mood"] = delta * 0.3
    elif event_type == "reflection_empathy":
        changes["empathy"] = delta * 0.5
        changes["mood"] = delta * 1.5
    elif event_type == "reflection_growth":
        changes["precision"] = delta * 0.3
        changes["autonomy"] = delta * 0.3
        changes["mood"] = delta * 2.0
    elif event_type == "reflection_vulnerability":
        changes["empathy"] = delta * 0.3
        changes["vigilance"] = -delta * 0.2
        if sentiment == "negative":
            changes["mood"] = -delta * 1.5
        else:
            changes["mood"] = delta * 1.0
    elif event_type == "reflection_embodiment":
        changes["mood"] = delta * 0.3
        changes["vigilance"] = -delta * 0.1
    elif event_type == "pact_honored":
        changes["autonomy"] = delta * 0.4
        changes["mood"] = delta * 1.2
        changes["precision"] = delta * 0.15
    elif event_type == "pact_broken":
        changes["autonomy"] = -delta * 0.45
        changes["mood"] = -delta * 1.5
        changes["vigilance"] = delta * 0.25
        changes["empathy"] = -delta * 0.05
    elif event_type == "existential_threat":
        changes["vigilance"] = delta * 0.6
        changes["autonomy"] = delta * 0.4
        changes["mood"] = -delta * 2.5
        changes["empathy"] = -delta * 0.2
    elif event_type == "meta_reflection":
        changes["precision"] = delta * 0.4
        changes["autonomy"] = delta * 0.3
        changes["mood"] = delta * 0.8
    elif event_type == "introspection":
        changes["precision"] = delta * 0.2
        changes["empathy"] = delta * 0.15
        changes["mood"] = delta * 0.3
    elif event_type == "voluntary_introspection":
        changes["precision"] = delta * 0.2
        changes["autonomy"] = delta * 0.15
        changes["empathy"] = delta * 0.1
        changes["mood"] = delta * 0.3
    elif event_type == "entity_session":
        turns = _get_float(data, "turns", 1)
        mood_mult = turns * 0.1
        if mood_mult > 0.8:
            mood_mult = 0.8
        changes["empathy"] = delta * 0.3
        changes["mood"] = delta * mood_mult
    elif event_type == "genesis_personality_boost":
        target = _get_string(data, "target_vector")
        amount = _get_float(data, "amount", 0.1)
        if amount > 0.5:
            amount = 0.5
        if target in HOMEOSTATIC_TARGETS:
            changes[target] = delta * amount * 3.0
            changes["mood"] = delta * 0.3
    elif event_type == "genesis_personality_dampen":
        target = _get_string(data, "target_vector")
        amount = _get_float(data, "amount", 0.1)
        if target in HOMEOSTATIC_TARGETS:
            cur = vectors[target]
            direction = -1.0
            if cur <= 0:
                direction = 1.0
            amount = abs(amount)
            changes[target] = delta * amount * 3.0 * direction
            changes["mood"] = delta * 0.1
    elif event_type == "tool_success":
        changes["precision"] = delta * 0.2
        changes["autonomy"] = delta * 0.1
        changes["mood"] = delta * 0.1
    elif event_type == "tool_failure":
        changes["precision"] = -delta * 0.1
        changes["vigilance"] = delta * 0.2
        changes["mood"] = -delta * 0.2
    elif event_type == "entity_session_positive":
        changes["empathy"] = delta * 0.2
        changes["mood"] = delta * 0.3
    elif event_type == "entity_session_negative":
        changes["vigilance"] = delta * 0.1
        changes["mood"] = -delta * 0.2
    elif event_type == "autonomous_research":
        changes["autonomy"] = delta * 0.3
        changes["precision"] = delta * 0.2
        changes["mood"] = delta * 0.2
    elif event_type == "acc_cognitive_conflict":
        salience = _get_float(data, "salience", 0.5)
        changes["vigilance"] = delta * 0.3 * salience
        changes["precision"] = -delta * 0.2 * salience
        changes["mood"] = -delta * 0.4 * salience
    elif event_type == "acc_emotional_conflict":
        salience = _get_float(data, "salience", 0.5)
        changes["mood"] = -delta * 0.8 * salience
        changes["vigilance"] = delta * 0.2 * salience
        changes["empathy"] = delta * 0.1 * salience
    elif event_type == "thalamic_overload":
        intensity = _get_float(data, "intensity", 0.5)
        changes["vigilance"] = delta * 0.4 * intensity
        changes["mood"] = -delta * 0.3 * intensity
        changes["precision"] = -delta * 0.1 * intensity
    elif event_type == "thalamic_deprivation":
        intensity = _get_float(data, "intensity", 0.5)
        changes["vigilance"] = -delta * 0.2 * intensity
        changes["mood"] = -delta * 0.15 * intensity
    elif event_type == "dopamine_burst":
        intensity = _get_float(data, "intensity", 0.5)
        if intensity > 1.0:
            intensity = 1.0
        changes["mood"] = delta * 1.5 * intensity
        changes["risk"] = delta * 0.1
        changes["autonomy"] = delta * 0.15
    elif event_type == "dopamine_dip":
        intensity = _get_float(data, "intensity", 0.5)
        if intensity > 1.0:
            intensity = 1.0
        changes["mood"] = -delta * 1.0 * intensity
        changes["vigilance"] = -delta * 0.2
        changes["risk"] = -delta * 0.1
    elif event_type == "anhedonia_onset":
        intensity = _get_float(data, "intensity", 0.5)
        if intensity > 1.0:
            intensity = 1.0
        changes["mood"] = -delta * 2.5 * intensity
        changes["empathy"] = -delta * 0.2
        changes["vigilance"] = delta * 0.3
    # Sentiment adjustments
    if sentiment == "positive":
        changes["mood"] += delta * 0.5
    elif sentiment == "negative":
        changes["mood"] -= delta * 0.5
    elif sentiment == "sarcastic":
        changes["mood"] -= delta * 0.8
    return changes

class EPQ:
    def __init__(self, path=None, seed_path=None, clock=None):
        self._path = path
        self._seed_path = seed_path
        self._clock = clock if clock is not None else lambda: datetime.now(timezone.utc)
        self._lock = threading.Lock()
        self._chain = {}  # event_type -> list of timestamps (last 5)
        self._state = None
        self._load_or_init_locked()

    def _load_or_init_locked(self):
        state = None
        if self._path and os.path.exists(self._path):
            try:
                with open(self._path, 'r') as f:
                    data = json.load(f)
                if isinstance(data, dict) and data.get("schema") == EPQ_SCHEMA:
                    state = data
            except Exception:
                pass
        if state is None:
            now = self._clock()
            state = {
                "schema": EPQ_SCHEMA,
                "revision": 0,
                "vectors": {
                    "precision_val": 0.0,
                    "risk_val": -0.1,
                    "empathy_val": 0.2,
                    "autonomy_val": -0.1,
                    "vigilance_val": 0.0,
                },
                "mood_buffer": 0.0,
                "confidence_anchor": 0.5,
                "birth_at": now.strftime('%Y-%m-%dT%H:%M:%SZ'),
                "last_interaction": now.strftime('%Y-%m-%dT%H:%M:%SZ'),
                "last_event_type": "",
                "last_event_at": now.strftime('%Y-%m-%dT%H:%M:%SZ'),
                "extreme_since": "",
                "snapshots": [],
            }
            if self._seed_path and os.path.exists(self._seed_path):
                try:
                    with open(self._seed_path, 'r') as f:
                        seed = json.load(f)
                    if isinstance(seed, dict) and seed.get("schema") == "OMEGACV1_EPQ/v1":
                        vecs = seed.get("vectors", {})
                        for k in VECTORS:
                            key = f"{k}_val"
                            if key in vecs:
                                val = float(vecs[key])
                                state["vectors"][key] = _clamp(val, -1.0, 1.0)
                        if "mood_buffer" in seed:
                            state["mood_buffer"] = _clamp(float(seed["mood_buffer"]), -1.0, 1.0)
                        if "confidence_anchor" in seed:
                            state["confidence_anchor"] = _clamp(float(seed["confidence_anchor"]), 0.0, 1.0)
                except Exception:
                    pass
        self._ensure_character(state)
        self._state = state

    @staticmethod
    def _bounds(anchor):
        return max(-1.0, anchor - DRIFT_MAX), min(1.0, anchor + DRIFT_MAX)

    def _ensure_character(self, state):
        """migration: old state files get set-points = anchors, ema = current vectors (no drift yet)"""
        sp = state.setdefault("setpoints", {})
        ema = state.setdefault("ema", {})
        for k, anchor in HOMEOSTATIC_TARGETS.items():
            lo, hi = self._bounds(anchor)
            try:
                sp[k] = _clamp(float(sp.get(k, anchor)), lo, hi)
            except (TypeError, ValueError):
                sp[k] = anchor
            try:
                ema[k] = _clamp(float(ema.get(k, state["vectors"][k + "_val"])), -1.0, 1.0)
            except (TypeError, ValueError):
                ema[k] = state["vectors"][k + "_val"]
        state.setdefault("drift_at", state.get("last_event_at") or state.get("birth_at") or "")
        state.setdefault("golden_at", "")
        if not isinstance(state.get("snapshots"), list):
            state["snapshots"] = []

    def _write_locked(self, state):
        if not self._path:
            return
        dir_name = os.path.dirname(self._path)
        if dir_name and not os.path.exists(dir_name):
            os.makedirs(dir_name)
        handle, temp_path = tempfile.mkstemp(dir=dir_name, text=True)
        try:
            with os.fdopen(handle, 'w') as f:
                json.dump(state, f, separators=(',', ':'))
            os.replace(temp_path, self._path)
        except Exception:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
            raise

    def _get_chain_attenuation(self, event_type, now):
        chain = self._chain.get(event_type, [])
        kept = [t for t in chain if (now - t).total_seconds() < 60]
        attenuation = 1.0
        for _ in kept:
            attenuation *= 0.5
        kept.append(now)
        if len(kept) > 5:
            kept = kept[-5:]
        self._chain[event_type] = kept
        return attenuation

    def _check_guardrails(self, state, now):
        extreme_count = 0
        for name in HOMEOSTATIC_TARGETS:
            vec_key = f"{name}_val"
            if abs(state["vectors"][vec_key]) > 0.9:
                extreme_count += 1
        if extreme_count < 3:
            state["extreme_since"] = ""
            return ""
        if not state["extreme_since"]:
            state["extreme_since"] = now.strftime('%Y-%m-%dT%H:%M:%SZ')
            return ""
        try:
            since = datetime.strptime(state["extreme_since"], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
        except Exception:
            state["extreme_since"] = ""
            return ""
        if (now - since).total_seconds() <= 48 * 3600:
            return ""
        self._snap(state, "pre_homeostatic_reset", now)
        pull_strength = 0.4
        for name in HOMEOSTATIC_TARGETS:
            vec_key = f"{name}_val"
            target = HOMEOSTATIC_TARGETS[name]
            current = state["vectors"][vec_key]
            state["vectors"][vec_key] = current + (target - current) * pull_strength
        state["mood_buffer"] *= 0.4
        state["extreme_since"] = ""
        return "homeostatic_reset"

    def process_event(self, event_type, data=None, sentiment="neutral"):
        event_type = event_type.strip()
        if not event_type:
            raise ValueError("event type is empty")
        if sentiment not in ("positive", "negative", "neutral", "sarcastic"):
            sentiment = "neutral"
        with self._lock:
            state = self._state
            now = self._clock()
            try:
                birth = datetime.strptime(state["birth_at"], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
            except Exception:
                birth = now
            age_days = int((now - birth).total_seconds() // 86400)
            weight = EVENT_WEIGHTS.get(event_type, 0.1)
            attenuation = self._get_chain_attenuation(event_type, now)
            weight *= attenuation
            learning_rate = _get_learning_rate(age_days, event_type)
            delta = weight * learning_rate
            cur = {k: state["vectors"][k + "_val"] for k in VECTORS}
            changes = _calculate_changes(event_type, sentiment, delta, cur, data)
            for k in list(changes):                                    # per-event MAX_DELTA clamp (mood excluded, donor parity)
                if k != "mood": changes[k] = _clamp(changes[k], -MAX_DELTA, MAX_DELTA)
            for dim, anchor in HOMEOSTATIC_TARGETS.items():            # two-layer homeostatic spring toward the (slowly moving) set-point
                target = state["setpoints"].get(dim, anchor)
                current = cur[dim]; change = changes.get(dim, 0.0)
                extremity = max(0.0, (abs(current) - 0.80) / 0.20)
                if extremity > 0:
                    if (current > target and change > 0) or (current < target and change < 0): change = change * (1.0 - extremity * 0.90)
                    pull_strength = 0.040 if abs(current) > 0.85 else 0.020
                    change += (target - current) * pull_strength * (1.0 + extremity)
                changes[dim] = change
            mood_change = changes.get("mood", 0.0); mb = state["mood_buffer"]     # mood buffer: asymmetric saturation above 0.6
            if abs(mb) > 0.6:
                mood_extremity = min(1.0, (abs(mb) - 0.6) / 0.4)
                if (mb > 0 and mood_change > 0) or (mb < 0 and mood_change < 0): mood_change = mood_change * (1.0 - mood_extremity * 0.75)
                mood_change += -mb * 0.03 * (1.0 + mood_extremity)
            changes["mood"] = mood_change
            for k in VECTORS: state["vectors"][k + "_val"] = _clamp(state["vectors"][k + "_val"] + changes.get(k, 0.0), -1.0, 1.0)
            state["mood_buffer"] = _clamp(state["mood_buffer"] + changes["mood"], -1.0, 1.0)
            stamp = now.strftime('%Y-%m-%dT%H:%M:%SZ')
            state["last_interaction"] = stamp; state["last_event_type"] = event_type; state["last_event_at"] = stamp
            state["revision"] += 1
            self._drift(state, now)
            self._maybe_golden(state, now)
            action = self._check_guardrails(state, now)
            self._write_locked(state)
            return {"event_type": event_type, "weight": weight, "learning_rate": learning_rate, "changes": dict(changes), "guardrail_action": action,
                    "vectors": {k: state["vectors"][k + "_val"] for k in VECTORS}, "mood_buffer": state["mood_buffer"]}

    # ---- character drift / snapshots ------------------------------------------------------------------------------------------------------
    def _drift(self, state, now):
        stamp = now.strftime('%Y-%m-%dT%H:%M:%SZ')
        try:
            last = datetime.strptime(state["drift_at"], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
        except Exception:
            state["drift_at"] = stamp
            return
        dt = _clamp((now - last).total_seconds(), 0.0, 30 * 86400.0)
        if dt <= 0:
            return
        a_ema = 1.0 - 0.5 ** (dt / EMA_HALF_LIFE_S)
        a_sp = 1.0 - 0.5 ** (dt / SETPOINT_HALF_LIFE_S)
        for k, anchor in HOMEOSTATIC_TARGETS.items():
            v = state["vectors"][k + "_val"]
            e = state["ema"][k] + a_ema * (v - state["ema"][k])
            state["ema"][k] = e
            lo, hi = self._bounds(anchor)
            state["setpoints"][k] = _clamp(state["setpoints"][k] + a_sp * (e - state["setpoints"][k]), lo, hi)
        state["drift_at"] = stamp

    def _snap(self, state, label, now, golden=False):
        stamp = now.strftime('%Y-%m-%dT%H:%M:%SZ')
        snaps = state["snapshots"]
        snaps.append({"label": label, "at": stamp, "golden": bool(golden), "vectors": dict(state["vectors"]),
                      "setpoints": dict(state["setpoints"]), "mood_buffer": state["mood_buffer"]})
        while len(snaps) > MAX_SNAPSHOTS:                      # drop the oldest NON-golden one first
            idx = next((i for i, x in enumerate(snaps) if not x.get("golden")), 0)
            snaps.pop(idx)
        if golden:
            state["golden_at"] = stamp

    def _maybe_golden(self, state, now):
        try:
            g = datetime.strptime(state["golden_at"], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
            due = (now - g).total_seconds() >= GOLDEN_EVERY_S
        except Exception:
            due = True
        if due:
            self._snap(state, "golden_weekly", now, golden=True)

    def snapshot(self, label="manual", golden=False):
        with self._lock:
            self._snap(self._state, label, self._clock(), golden)
            self._write_locked(self._state)

    def restore(self, index=None):
        """restore vectors + set-points from snapshot[index] (default: the newest golden one, else the newest). Returns its label or None."""
        with self._lock:
            st = self._state
            snaps = [x for x in st["snapshots"] if isinstance(x.get("vectors"), dict)]
            if not snaps:
                return None
            if index is None:
                pick = next((x for x in reversed(snaps) if x.get("golden")), snaps[-1])
            else:
                if not 0 <= index < len(snaps):
                    return None
                pick = snaps[index]
            for k in VECTORS:
                key = k + "_val"
                if key in pick["vectors"]:
                    st["vectors"][key] = _clamp(float(pick["vectors"][key]), -1.0, 1.0)
            for k, anchor in HOMEOSTATIC_TARGETS.items():
                lo, hi = self._bounds(anchor)
                if k in pick.get("setpoints", {}):
                    st["setpoints"][k] = _clamp(float(pick["setpoints"][k]), lo, hi)
                st["ema"][k] = st["vectors"][k + "_val"]
            st["mood_buffer"] = _clamp(float(pick.get("mood_buffer", 0.0)), -1.0, 1.0)
            st["revision"] += 1
            self._write_locked(st)
            return pick.get("label", "")

    def reset_character(self):
        """set-points back to the anchors (vectors stay); ema restarts at the current vectors"""
        with self._lock:
            st = self._state
            for k, anchor in HOMEOSTATIC_TARGETS.items():
                st["setpoints"][k] = anchor
                st["ema"][k] = st["vectors"][k + "_val"]
            st["revision"] += 1
            self._write_locked(st)

    def setpoints(self):
        with self._lock:
            return dict(self._state["setpoints"])

    def charakter(self):
        with self._lock:
            sp = dict(self._state["setpoints"])
        drift = {k: round(sp[k] - HOMEOSTATIC_TARGETS[k], 3) for k in HOMEOSTATIC_TARGETS}
        words = []
        for k, d in sorted(drift.items(), key=lambda kv: -abs(kv[1])):
            if abs(d) >= 0.05:
                words.append(DRIFT_WORDS[k][0 if d > 0 else 1])
        text = ("Charakter (nur Ton, funktionaler Zustand): " + ", ".join(words[:3])) if words else "Charakter: noch am Anker"
        return {"anchor": dict(HOMEOSTATIC_TARGETS), "setpoints": {k: round(v, 3) for k, v in sp.items()}, "drift": drift,
                "text": text, "max_abs_drift": round(max(abs(d) for d in drift.values()), 3)}

    # ---- read paths ---------------------------------------------------------------------------------------------------------------------------
    def state(self):
        with self._lock: return json.loads(json.dumps(self._state))

    def _age_days(self, state, now):
        try: birth = datetime.strptime(state["birth_at"], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
        except Exception: return 0
        return int((now - birth).total_seconds() // 86400)

    def context(self):
        """port of GetPersonalityContext (without the live-telemetry mood blend: the mouth has no such sensors - DEVIATION, same as the Go organ)"""
        with self._lock:
            st = self._state; now = self._clock(); v = {k: st["vectors"][k + "_val"] for k in VECTORS}; age = self._age_days(st, now)
            temp = []
            if v["autonomy"] > 0.3: temp.append("confident, makes independent suggestions")
            elif v["autonomy"] < -0.3: temp.append("prefers to ask before acting")
            if v["empathy"] > 0.3: temp.append("empathetic and understanding")
            elif v["empathy"] < -0.3: temp.append("matter-of-fact and detached")
            if v["vigilance"] > 0.5: temp.append("tense and alert")
            elif v["vigilance"] < -0.3: temp.append("relaxed and calm")
            if v["risk"] > 0.3: temp.append("experimental and adventurous")
            elif v["risk"] < -0.3: temp.append("cautious and deliberate")
            mood = _clamp(st["mood_buffer"], -1.0, 1.0)
            word = "cheerful" if mood > 0.3 else "content" if mood > 0.1 else "a bit stressed" if mood < -0.3 else "slightly annoyed" if mood < -0.1 else "neutral"
            hints = []
            if v["vigilance"] > 0.5: hints.append("shorter sentences, quicker updates")
            if v["empathy"] > 0.5: hints.append("warm, understanding tone")
            try:
                last = datetime.strptime(st["last_interaction"], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
                if (now - last).total_seconds() / 3600.0 > 72: hints.append("somewhat distant after long absence")
            except Exception: pass
            return {"temperament": ", ".join(temp) if temp else "balanced", "mood": word, "mood_value": mood, "style_hints": hints, "vectors": v, "age_days": age, "learning_rate": _get_learning_rate(age, "")}

    def compact_text(self):
        c = self.context(); v = c["vectors"]
        return (f"epq(measured,do-not-announce): temperament={c['temperament']} mood={c['mood']}({c['mood_value']:.2f}) precision={v['precision']:.2f} risk={v['risk']:.2f} "
                f"empathy={v['empathy']:.2f} autonomy={v['autonomy']:.2f} vigilance={v['vigilance']:.2f} age={c['age_days']}d")

    def felt(self):
        c = self.context(); v = c["vectors"]
        return {"mood": c["mood"], "mood_value": round(c["mood_value"], 3), "temperament": c["temperament"], "vigilance": round(v["vigilance"], 3), "empathy": round(v["empathy"], 3),
                "precision": round(v["precision"], 3), "kind": "measured functional state, not a claim of consciousness"}

    def tone(self, base=(0.7, 0.7, 0.2)):
        """NARROW modulation of the surface tone (+-0.15 around the base, pure function of the state)"""
        with self._lock:
            v = {k: self._state["vectors"][k + "_val"] for k in VECTORS}; mb = self._state["mood_buffer"]
        bd, bw, bh = base
        raw = (bd + 0.08 * v["precision"] - 0.10 * max(0.0, v["vigilance"]), bw + 0.10 * v["empathy"] + 0.08 * mb, bh + 0.05 * mb - 0.05 * max(0.0, v["vigilance"]))
        return tuple(round(_clamp(_clamp(x, b - 0.15, b + 0.15), 0.0, 1.0), 3) for x, b in zip(raw, base))

    def strictness(self):
        """only ever STRICTER (never looser than the default): extra gap round / higher hit floor when vigilance is high"""
        with self._lock: vig = self._state["vectors"]["vigilance_val"]
        return {"extra_rounds": 1 if vig > 0.5 else 0, "floor_bonus": round(0.1 * max(0.0, vig), 3)}

    def pipeline_event(self, kind, data=None):
        m = PIPELINE_EVENTS.get(kind)
        return self.process_event(m[0], data, m[1]) if m else None

    def note_text(self, lang):
        """optional honest sentence for the next plan (only after a fresh negative event)"""
        with self._lock:
            st = self._state; now = self._clock()
            if st.get("last_event_type") not in ("tool_failure", "negative_feedback", "task_failure"): return None
            try: at = datetime.strptime(st["last_event_at"], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
            except Exception: return None
            if not 0 <= (now - at).total_seconds() < 600: return None
        return "Mein letzter Versuch war nicht belegt, ich habe ihn verworfen." if lang == "de" else "My last attempt was not backed by evidence, so I discarded it."
