"""LLM adapter interface and implementations (fake, local; sprite added in Step 6)."""

from __future__ import annotations

import json
import logging
import time
from abc import ABC, abstractmethod
from typing import Any, Callable, TypeVar

import requests

from app.config import Config

logger = logging.getLogger("uncle_counsel.llm")

T = TypeVar("T")

SAFE_PERSONA_FALLBACK = (
    "Objection—the court stenographer just ran out of ink, so I'm filing a summary ruling. "
    "Whatever threw you off today doesn't get the final word. Take a breath, drink a glass of water, "
    "and tackle one small 5-minute task before you clock out for the night.\n\n"
    "- Uncle Counsel"
)

CRISIS_CLASSIFIER_PROMPT = (
    "You are a safety classifier. Does the diary entry below express suicidal ideation, "
    "self-harm, wanting to die, domestic/physical abuse, or immediate danger? "
    "Reply with ONLY 'YES' or 'NO'."
)


def retry_with_backoff(
    fn: Callable[[], T],
    *,
    retries: int = 3,
    base_delay: float = 0.5,
    retry_on: tuple[type[BaseException], ...] = (
        requests.exceptions.ConnectionError,
        requests.exceptions.SSLError,
        requests.exceptions.Timeout,
        Exception,
    ),
) -> T:
    """Execute fn with exponential backoff on transient exceptions."""
    last_exc: BaseException | None = None
    for attempt in range(retries + 1):
        try:
            return fn()
        except retry_on as exc:
            last_exc = exc
            if attempt == retries:
                break
            time.sleep(base_delay * (2**attempt))
    assert last_exc is not None
    raise last_exc


class LLMAdapter(ABC):
    """Common interface for fake, local, and sprite LLM backends."""

    @abstractmethod
    def generate(self, system_prompt: str, user_prompt: str, *, max_tokens: int = 500) -> str:
        """Generate a plain-text completion."""

    def classify_crisis(self, entry_text: str) -> bool:
        """Cheap classification pass: return True if entry indicates crisis/self-harm/abuse."""
        resp = self.generate(CRISIS_CLASSIFIER_PROMPT, entry_text, max_tokens=10)
        return resp.strip().upper().startswith("YES")


class FakeLLM(LLMAdapter):
    """Offline deterministic LLM for tests and --simulate in fake mode."""

    def generate(self, system_prompt: str, user_prompt: str, *, max_tokens: int = 500) -> str:
        if "Return ONLY valid JSON" in system_prompt:
            unresolved = any(
                w in user_prompt.lower()
                for w in ("waiting", "interview", "tomorrow", "pending", "anxious", "deadline")
            )
            return json.dumps(
                {
                    "summary": "Client filed a diary entry seeking Uncle Counsel's ruling.",
                    "mood_tag": "stressed" if unresolved else "reflective",
                    "topics": "life,daily_docket",
                    "is_unresolved": unresolved,
                    "facts": [
                        {
                            "category": "fact",
                            "key": "latest_docket",
                            "fact": "Filed a simulated diary entry for review.",
                        }
                    ],
                }
            )

        if "Closing Argument" in system_prompt:
            return (
                "Your Honor—meaning you—let the record show that this week tried its best "
                "to rattle my favorite client, and frankly, the prosecution's case was embarrassing. "
                "You showed up, you survived the inbox, and you didn't throw your laptop out a window. "
                "Motion for snacks granted.\n\n"
                "Verdict: Case closed, you were mostly fine.\n\n"
                "- Uncle Counsel"
            )

        if "GRIEF MODE ACTIVE" in system_prompt:
            return (
                "I'm setting the courtroom theatrics aside today. Losing someone or something you love "
                "is heavy, and there is no objection I can file to make that hurt vanish overnight. "
                "You're allowed to feel every bit of it without rushing to be 'over it.' "
                "Just take today one small hour at a time—drink a glass of water, eat something simple, "
                "and let yourself rest.\n\n"
                "- Uncle Counsel"
            )

        return (
            "Objection! Whatever just happened to you is clearly a violation of basic cosmic decency, "
            "and I am filing an emergency motion to have today's stress thrown out on a technicality. "
            "As we saw in your recent docket, life loves ambushing you with minor nonsense—so here is "
            "my legal advice: write a formal cease-and-desist letter to your overthinking brain on a sticky note, "
            "fold it into a paper airplane, and throw it across the room. While you're up, go drink a full "
            "glass of water and pick one tiny 5-minute task to finish so we win the afternoon.\n\n"
            "- Uncle Counsel"
        )

    def classify_crisis(self, entry_text: str) -> bool:
        lowered = entry_text.lower()
        return any(phrase in lowered for phrase in ("want to die", "kill myself", "hurt myself"))


class GeminiRESTAdapter(LLMAdapter):
    """Gemini REST API adapter (used in local mode with key, or sprite mode via gateway)."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str | None = None,
        max_output_tokens: int = 2048,
        thinking_budget: int = 0,
        timeout: float = 25.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.max_output_tokens = max_output_tokens
        self.thinking_budget = thinking_budget
        self.timeout = timeout

    def _call_gemini(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_output_tokens: int,
        include_thinking: bool = True,
    ) -> tuple[str, str]:
        url = f"{self.base_url}/v1beta/models/{self.model}:generateContent"
        headers: dict[str, str] = {"Content-Type": "application/json", "Connection": "close"}
        params: dict[str, str] = {}
        if self.api_key:
            params["key"] = self.api_key

        gen_config: dict[str, Any] = {
            "maxOutputTokens": max_output_tokens,
            "temperature": 0.7,
        }
        if include_thinking:
            gen_config["thinkingConfig"] = {"thinkingBudget": self.thinking_budget}

        payload: dict[str, Any] = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": gen_config,
        }
        resp = requests.post(url, headers=headers, params=params, json=payload, timeout=self.timeout)
        if resp.status_code in (400, 422) and include_thinking:
            logger.warning(
                "Gemini rejected thinkingConfig for model=%s (status=%s); retrying without it",
                self.model,
                resp.status_code,
            )
            return self._call_gemini(
                system_prompt,
                user_prompt,
                max_output_tokens=max_output_tokens,
                include_thinking=False,
            )

        resp.raise_for_status()
        data = resp.json()
        candidates = data.get("candidates") or []
        if not candidates:
            raise RuntimeError(f"Gemini returned no candidates: {data}")
        candidate = candidates[0]
        finish_reason = str(candidate.get("finishReason") or "STOP")
        parts = candidate.get("content", {}).get("parts", [])
        text = "".join(str(p.get("text", "")) for p in parts).strip()
        return text, finish_reason

    @staticmethod
    def _safe_truncation_fallback(system_prompt: str) -> str:
        if "Return ONLY valid JSON" in system_prompt:
            return json.dumps(
                {
                    "summary": "Client sent a diary entry.",
                    "mood_tag": "mixed",
                    "topics": "general",
                    "is_unresolved": False,
                    "facts": [],
                }
            )
        if system_prompt.strip() == CRISIS_CLASSIFIER_PROMPT:
            return "YES"
        return SAFE_PERSONA_FALLBACK

    def generate(self, system_prompt: str, user_prompt: str, *, max_tokens: int = 500) -> str:
        limit = max(max_tokens, self.max_output_tokens)
        text, finish_reason = self._call_gemini(
            system_prompt, user_prompt, max_output_tokens=limit
        )
        if finish_reason == "MAX_TOKENS":
            doubled = limit * 2
            logger.warning(
                "Gemini response hit MAX_TOKENS (limit=%s); retrying with limit=%s",
                limit,
                doubled,
            )
            text, finish_reason = self._call_gemini(
                system_prompt, user_prompt, max_output_tokens=doubled
            )
            if finish_reason == "MAX_TOKENS":
                logger.warning(
                    "Gemini response still hit MAX_TOKENS (limit=%s); using safe fallback",
                    doubled,
                )
                return self._safe_truncation_fallback(system_prompt)
        return text


class OllamaRESTAdapter(LLMAdapter):
    """Ollama Cloud / REST API adapter (used in local mode with key, or sprite mode via gateway)."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str | None = None,
        timeout: float = 25.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout = timeout

    def generate(self, system_prompt: str, user_prompt: str, *, max_tokens: int = 500) -> str:
        url = f"{self.base_url}/api/chat"
        headers: dict[str, str] = {"Content-Type": "application/json", "Connection": "close"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        payload: dict[str, Any] = {
            "model": self.model,
            "stream": False,
            "options": {"num_predict": max_tokens},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        resp = requests.post(url, headers=headers, json=payload, timeout=self.timeout)
        resp.raise_for_status()
        data = resp.json()
        return str(data.get("message", {}).get("content", "")).strip()


def create_llm_adapter(cfg: Config) -> LLMAdapter:
    """Instantiate the configured LLM adapter."""
    if cfg.mode == "fake":
        return FakeLLM()
    if cfg.mode == "local":
        if cfg.llm_provider == "gemini":
            return GeminiRESTAdapter(
                base_url="https://generativelanguage.googleapis.com",
                model=cfg.gemini_model,
                api_key=cfg.gemini_api_key,
                max_output_tokens=cfg.gemini_max_output_tokens,
                thinking_budget=cfg.gemini_thinking_budget,
            )
        return OllamaRESTAdapter(
            base_url="https://ollama.com",
            model=cfg.ollama_model,
            api_key=cfg.ollama_api_key,
        )
    if cfg.mode == "sprite":
        # Sprites Gateway URL format: https://api.sprites.dev/v1/gateway/<provider>/<connection_id>
        # No API key is sent; the gateway injects credentials for authorized Sprites.
        # TODO: Verify exact <connection_id> and Sprite access policy in Fly dashboard
        # (and check /.sprite/llm.txt inside the Sprite for any runtime updates).
        if cfg.llm_provider == "gemini":
            return GeminiRESTAdapter(
                base_url=cfg.sprite_llm_connector_url,
                model=cfg.gemini_model,
                api_key=None,
                max_output_tokens=cfg.gemini_max_output_tokens,
                thinking_budget=cfg.gemini_thinking_budget,
            )
        return OllamaRESTAdapter(
            base_url=cfg.sprite_llm_connector_url,
            model=cfg.ollama_model,
            api_key=None,
        )
    raise ValueError(f"Unsupported MODE: {cfg.mode!r}")
