"""LLM adapter interface and fake implementation (local & sprite added in Steps 5-6)."""

from __future__ import annotations

import json
import time
from abc import ABC, abstractmethod
from typing import Callable, TypeVar

from app.config import Config

T = TypeVar("T")


def retry_with_backoff(
    fn: Callable[[], T],
    *,
    retries: int = 3,
    base_delay: float = 1.0,
) -> T:
    """Execute fn with exponential backoff on transient exceptions."""
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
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

    @abstractmethod
    def classify_crisis(self, entry_text: str) -> bool:
        """Cheap classification pass: return True if entry indicates crisis/self-harm/abuse."""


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


def create_llm_adapter(cfg: Config) -> LLMAdapter:
    """Instantiate the configured LLM adapter."""
    if cfg.mode == "fake":
        return FakeLLM()
    raise NotImplementedError(f"LLM mode {cfg.mode!r} will be implemented in later steps.")
