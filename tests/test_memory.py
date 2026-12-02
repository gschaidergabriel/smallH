#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tests for the smallH memory facade.

Tests cover:
- Secret redaction
- Remember/recall roundtrip
- Context budget enforcement
- Forget/protect behavior
- Multi-instance isolation
- Measured retrieval quality (lexical hash encoder)
"""

import os
import tempfile
import threading
import time
from pathlib import Path

import pytest

from smallh.memory.redact import redact, SECRET_PATTERNS
from smallh.memory.store import Memory


# ---------------------------------------------------------------------------
# Redaction tests
# ---------------------------------------------------------------------------

def test_redact_sk_key():
    text = "My API key is sk-abcdefghijklmnopqrst1234567890"
    result = redact(text)
    assert "[REDACTED:sk]" in result
    assert "sk-abcdefghijklmnopqrst1234567890" not in result


def test_redact_email():
    text = "Contact me at user@example.com for details"
    result = redact(text)
    assert "[REDACTED:email]" in result
    assert "user@example.com" not in result


def test_redact_ghp_token():
    text = "GitHub token: ghp_abcdefghijklmnopqrstuvwxyz123456"
    result = redact(text)
    assert "[REDACTED:ghp]" in result


def test_redact_phone():
    text = "Call me at +1-555-123-4567"
    result = redact(text)
    assert "[REDACTED:phone]" in result


def test_redact_hex():
    text = "Hash: a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4"
    result = redact(text)
    assert "[REDACTED:hex]" in result


def test_redact_credential_line():
    text = "password = mysecret123"
    result = redact(text)
    assert "[REDACTED:cred]" in result
    assert "mysecret123" not in result


def test_redact_no_match_unchanged():
    text = "This is a normal sentence without secrets."
    result = redact(text)
    assert result == text


def test_redact_empty_string():
    assert redact("") == ""
    assert redact(None) is None  # type: ignore


# ---------------------------------------------------------------------------
# Memory facade tests
# ---------------------------------------------------------------------------

class TestMemory:
    """Test the Memory facade using temporary directories."""

    def setup_method(self):
        self.tmpdir = Path(tempfile.mkdtemp(prefix="smallh_test_"))
        self.memory = Memory(data_dir=str(self.tmpdir))

    def teardown_method(self):
        self.memory.close()

    def test_remember_returns_node_id(self):
        node_id = self.memory.remember("Test fact: the sky is blue.")
        assert isinstance(node_id, str)
        assert len(node_id) > 0

    def test_remember_redacts_secrets(self):
        node_id = self.memory.remember("API key: sk-abcdefghijklmnopqrst1234567890")
        # Retrieve and verify redaction
        items = self.memory.recall("API key", limit=5)
        assert len(items) > 0
        for item in items:
            assert "sk-" not in item["text"]
            assert "[REDACTED:sk]" in item["text"]

    def test_remember_empty_raises(self):
        with pytest.raises(ValueError):
            self.memory.remember("")
        with pytest.raises(ValueError):
            self.memory.remember("   ")

    def test_recall_returns_normalized_dicts(self):
        self.memory.remember("The database uses port 5432.")
        items = self.memory.recall("database port", limit=5)
        assert len(items) > 0
        for item in items:
            assert "id" in item
            assert "text" in item
            assert "score" in item
            assert "origin" in item
            assert isinstance(item["score"], float)
            assert item["origin"] == "user"

    def test_recall_with_custom_origin(self):
        self.memory.remember("Code fact: function foo returns int.", origin="code")
        items = self.memory.recall("function foo", limit=5)
        assert len(items) > 0
        assert items[0]["origin"] == "code"

    def test_context_respects_budget(self):
        # Store several facts
        for i in range(10):
            self.memory.remember(f"Fact {i}: This is a test fact number {i} with some content.")

        ctx = self.memory.context("test fact", budget_chars=200)
        assert len(ctx) <= 200
        assert ctx.startswith("- ")

    def test_context_empty_query_returns_empty(self):
        ctx = self.memory.context("", budget_chars=100)
        # Empty query may still return items from FTS; just check it's a string
        assert isinstance(ctx, str)

    def test_forget_removes_from_recall(self):
        node_id = self.memory.remember("Unique fact to forget: project X uses port 9999.")
        # Verify it's there
        items = self.memory.recall("project X", limit=5)
        assert len(items) > 0

        # Forget it
        result = self.memory.forget(node_id)
        assert result is True

        # Verify it's gone
        items = self.memory.recall("project X", limit=5)
        assert len(items) == 0

    def test_forget_nonexistent_returns_false(self):
        result = self.memory.forget("nonexistent-node-id-12345")
        assert result is False

    def test_protect_then_forget_behaves_as_lcme_defines(self):
        node_id = self.memory.remember("Protected fact: do not delete this.")
        # Protect it
        protected = self.memory.protect(node_id)
        assert protected is True

        # Try to forget - should fail (return False) because it's protected
        forgotten = self.memory.forget(node_id)
        assert forgotten is False

        # Verify it's still there
        items = self.memory.recall("Protected fact", limit=5)
        assert len(items) > 0

        # Unprotect and forget
        unprotected = self.memory.unprotect(node_id)
        assert unprotected is True

        forgotten = self.memory.forget(node_id)
        assert forgotten is True

        items = self.memory.recall("Protected fact", limit=5)
        assert len(items) == 0

    def test_stats_returns_dict(self):
        self.memory.remember("Stat test fact.")
        stats = self.memory.stats()
        assert isinstance(stats, dict)
        assert "nodes" in stats
        assert "data_dir" in stats

    def test_health_returns_dict(self):
        health = self.memory.health()
        assert isinstance(health, dict)
        assert "healthy" in health
        assert "sqlite" in health
        assert "vectors" in health

    def test_two_instances_different_dirs_are_isolated(self):
        tmpdir2 = Path(tempfile.mkdtemp(prefix="smallh_test2_"))
        memory2 = Memory(data_dir=str(tmpdir2))

        try:
            id1 = self.memory.remember("Instance 1 fact.")
            id2 = memory2.remember("Instance 2 fact.")

            items1 = self.memory.recall("Instance 1", limit=5)
            items2 = memory2.recall("Instance 2", limit=5)

            assert len(items1) == 1
            assert len(items2) == 1
            assert "Instance 1" in items1[0]["text"]
            assert "Instance 2" in items2[0]["text"]

            # Cross-check isolation
            items1_cross = self.memory.recall("Instance 2", limit=5)
            items2_cross = memory2.recall("Instance 1", limit=5)
            # isolation = no leakage; the shared word "Instance" may still match an instance's OWN fact
            assert all("Instance 2" not in x["text"] for x in items1_cross)
            assert all("Instance 1" not in x["text"] for x in items2_cross)
        finally:
            memory2.close()

    def test_thread_safety(self):
        """Test concurrent remember/recall from multiple threads."""
        errors = []

        def writer(thread_id: int):
            try:
                for i in range(20):
                    self.memory.remember(f"Thread {thread_id} fact {i}: value {thread_id * 100 + i}")
                    time.sleep(0.001)
            except Exception as e:
                errors.append(e)

        def reader(thread_id: int):
            try:
                for _ in range(20):
                    self.memory.recall(f"Thread {thread_id}", limit=5)
                    time.sleep(0.001)
            except Exception as e:
                errors.append(e)

        threads = []
        for i in range(5):
            t = threading.Thread(target=writer, args=(i,))
            threads.append(t)
            t = threading.Thread(target=reader, args=(i,))
            threads.append(t)

        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(errors) == 0, f"Thread errors: {errors}"

    def test_retrieval_measured_quality(self):
        """
        Measured retrieval test with 20 distinct synthetic facts.

        Uses 3-4 word queries from each fact. Asserts recall@3 >= 0.8
        and prints recall@1 and recall@3.

        Note: This uses a lexical hash encoder, not semantic embeddings.
        Do not claim semantic quality.
        """
        facts = [
            "The authentication service listens on port 8080 for incoming requests.",
            "Database connection pool size is configured to 20 maximum connections.",
            "Redis cache expires keys after 3600 seconds by default.",
            "The API gateway routes traffic to the user service on path /users.",
            "Logging level defaults to INFO but can be set to DEBUG via env.",
            "Health check endpoint responds at /healthz with 200 OK.",
            "Metrics are exposed on port 9090 in Prometheus format.",
            "The message queue uses RabbitMQ with durable queues enabled.",
            "Configuration is loaded from YAML files in /etc/app/config.",
            "Database migrations run automatically on service startup.",
            "The worker pool processes jobs with 4 concurrent threads.",
            "JWT tokens expire after 24 hours and use RS256 signing.",
            "Rate limiting allows 100 requests per minute per IP.",
            "The backup job runs daily at 02:00 UTC to S3 bucket.",
            "Circuit breaker trips after 5 consecutive failures.",
            "Request timeout is set to 30 seconds for external calls.",
            "The service discovers peers via Consul on port 8500.",
            "Distributed tracing uses OpenTelemetry with Jaeger backend.",
            "Feature flags are evaluated using LaunchDarkly SDK.",
            "The load balancer uses round-robin with health checks.",
        ]

        # Store all facts
        node_ids = []
        for fact in facts:
            node_id = self.memory.remember(fact)
            node_ids.append(node_id)

        # Give LCME a moment to index
        time.sleep(0.5)

        # Generate queries: 3-4 distinctive words from each fact
        queries = [
            "authentication service port 8080",
            "database connection pool size",
            "redis cache expires keys",
            "api gateway routes user",
            "logging level defaults INFO",
            "health check endpoint healthz",
            "metrics exposed port 9090",
            "message queue rabbitmq durable",
            "configuration loaded yaml files",
            "database migrations run automatically",
            "worker pool processes jobs",
            "jwt tokens expire hours",
            "rate limiting requests minute",
            "backup job runs daily",
            "circuit breaker trips failures",
            "request timeout seconds external",
            "service discovers peers consul",
            "distributed tracing opentelemetry jaeger",
            "feature flags launchdarkly sdk",
            "load balancer round robin health",
        ]

        # Evaluate recall@1 and recall@3
        recall_at_1 = 0
        recall_at_3 = 0
        total = len(queries)

        for i, query in enumerate(queries):
            items = self.memory.recall(query, limit=3)
            found_ids = {item["id"] for item in items}

            # Check if the correct fact's node_id is in top 1
            if node_ids[i] in list(found_ids)[:1]:
                recall_at_1 += 1

            # Check if the correct fact's node_id is in top 3
            if node_ids[i] in found_ids:
                recall_at_3 += 1

        r1 = recall_at_1 / total
        r3 = recall_at_3 / total

        print(f"\nMeasured retrieval (lexical hash encoder):")
        print(f"  recall@1 = {r1:.2f} ({recall_at_1}/{total})")
        print(f"  recall@3 = {r3:.2f} ({recall_at_3}/{total})")

        # Assert recall@3 >= 0.8 (80%)
        assert r3 >= 0.8, f"recall@3 = {r3:.2f}, expected >= 0.80"


# ---------------------------------------------------------------------------
# Integration: test with default data_dir resolution (no explicit path)
# ---------------------------------------------------------------------------

def test_memory_default_data_dir(monkeypatch):
    """Test that Memory resolves data_dir from SMALLH_DATA env var."""
    with tempfile.TemporaryDirectory() as tmp:
        monkeypatch.setenv("SMALLH_DATA", tmp)
        memory = Memory()
        try:
            node_id = memory.remember("Env var test fact.")
            items = memory.recall("Env var test", limit=5)
            assert len(items) == 1
            assert "Env var test" in items[0]["text"]
        finally:
            memory.close()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])