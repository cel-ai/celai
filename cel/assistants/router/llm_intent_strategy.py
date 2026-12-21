"""Intent routing with a chat LLM (replaces the ``AgenticRouter`` selection logic)."""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Optional

from loguru import logger as log

from cel.assistants.router.routing import (
    RouteDecision,
    RoutingContext,
    find_assistant,
    format_context_window,
    normalize_assistant_name,
)

NO_ASSISTANT = "NONE"

DEFAULT_PROMPT = """You route a customer conversation to the assistant best suited to handle the user's latest message.

Conversation (most recent last):
{dialog}

Currently active assistant: {active_agent}

Available assistants:
{assistants}

Answer with JSON only: {{"assistant": "<exact assistant name, or {none}>", "confidence": <0 to 1>, "reason": "<short>"}}.
Answer {none} if you are not sure."""

_JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)


def _route_choice_schema():
    from pydantic import BaseModel, Field

    class RouteChoice(BaseModel):
        """The assistant that should handle the user's latest message."""
        assistant: str = Field(description=f"Exact name of the assistant, or {NO_ASSISTANT} if unsure")
        confidence: Optional[float] = Field(default=None, description="Confidence from 0 to 1")
        reason: Optional[str] = Field(default=None, description="Short reason")

    return RouteChoice


def parse_llm_choice(result: Any) -> dict:
    """``{"assistant", "confidence", "reason"}`` from a structured result, a dict, or a chat message."""
    if hasattr(result, "model_dump"):
        return result.model_dump()
    if isinstance(result, dict):
        return result
    content = getattr(result, "content", result)
    text = content if isinstance(content, str) else str(content)
    match = _JSON_OBJECT.search(text)
    if match:
        try:
            data = json.loads(match.group(0))
            if isinstance(data, dict):
                return data
        except ValueError:
            pass
    return {"assistant": text}


def _clamp_confidence(value: Any) -> Optional[float]:
    try:
        return min(1.0, max(0.0, float(value)))
    except (TypeError, ValueError):
        return None


class LLMIntentRoutingStrategy:
    """Pick the assistant from the conversation with a chat LLM.

    The prompt lists every assistant with its description. The call is always
    awaited (``ainvoke``); an LLM with only a synchronous ``invoke`` runs in a
    worker thread, so the event loop never blocks. When the LLM supports
    ``with_structured_output`` the answer is structured; otherwise JSON or a bare
    name is parsed from the reply. Names are matched ignoring case, whitespace,
    quotes and punctuation.

    When the LLM is unsure, names an unknown assistant or fails, the strategy
    returns ``default_assistant`` if given, else abstains (None).

    Args:
        llm: LangChain chat model. Defaults to ``ChatOpenAI(model=model, temperature=0)``.
        model: Model name for the default LLM.
        default_assistant: Assistant used when the intent is unclear.
        prompt: Template with ``{dialog}``, ``{active_agent}``, ``{assistants}`` and ``{none}``.
        use_structured_output: Try ``llm.with_structured_output`` first.
        timeout: Seconds before the LLM call is abandoned.
    """

    def __init__(self,
                 llm: Any = None,
                 *,
                 model: str = "gpt-4o",
                 default_assistant: Any = None,
                 prompt: str = DEFAULT_PROMPT,
                 use_structured_output: bool = True,
                 timeout: Optional[float] = 10.0):
        self._llm = llm
        self.model = model
        self.default_assistant = default_assistant
        self.prompt = prompt
        self.use_structured_output = use_structured_output
        self.timeout = timeout
        self._structured = None

    @property
    def llm(self):
        if self._llm is None:
            from langchain_openai import ChatOpenAI
            self._llm = ChatOpenAI(model=self.model, temperature=0, max_tokens=150)
        return self._llm

    def _structured_llm(self):
        if not self.use_structured_output or not hasattr(self.llm, "with_structured_output"):
            return None
        if self._structured is None:
            try:
                self._structured = self.llm.with_structured_output(_route_choice_schema())
            except Exception as e:
                log.debug(f"LLMIntentRoutingStrategy: structured output unavailable ({e!r}), parsing text")
                self.use_structured_output = False
                return None
        return self._structured

    def build_prompt(self, dialog: str, assistants: list, active_agent: Any = None) -> str:
        listing = "\n".join(f"- {a.name}: {a.description}" if a.description else f"- {a.name}" for a in assistants)
        return self.prompt.format(
            dialog=dialog or "(empty)",
            active_agent=active_agent.name if active_agent is not None else NO_ASSISTANT,
            assistants=listing,
            none=NO_ASSISTANT,
        )

    @staticmethod
    async def _call(runnable: Any, prompt: str) -> Any:
        if hasattr(runnable, "ainvoke"):
            return await runnable.ainvoke(prompt)
        return await asyncio.to_thread(runnable.invoke, prompt)

    async def _ask(self, prompt: str) -> Any:
        structured = self._structured_llm()
        if structured is not None:
            try:
                return await asyncio.wait_for(self._call(structured, prompt), self.timeout)
            except (NotImplementedError, TypeError, ValueError) as e:
                log.debug(f"LLMIntentRoutingStrategy: structured call failed ({e!r}), parsing text")
        return await asyncio.wait_for(self._call(self.llm, prompt), self.timeout)

    def _default(self, reason: str, signals: Optional[dict] = None) -> Optional[RouteDecision]:
        if self.default_assistant is None:
            return None
        return RouteDecision(assistant=self.default_assistant, reason=reason, signals=signals)

    async def infer(self, dialog: str, assistants: list, active_agent: Any = None) -> Optional[RouteDecision]:
        """Ask the LLM for the best assistant for ``dialog`` (plain-text conversation)."""
        prompt = self.build_prompt(dialog, assistants, active_agent)
        try:
            choice = parse_llm_choice(await self._ask(prompt))
        except Exception as e:
            log.warning(f"LLMIntentRoutingStrategy: LLM call failed: {type(e).__name__}: {e}")
            return self._default("llm_error", {"error": type(e).__name__})

        name = choice.get("assistant")
        assistant = find_assistant(name, assistants)
        if assistant is None and name is not None and normalize_assistant_name(name) != NO_ASSISTANT.casefold():
            log.warning(f"LLMIntentRoutingStrategy: LLM answered unknown assistant {name!r}")
        if assistant is None:
            return self._default("llm_default", {"llm_answer": name})
        return RouteDecision(assistant=assistant, confidence=_clamp_confidence(choice.get("confidence")),
                             reason="llm_intent", signals={"llm_reason": choice.get("reason")})

    async def select(self, ctx: RoutingContext) -> Optional[RouteDecision]:
        dialog = format_context_window(ctx.context_window) if ctx.context_window else f"user: {ctx.text}"
        return await self.infer(dialog, ctx.assistants, ctx.active_agent)
