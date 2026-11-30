"""
Key and KeyPool implementation for smallH connector.

Provides thread-safe API key management with cooldown, rotation, and status tracking.
"""

from __future__ import annotations

import fnmatch
import hashlib
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional


@dataclass
class Key:
    """API key with metadata. Secret is only accessible via secret() method."""
    id: str
    name: str
    fingerprint: str
    _secret: str = field(repr=False)

    def secret(self) -> str:
        """Return the secret value. Only accessor for the secret."""
        return self._secret

    def __repr__(self) -> str:
        return f"Key(id={self.id!r}, name={self.name!r}, fingerprint={self.fingerprint!r})"

    def __str__(self) -> str:
        return f"Key({self.id})"


class _KeyState:
    """Internal mutable state for a key in the pool."""

    def __init__(self, key: Key) -> None:
        self.key = key
        self.in_flight: int = 0
        self.ok: int = 0
        self.fail: int = 0
        self.consecutive_429: int = 0
        self.consecutive_5xx: int = 0
        self.cooling_until: float = 0.0
        self.dead: bool = False
        self.last_used: float = 0.0

    @property
    def state(self) -> str:
        if self.dead:
            return "dead"
        if self.cooling_until > 0:
            return "cooling"
        return "ok"

    def cooldown_left(self, now: float) -> float:
        if self.cooling_until <= now:
            return 0.0
        return self.cooling_until - now

    def is_available(self, now: float) -> bool:
        return not self.dead and self.cooling_until <= now and self.in_flight == 0


class KeyPool:
    """Thread-safe pool of API keys with least-in-flight then LRU rotation."""

    def __init__(
        self,
        provider: str,
        keys: list[Key],
        clock: Optional[callable] = None,
    ) -> None:
        self.provider = provider
        self._keys: list[_KeyState] = [_KeyState(k) for k in keys]
        self._clock = clock or time.monotonic
        self._lock = threading.RLock()
        self.missing: list[str] = []

    @classmethod
    def from_spec(
        cls,
        provider: str,
        spec: dict[str, Any],
        environ: Optional[dict[str, str]] = None,
        clock: Optional[callable] = None,
    ) -> KeyPool:
        """
        Create KeyPool from specification.

        spec keys (all optional, combined, de-duplicated by name):
        - "env": list of environment variable names
        - "env_glob": list of fnmatch patterns over environ names
        - "file": path to a dotenv file (lines NAME=VALUE, optional 'export ',
                  optional single/double quotes, '#' comments; ~ expanded)
        Only names selected by "env"/"env_glob" are taken from the file.
        Process environment wins over the file.
        Empty or missing values are skipped and counted in pool.missing.
        """
        environ = environ or os.environ
        selected_names: set[str] = set()

        # Collect names from "env"
        for name in spec.get("env", []):
            selected_names.add(name)

        # Collect names from "env_glob" patterns
        for pattern in spec.get("env_glob", []):
            for name in environ:
                if fnmatch.fnmatch(name, pattern):
                    selected_names.add(name)

        # Parse dotenv file if specified
        file_values: dict[str, str] = {}
        file_path = spec.get("file")
        if file_path:
            path = Path(file_path).expanduser()
            if path.exists():
                file_values = cls._parse_dotenv_file(path)

        # Build keys: environ wins over file
        keys: list[Key] = []
        missing: list[str] = []

        for name in sorted(selected_names):
            value = environ.get(name)
            if value is None:
                value = file_values.get(name)
            if value is None or value == "":
                missing.append(name)
                continue
            fingerprint = hashlib.sha256(value.encode()).hexdigest()[:8]
            key_id = f"{provider}:{name}:{fingerprint}"
            keys.append(Key(id=key_id, name=name, fingerprint=fingerprint, _secret=value))

        pool = cls(provider, keys, clock)
        pool.missing = missing
        return pool

    @staticmethod
    def _parse_dotenv_file(path: Path) -> dict[str, str]:
        """Parse a dotenv file, returning name->value dict."""
        result: dict[str, str] = {}
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("export "):
                    line = line[7:].strip()
                if "=" not in line:
                    continue
                name, value = line.split("=", 1)
                name = name.strip()
                value = value.strip()
                # Strip optional quotes
                if len(value) >= 2 and (
                    (value[0] == '"' and value[-1] == '"')
                    or (value[0] == "'" and value[-1] == "'")
                ):
                    value = value[1:-1]
                result[name] = value
        return result

    def acquire(self) -> Optional[Key]:
        """Acquire a key: least in_flight, then least recently used, then name."""
        with self._lock:
            now = self._clock()
            candidates = [ks for ks in self._keys if ks.is_available(now)]
            if not candidates:
                return None
            # Sort by in_flight asc, last_used asc, name asc
            candidates.sort(key=lambda ks: (ks.in_flight, ks.last_used, ks.key.name))
            chosen = candidates[0]
            chosen.in_flight += 1
            chosen.last_used = now
            return chosen.key

    def release(self, key: Key, status: int, retry_after: Optional[float] = None) -> None:
        """Release a key and update its state based on response status."""
        with self._lock:
            now = self._clock()
            ks = self._find_key_state(key)
            if ks is None:
                return
            # Decrement in_flight, not below 0
            ks.in_flight = max(0, ks.in_flight - 1)

            if 200 <= status < 300:
                ks.ok += 1
                ks.consecutive_429 = 0
                ks.consecutive_5xx = 0
                ks.cooling_until = 0.0
            elif status == 429:
                ks.fail += 1
                ks.consecutive_429 += 1
                ks.consecutive_5xx = 0
                n = ks.consecutive_429
                backoff = 2.0 * (2 ** (n - 1))
                delay = max(retry_after or 0.0, backoff)
                delay = min(delay, 300.0)
                ks.cooling_until = now + delay
            elif status in (401, 403):
                ks.fail += 1
                ks.dead = True
                ks.cooling_until = 0.0
            elif status >= 500 or status == 0:
                ks.fail += 1
                ks.consecutive_5xx += 1
                ks.consecutive_429 = 0
                n = ks.consecutive_5xx
                backoff = 5.0 * (2 ** (n - 1))
                delay = min(backoff, 60.0)
                ks.cooling_until = now + delay
            else:
                # Other 4xx: counted as fail, no cooldown
                ks.fail += 1
                ks.consecutive_429 = 0
                ks.consecutive_5xx = 0

    def wait_time(self) -> float:
        """Return seconds until a key becomes available, or inf if none ever will."""
        with self._lock:
            now = self._clock()
            # If any key available now, wait_time is 0
            for ks in self._keys:
                if ks.is_available(now):
                    return 0.0
            # If no keys at all, or all keys are dead, return inf
            if not self._keys or all(ks.dead for ks in self._keys):
                return float("inf")
            # Otherwise, earliest cooling key
            min_cooldown = min(ks.cooldown_left(now) for ks in self._keys if not ks.dead)
            return max(0.0, min_cooldown)

    def status(self) -> list[dict[str, Any]]:
        """Return status list for all keys (no secrets)."""
        with self._lock:
            now = self._clock()
            result = []
            for ks in self._keys:
                result.append(
                    {
                        "id": ks.key.id,
                        "name": ks.key.name,
                        "fingerprint": ks.key.fingerprint,
                        "state": ks.state,
                        "in_flight": ks.in_flight,
                        "ok": ks.ok,
                        "fail": ks.fail,
                        "cooldown_left": ks.cooldown_left(now),
                    }
                )
            return result

    def _find_key_state(self, key: Key) -> Optional[_KeyState]:
        for ks in self._keys:
            if ks.key is key:
                return ks
        return None
