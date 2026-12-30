"""Deterministic legal, copyright, defamation, and advertiser-safety guardrails."""

from __future__ import annotations

import re
from typing import Any

from src.public_copy import spoken_issue


class SafetyPolicyError(ValueError):
    """Raised when scraped content or generated scripts violate legal/safety guardrails."""


# Topics/terms that trigger advertiser-unfriendly limits, controversy, or legal/defamation risk.
BLOCKED_TOPICS_PATTERN = re.compile(
    r"\b("
    r"genocide|massacre|terroris[mt]|airstrike|strikes?|attack(?:s|ed|ing)?|bombing|explosion|casualt(?:y|ies)|"
    r"killing|killed|deadly|wounded|injured|victims?|murder|homicide|shooting|gunman|hostage|torture|rape|sexual\s+assault|"
    r"suicide|self[- ]harm|executions?|beheading|war\s+crime|ethnic\s+cleansing|"
    r"protest(?:s|ers|ing)?|demonstrat(?:ion|ions|ors)|riot(?:s|ing)?|clash(?:es|ing)?|"
    r"militia|militant|hezbollah|hamas|houthi|taliban|isis|al[- ]qaeda|insurgent|rebel(?:s|lion)?|"
    r"invasion|troops|combat|artillery|missile|shelling|siege|frontline|military|warfare|drone\s+strike|ceasefire|hostilities|"
    r"drugs?|addiction|narcotics?|smuggl(?:ing|er|ers)|trafficking|overdose|contraband|weapon(?:s|ry)?|crime|criminal|gangs?|"
    r"indicted|indictment|arrested|convicted|bribery|embezzlement|money\s+laundering|"
    r"corruption\s+scandal|fraud(?:ulent)?|lawsuit|sue(?:s|d)?|suing|defamation|libel|prosecut(?:or|ion)|jailed|detained|"
    r"extremis[mt]|supremacis[mt]|hate\s+speech|racis[mt]|cartel|"
    r"election\s+(?:rigging|fraud|stolen)|impeach(?:ment)?|"
    r"guaranteed\s+returns?|financial\s+advice|legal\s+advice|medical\s+advice|cures?\s+cancer"
    r")\b",
    flags=re.IGNORECASE,
)

# High-value, advertiser-friendly geopolitics, trade, infrastructure, and history signals.
SAFE_GEOPOLITICS_KEYWORDS = (
    "trade",
    "shipping",
    "canal",
    "strait",
    "treaty",
    "diplomacy",
    "diplomatic",
    "infrastructure",
    "rail",
    "port",
    "energy",
    "grid",
    "solar",
    "semiconductor",
    "satellite",
    "cable",
    "maritime",
    "geography",
    "summit",
    "agreement",
    "accord",
    "economy",
    "currency",
    "supply chain",
    "aviation",
    "space",
    "expedition",
    "invention",
    "discovery",
)


def find_blocked_match(text: str) -> str | None:
    """Return the first blocked term matched in text, or None if clean."""
    match = BLOCKED_TOPICS_PATTERN.search(text or "")
    return match.group(0) if match else None


def is_safe_candidate(text: str) -> bool:
    """Return True if a headline/summary passes legal and controversy filters."""
    return find_blocked_match(text) is None


def safe_topic_score(text: str) -> int:
    """Score safe educational geopolitics/trade/history relevance using word boundaries."""
    lower = (text or "").lower()
    return sum(1 for kw in SAFE_GEOPOLITICS_KEYWORDS if re.search(rf"\b{re.escape(kw)}\b", lower))


def _five_grams(text: str) -> set[tuple[str, ...]]:
    tokens = re.findall(r"[a-z0-9]+", (text or "").lower())
    if len(tokens) < 5:
        return set()
    return set(zip(tokens, tokens[1:], tokens[2:], tokens[3:], tokens[4:]))


def has_verbatim_copy(generated_text: str, source_facts: list[str], max_overlap_ngrams: int = 8) -> bool:
    """Prevent copying copyrighted news sentences verbatim (copyright safety)."""
    gen_grams = _five_grams(generated_text)
    if not gen_grams:
        return False
    source_grams: set[tuple[str, ...]] = set()
    for fact in source_facts:
        source_grams |= _five_grams(fact)
    return len(gen_grams & source_grams) >= max_overlap_ngrams


def validate_package_safety(
    package: dict[str, Any],
    *,
    source_facts: list[str] | None = None,
) -> None:
    """Enforce zero-controversy, zero-defamation, and original-phrasing rules before publish."""
    issue = spoken_issue(package)
    if issue:
        raise SafetyPolicyError(issue)
    parts = [
        str(package.get("topic", "")),
        str(package.get("title", "")),
        str(package.get("description", "")),
        str(package.get("narration", "")),
    ]
    for ch in package.get("chapters", []) or []:
        if isinstance(ch, dict):
            parts.append(str(ch.get("chapter_title", "")))
            parts.append(str(ch.get("narration", "")))
            parts.extend(str(b) for b in (ch.get("on_screen_bullets") or []))

    combined = " ".join(parts)
    blocked = find_blocked_match(combined)
    if blocked is not None:
        raise SafetyPolicyError(f"Blocked controversial or legally sensitive term detected: '{blocked}'")

    # Guard against invented verbatim quotes from living people inside generated narration.
    narration = str(package.get("narration", ""))
    if re.search(r'"[^"]{25,}"', narration):
        raise SafetyPolicyError("Generated narration contains long quoted speech; paraphrase neutrally instead.")

    if source_facts and has_verbatim_copy(narration, source_facts):
        raise SafetyPolicyError("Generated narration copied source text too closely; regenerate original wording.")
