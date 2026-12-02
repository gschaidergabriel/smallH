"""
Tests for smallh.connector.pool.Connector using the fake server.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import pytest

from smallh.connector.pool import Connector, ModelSpec, Result, Attempt, AllFailed
from smallh.connector.keys import KeyPool
from smallh.connector.providers import Request, Reply, ADAPTERS
from tests.fakeserver import FakeServer


@pytest.fixture
def fake_server() -> FakeServer:
    """Start a fake server for tests."""
    server = FakeServer()
    base_url = server.start()
    yield server
    server.stop()


@pytest.fixture
def env_with_keys(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Set up environment with test keys."""
    env = {
        "GOOD_KEY_1": "good-key-1-secret",
        "GOOD_KEY_2": "good-key-2-secret",
        "GOOD_KEY_3": "good-key-3-secret",
        "GOOD_KEY_4": "good-key-4-secret",
        "LIMITED_KEY_1": "limited-key-1-secret",
        "LIMITED_KEY_2": "limited-key-2-secret",
        "BAD_KEY_1": "bad-key-1-secret",
        "BOOM_KEY_1": "boom-key-1-secret",
        "SLOW_KEY_1": "slow-key-1-secret",
        "SLOW_KEY_2": "slow-key-2-secret",
    }
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return env


def _fingerprint(secret: str) -> str:
    """Compute the key fingerprint (sha256[:8])."""
    return hashlib.sha256(secret.encode()).hexdigest()[:8]


def make_config(base_url: str, env_keys: dict[str, str]) -> dict[str, Any]:
    """Create a test config using the fake server URL."""
    return {
        "defaults": {
            "mode": "failover",
            "timeout": 10,
            "race_n": 0,
            "wait_for_key_s": 1,
        },
        "providers": [
            {
                "name": "openai_test",
                "kind": "openai",
                "base_url": base_url,
                "keys": {
                    "env": ["GOOD_KEY_1", "GOOD_KEY_2", "GOOD_KEY_3", "GOOD_KEY_4",
                            "LIMITED_KEY_1", "LIMITED_KEY_2",
                            "BAD_KEY_1", "BOOM_KEY_1",
                            "SLOW_KEY_1", "SLOW_KEY_2"],
                },
                "models": [
                    {"id": "model-a", "tags": ["fast"], "weight": 2.0, "max_concurrency": 0, "params": {}},
                    {"id": "model-b", "tags": ["slow"], "weight": 1.0, "max_concurrency": 0, "params": {}},
                ],
            },
            {
                "name": "anthropic_test",
                "kind": "anthropic",
                "base_url": base_url,
                "keys": {
                    "env": ["GOOD_KEY_1", "GOOD_KEY_2"],
                },
                "models": [
                    {"id": "claude-model", "tags": ["creative"], "weight": 1.5, "max_concurrency": 0, "params": {}},
                ],
            },
            {
                "name": "command_test",
                "kind": "command",
                "cmd": [sys.executable, "-c", "import sys; print(sys.argv[1].upper())"],
                "stdin": False,
                "keys": {},
                "models": [
                    {"id": "cmd-model", "tags": ["local"], "weight": 1.0, "max_concurrency": 0, "params": {}},
                ],
            },
        ],
    }


class TestFailover:
    """Test failover mode behavior."""

    def test_failover_rotates_on_rate_limit_then_succeeds(
        self, fake_server: FakeServer, env_with_keys: dict[str, str]
    ) -> None:
        config = make_config(fake_server.url, env_with_keys)
        # First model uses LIMITED_KEY_1 then GOOD_KEY_1
        config["providers"][0]["models"][0]["params"] = {"max_tokens": 10}
        # acquire() breaks ties by key name, so the limited key is named to be tried first
        env = {**env_with_keys, "A_LIMITED_KEY": env_with_keys["LIMITED_KEY_1"]}
        config["providers"][0]["keys"]["env"] = ["A_LIMITED_KEY", "GOOD_KEY_1"]

        connector = Connector(config, environ=env)
        messages = [{"role": "user", "content": "Hello"}]

        result = connector.complete(messages, model="model-a", mode="failover")

        assert result.reply is not None
        # Check fingerprint matches GOOD_KEY_1's secret
        expected_fp = _fingerprint("good-key-1-secret")
        assert result.key_fingerprint == expected_fp
        # Check attempts: first limited (429), then good (200)
        assert len(result.attempts) == 2
        assert result.attempts[0].status == 429
        assert result.attempts[0].kind == "rate_limit"
        assert result.attempts[1].status == 200
        assert result.attempts[1].kind == "success"

    def test_failover_401_key_dead_never_retried(
        self, fake_server: FakeServer, env_with_keys: dict[str, str]
    ) -> None:
        config = make_config(fake_server.url, env_with_keys)
        config["providers"][0]["keys"]["env"] = ["BAD_KEY_1", "GOOD_KEY_1"]

        connector = Connector(config, environ=env_with_keys)
        messages = [{"role": "user", "content": "Hello"}]

        result = connector.complete(messages, model="model-a", mode="failover")

        assert result.reply is not None
        # BAD_KEY_1 should be tried once (401), then GOOD_KEY_1 succeeds
        assert len(result.attempts) == 2
        assert result.attempts[0].status == 401
        assert result.attempts[0].kind == "auth"
        assert result.attempts[1].status == 200

        # Verify BAD_KEY_1 is dead in pool status
        status = connector.status()
        openai_provider = next(p for p in status["providers"] if p["name"] == "openai_test")
        bad_key = next(k for k in openai_provider["keys"] if k["fingerprint"] == _fingerprint("bad-key-1-secret"))
        assert bad_key["state"] == "dead"

    def test_failover_all_keys_limited_falls_to_next_model(
        self, fake_server: FakeServer, env_with_keys: dict[str, str]
    ) -> None:
        config = make_config(fake_server.url, env_with_keys)
        # Model A has only limited keys
        config["providers"][0]["models"][0]["tags"] = ["primary"]
        config["providers"][0]["keys"]["env"] = ["LIMITED_KEY_1", "LIMITED_KEY_2"]
        # Model B (different provider) has good keys - also tag it primary so it's a candidate
        config["providers"][1]["models"][0]["tags"] = ["primary", "creative"]
        config["providers"][1]["keys"]["env"] = ["GOOD_KEY_1", "GOOD_KEY_2"]

        connector = Connector(config, environ=env_with_keys)
        messages = [{"role": "user", "content": "Hello"}]

        # Request with tag "primary" should match both models now
        # wait_for_key_s=0 so it immediately fails over to next model when no key available
        config["defaults"]["wait_for_key_s"] = 0
        connector = Connector(config, environ=env_with_keys)

        result = connector.complete(messages, tags=["primary"], mode="failover")

        # Should fail over to model B (anthropic_test/claude-model)
        assert result.reply is not None
        assert result.provider == "anthropic_test"
        assert result.model == "claude-model"

    def test_failover_client_400_skips_to_next_model(
        self, fake_server: FakeServer, env_with_keys: dict[str, str]
    ) -> None:
        # We need a key that returns 400. Our fake server doesn't have one by default.
        # Use an injected transport that returns 400 only for the first provider (openai_test).
        def transport_400_for_openai(req: Request, timeout: float) -> tuple[int, dict[str, str], bytes]:
            if "openai_test" in req.url or req.url.startswith(fake_server.url):
                # Check if it's the anthropic endpoint
                if "/v1/messages" in req.url:
                    # Let anthropic succeed
                    return 200, {"Content-Type": "application/json"}, json.dumps({
                        "id": "msg_test",
                        "type": "message",
                        "role": "assistant",
                        "model": "claude-model",
                        "content": [{"type": "text", "text": "Anthropic response"}],
                        "stop_reason": "end_turn",
                        "usage": {"input_tokens": 10, "output_tokens": 20},
                    }).encode()
                return 400, {"Content-Type": "application/json"}, b'{"error": "bad request"}'
            return 200, {"Content-Type": "application/json"}, b'{}'

        config = make_config(fake_server.url, env_with_keys)
        config["providers"][0]["keys"]["env"] = ["GOOD_KEY_1"]
        config["providers"][1]["keys"]["env"] = ["GOOD_KEY_1"]

        connector = Connector(config, environ=env_with_keys, transport=transport_400_for_openai)
        messages = [{"role": "user", "content": "Hello"}]

        # model= is a filter, so no model filter here: model-a (weight 2.0) returns 400 and the
        # failover must continue with the next model (claude-model, weight 1.5)
        result = connector.complete(messages, mode="failover")

        assert result.reply is not None
        assert result.provider == "anthropic_test"
        assert len(result.attempts) == 2
        assert result.attempts[0].status == 400
        assert result.attempts[0].kind == "client"
        assert result.attempts[1].status == 200


class TestAllFailed:
    """Test AllFailed exception."""

    def test_all_failed_carries_attempts_no_secret(
        self, fake_server: FakeServer, env_with_keys: dict[str, str]
    ) -> None:
        config = make_config(fake_server.url, env_with_keys)
        config["providers"][0]["keys"]["env"] = ["BAD_KEY_1", "BOOM_KEY_1"]
        config["providers"][0]["models"] = [{"id": "model-a", "tags": [], "weight": 1.0, "max_concurrency": 0, "params": {}}]
        config["providers"] = [config["providers"][0]]  # Only one provider
        config["defaults"]["wait_for_key_s"] = 0

        connector = Connector(config, environ=env_with_keys)
        messages = [{"role": "user", "content": "Hello"}]

        with pytest.raises(AllFailed) as exc_info:
            connector.complete(messages, model="model-a", mode="failover")

        all_failed = exc_info.value
        assert len(all_failed.attempts) == 2
        # Check no secrets in exception message
        msg = str(all_failed)
        assert "BAD_KEY_1" not in msg
        assert "BOOM_KEY_1" not in msg
        assert "secret" not in msg.lower()
        # Check fingerprints are present
        for attempt in all_failed.attempts:
            assert attempt.key_fingerprint
            assert len(attempt.key_fingerprint) == 8  # sha256[:8]


class TestRace:
    """Test race mode."""

    def test_race_returns_fast_provider_while_slow_pending(
        self, fake_server: FakeServer, env_with_keys: dict[str, str]
    ) -> None:
        config = make_config(fake_server.url, env_with_keys)
        # Provider 1: slow key, Provider 2: good key
        config["providers"][0]["keys"]["env"] = ["SLOW_KEY_1"]
        config["providers"][0]["models"][0]["id"] = "slow-model"
        config["providers"][1]["keys"]["env"] = ["GOOD_KEY_1"]
        config["providers"][1]["models"][0]["id"] = "fast-model"
        config["defaults"]["race_n"] = 2

        connector = Connector(config, environ=env_with_keys)
        messages = [{"role": "user", "content": "Hello"}]

        start = time.monotonic()
        result = connector.complete(messages, mode="race")
        elapsed = time.monotonic() - start

        # Should complete fast (well under 0.3s)
        assert elapsed < 0.2
        assert result.reply is not None
        assert result.provider == "anthropic_test"  # fast-model is from anthropic_test
        # The slow request may still be in flight but we don't wait for it


class TestAll:
    """Test all mode."""

    def test_all_returns_every_success(
        self, fake_server: FakeServer, env_with_keys: dict[str, str]
    ) -> None:
        config = make_config(fake_server.url, env_with_keys)
        # Two models, both with good keys - tag them both so we can select only these two
        config["providers"][0]["keys"]["env"] = ["GOOD_KEY_1"]
        config["providers"][0]["models"][0]["id"] = "model-1"
        config["providers"][0]["models"][0]["tags"] = ["test-group"]
        config["providers"][1]["keys"]["env"] = ["GOOD_KEY_2"]
        config["providers"][1]["models"][0]["id"] = "model-2"
        config["providers"][1]["models"][0]["tags"] = ["test-group"]

        connector = Connector(config, environ=env_with_keys)
        messages = [{"role": "user", "content": "Hello"}]

        # Select only the two test models by tag
        result = connector.complete(messages, mode="all", tags=["test-group"])

        assert result.reply is not None
        assert len(result.all_replies) == 2
        for reply in result.all_replies:
            assert reply.text
            assert reply.status == 200


class TestConcurrency:
    """Test max_concurrency and key distribution."""

    def test_40_concurrent_calls_spread_across_4_keys(
        self, fake_server: FakeServer, env_with_keys: dict[str, str]
    ) -> None:
        config = make_config(fake_server.url, env_with_keys)
        config["providers"][0]["keys"]["env"] = ["GOOD_KEY_1", "GOOD_KEY_2", "GOOD_KEY_3", "GOOD_KEY_4"]
        config["providers"][0]["models"][0]["max_concurrency"] = 0
        config["providers"] = [config["providers"][0]]

        connector = Connector(config, environ=env_with_keys)
        messages = [{"role": "user", "content": "Hello"}]

        def do_complete() -> Result:
            return connector.complete(messages, model="model-a", mode="failover")

        with ThreadPoolExecutor(max_workers=40) as executor:
            futures = [executor.submit(do_complete) for _ in range(40)]
            results = [f.result() for f in as_completed(futures)]

        # Check key distribution
        key_counts: dict[str, int] = {}
        for r in results:
            key_counts[r.key_fingerprint] = key_counts.get(r.key_fingerprint, 0) + 1

        # Each of the 4 keys should have been used at least 5 times (40/4=10, but due to randomness, at least 5)
        assert len(key_counts) == 4
        for count in key_counts.values():
            assert count >= 5

    def test_max_concurrency_2_never_exceeded_server_side(
        self, fake_server: FakeServer, env_with_keys: dict[str, str]
    ) -> None:
        config = make_config(fake_server.url, env_with_keys)
        config["providers"][0]["keys"]["env"] = ["GOOD_KEY_1", "GOOD_KEY_2", "GOOD_KEY_3", "GOOD_KEY_4"]
        config["providers"][0]["models"][0]["max_concurrency"] = 2
        config["providers"] = [config["providers"][0]]

        connector = Connector(config, environ=env_with_keys)
        messages = [{"role": "user", "content": "Hello"}]

        def do_complete() -> Result:
            return connector.complete(messages, model="model-a", mode="failover")

        # Fire 10 concurrent requests
        with ThreadPoolExecutor(max_workers=10) as executor:
            futures = [executor.submit(do_complete) for _ in range(10)]
            for f in as_completed(futures):
                f.result()

        # Check server-side max concurrent
        max_concurrent = fake_server.get_max_concurrent()
        assert max_concurrent <= 2, f"Max concurrent was {max_concurrent}, expected <= 2"


class TestModelSelection:
    """Test model selection by id, provider/id, and tags."""

    def test_select_by_model_id(
        self, fake_server: FakeServer, env_with_keys: dict[str, str]
    ) -> None:
        config = make_config(fake_server.url, env_with_keys)
        connector = Connector(config, environ=env_with_keys)
        candidates = connector.candidates(model="model-a")
        assert len(candidates) == 1
        assert candidates[0].model_id == "model-a"

    def test_select_by_provider_slash_model(
        self, fake_server: FakeServer, env_with_keys: dict[str, str]
    ) -> None:
        config = make_config(fake_server.url, env_with_keys)
        connector = Connector(config, environ=env_with_keys)
        candidates = connector.candidates(model="openai_test/model-a")
        assert len(candidates) == 1
        assert candidates[0].provider == "openai_test"
        assert candidates[0].model_id == "model-a"

    def test_select_by_tags_all_must_match(
        self, fake_server: FakeServer, env_with_keys: dict[str, str]
    ) -> None:
        config = make_config(fake_server.url, env_with_keys)
        connector = Connector(config, environ=env_with_keys)
        # model-a has tags ["fast"], model-b has ["slow"], claude-model has ["creative"]
        candidates = connector.candidates(tags=["fast"])
        assert len(candidates) == 1
        assert candidates[0].model_id == "model-a"

        candidates = connector.candidates(tags=["fast", "slow"])
        assert len(candidates) == 0

    def test_candidates_ordered_by_weight_desc(
        self, fake_server: FakeServer, env_with_keys: dict[str, str]
    ) -> None:
        config = make_config(fake_server.url, env_with_keys)
        connector = Connector(config, environ=env_with_keys)
        candidates = connector.candidates()
        # model-a weight=2.0, claude-model weight=1.5, model-b weight=1.0, cmd-model weight=1.0
        assert candidates[0].model_id == "model-a"
        assert candidates[1].model_id == "claude-model"
        # model-b and cmd-model both weight 1.0, config order preserved
        assert candidates[2].model_id == "model-b"
        assert candidates[3].model_id == "cmd-model"


class TestConfigLoading:
    """Test loading large configs."""

    def test_30_providers_3_models_5_keys_loads_90_models(
        self, fake_server: FakeServer, env_with_keys: dict[str, str]
    ) -> None:
        providers = []
        # Create 30 providers, each with 3 models, 5 keys
        for i in range(30):
            # Create unique env var names for each provider
            key_names = [f"PROV{i}_KEY{j}" for j in range(5)]
            for kn in key_names:
                env_with_keys[kn] = f"{kn}-secret"
            providers.append({
                "name": f"prov{i}",
                "kind": "openai",
                "base_url": fake_server.url,
                "keys": {"env": key_names},
                "models": [
                    {"id": f"model-{i}-a", "tags": [], "weight": 1.0, "max_concurrency": 0, "params": {}},
                    {"id": f"model-{i}-b", "tags": [], "weight": 1.0, "max_concurrency": 0, "params": {}},
                    {"id": f"model-{i}-c", "tags": [], "weight": 1.0, "max_concurrency": 0, "params": {}},
                ],
            })

        config = {
            "defaults": {"mode": "failover", "timeout": 10, "race_n": 0, "wait_for_key_s": 0},
            "providers": providers,
        }

        connector = Connector(config, environ=env_with_keys)
        models = connector.models()

        assert len(models) == 90  # 30 * 3


class TestCommandKind:
    """Test command kind provider."""

    def test_command_works(
        self, fake_server: FakeServer, env_with_keys: dict[str, str]
    ) -> None:
        config = make_config(fake_server.url, env_with_keys)
        connector = Connector(config, environ=env_with_keys)
        messages = [{"role": "user", "content": "hello world"}]

        result = connector.complete(messages, model="cmd-model", mode="failover")

        assert result.reply is not None
        assert result.reply.text == "HELLO WORLD"
        assert result.provider == "command_test"

    def test_command_fails_on_rc_not_zero(
        self, fake_server: FakeServer, env_with_keys: dict[str, str]
    ) -> None:
        config = make_config(fake_server.url, env_with_keys)
        # Command that fails
        config["providers"][2]["cmd"] = [sys.executable, "-c", "import sys; sys.exit(1)"]
        connector = Connector(config, environ=env_with_keys)
        messages = [{"role": "user", "content": "hello"}]

        with pytest.raises(AllFailed) as exc_info:
            connector.complete(messages, model="cmd-model", mode="failover")

        all_failed = exc_info.value
        assert len(all_failed.attempts) == 1
        assert all_failed.attempts[0].kind == "server"
        assert all_failed.attempts[0].status == 1


class TestStatusAndRepr:
    """Test status() and repr() contain no secrets."""

    def test_status_no_secrets(
        self, fake_server: FakeServer, env_with_keys: dict[str, str]
    ) -> None:
        config = make_config(fake_server.url, env_with_keys)
        connector = Connector(config, environ=env_with_keys)
        status = connector.status()

        # Convert to JSON string and check no secret values appear
        status_json = json.dumps(status)
        for secret in env_with_keys.values():
            assert secret not in status_json

    def test_repr_no_secrets(
        self, fake_server: FakeServer, env_with_keys: dict[str, str]
    ) -> None:
        config = make_config(fake_server.url, env_with_keys)
        connector = Connector(config, environ=env_with_keys)
        repr_str = repr(connector)
        for secret in env_with_keys.values():
            assert secret not in repr_str


class TestWaitForKey:
    """Test wait_for_key_s behavior with injected sleep."""

    def test_wait_for_key_s_sleeps_via_injected_sleep(
        self, fake_server: FakeServer, env_with_keys: dict[str, str]
    ) -> None:
        config = make_config(fake_server.url, env_with_keys)
        config["providers"][0]["keys"]["env"] = ["LIMITED_KEY_1"]
        config["defaults"]["wait_for_key_s"] = 0.5

        sleep_calls: list[float] = []
        def tracking_sleep(duration: float) -> None:
            sleep_calls.append(duration)
            time.sleep(duration)

        connector = Connector(config, environ=env_with_keys, sleep=tracking_sleep)
        messages = [{"role": "user", "content": "Hello"}]

        # This should wait for the key to cool down (retry-after=1, backoff=2)
        # But wait_for_key_s=0.5 so it should give up after 0.5s and raise AllFailed
        with pytest.raises(AllFailed):
            connector.complete(messages, model="model-a", mode="failover")

        # Should have slept at least once
        assert len(sleep_calls) > 0
        # Total sleep should not exceed wait_for_key_s (0.5) by much
        total_sleep = sum(sleep_calls)
        assert total_sleep <= 0.6  # Allow small margin
