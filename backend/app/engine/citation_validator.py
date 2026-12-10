from __future__ import annotations

import logging
from dataclasses import dataclass

from app.models.verdict import CitedReason

logger = logging.getLogger("release_gate.citation_validator")


@dataclass(frozen=True)
class CitationValidationResult:
    valid_reasons: list[CitedReason]
    dropped_count: int


def validate_reason_citations(
    reasons: list[CitedReason],
    retrieved_evidence: dict[str, str],
) -> CitationValidationResult:
    """Drop any claim whose evidence_id or URL was not present in the retrieved evidence set."""
    valid: list[CitedReason] = []
    dropped = 0

    for reason in reasons:
        expected_url = retrieved_evidence.get(reason.evidence_id)
        if not reason.evidence_id or expected_url is None or not reason.cited_url or reason.cited_url != expected_url:
            dropped += 1
            logger.warning(
                "Dropped uncited/unverified reason claim (evidence_id=%r)",
                reason.evidence_id,
            )
            continue
        valid.append(reason)

    return CitationValidationResult(valid_reasons=valid, dropped_count=dropped)
