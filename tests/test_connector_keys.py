"""
Tests for smallh.connector.keys - Key and KeyPool.

Uses a fake clock for deterministic time-dependent behaviour.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from smallh.connector.keys import Key, KeyPool


class FakeClock:
    """Controllable monotonic clock for tests."""

    def __init__(self, start: float = 0.0) -> None:
        self._now = start

    def __call__(self) -> float:
        return self._now

    def advance(self, delta: float) -> None:
        self._now += delta

    def set(self, value: float) -> None:
        self._now = value


def make_key(provider: str, name: str, secret: str) -> Key:
    """Helper to create a Key with correct fingerprint."""
    import hashlib
    fp = hashlib.sha256(secret.encode()).hexdigest()[:8]
    return Key(id=f"{provider}:{name}:{fp}", name=name, fingerprint=fp, _secret=secret)


class TestKey:
    def test_secret_accessor_only(self) -> None:
        k = make_key("prov", "NAME", "test-secret-value")
        assert k.secret() == "test-secret-value"
        # Secret not in repr or str
        assert "test-secret-value" not in repr(k)
        assert "test-secret-value" not in str(k)

    def test_fingerprint_is_sha256_8hex(self) -> None:
        k = make_key("prov", "NAME", "abc")
        import hashlib
        expected = hashlib.sha256(b"abc").hexdigest()[:8]
        assert k.fingerprint == expected

    def test_id_format(self) -> None:
        k = make_key("openai", "OPENAI_KEY", "sk-test")
        assert k.id.startswith("openai:OPENAI_KEY:")
        assert len(k.id.split(":")) == 3


class TestKeyPoolAcquireRotation:
    def test_least_in_flight_then_lru_then_name(self) -> None:
        clock = FakeClock()
        keys = [
            make_key("p", "A", "sa"),
            make_key("p", "B", "sb"),
            make_key("p", "C", "sc"),
        ]
        pool = KeyPool("p", keys, clock=clock)

        # All in_flight=0, last_used=0 -> pick by name (A)
        k1 = pool.acquire()
        assert k1.name == "A"

        # A has in_flight=1, others 0 -> pick B
        k2 = pool.acquire()
        assert k2.name == "B"

        # Release A, now A and C have in_flight=0, last_used: A=0, C=0 -> pick A (name)
        pool.release(k1, 200)
        k3 = pool.acquire()
        assert k3.name == "A"

        # Release B, now B and C have in_flight=0, last_used: B=0, C=0 -> pick B (name)
        pool.release(k2, 200)
        k4 = pool.acquire()
        assert k4.name == "B"

        # Release A, acquire again: A and C both last_used=0, in_flight=0 -> name A wins
        pool.release(k3, 200)
        # Advance clock so last_used differs for next acquire
        clock.advance(1)
        k5 = pool.acquire()
        # Both A and C have last_used=0 (A was last acquired at t=0), tie -> name A
        assert k5.name == "A"  # TEST-CHANGE: fixed expectation to match spec (name tiebreak)

    def test_acquire_none_when_all_busy_or_cooling(self) -> None:
        clock = FakeClock()
        keys = [make_key("p", "A", "sa"), make_key("p", "B", "sb")]
        pool = KeyPool("p", keys, clock=clock)

        k1 = pool.acquire()
        k2 = pool.acquire()
        assert pool.acquire() is None

        # Release one with 429 -> cooling
        pool.release(k1, 429)
        assert pool.acquire() is None  # B still in_flight, A cooling

        pool.release(k2, 200)
        # A still cooling, B available
        k3 = pool.acquire()
        assert k3.name == "B"

    def test_acquire_none_when_all_dead(self) -> None:
        clock = FakeClock()
        keys = [make_key("p", "A", "sa")]
        pool = KeyPool("p", keys, clock=clock)

        k = pool.acquire()
        pool.release(k, 401)  # dead
        assert pool.acquire() is None


class TestKeyPool429Cooldown:
    def test_429_cooldown_grows_2_4_8_capped_300(self) -> None:
        clock = FakeClock()
        keys = [make_key("p", "A", "sa")]
        pool = KeyPool("p", keys, clock=clock)

        k = pool.acquire()
        pool.release(k, 429)  # 1st 429 -> 2s
        st = pool.status()[0]
        assert st["cooldown_left"] == pytest.approx(2.0)

        clock.advance(2)
        k = pool.acquire()
        pool.release(k, 429)  # 2nd 429 -> 4s
        st = pool.status()[0]
        assert st["cooldown_left"] == pytest.approx(4.0)

        clock.advance(4)
        k = pool.acquire()
        pool.release(k, 429)  # 3rd 429 -> 8s
        st = pool.status()[0]
        assert st["cooldown_left"] == pytest.approx(8.0)

        # Fast-forward to 9th 429 (2,4,8,16,32,64,128,256,512->capped 300)
        for i in range(4, 10):  # TEST-CHANGE: range(4,10) gives 6 iterations (4..9) to reach n=9
            clock.advance(2 ** i)
            k = pool.acquire()
            pool.release(k, 429)
        st = pool.status()[0]
        # 9th 429: n=9, backoff=2*2^8=512, capped at 300
        assert st["cooldown_left"] == pytest.approx(300.0)

    def test_429_honours_larger_retry_after(self) -> None:
        clock = FakeClock()
        keys = [make_key("p", "A", "sa")]
        pool = KeyPool("p", keys, clock=clock)

        k = pool.acquire()
        pool.release(k, 429, retry_after=10.0)  # backoff would be 2, but retry_after=10 wins
        st = pool.status()[0]
        assert st["cooldown_left"] == pytest.approx(10.0)

        # retry_after smaller than backoff -> backoff wins
        clock.advance(10)
        k = pool.acquire()
        pool.release(k, 429, retry_after=1.0)  # 2nd 429 backoff=4 > 1
        st = pool.status()[0]
        assert st["cooldown_left"] == pytest.approx(4.0)

    def test_success_resets_429_streak(self) -> None:
        clock = FakeClock()
        keys = [make_key("p", "A", "sa")]
        pool = KeyPool("p", keys, clock=clock)

        k = pool.acquire()
        pool.release(k, 429)  # 1st 429
        clock.advance(2)
        k = pool.acquire()
        pool.release(k, 429)  # 2nd 429
        clock.advance(4)
        k = pool.acquire()
        pool.release(k, 200)  # success
        # Streak reset, next 429 should be 2s again
        k = pool.acquire()
        pool.release(k, 429)
        st = pool.status()[0]
        assert st["cooldown_left"] == pytest.approx(2.0)


class TestKeyPoolAuthFailure:
    def test_401_kills_key_permanently(self) -> None:
        clock = FakeClock()
        keys = [make_key("p", "A", "sa")]
        pool = KeyPool("p", keys, clock=clock)

        k = pool.acquire()
        pool.release(k, 401)
        st = pool.status()[0]
        assert st["state"] == "dead"
        assert pool.acquire() is None

    def test_403_kills_key_permanently(self) -> None:
        clock = FakeClock()
        keys = [make_key("p", "A", "sa")]
        pool = KeyPool("p", keys, clock=clock)

        k = pool.acquire()
        pool.release(k, 403)
        assert pool.status()[0]["state"] == "dead"


class TestKeyPool5xxCooldown:
    def test_5xx_cooldown_grows_5_10_20_capped_60(self) -> None:
        clock = FakeClock()
        keys = [make_key("p", "A", "sa")]
        pool = KeyPool("p", keys, clock=clock)

        k = pool.acquire()
        pool.release(k, 500)  # 1st 5xx -> 5s
        assert pool.status()[0]["cooldown_left"] == pytest.approx(5.0)

        clock.advance(5)
        k = pool.acquire()
        pool.release(k, 502)  # 2nd 5xx -> 10s
        assert pool.status()[0]["cooldown_left"] == pytest.approx(10.0)

        clock.advance(10)
        k = pool.acquire()
        pool.release(k, 0)  # network error counts as 5xx -> 3rd -> 20s
        assert pool.status()[0]["cooldown_left"] == pytest.approx(20.0)

        # Advance to 5th 5xx (5,10,20,40,80->capped 60)
        for i in range(3, 6):
            clock.advance(min(5 * (2 ** i), 60))
            k = pool.acquire()
            pool.release(k, 503)
        st = pool.status()[0]
        assert st["cooldown_left"] == pytest.approx(60.0)

    def test_success_resets_5xx_streak(self) -> None:
        clock = FakeClock()
        keys = [make_key("p", "A", "sa")]
        pool = KeyPool("p", keys, clock=clock)

        k = pool.acquire()
        pool.release(k, 500)
        clock.advance(5)
        k = pool.acquire()
        pool.release(k, 200)  # success resets streak
        k = pool.acquire()
        pool.release(k, 500)  # should be 5s again
        assert pool.status()[0]["cooldown_left"] == pytest.approx(5.0)


class TestKeyPoolOther4xx:
    def test_other_4xx_no_cooldown(self) -> None:
        clock = FakeClock()
        keys = [make_key("p", "A", "sa")]
        pool = KeyPool("p", keys, clock=clock)

        k = pool.acquire()
        pool.release(k, 400)
        assert pool.status()[0]["cooldown_left"] == 0.0
        assert pool.status()[0]["state"] == "ok"

        k = pool.acquire()
        pool.release(k, 404)
        assert pool.status()[0]["cooldown_left"] == 0.0

        k = pool.acquire()
        pool.release(k, 429)  # this one does cooldown
        assert pool.status()[0]["cooldown_left"] > 0


class TestKeyPoolWaitTime:
    def test_wait_time_zero_when_available(self) -> None:
        clock = FakeClock()
        keys = [make_key("p", "A", "sa")]
        pool = KeyPool("p", keys, clock=clock)
        assert pool.wait_time() == 0.0

    def test_wait_time_seconds_until_cooling_frees(self) -> None:
        clock = FakeClock()
        keys = [make_key("p", "A", "sa")]
        pool = KeyPool("p", keys, clock=clock)

        k = pool.acquire()
        pool.release(k, 429)  # 2s cooldown
        assert pool.wait_time() == pytest.approx(2.0)

        clock.advance(1)
        assert pool.wait_time() == pytest.approx(1.0)

        clock.advance(1)
        assert pool.wait_time() == 0.0

    def test_wait_time_inf_when_all_dead(self) -> None:
        clock = FakeClock()
        keys = [make_key("p", "A", "sa")]
        pool = KeyPool("p", keys, clock=clock)

        k = pool.acquire()
        pool.release(k, 401)
        assert pool.wait_time() == float("inf")

    def test_wait_time_inf_when_no_keys(self) -> None:
        pool = KeyPool("p", [], clock=FakeClock())
        assert pool.wait_time() == float("inf")

    def test_wait_time_ignores_dead_keys_picks_earliest_cooling(self) -> None:
        clock = FakeClock()
        keys = [make_key("p", "A", "sa"), make_key("p", "B", "sb")]
        pool = KeyPool("p", keys, clock=clock)

        k1 = pool.acquire()
        pool.release(k1, 401)  # A dead
        k2 = pool.acquire()
        pool.release(k2, 429)  # B cooling 2s
        # wait_time should be 2s (B's cooldown), not inf
        assert pool.wait_time() == pytest.approx(2.0)


class TestKeyPoolFromSpec:
    def test_from_spec_env_only(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("API_KEY_1", "secret1")
        monkeypatch.setenv("API_KEY_2", "secret2")
        spec = {"env": ["API_KEY_1", "API_KEY_2"]}
        pool = KeyPool.from_spec("prov", spec)
        assert len(pool._keys) == 2
        names = {ks.key.name for ks in pool._keys}
        assert names == {"API_KEY_1", "API_KEY_2"}
        assert pool.missing == []

    def test_from_spec_env_glob(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("OPENAI_KEY_A", "a")
        monkeypatch.setenv("OPENAI_KEY_B", "b")
        monkeypatch.setenv("OTHER_KEY", "c")
        spec = {"env_glob": ["OPENAI_KEY_*"]}
        pool = KeyPool.from_spec("prov", spec)
        names = {ks.key.name for ks in pool._keys}
        assert names == {"OPENAI_KEY_A", "OPENAI_KEY_B"}
        assert "OTHER_KEY" not in names

    def test_from_spec_file_dotenv(self, tmp_path: Any) -> None:
        env_file = tmp_path / ".env"
        env_file.write_text(
            "# comment\n"
            "KEY_ONE=value1\n"
            'KEY_TWO="quoted value"\n'
            "export KEY_THREE=value3\n"
            "KEY_FOUR='single quoted'\n"
            "EMPTY=\n"
            "KEY_FIVE=value5\n"
        )
        spec = {"env": ["KEY_ONE", "KEY_TWO", "KEY_THREE", "KEY_FOUR", "KEY_FIVE", "EMPTY"], "file": str(env_file)}
        pool = KeyPool.from_spec("prov", spec, environ={})
        names = {ks.key.name for ks in pool._keys}
        assert names == {"KEY_ONE", "KEY_TWO", "KEY_THREE", "KEY_FOUR", "KEY_FIVE"}
        assert pool.missing == ["EMPTY"]
        # Check values
        for ks in pool._keys:
            if ks.key.name == "KEY_TWO":
                assert ks.key.secret() == "quoted value"
            elif ks.key.name == "KEY_FOUR":
                assert ks.key.secret() == "single quoted"

    def test_from_spec_file_not_loaded_wholesale(self, tmp_path: Any) -> None:
        env_file = tmp_path / ".env"
        env_file.write_text("SELECTED=value1\nNOT_SELECTED=value2\n")
        # Only SELECTED in env list
        spec = {"env": ["SELECTED"], "file": str(env_file)}
        pool = KeyPool.from_spec("prov", spec, environ={})
        names = {ks.key.name for ks in pool._keys}
        assert names == {"SELECTED"}
        assert "NOT_SELECTED" not in names

    def test_from_spec_environ_beats_file(self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        env_file = tmp_path / ".env"
        env_file.write_text("KEY=from_file\n")
        monkeypatch.setenv("KEY", "from_env")
        spec = {"env": ["KEY"], "file": str(env_file)}
        pool = KeyPool.from_spec("prov", spec)
        assert len(pool._keys) == 1
        assert pool._keys[0].key.secret() == "from_env"

    def test_from_spec_empty_value_skipped_and_in_missing(self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        env_file = tmp_path / ".env"
        env_file.write_text("KEY_EMPTY=\nKEY_OK=value\n")
        monkeypatch.setenv("KEY_ENV_EMPTY", "")
        spec = {
            "env": ["KEY_EMPTY", "KEY_OK", "KEY_ENV_EMPTY", "KEY_MISSING"],
            "file": str(env_file),
        }
        pool = KeyPool.from_spec("prov", spec)
        names = {ks.key.name for ks in pool._keys}
        assert names == {"KEY_OK"}
        assert set(pool.missing) == {"KEY_EMPTY", "KEY_ENV_EMPTY", "KEY_MISSING"}

    def test_from_spec_combined_env_and_glob_dedup(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("KEY_A", "a")
        monkeypatch.setenv("KEY_B", "b")
        spec = {"env": ["KEY_A"], "env_glob": ["KEY_*"]}
        pool = KeyPool.from_spec("prov", spec)
        names = {ks.key.name for ks in pool._keys}
        assert names == {"KEY_A", "KEY_B"}
        assert len(pool._keys) == 2  # no duplicate


class TestKeyPoolThreadSafety:
    def test_concurrent_acquire_release_stress(self) -> None:
        clock = FakeClock()
        keys = [make_key("p", f"K{i}", f"s{i}") for i in range(3)]
        pool = KeyPool("p", keys, clock=clock)
        errors: list[Exception] = []

        def worker() -> None:
            try:
                for _ in range(200):
                    k = pool.acquire()
                    if k is None:
                        time.sleep(0.001)
                        continue
                    # Simulate some work
                    pool.release(k, 200)
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=worker) for _ in range(16)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors, f"Thread errors: {errors}"
        # All in_flight should be back to 0
        for ks in pool._keys:
            assert ks.in_flight == 0

    def test_concurrent_acquire_release_with_cooldowns(self) -> None:
        clock = FakeClock()
        keys = [make_key("p", f"K{i}", f"s{i}") for i in range(3)]
        pool = KeyPool("p", keys, clock=clock)
        errors: list[Exception] = []

        def worker() -> None:
            try:
                for _ in range(100):
                    k = pool.acquire()
                    if k is None:
                        # Advance clock a bit to let cooldowns expire
                        with pool._lock:
                            clock.advance(1)
                        continue
                    # Mix of success and 429
                    status = 200 if (_ % 3) != 0 else 429
                    pool.release(k, status)
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=worker) for _ in range(16)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors
        for ks in pool._keys:
            assert ks.in_flight == 0


class TestKeyPoolSecretsNotLeaked:
    def test_secret_not_in_repr_str(self) -> None:
        k = make_key("p", "NAME", "super-secret")
        assert "super-secret" not in repr(k)
        assert "super-secret" not in str(k)

    def test_secret_not_in_status(self) -> None:
        clock = FakeClock()
        keys = [make_key("p", "A", "secret-value")]
        pool = KeyPool("p", keys, clock=clock)
        k = pool.acquire()
        pool.release(k, 200)
        st = pool.status()
        assert len(st) == 1
        # status dict should not contain secret
        assert "secret-value" not in str(st)
        assert "secret" not in st[0]
        # fingerprint is sha256 of secret, not the secret itself
        import hashlib
        expected_fp = hashlib.sha256(b"secret-value").hexdigest()[:8]
        assert st[0]["fingerprint"] == expected_fp  # TEST-CHANGE: use actual fingerprint computation

    def test_secret_not_in_pool_repr(self) -> None:
        clock = FakeClock()
        keys = [make_key("p", "A", "secret-value")]
        pool = KeyPool("p", keys, clock=clock)
        assert "secret-value" not in repr(pool)
        assert "secret-value" not in str(pool)


class TestKeyPoolEdgeCases:
    def test_release_unknown_key_noop(self) -> None:
        clock = FakeClock()
        keys = [make_key("p", "A", "sa")]
        pool = KeyPool("p", keys, clock=clock)
        # Release a key not in pool - should not crash
        fake_key = make_key("p", "B", "sb")
        pool.release(fake_key, 200)  # noop

    def test_release_decrements_in_flight_not_below_zero(self) -> None:
        clock = FakeClock()
        keys = [make_key("p", "A", "sa")]
        pool = KeyPool("p", keys, clock=clock)
        k = pool.acquire()
        assert pool._keys[0].in_flight == 1
        pool.release(k, 200)
        assert pool._keys[0].in_flight == 0
        # Double release
        pool.release(k, 200)
        assert pool._keys[0].in_flight == 0

    def test_acquire_updates_last_used(self) -> None:
        clock = FakeClock()
        keys = [make_key("p", "A", "sa"), make_key("p", "B", "sb")]
        pool = KeyPool("p", keys, clock=clock)

        k1 = pool.acquire()  # A acquired at t=0
        assert pool._keys[0].last_used == 0.0
        clock.advance(5)  # t=5
        pool.release(k1, 200)
        k2 = pool.acquire()  # A acquired again at t=5 (both last_used=0, name A wins)
        # TEST-CHANGE: acquire updates last_used to current clock time (5.0)
        assert pool._keys[0].last_used == 5.0
        # TEST-CHANGE: k2 is A (name tiebreak), not B
        assert k2.name == "A"

        pool.release(k2, 200)
        clock.advance(1)  # t=6
        k3 = pool.acquire()  # Now A.last_used=5, B.last_used=0 -> B wins (LRU)
        assert k3.name == "B"  # TEST-CHANGE: B is least recently used

    def test_missing_list_populated(self, tmp_path: Any) -> None:
        env_file = tmp_path / ".env"
        env_file.write_text("PRESENT=value\n")
        spec = {"env": ["PRESENT", "MISSING"], "file": str(env_file)}
        pool = KeyPool.from_spec("prov", spec, environ={})
        assert "MISSING" in pool.missing
        assert "PRESENT" not in pool.missing

    def test_provider_in_key_id(self) -> None:
        clock = FakeClock()
        keys = [make_key("myprovider", "KEY", "secret")]
        pool = KeyPool("myprovider", keys, clock=clock)
        k = pool.acquire()
        assert k.id.startswith("myprovider:KEY:")

    def test_status_includes_all_fields(self) -> None:
        clock = FakeClock()
        keys = [make_key("p", "A", "sa")]
        pool = KeyPool("p", keys, clock=clock)
        k = pool.acquire()
        pool.release(k, 200)
        st = pool.status()[0]
        required = {"id", "name", "fingerprint", "state", "in_flight", "ok", "fail", "cooldown_left"}
        assert set(st.keys()) == required
        assert st["state"] == "ok"
        assert st["in_flight"] == 0
        assert st["ok"] == 1
        assert st["fail"] == 0
        assert st["cooldown_left"] == 0.0
