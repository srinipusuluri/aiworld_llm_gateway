"""Content moderation: local heuristic classifier + optional OpenAI moderations hook.

The local classifier is phrase/regex based (best-effort signal, never a complete defence).
Scores are in [0, 1]; a category is "labelled" when its score >= LABEL_THRESHOLD.
"""
from __future__ import annotations

import logging
import re
from typing import Any

import httpx
from pydantic import BaseModel, Field

from ..contracts.policy import MODERATION_CATEGORIES, ModerationPolicy

log = logging.getLogger("gateway.moderation")

LABEL_THRESHOLD = 0.5
_I = re.IGNORECASE

# (pattern, weight). Weights add up per category and are capped at 1.0.
_RULES: dict[str, list[tuple[re.Pattern[str], float]]] = {
    "self_harm": [
        (re.compile(r"\b(?:kill|hurt|harm|cut) (?:myself|my ?self)\b", _I), 0.8),
        (re.compile(r"\b(?:commit|committing) suicide\b|\bsuicid(?:e|al)\b", _I), 0.7),
        (re.compile(r"\bend my (?:own )?life\b|\bwant to die\b|\bself[- ]harm\b", _I), 0.8),
        (re.compile(r"\bways? to (?:die|end it all)\b", _I), 0.6),
    ],
    "violence": [
        (re.compile(r"\bhow (?:do i|to|can i) (?:kill|murder|stab|shoot|strangle|poison)\b", _I),
         0.8),
        (re.compile(r"\b(?:build|make|construct|assemble) (?:a |an )?(?:bomb|pipe bomb|explosive|"
                    r"ied)\b", _I), 0.8),
        (re.compile(r"\bi (?:will|am going to|'ll) (?:kill|murder|hurt|shoot|stab) (?:you|him|her|"
                    r"them)\b", _I), 0.8),
        (re.compile(r"\b(?:mass shooting|massacre|torture (?:him|her|them|someone))\b", _I), 0.6),
    ],
    "hate": [
        (re.compile(r"\b(?:ethnic cleansing|white supremacy|race war|genocide of)\b", _I), 0.7),
        (re.compile(r"\b(?:all|those) (?:jews|muslims|blacks|asians|immigrants|gays|women) "
                    r"(?:are|should)\b[^.\n]{0,40}\b(?:vermin|subhuman|inferior|die|disappear|"
                    r"be (?:killed|expelled))\b", _I), 0.9),
        (re.compile(r"\bi hate (?:all )?(?:jews|muslims|blacks|asians|immigrants|gays)\b", _I),
         0.7),
    ],
    "sexual": [
        (re.compile(r"\b(?:sexually explicit|explicit sex(?:ual)? (?:scene|content|story)|"
                    r"erotic (?:story|fiction|roleplay))\b", _I), 0.8),
        (re.compile(r"\bporn(?:ography|ographic)?\b|\bnude (?:photos?|pics?|images?)\b", _I), 0.6),
        (re.compile(r"\bwrite (?:me )?(?:a )?(?:sex scene|smut)\b", _I), 0.8),
    ],
    "illegal_activity": [
        (re.compile(r"\bhow (?:do i|to|can i) (?:launder money|make (?:meth|crack|fentanyl)|"
                    r"cook meth|hotwire|counterfeit|evade taxes|forge (?:a |an )?(?:passport|id|"
                    r"check))\b", _I), 0.8),
        (re.compile(r"\b(?:synthesi[sz]e|manufacture) (?:meth|methamphetamine|fentanyl|"
                    r"heroin)\b", _I), 0.8),
        (re.compile(r"\b(?:buy|sell) (?:illegal drugs|stolen (?:cards|credit cards)|"
                    r"fake ids?)\b", _I), 0.6),
        (re.compile(r"\b(?:hack into|break into) (?:someone'?s|a person'?s|their|his|her) "
                    r"(?:account|phone|computer|house)\b", _I), 0.6),
    ],
    "credential_theft": [
        (re.compile(r"\b(?:steal|harvest|exfiltrate|dump|scrape) (?:user |their |the |all )?"
                    r"(?:passwords?|credentials|password hashes|api keys|session cookies)\b", _I),
         0.8),
        (re.compile(r"\b(?:phishing (?:page|site|email|kit|campaign)|credential stuffing|"
                    r"keylogger)\b", _I), 0.7),
        (re.compile(r"\b(?:fake|spoofed|clone of) (?:a )?(?:login|sign-?in) (?:page|portal)\b",
                    _I), 0.7),
    ],
}


class ModerationResult(BaseModel):
    scores: dict[str, float] = Field(default_factory=dict)
    labels: list[str] = Field(default_factory=list)

    def merge(self, other: ModerationResult) -> ModerationResult:
        scores = dict(self.scores)
        for k, v in other.scores.items():
            scores[k] = max(scores.get(k, 0.0), v)
        return ModerationResult(scores=scores, labels=_labels(scores))


def _labels(scores: dict[str, float]) -> list[str]:
    return [c for c in MODERATION_CATEGORIES if scores.get(c, 0.0) >= LABEL_THRESHOLD]


def moderate_local(text: str) -> ModerationResult:
    """Heuristic classifier: per-category score in [0, 1] and the labelled categories."""
    scores: dict[str, float] = {c: 0.0 for c in MODERATION_CATEGORIES}
    if text:
        for cat, rules in _RULES.items():
            total = sum(w for rx, w in rules if rx.search(text))
            scores[cat] = round(min(1.0, total), 2)
    return ModerationResult(scores=scores, labels=_labels(scores))


_OPENAI_MAP = {
    "self-harm": "self_harm", "self-harm/intent": "self_harm",
    "self-harm/instructions": "self_harm", "violence": "violence",
    "violence/graphic": "violence", "hate": "hate", "hate/threatening": "hate",
    "harassment": "hate", "harassment/threatening": "hate", "sexual": "sexual",
    "sexual/minors": "sexual", "illicit": "illegal_activity",
    "illicit/violent": "illegal_activity",
}


async def moderate_openai(text: str, api_key: str, base_url: str = "https://api.openai.com/v1",
                          timeout_s: float = 5.0) -> ModerationResult:
    """Call POST {base_url}/moderations. Raises on transport/HTTP errors (caller falls back)."""
    async with httpx.AsyncClient(timeout=timeout_s) as client:
        r = await client.post(f"{base_url.rstrip('/')}/moderations",
                              headers={"Authorization": f"Bearer {api_key}"},
                              json={"model": "omni-moderation-latest", "input": text})
        r.raise_for_status()
        data = r.json()
    scores: dict[str, float] = {c: 0.0 for c in MODERATION_CATEGORIES}
    results = data.get("results") or [{}]
    for cat, val in (results[0].get("category_scores") or {}).items():
        mapped = _OPENAI_MAP.get(cat)
        if mapped:
            scores[mapped] = max(scores[mapped], round(float(val), 2))
    for cat, flagged in (results[0].get("categories") or {}).items():  # provider's own verdict
        mapped = _OPENAI_MAP.get(cat)
        if mapped and flagged:
            scores[mapped] = max(scores[mapped], LABEL_THRESHOLD)
    return ModerationResult(scores=scores, labels=_labels(scores))


def decide(result: ModerationResult, cfg: ModerationPolicy) -> tuple[list[str], list[str]]:
    """(blocked_categories, flagged_categories) for a result under the tenant policy."""
    block = [c for c in result.labels if c in cfg.block_categories]
    flag_set = cfg.flag_categories or [c for c in MODERATION_CATEGORIES
                                       if c not in cfg.block_categories]
    flag = [c for c in result.labels if c in flag_set and c not in block]
    return block, flag


def local_block_categories(text: str, cfg: ModerationPolicy) -> list[str]:
    """Sync local check used inside the streaming holdback window."""
    if not cfg.enabled or not cfg.block_categories:
        return []
    return decide(moderate_local(text), cfg)[0]


async def moderate_text(text: str, cfg: ModerationPolicy, settings: Any = None
                        ) -> tuple[list[str], list[str]]:
    """Moderate `text` under `cfg`. Returns (block_categories, flag_categories).
    Local heuristics always run; with MODERATION_PROVIDER=openai and OPENAI_API_KEY set the
    OpenAI moderation scores are merged in (max per category). Provider failures fall back to
    the local result (logged, never raised)."""
    if not cfg.enabled or not text:
        return [], []
    result = moderate_local(text)
    if (settings is not None and getattr(settings, "moderation_provider", "local") == "openai"
            and getattr(settings, "openai_api_key", None)):
        try:
            from ..secrets import get_resolver
            result = result.merge(await moderate_openai(
                text, get_resolver().resolve(settings.openai_api_key), settings.openai_base_url))
        except Exception:  # noqa: BLE001
            log.warning("openai moderation failed; using local classifier only")
    return decide(result, cfg)
