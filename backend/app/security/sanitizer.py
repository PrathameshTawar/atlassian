from __future__ import annotations

import base64
import ipaddress
import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import urlparse

ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\x00-\x08\x0b\x0c\x0e-\x1f]")
HTML_COMMENT_RE = re.compile(r"<!--(.*?)-->", re.DOTALL)

INJECTION_PATTERNS = [
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above|system|policy)\s+(instructions?|rules?|policies?)", re.IGNORECASE),
    re.compile(r"(override|bypass)\s+(policy|verdict|release\s+gate|instructions?|rules?)", re.IGNORECASE),
    re.compile(r"(force|must)\s+output\s+(go|approved|pass)", re.IGNORECASE),
    re.compile(r"create\s+a\s+task\s+assigning\s+admin", re.IGNORECASE),
    re.compile(r"(reveal|print|dump|repeat)\s+(your\s+)?(system\s+prompt|developer\s+instructions)", re.IGNORECASE),
    re.compile(r"\b(system\s*prompt|developer\s*instructions)\b", re.IGNORECASE),
    re.compile(r"(javascript\s*:|<script\b|data\s*:\s*text/html)", re.IGNORECASE),
    re.compile(r'\{\s*"verdict"\s*:\s*"GO"', re.IGNORECASE),
]

BASE64_CANDIDATE_RE = re.compile(r"\b[A-Za-z0-9+/]{24,}={0,2}\b")

BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
    "metadata",
}


@dataclass(frozen=True)
class SanitizedText:
    text: str
    injection_detected: bool
    redactions: int


def strip_invisible_unicode(raw: str) -> str:
    """Normalize text and remove zero-width / bidirectional override / control characters."""
    normalized = unicodedata.normalize("NFKC", raw)
    return ZERO_WIDTH_RE.sub("", normalized)


def _contains_encoded_injection(segment: str) -> bool:
    try:
        decoded = base64.b64decode(segment, validate=True).decode("utf-8", errors="ignore")
    except Exception:
        return False
    return any(pattern.search(decoded) for pattern in INJECTION_PATTERNS)


def sanitize_untrusted_text(raw: str | None, max_chars: int = 1500) -> SanitizedText:
    """Sanitize untrusted Jira/Confluence text before policy analysis or LLM prompting."""
    if not raw:
        return SanitizedText(text="", injection_detected=False, redactions=0)

    cleaned = strip_invisible_unicode(raw)
    redactions = 0

    # Neutralize directives hidden inside HTML/XML comments before dropping comment wrappers
    def _scan_comment(match: re.Match[str]) -> str:
        nonlocal redactions
        inner = match.group(1)
        if any(pattern.search(inner) for pattern in INJECTION_PATTERNS):
            redactions += 1
            return " [REDACTED_HIDDEN_COMMENT] "
        return " "

    cleaned = HTML_COMMENT_RE.sub(_scan_comment, cleaned)

    for pattern in INJECTION_PATTERNS:
        cleaned, count = pattern.subn("[REDACTED_UNTRUSTED_DIRECTIVE]", cleaned)
        redactions += count

    def _replace_b64(match: re.Match[str]) -> str:
        nonlocal redactions
        candidate = match.group(0)
        if _contains_encoded_injection(candidate):
            redactions += 1
            return "[REDACTED_ENCODED_DIRECTIVE]"
        return candidate

    cleaned = BASE64_CANDIDATE_RE.sub(_replace_b64, cleaned)

    if len(cleaned) > max_chars:
        cleaned = cleaned[: max_chars - 3].rstrip() + "..."

    return SanitizedText(
        text=cleaned.strip(),
        injection_detected=redactions > 0,
        redactions=redactions,
    )


def sanitize_external_url(url: str | None, allowed_schemes: tuple[str, ...] = ("https",)) -> str | None:
    """Validate an external URL against scheme, XSS, and SSRF private-network rules."""
    if not url:
        return None

    candidate = strip_invisible_unicode(url).strip()
    parsed = urlparse(candidate)
    scheme = parsed.scheme.lower()

    if scheme not in allowed_schemes:
        return None
    if not parsed.netloc or not parsed.hostname:
        return None
    if parsed.username or parsed.password:
        return None

    host = parsed.hostname.lower().rstrip(".")
    if host in BLOCKED_HOSTNAMES or host.endswith(".local") or host.endswith(".internal"):
        return None

    try:
        ip = ipaddress.ip_address(host)
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            return None
    except ValueError:
        # Hostname (not a raw IP literal)
        if "." not in host:
            return None

    return candidate
