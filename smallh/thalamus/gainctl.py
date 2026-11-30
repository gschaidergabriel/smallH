"""GainCtl: a pure-Python port of OrganKit OK-2 (omega_kit_gainctl.go).

Three variants share one pure transition Step(R, E) -> (R', Out); the
clock enters only as a measured dt (no wall clock inside):

- GC0: EMA baseline + robust z (MAD). Relay iff |z| >= RelayZ.
- GC1: GC0 + adaptation h (rises while a channel keeps being relayed
  unchanged, decays with dt-based exp(-dt/TauRelease)) + a slow Refresh
  re-relay of a fully habituated channel. Burst (|z| >= BurstZ) always
  relays and dishabituates.
- GC2: GC1 + divisive pool normalisation + fatigue-on-win (Recency).

Authority: NONE. O(1) per channel per step, zero I/O.
"""

from __future__ import annotations
import math
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Optional


class GainVariant(IntEnum):
    """Gain control variant: GC0, GC1, or GC2."""
    GC0 = 0
    GC1 = 1
    GC2 = 2

    def __str__(self) -> str:
        return self.name


@dataclass
class GainCtlConfig:
    """Configuration for one channel class. Zero fields take defaults (see with_defaults)."""
    variant: GainVariant = GainVariant.GC0
    tau_baseline: float = 0.0      # seconds, slow baseline (default 300)
    tau_attack: float = 0.0        # seconds, adaptation rise (default 60)
    tau_release: float = 0.0       # seconds, adaptation recovery (default 300)
    h_max: float = 0.0             # adaptation cap < 1 (default 0.9)
    relay_z: float = 0.0           # |z| threshold for an ordinary relay (default 1.5)
    burst_z: float = 0.0           # |z| threshold for a burst (default 4)
    refresh: float = 0.0           # seconds; suppressed channel re-relayed this often (default 300); <=0 disables (GC1/GC2)
    norm_sigma: float = 0.0        # divisive-normalisation constant (default 1) (GC2)
    fatigue: float = 0.0           # alpha of Score_eff = Score_raw*(1-alpha*Recency) (GC2, default 0.5)
    recency_tau: float = 0.0       # seconds, recency decay (default 120)
    mad_floor: float = 0.0         # minimum robust scale (default 0.02)

    def with_defaults(self) -> GainCtlConfig:
        """Return a copy with zero fields filled with defaults (omega_kit_gainctl.go:60-81)."""
        c = GainCtlConfig(
            variant=self.variant,
            tau_baseline=self.tau_baseline or 300.0,
            tau_attack=self.tau_attack or 60.0,
            tau_release=self.tau_release or 300.0,
            h_max=self.h_max or 0.9,
            relay_z=self.relay_z or 1.5,
            burst_z=self.burst_z or 4.0,
            refresh=self.refresh or 300.0,
            norm_sigma=self.norm_sigma or 1.0,
            fatigue=self.fatigue or 0.5,
            recency_tau=self.recency_tau or 120.0,
            mad_floor=self.mad_floor or 0.02,
        )
        if c.h_max >= 1.0:  # omega_kit_gainctl.go:77-79
            c.h_max = 0.95
        return c


@dataclass
class GainCtlState:
    """State R: five-ish floats per channel (omega_kit_gainctl.go:84-95)."""
    init: bool = False
    baseline: float = 0.0
    mad: float = 0.0
    adapt: float = 0.0
    recency: float = 0.0
    since_relay: float = 0.0
    relays: int = 0
    suppressed: int = 0
    bursts: int = 0
    steps: int = 0


@dataclass
class GainCtlIn:
    """Input E: a channel sample, elapsed seconds since previous step,
    pool activity for divisive normalisation, and whether this channel
    just won a competition (fatigue). X and Dt use Optional[float] where
    None means Unknown (replacing Go's Ev wrappers)."""
    x: Optional[float] = None
    dt: Optional[float] = None
    pool: float = 0.0
    won: bool = False


@dataclass
class GainCtlOut:
    """Step result (omega_kit_gainctl.go:108-115)."""
    y: float = 0.0          # gain-modulated response in [0,1)
    z: float = 0.0
    relay: bool = False
    burst: bool = False
    refreshed: bool = False
    # class field omitted: in Python port, None input -> no output,
    # so we don't need EvKind tracking


class GainCtl:
    """Stateless primitive; the config is its only field (omega_kit_gainctl.go:118-121)."""
    def __init__(self, cfg: GainCtlConfig) -> None:
        self.cfg = cfg.with_defaults()

    def step(self, r: GainCtlState, e: GainCtlIn) -> tuple[GainCtlState, GainCtlOut]:
        """Pure and deterministic: same (R, E) -> same (R', Out).

        Mirrors omega_kit_gainctl.go:124-217 line by line.
        """
        c = self.cfg
        r.steps += 1

        # omega_kit_gainctl.go:130-133: handle dt
        dt = e.dt if e.dt is not None else 0.0
        if dt < 0 or math.isnan(dt) or math.isinf(dt):
            dt = 0.0

        # omega_kit_gainctl.go:137-141: adaptation and recency recover by dt-based decay
        if dt > 0:
            r.adapt *= math.exp(-dt / c.tau_release)                     # line 138
            r.recency *= math.exp(-dt / c.recency_tau)                   # line 139
            r.since_relay += dt                                          # line 140

        # omega_kit_gainctl.go:142-150: handle unknown input
        x = e.x
        if x is None or math.isnan(x) or math.isinf(x):
            # FACT_UNKNOWN + METHOD_PRESENT != FACT_PRESENT: no gain.
            # In Python port: return state unchanged, output all zeros/False.
            return r, GainCtlOut()

        # omega_kit_gainctl.go:151-158: first sample initialises baseline
        if not r.init:
            r.init = True
            r.baseline = x
            r.mad = c.mad_floor
            r.relays += 1
            r.since_relay = 0.0
            return r, GainCtlOut(y=0.0, relay=True)

        # omega_kit_gainctl.go:159-162: compute robust z-score
        scale = max(r.mad, c.mad_floor)
        z = (x - r.baseline) / scale
        az = abs(z)
        out = GainCtlOut(z=z)

        # omega_kit_gainctl.go:164-172: relay/burst/refreshed logic
        relay_z = c.relay_z
        if c.variant >= GainVariant.GC1 and r.adapt > 0:                 # line 165-166
            relay_z = c.relay_z / (1.0 - r.adapt)   # habituated channel needs bigger change
        out.burst = az >= c.burst_z                                      # line 168
        out.relay = out.burst or az >= relay_z                           # line 169
        if c.variant >= GainVariant.GC1 and not out.relay and c.refresh > 0 and r.since_relay >= c.refresh:  # line 170-171
            out.relay = True
            out.refreshed = True

        # omega_kit_gainctl.go:174-183: response magnitude y
        y = math.tanh(az / c.burst_z)                                    # line 175
        if c.variant >= GainVariant.GC1:                                 # line 176-177
            y *= 1.0 - r.adapt
        if c.variant >= GainVariant.GC2:                                 # line 179-182
            y /= c.norm_sigma + max(e.pool, 0.0)
            y *= 1.0 - c.fatigue * min(r.recency, 1.0)
        out.y = y                                                        # line 183

        # omega_kit_gainctl.go:186-205: state update
        if out.burst:                                                    # line 187-189
            r.bursts += 1
            r.adapt = 0.0  # a change dishabituates
        elif c.variant >= GainVariant.GC1 and out.relay and not out.refreshed:  # line 190-192
            # relayed and (per the baseline) unchanged: habituate toward HMax
            r.adapt += (c.h_max - r.adapt) * (1.0 - math.exp(-dt / c.tau_attack))

        # clamp adapt (omega_kit_gainctl.go:194-199)
        if r.adapt > c.h_max:
            r.adapt = c.h_max
        if r.adapt < 0.0:
            r.adapt = 0.0

        if out.relay:                                                    # line 200-205
            r.relays += 1
            r.since_relay = 0.0
        else:
            r.suppressed += 1

        # omega_kit_gainctl.go:206-208: recency update for GC2
        if c.variant >= GainVariant.GC2 and e.won:
            r.recency = min(r.recency + 1.0, 2.0)

        # omega_kit_gainctl.go:211-215: baseline/MAD follow with EMA (after decision)
        if dt > 0:
            a = 1.0 - math.exp(-dt / c.tau_baseline)
            r.mad += a * (1.4826 * abs(x - r.baseline) - r.mad)          # line 213
            r.baseline += a * (x - r.baseline)                           # line 214

        return r, out


def new_gain_ctl(cfg: GainCtlConfig) -> GainCtl:
    """Factory function matching Go's NewGainCtl (omega_kit_gainctl.go:121)."""
    return GainCtl(cfg)