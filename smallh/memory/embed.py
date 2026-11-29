"""smallh.memory.embed — dependency-light embedding backends for the vendored LCME.

The original LCME hard-requires ``sentence_transformers`` (storage.py, hippocampus.py).
smallH must run on a bare box, so this module adds a deterministic numpy-only
encoder (feature hashing over word and character n-grams, 384 dims, L2-normalised)
and a backend resolver:

    SMALLH_EMBED=hash   always the hash encoder (default when ST is missing)
    SMALLH_EMBED=st     sentence-transformers or fail loudly
    SMALLH_EMBED=auto   st if importable, else hash   (default)

Honest limit: the hash encoder captures lexical overlap (shared words, word
stems, character n-grams), not meaning. "car" and "automobile" are unrelated to it.

Embedding-space guard: vectors from two backends are not comparable. The first
backend used in a data directory is recorded in ``embed_backend.txt``; asking for a
different one later raises ``EmbedBackendMismatch`` instead of silently mixing.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import zlib
from pathlib import Path
from typing import Iterable, Optional, Union

import numpy as np

LOG = logging.getLogger("smallh.embed")

DIM = 384
HASH_NAME = "smallh-hash-384"
_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)


class EmbedBackendMismatch(RuntimeError):
    """Data directory was filled with a different embedding backend."""


class HashEncoder:
    """Signed feature hashing; stdlib crc32 so it is stable across processes."""

    backend = "hash"
    name = HASH_NAME

    def __init__(self, dim: int = DIM):
        self.dim = dim

    def _add(self, v: np.ndarray, feat: str, weight: float) -> None:
        h = zlib.crc32(feat.encode("utf-8"))
        idx = h % self.dim
        sign = 1.0 if (h >> 16) & 1 else -1.0
        v[idx] += sign * weight

    def _encode_one(self, text: str) -> np.ndarray:
        v = np.zeros(self.dim, dtype=np.float32)
        words = _TOKEN.findall((text or "").lower())
        for w in words:
            self._add(v, "w:" + w, 1.0)
            padded = f"<{w}>"
            for n in (3, 4, 5):
                if len(padded) < n:
                    continue
                for i in range(len(padded) - n + 1):
                    self._add(v, f"c{n}:" + padded[i:i + n], 0.35)
        for a, b in zip(words, words[1:]):
            self._add(v, f"b:{a}_{b}", 0.6)
        norm = float(np.linalg.norm(v))
        if norm > 0.0:
            v /= norm
        return v

    def encode(self, text: Union[str, Iterable[str]], convert_to_numpy: bool = True, **_kw):
        if isinstance(text, str):
            return self._encode_one(text)
        return np.stack([self._encode_one(t) for t in text]) if text else np.zeros((0, self.dim), np.float32)


_lock = threading.Lock()
_cache: dict = {}


def _requested() -> str:
    return os.environ.get("SMALLH_EMBED", "auto").strip().lower() or "auto"


def _load_st(model_name: str):
    from sentence_transformers import SentenceTransformer  # optional heavy dependency

    enc = SentenceTransformer(model_name)
    enc.backend = "st"  # type: ignore[attr-defined]
    return enc


def _guard(data_dir: Optional[Path], backend: str) -> None:
    if data_dir is None:
        return
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    marker = data_dir / "embed_backend.txt"
    if marker.exists():
        have = marker.read_text(encoding="utf-8").strip()
        if have and have != backend:
            raise EmbedBackendMismatch(
                f"{data_dir} holds '{have}' vectors, requested '{backend}'. "
                "Re-embed into a new data dir; mixing spaces corrupts retrieval."
            )
    else:
        marker.write_text(backend + "\n", encoding="utf-8")


def get_encoder(model_name: str = "all-MiniLM-L6-v2", data_dir: Optional[Path] = None):
    """Resolve the encoder. ``model_name`` starting with 'smallh-hash' forces hash."""
    want = _requested()
    if model_name.startswith("smallh-hash"):
        want = "hash"
    with _lock:
        if want in ("auto", "st"):
            try:
                key = ("st", model_name)
                if key not in _cache:
                    _cache[key] = _load_st(model_name)
                enc = _cache[key]
                _guard(data_dir, "st")
                return enc
            except ImportError:
                if want == "st":
                    raise
                LOG.warning("sentence_transformers missing; using numpy hash encoder (lexical only)")
        enc = _cache.setdefault(("hash", HASH_NAME), HashEncoder())
        _guard(data_dir, "hash")
        return enc
