"""OpenAI-Compatible LLM API Client for MeetingOS.

Provides structured integration with free open-weight models via OpenAI-compatible
Chat Completions APIs (default: NVIDIA NIM at https://integrate.api.nvidia.com/v1
running nvidia/nemotron-3.5-lightning-30b-a3b and mistralai/mistral-large-4-1t-a52b,
and compatible with OpenRouter, Groq, Ollama, Together, and OpenAI).
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Optional

import requests

from meetingos.config import (
    DEFAULT_LLM_BASE_URL,
    DEFAULT_LLM_SYNTHESIS_MODEL,
    get_env_or_dotenv,
)
from meetingos.models import Answer, Citation

logger = logging.getLogger(__name__)


class LLMClient:
    """OpenAI-compatible client for evidence-grounded answer synthesis."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        timeout: int = 45,
    ):
        self.api_key = (
            api_key
            or get_env_or_dotenv("NVIDIA_API_KEY")
            or get_env_or_dotenv("OPENAI_API_KEY")
            or ""
        )
        self.base_url = (
            base_url
            or get_env_or_dotenv("LLM_BASE_URL")
            or DEFAULT_LLM_BASE_URL
        ).rstrip("/")
        self.model = (
            model
            or get_env_or_dotenv("LLM_MODEL")
            or DEFAULT_LLM_SYNTHESIS_MODEL
        )
        self.timeout = timeout
        self.total_input_tokens = 0
        self.total_output_tokens = 0
        self.total_requests = 0
        self.last_latency_s = 0.0

    @property
    def endpoint_url(self) -> str:
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        return f"{self.base_url}/chat/completions"

    @property
    def is_available(self) -> bool:
        return bool(self.api_key and len(self.api_key) > 10)

    def get_usage_summary(self) -> dict[str, Any]:
        """Return cumulative API usage statistics."""
        return {
            "requests": self.total_requests,
            "input_tokens": self.total_input_tokens,
            "output_tokens": self.total_output_tokens,
            "model": self.model,
            "base_url": self.base_url,
            "last_latency_s": round(self.last_latency_s, 3),
            "estimated_cost_usd": 0.0,  # Free open-weight tier via NVIDIA NIM
        }

    def synthesize_answer(
        self,
        question_id: str,
        question_text: str,
        team_id: str,
        evidence_turns: list[dict[str, Any]],
        decision_events: Optional[list[dict[str, Any]]] = None,
    ) -> Optional[Answer]:
        """
        Send retrieved evidence turns (and optional decision events) to an
        OpenAI-compatible LLM to generate a grounded answer and verbatim citations.
        """
        if not self.is_available:
            return None

        # Preserve retrieval & decision-memory priority order while keeping broad coverage
        formatted_evidence = []
        for t in evidence_turns[:60]:
            mid = t.get("meeting_id", "")
            tid = t.get("turn_id", "")
            spk = t.get("speaker_id", "")
            txt = t.get("text", "")
            formatted_evidence.append(f"[{mid} Turn {tid}] Speaker {spk}: {txt}")

        evidence_str = "\n".join(formatted_evidence)

        decision_block = ""
        if decision_events:
            dec_lines = []
            for d in decision_events[:10]:
                quotes = d.get("evidence_quotes") or []
                q_str = f" | quotes={quotes[:2]}" if quotes else ""
                dec_lines.append(
                    f"- [{d.get('meeting_id', '')}] topic={d.get('topic', '')} "
                    f"status={d.get('event_type', '')}: {d.get('description', '')}{q_str}"
                )
            decision_block = "\nEXTRACTED DECISION HISTORY (from Layer 3 Event Memory):\n" + "\n".join(dec_lines) + "\n"

        system_prompt = (
            "You are MeetingOS, a strict evidence-grounded meeting intelligence engine. "
            "Every citation quote MUST be copied character-for-character verbatim from a single "
            "speaker turn in the provided transcript evidence (at least 6 consecutive words). "
            "Never paraphrase quotes, never alter punctuation or disfluencies like 'um', 'uh', or 'L_C_D_'. "
            "Return ONLY valid JSON."
        )

        user_prompt = f"""Answer the question about Team {team_id}'s design meetings using ONLY the provided transcript evidence.

QUESTION:
{question_text}
{decision_block}
EVIDENCE FROM TRANSCRIPTS:
{evidence_str}

CONSTRAINTS:
1. Provide a direct, factually accurate answer in strictly 1 to 3 plain sentences.
2. Select 1 to 3 citations from the evidence turns supporting your answer.
3. Every citation quote MUST be an EXACT verbatim substring of at least 6 consecutive words copied directly from within ONE speaker turn in EVIDENCE FROM TRANSCRIPTS. Do NOT fix grammar, spelling, or punctuation inside the quote.
4. If the question asks about a decision that changed over time, ground the final decision in the later meeting.
5. Return ONLY valid JSON matching this schema:
{{
  "answer": "1 to 3 plain sentences answering the question directly",
  "citations": [
    {{"meeting_id": "TS3006d", "quote": "exact verbatim quote of 6 or more words from one turn"}}
  ]
}}
"""
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self.model,
            "temperature": 0.0,
            "max_tokens": 800,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        # Disable internal reasoning trace on Nemotron models for fast, clean JSON synthesis
        if "nemotron" in self.model.lower():
            payload["chat_template_kwargs"] = {"enable_thinking": False}

        t0 = time.monotonic()
        try:
            resp = requests.post(
                self.endpoint_url,
                headers=headers,
                json=payload,
                timeout=self.timeout,
            )
            self.last_latency_s = time.monotonic() - t0
            if resp.status_code != 200:
                logger.warning(
                    f"LLM API ({self.model}) returned status {resp.status_code}: {resp.text[:200]}"
                )
                return None

            data = resp.json()
            usage = data.get("usage", {})
            in_tok = usage.get("prompt_tokens", 0)
            out_tok = usage.get("completion_tokens", 0)
            self.total_input_tokens += in_tok
            self.total_output_tokens += out_tok
            self.total_requests += 1
            logger.info(
                f"[{question_id}] LLM call succeeded ({self.model}, "
                f"{self.last_latency_s:.2f}s, tokens: in={in_tok}, out={out_tok})"
            )

            choices = data.get("choices", [])
            if not choices:
                logger.warning(f"No choices returned from LLM API ({self.model})")
                return None

            message = choices[0].get("message", {})
            text = (message.get("content") or "").strip()
            if not text:
                logger.warning(f"Empty content from LLM API ({self.model})")
                return None

            # Strip optional markdown code fences before parsing JSON
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE | re.DOTALL).strip()
            match = re.search(r"\{.*\}", cleaned, re.DOTALL)
            if not match:
                logger.warning(f"No JSON found in LLM response: {text[:120]}")
                return None

            parsed = json.loads(match.group(0))
            ans_text = str(parsed.get("answer", "")).strip()
            cits_data = parsed.get("citations", [])

            citations = [
                Citation(meeting_id=str(c["meeting_id"]).strip(), quote=str(c["quote"]).strip())
                for c in cits_data
                if isinstance(c, dict) and c.get("meeting_id") and c.get("quote")
            ]

            if not ans_text or not citations:
                return None

            return Answer(
                question_id=question_id,
                answer=ans_text,
                citations=citations,
                abstained=False,
            )

        except Exception as exc:
            self.last_latency_s = time.monotonic() - t0
            logger.warning(f"Failed to call OpenAI-compatible LLM API ({self.model}): {exc}")
            return None
