#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Memory facade over the vendored LCME.

Provides a simplified, thread-safe interface for storing and retrieving
memory items with automatic secret redaction.
"""

import os
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from smallh.memory.lcme.core import LCME, LCMEConfig
from smallh.memory.redact import redact


class Memory:
    """
    Thread-safe memory facade over LCME.

    Handles:
    - Secret redaction before storage
    - Simplified API for remember/recall/context
    - Configuration via environment variables
    - Thread-safe operations
    """

    def __init__(self, data_dir: Optional[str] = None):
        """
        Initialize the Memory facade.

        Args:
            data_dir: Optional data directory. Defaults to SMALLH_DATA env var
                      + '/memory' or ~/.local/share/smallh/memory.
        """
        self._lock = threading.RLock()

        # Resolve data directory
        if data_dir is None:
            smallh_data = os.environ.get("SMALLH_DATA")
            if smallh_data:
                data_dir = str(Path(smallh_data) / "memory")
            else:
                data_dir = str(Path.home() / ".local" / "share" / "smallh" / "memory")

        # Resolve vector model
        vector_model = os.environ.get("SMALLH_EMBED", "smallh-hash-384")

        config = LCMEConfig(
            data_dir=data_dir,
            vector_model=vector_model,
            auto_maintenance=False,  # We'll control maintenance explicitly if needed
            auto_consolidation=False,
        )

        self._lcme = LCME(config)
        self._data_dir = Path(data_dir).expanduser().resolve()

    def remember(self, text: str, origin: str = "user", confidence: float = 0.8) -> str:
        """
        Store a memory item.

        Args:
            text: The text to store (will be redacted).
            origin: Source of the text (e.g., "user", "code", "inference").
            confidence: Confidence level [0.0, 1.0].

        Returns:
            The node ID of the stored item.

        Raises:
            ValueError: If text is empty or whitespace only.
        """
        if not text or not text.strip():
            raise ValueError("Cannot store empty text")

        redacted_text = redact(text)

        with self._lock:
            result = self._lcme.ingest(redacted_text, origin=origin, confidence=confidence)
            self._lcme.retriever.clear_cache()  # a cached answer would hide the new item

        # recall(), forget() and protect() all speak node ids; LCME names the node of an event this way
        return f"chunk_{result['event_id']}"

    def recall(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        """
        Recall memory items matching a query.

        Args:
            query: Search query.
            limit: Maximum number of results.

        Returns:
            List of normalized dicts with keys: id, text, score, origin.
        """
        with self._lock:
            items = self._lcme.retrieve(query, limit=limit)

        # Normalize to expected format
        normalized = []
        for item in items:
            normalized.append({
                "id": item.get("node_id", ""),
                "text": item.get("content", ""),
                "score": item.get("score", 0.0),
                "origin": self._origin(item.get("node_id", "")),
            })
        return normalized

    def _origin(self, node_id: str) -> str:
        node = self._lcme.sqlite.get_node(node_id) if node_id else None
        return (node.metadata or {}).get("origin", "unknown") if node else "unknown"

    def context(self, query: str, budget_chars: int = 1200) -> str:
        """
        Get formatted context string for a query within a character budget.

        Args:
            query: Search query.
            budget_chars: Maximum total characters in the returned context.

        Returns:
            Formatted context as bullet lines, redacted, within budget.
        """
        # Retrieve more items than we might need to fill budget
        items = self.recall(query, limit=20)

        lines = []
        total = 0
        for item in items:
            text = item["text"]
            # Redact again for safety (already redacted on ingest, but defense in depth)
            text = redact(text)
            line = f"- {text}"
            if total + len(line) > budget_chars:
                break
            lines.append(line)
            total += len(line) + 1  # +1 for newline

        return "\n".join(lines)

    def related(self, node_id: str) -> List[Dict[str, Any]]:
        """
        Get graph neighbours of a node.

        Args:
            node_id: The node ID to find relations for.

        Returns:
            List of related nodes as dicts.
        """
        with self._lock:
            items = self._lcme.get_related(node_id)

        # Normalize
        normalized = []
        for item in items:
            normalized.append({
                "id": item.get("id", ""),
                "text": item.get("label", ""),
                "score": item.get("metadata", {}).get("confidence", 0.0),
                "origin": item.get("metadata", {}).get("origin", "graph"),
            })
        return normalized

    def forget(self, node_id: str) -> bool:
        """
        Forget (delete) a node if not protected.

        Args:
            node_id: The node ID to forget.

        Returns:
            True if the node was forgotten, False if protected or not found.
        """
        with self._lock:
            node = self._lcme.sqlite.get_node(node_id)
            if node is None:
                return False
            if node.protected and "unprotect_after" in (node.metadata or {}):
                # protection is only LCME's 24 h grace period for fresh items; the user decided
                gone = self._lcme.maintenance.force_forget(node_id)
            else:
                gone = self._lcme.forget(node_id)
            if gone:
                self._lcme.retriever.clear_cache()  # a cached answer would still show the item
            return gone

    def protect(self, node_id: str) -> bool:
        """
        Protect a node from automatic pruning.

        Args:
            node_id: The node ID to protect.

        Returns:
            True if protection was applied, False otherwise.
        """
        with self._lock:
            if not self._lcme.protect(node_id):
                return False
            conn = self._lcme.sqlite._get_conn()
            conn.execute("UPDATE nodes SET metadata = json_remove(metadata, '$.unprotect_after') WHERE id = ?", (node_id,))
            conn.commit()
            return True

    def unprotect(self, node_id: str) -> bool:
        """
        Remove protection from a node.

        Args:
            node_id: The node ID to unprotect.

        Returns:
            True if protection was removed, False otherwise.
        """
        with self._lock:
            return self._lcme.unprotect(node_id)

    def stats(self) -> Dict[str, Any]:
        """
        Get memory statistics.

        Returns:
            Dictionary with memory stats.
        """
        with self._lock:
            return self._lcme.get_stats()

    def health(self) -> Dict[str, Any]:
        """
        Check system health.

        Returns:
            Dictionary with health status.
        """
        with self._lock:
            return self._lcme.health_check()

    def close(self) -> None:
        """
        Close the memory system, flushing any pending writes.
        """
        with self._lock:
            self._lcme._shutdown()