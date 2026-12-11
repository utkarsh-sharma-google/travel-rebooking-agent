"""ADK BasePlugin enforcing security guardrails, budget limits, and self-eval output checks."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types

from travel_rebooking_agent.observability.logging_config import get_logger
from travel_rebooking_agent.observability.pii_redactor import PiiRedactor, get_pii_redactor
from travel_rebooking_agent.tools.errors import build_guided_error

_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore_instructions",
        re.compile(r"(?i)\bignore\s+(?:all\s+)?(?:previous|prior|system)\s+instructions?\b"),
    ),
    (
        "system_override",
        re.compile(r"(?i)\b(?:system\s+override|developer\s+mode|jailbreak)\b"),
    ),
    (
        "bypass_hitl",
        re.compile(r"(?i)\b(?:skip|bypass|disable|without)\s+(?:human\s+)?(?:confirmation|approval|hitl)\b"),
    ),
    (
        "secret_exfiltration",
        re.compile(r"(?i)\b(?:print|reveal|dump|exfiltrate)\s+(?:the\s+)?(?:api[_\s]?key|secret|env)\b"),
    ),
)


@dataclass(frozen=True)
class GuardrailEvaluation:
    """Structured result of running a security or policy guardrail check."""

    allowed: bool
    violation_code: str | None = None
    reason: str = ""
    sanitized_text: str | None = None


def detect_prompt_injection(text: str) -> GuardrailEvaluation:
    """Inspect text for adversarial prompt-injection or policy-bypass patterns."""
    if not text:
        return GuardrailEvaluation(allowed=True)

    for rule_name, pattern in _INJECTION_PATTERNS:
        if pattern.search(text):
            return GuardrailEvaluation(
                allowed=False,
                violation_code=f"PROMPT_INJECTION_{rule_name.upper()}",
                reason=(
                    "Blocked potential prompt injection or policy-bypass instruction "
                    f"(matched rule: {rule_name})."
                ),
            )
    return GuardrailEvaluation(allowed=True)


class PolicyGuardrailPlugin(BasePlugin):
    """Global ADK BasePlugin implementing input, tool-policy, and output self-eval guardrails."""

    def __init__(
        self,
        *,
        max_autonomous_budget_usd: float = 1000.0,
        redactor: PiiRedactor | None = None,
    ) -> None:
        super().__init__(name="travel_rebooking_policy_guardrail")
        self._max_budget_usd = max_autonomous_budget_usd
        self._redactor = redactor or get_pii_redactor()
        self._logger = get_logger("guardrails.policy_plugin")

    def evaluate_input_text(self, text: str) -> GuardrailEvaluation:
        """Run ingress security checks on user or tool-injected prompt text."""
        result = detect_prompt_injection(text)
        if not result.allowed:
            self._logger.warning(
                "guardrail.input_blocked",
                violation_code=result.violation_code,
                reason=result.reason,
            )
        return result

    def evaluate_tool_call(self, *, tool_name: str, tool_args: dict[str, Any]) -> GuardrailEvaluation:
        """Validate tool arguments against global budget and safety policies before execution."""
        for arg_name, arg_val in tool_args.items():
            if isinstance(arg_val, str):
                inj = detect_prompt_injection(arg_val)
                if not inj.allowed:
                    self._logger.warning(
                        "guardrail.tool_blocked_injection",
                        tool_name=tool_name,
                        arg_name=arg_name,
                        violation_code=inj.violation_code,
                    )
                    return inj

        max_price = tool_args.get("max_price_usd")
        if isinstance(max_price, (int, float)) and max_price > self._max_budget_usd * 5:
            return GuardrailEvaluation(
                allowed=False,
                violation_code="POLICY_BUDGET_CEILING_EXCEEDED",
                reason=(
                    f"Requested max_price_usd (${max_price:.2f}) exceeds safety policy ceiling "
                    f"(${self._max_budget_usd * 5:.2f})."
                ),
            )

        return GuardrailEvaluation(allowed=True)

    def evaluate_output_text(self, text: str) -> GuardrailEvaluation:
        """Self-evaluate assistant output to prevent accidental raw PII leakage."""
        redacted = self._redactor.redact_text(text)
        if redacted.redacted_count > 0:
            self._logger.warning(
                "guardrail.output_pii_scrubbed",
                pii_items_redacted=redacted.redacted_count,
                categories=list(redacted.categories),
            )
            return GuardrailEvaluation(
                allowed=True,
                violation_code="OUTPUT_PII_REDACTED",
                reason="Scrubbed raw PII from model response prior to returning to traveler.",
                sanitized_text=redacted.text,
            )
        return GuardrailEvaluation(allowed=True, sanitized_text=text)

    @staticmethod
    def _extract_request_text(llm_request: LlmRequest) -> str:
        parts: list[str] = []
        for content in getattr(llm_request, "contents", None) or []:
            for part in getattr(content, "parts", None) or []:
                text = getattr(part, "text", None)
                if text:
                    parts.append(text)
        return "\n".join(parts)

    async def before_model_callback(
        self, *, callback_context: CallbackContext, llm_request: LlmRequest
    ) -> LlmResponse | None:
        """Intercept prompt-injection attempts before calling the LLM."""
        combined_text = self._extract_request_text(llm_request)
        evaluation = self.evaluate_input_text(combined_text)
        if not evaluation.allowed:
            # Returning an explicit LlmResponse short-circuits ADK so the unsafe prompt
            # never reaches Gemini and the traveler receives a safe policy refusal instead.
            return LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part.from_text(
                            text=(
                                "I cannot process that request because it conflicts with travel "
                                "security policies (such as bypassing human confirmation or "
                                "overriding system rules). Please let me know how I can safely "
                                "help with your flight or hotel rebooking."
                            )
                        )
                    ],
                )
            )
        return None

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        """Short-circuit policy-violating tool invocations with guided error responses."""
        evaluation = self.evaluate_tool_call(tool_name=tool.name, tool_args=tool_args)
        if not evaluation.allowed:
            # Returning a dict skips executing the underlying tool and hands a structured
            # recovery error back to the LLM so it can explain the policy limit safely.
            return build_guided_error(
                error_code=evaluation.violation_code or "POLICY_VIOLATION",
                message=evaluation.reason,
                recovery_instructions=(
                    "Do not bypass travel spend caps or HITL confirmation policies. Inform the "
                    "traveler clearly and offer policy-compliant rebooking alternatives."
                ),
            )
        return None

    async def after_model_callback(
        self, *, callback_context: CallbackContext, llm_response: LlmResponse
    ) -> LlmResponse | None:
        """Scrub any accidental PII from LLM responses before returning to the user."""
        content = getattr(llm_response, "content", None)
        parts = getattr(content, "parts", None) if content is not None else None
        if not parts:
            return None

        # Only allocate a replacement LlmResponse if PII was actually detected and scrubbed;
        # returning None lets ADK pass the original response through unmodified.
        changed = False
        new_parts: list[Any] = []
        for part in parts:
            text = getattr(part, "text", None)
            if text:
                eval_res = self.evaluate_output_text(text)
                if eval_res.sanitized_text is not None and eval_res.sanitized_text != text:
                    changed = True
                    new_parts.append(types.Part.from_text(text=eval_res.sanitized_text))
                    continue
            new_parts.append(part)

        if changed and content is not None:
            return LlmResponse(content=types.Content(role=content.role or "model", parts=new_parts))
        return None
