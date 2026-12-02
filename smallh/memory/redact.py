#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Secret redaction utilities for smallH memory.

Provides regex-based redaction of common secret patterns (API keys, tokens,
emails, phone numbers, etc.) before text is stored in memory.
"""

import re
from typing import List, Tuple

# Secret redaction patterns: (compiled regex, replacement string)
SECRET_PATTERNS: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"), "[REDACTED:sk]"),
    (re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"), "[REDACTED:ghp]"),
    (re.compile(r"\bAIza[A-Za-z0-9_-]{20,}\b"), "[REDACTED:AIza]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"), "[REDACTED:xox]"),
    (re.compile(r"\b[a-fA-F0-9]{24,}\b"), "[REDACTED:hex]"),
    (re.compile(r"\b[A-Za-z0-9+/=]{24,}\b"), "[REDACTED:b64]"),
    (re.compile(r"\b[\w.+-]+@[\w.-]+\.\w{2,}\b"), "[REDACTED:email]"),
    (re.compile(r"\b(?:\+?\d[\d\s-]{8,}\d)\b"), "[REDACTED:phone]"),
    (re.compile(r"\b(password|token|secret|key|api_key|apikey)\s*[:=]\s*(?!\[REDACTED:)\S+", re.I), "[REDACTED:cred]"),
]


def _redact(text: str) -> str:
    """
    Apply all secret redaction patterns to the given text.

    Args:
        text: Input text to redact.

    Returns:
        Text with all matched secret patterns replaced.
    """
    for pattern, repl in SECRET_PATTERNS:
        text = pattern.sub(repl, text)
    return text


def redact(text: str) -> str:
    """
    Public API: redact secrets from text.

    Args:
        text: Input text to redact.

    Returns:
        Redacted text.
    """
    if not text:
        return text
    return _redact(text)