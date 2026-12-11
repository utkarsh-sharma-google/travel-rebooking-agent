"""Active PII scrubbing for logging and memory pipelines (Cloud DLP + deterministic fallback)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# Deterministic patterns scoped carefully so synthetic travel tokens (e.g., TP-402,
# FLT-1001, HTL-9001, 2026-06-15) are preserved while sensitive PII/secrets are scrubbed.
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?<!\w)(?:\+?1[-.\s]?)?(?:\(\d{3}\)|\d{3})[-.\s]\d{3}[-.\s]\d{4}(?!\w)")
_LABELED_PASSPORT_RE = re.compile(
    r"(?i)\b(passport(?:\s*(?:number|no\.?|id|#))?\s*[:#]?\s*)([A-Z]{1,2}\d{6,9})\b"
)
_STANDALONE_PASSPORT_RE = re.compile(r"\b[A-Z]\d{8}\b")
_CARD_FULL_RE = re.compile(r"(?<!\d)(?:\d{4}[-\s]?){3}\d{4}(?!\d)")
_CARD_LAST4_RE = re.compile(r"(?i)\b(card\s+(?:ending\s+in|last\s*4(?:\s*digits)?)\s*[:#]?\s*)(\d{4})\b")
_SSN_RE = re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")
_STREET_ADDRESS_RE = re.compile(
    r"\b\d{1,5}\s+[A-Z][A-Za-z0-9.\s]{1,30}\s+(?:Street|St\.?|Avenue|Ave\.?|Road|Rd\.?|Boulevard|Blvd\.?|Drive|Dr\.?|Lane|Ln\.?)\b"
)
_SECRET_KEY_RE = re.compile(r"\b(?:AIza[0-9A-Za-z\-_]{20,}|sk-[A-Za-z0-9]{20,})\b")


@dataclass(frozen=True)
class RedactionResult:
    """Result of scrubbing a string for sensitive PII/credentials."""

    text: str
    redacted_count: int = 0
    categories: tuple[str, ...] = field(default_factory=tuple)


class PiiRedactor:
    """Scrubs sensitive PII and accidental credentials before logs or persistent storage.

    Supports Google Cloud DLP (`google-cloud-dlp`) when `use_cloud_dlp=True` and a valid
    `gcp_project_id` is configured, while always applying deterministic local scrubbing as
    a guaranteed zero-latency fallback.
    """

    def __init__(
        self,
        *,
        use_cloud_dlp: bool = False,
        gcp_project_id: str = "",
        dlp_client: Any | None = None,
    ) -> None:
        self._use_cloud_dlp = use_cloud_dlp and bool(gcp_project_id)
        self._gcp_project_id = gcp_project_id
        self._dlp_client = dlp_client

    def _redact_with_cloud_dlp(self, text: str) -> RedactionResult | None:
        """Attempt de-identification via Google Cloud DLP if enabled and reachable."""
        if not self._use_cloud_dlp:
            return None
        try:
            client = self._dlp_client
            if client is None:
                from google.cloud import dlp_v2  # type: ignore[import-untyped]

                client = dlp_v2.DlpServiceClient()
                self._dlp_client = client

            parent = f"projects/{self._gcp_project_id}/locations/global"
            inspect_config = {
                "info_types": [
                    {"name": "EMAIL_ADDRESS"},
                    {"name": "PHONE_NUMBER"},
                    {"name": "PASSPORT"},
                    {"name": "CREDIT_CARD_NUMBER"},
                    {"name": "US_SOCIAL_SECURITY_NUMBER"},
                ]
            }
            deidentify_config = {
                "info_type_transformations": {
                    "transformations": [{"primitive_transformation": {"replace_with_info_type_config": {}}}]
                }
            }
            response = client.deidentify_content(
                request={
                    "parent": parent,
                    "deidentify_config": deidentify_config,
                    "inspect_config": inspect_config,
                    "item": {"value": text},
                }
            )
            transformed = response.item.value
            summaries = getattr(getattr(response, "overview", None), "transformation_summaries", [])
            count = sum(sum(getattr(res, "count", 0) for res in getattr(s, "results", [])) for s in summaries)
            return RedactionResult(
                text=transformed,
                redacted_count=count,
                categories=("cloud_dlp",) if count > 0 else (),
            )
        except Exception:
            # Never fail open: fall back to deterministic local PII redaction.
            return None

    def redact_text(self, text: str) -> RedactionResult:
        """Scrub all recognized PII and secret patterns from a string."""
        if not text:
            return RedactionResult(text=text, redacted_count=0, categories=())

        working = text
        total_redactions = 0
        categories: list[str] = []

        # Run Cloud DLP first when enabled in GCP, then always apply local regex rules as
        # defense-in-depth so redaction never silently fails open offline or during API errors.
        cloud_result = self._redact_with_cloud_dlp(working)
        if cloud_result is not None:
            working = cloud_result.text
            total_redactions += cloud_result.redacted_count
            categories.extend(cloud_result.categories)

        rules: list[tuple[str, re.Pattern[str], Any]] = [
            ("secret", _SECRET_KEY_RE, "[REDACTED_SECRET]"),
            ("email", _EMAIL_RE, "[REDACTED_EMAIL]"),
            ("ssn", _SSN_RE, "[REDACTED_SSN]"),
            ("card", _CARD_FULL_RE, "[REDACTED_CARD]"),
            ("card", _CARD_LAST4_RE, lambda m: f"{m.group(1)}[REDACTED_CARD]"),
            ("passport", _LABELED_PASSPORT_RE, lambda m: f"{m.group(1)}[REDACTED_PASSPORT]"),
            ("passport", _STANDALONE_PASSPORT_RE, "[REDACTED_PASSPORT]"),
            ("phone", _PHONE_RE, "[REDACTED_PHONE]"),
            ("address", _STREET_ADDRESS_RE, "[REDACTED_ADDRESS]"),
        ]

        for category, pattern, replacement in rules:
            working, count = pattern.subn(replacement, working)
            if count > 0:
                total_redactions += count
                if category not in categories:
                    categories.append(category)

        return RedactionResult(
            text=working,
            redacted_count=total_redactions,
            categories=tuple(categories),
        )

    def redact_value(self, value: Any) -> Any:
        """Recursively scrub strings inside nested dicts, lists, and tuples."""
        if isinstance(value, str):
            return self.redact_text(value).text
        if isinstance(value, dict):
            return {k: self.redact_value(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.redact_value(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self.redact_value(item) for item in value)
        return value


_DEFAULT_REDACTOR = PiiRedactor()


def get_pii_redactor() -> PiiRedactor:
    """Return the process-wide PII redactor instance."""
    return _DEFAULT_REDACTOR
