# ADR-0001: Message Routing Architecture

- **Status:** Proposed
- **Date:** 2026-12-21
- **Authors:** Cel.ai Maintainers

## Context and Problem Statement

Cel.ai's multi-assistant routing is a core feature advertised in the README and used in production deployments (e.g., Lola). However, the current routing implementations in `cel/assistants/router/` have accumulated technical debt that blocks further evolution and poses reliability risks.

### Current State (v0.9.1)

#### LogicRouter (`cel/assistants/router/logic_router.py`)

The `LogicRouter` routes messages based on a user-supplied selector function that receives session state, lead, and message text. While functional and used in production, it has several issues:

1. **Mixes concerns:** Dispatch logic, client command handling (`/reset`, `/state`, `/history`, `/set`, `/prompt`), and history management are all implemented in a single 220+ line class.

2. **Type mismatch in `new_message` → `get_assistant`:** The `new_message` method (line 101) receives a `Message` object but passes it directly to `get_assistant` (line 105), which then passes it to `__call_function` expecting `message: str` (line 63). This works accidentally because the selector function receives it as `message` and may not use it, but breaks type safety.

3. **Keyword-only argument bug:** The `__call_function` method uses `inspect.getfullargspec(func).args` (line 78) which does not include keyword-only arguments. Selector functions using `def select(*, lead, state)` syntax silently receive empty kwargs.

4. **`/set` None-state bug:** Lines 203-206 retrieve state with `get_store()` which may return `None`, then immediately index into it with `state[key] = value`, causing `TypeError`.

5. **`/prompt` bug:** Lines 210-220 access `self.prompt[:250]`, but `self.prompt` is a `PromptTemplate` instance, not a string. This raises a `TypeError` or returns unexpected sliced object.

6. **No fallback or validation:** If the selector function raises an exception or returns an invalid assistant, the error propagates directly with no recovery path.

7. **Child middleware events fire through router:** Line 110 calls `ast.call_event("message", lead, message)` on the selected child assistant. Events registered on child assistants fire when messages route through the parent, which may be unexpected.

#### AgenticRouter (`cel/assistants/router/agentic_router.py`)

The `AgenticRouter` uses GPT-4o to infer user intent from conversation history and select an assistant. It is marked experimental but ships as the primary documented router:

1. **Synchronous LLM call inside async method:** Line 149 calls `llm.invoke(...)` without `await`. The `ChatOpenAI.invoke()` method is synchronous and blocks the event loop, degrading concurrency under load.

2. **Ignores assistant descriptions:** Line 144 builds the assistant list using only `agent.name`, discarding `agent.description`. The LLM cannot consider what each assistant does, only its name.

3. **Missing `.strip()` causes `ValueError`:** Line 161 raises `ValueError(f"Agent {ast_name} not found")` when the LLM response contains trailing whitespace or punctuation. No normalization is applied before the exact string match.

4. **Broken `/set` command:** Lines 280-289 call `self._state_store.get_store(...)` and `self._state_store.set_store(...)` without `await`, returning coroutines instead of values.

5. **Broken `/prompt` command:** Same `PromptTemplate` slicing bug as `LogicRouter`.

6. **History typo:** Line 100 stores `self._hisory_length` (typo).

#### SemanticRouter

Mentioned in `README.md` line 33 as "Semantic Router (coming soon)" but never implemented. No code exists for this router type.

#### ConciergeRouter ([PR #90](https://github.com/cel-ai/celai/pull/90))

Open since June 2025 and unmerged. Introduces stateful agent handoff with a `request_transfer` tool, but:

1. **Buffers full response before streaming:** The implementation collects the entire response before yielding, breaking Cel.ai's streaming architecture (`StreamMode.SENTENCE`, `StreamMode.DIRECT`).

2. **Tight coupling to `AgenticRouter`:** Extends `AgenticRouter` and inherits its blocking LLM and bug issues.

#### Structural Issues

- **Zero unit tests:** No test files exist for any router (confirmed by grep for `LogicRouter|AgenticRouter` in `tests/`).
- **No `BaseRouter` abstraction:** Both routers extend `BaseAssistant` directly, duplicating store-sharing logic, command handling, and history methods.
- **Coupling to `langchain.load`:** Both routers import `langchain.load.load` and `langchain.load.dump` for history serialization, tying them to LangChain 0.x internals.

## Decision

### Proposed Architecture

Decouple **selection** (choosing which assistant handles a message) from **dispatch/execution** (invoking the assistant, handling commands, managing streaming).

#### 1. RoutingStrategy Protocol

Introduce a clean protocol that any routing strategy must implement:

```python
from typing import Protocol, runtime_checkable
from dataclasses import dataclass

@dataclass
class RoutingContext:
    """Normalized input for routing decisions."""
    lead: ConversationLead
    text: str                      # Always a normalized string
    raw_message: Message | None    # Original Message reference
    state: dict
    history: list
    assistants: list[BaseAssistant]
    
    # Stateful routing context
    active_agent: BaseAssistant | None = None   # Currently assigned agent
    flow_lock: str | None = None                # e.g., "payment_confirmation"
    last_turn_at: datetime | None = None        # For session timeout detection
    context_window: list[dict] | None = None    # Compact rolling window (last 2-4 turns)

@dataclass
class RouteDecision:
    """Output of a routing decision."""
    assistant: BaseAssistant
    confidence: float | None = None
    reason: str | None = None
    signals: dict | None = None    # e.g., {"frustration": 0.8, "escalation_hint": True}

@runtime_checkable
class RoutingStrategy(Protocol):
    async def select(self, ctx: RoutingContext) -> RouteDecision:
        """Select the best assistant for this context."""
        ...
```

#### 2. Unified RouterAssistant

A single `RouterAssistant(BaseAssistant)` handles all dispatch responsibilities:

- **Store sharing:** Ensures all child assistants share `state_store` and `history_store`.
- **Event forwarding:** Decides whether to forward `message` events to children and how.
- **Streaming preservation:** Passes through `async for chunk` from child `new_message()` without buffering.
- **Command handling:** Implements `/set`, `/prompt`, `/reset`, etc. correctly with proper `await` and type handling.
- **Fallback on error/low confidence:** Configurable default assistant when strategy fails or returns low confidence.
- **Validation:** Asserts strategy returns valid `RouteDecision` with an assistant from the configured list.

#### 3. Strategy Implementations

Under this uniform contract, support multiple routing strategies:

| Strategy | Description |
|----------|-------------|
| `LogicRoutingStrategy` | Deterministic sync/async function. Backward-compatible wrapper for existing `LogicRouter` selector functions. |
| `DecisionModelRoutingStrategy` | Fast, non-generative typed decision models (e.g., TypeSafe AI's Jev via `choice` + `score`). Returns confidence threshold; falls back to default or human escalation on low confidence. |
| `LLMIntentRoutingStrategy` | Async-only, uses assistant descriptions, structured output. Replaces fragile `AgenticRouter` with proper async LLM calls and output normalization. |
| `StickyAgentStrategy` | Optional stateful strategy that keeps routing to the same assistant until explicit handoff. Cleanly implements PR #90's intent without breaking streaming. |
| `CascadeRoutingStrategy` | Ordered chain of strategies where each tier can return a decision or abstain to fall through to the next. See below. |

#### 4. Cascade of Strategies (`CascadeRoutingStrategy`)

Production routing rarely fits a single strategy. A `CascadeRoutingStrategy` chains multiple strategies in priority order, where each tier can either return a `RouteDecision` or abstain (`None`) to fall through to the next:

```python
@dataclass
class CascadeRoutingStrategy:
    """Ordered chain of strategies with fall-through semantics."""
    tiers: list[RoutingStrategy]
    
    async def select(self, ctx: RoutingContext) -> RouteDecision:
        for strategy in self.tiers:
            decision = await strategy.select(ctx)
            if decision is not None:
                return decision
        raise NoRouteError("All tiers abstained")
```

**Recommended Tier Order:**

| Tier | Strategy | Purpose |
|------|----------|---------|
| 1 | `LogicRoutingStrategy` | **Hard deterministic rules.** Auth/onboarding state gates, human takeover flag, locked transactional flow (e.g., mid-payment confirmation). These never abstain when their condition matches. |
| 2 | `DecisionModelRoutingStrategy` | **Fast stateful/sticky routing.** Uses typed decision models (e.g., TypeSafe Jev) with `choice` + `score`. Abstains on low confidence below `switch_threshold`. |
| 3 | Fallback | **Default behavior.** Stay on `active_agent`, invoke `LLMIntentRoutingStrategy`, or escalate to human on high frustration score. Always returns a decision. |

This cascade ensures:
- Deterministic overrides (human takeover, auth gates) always win.
- ML-based routing only fires when deterministic rules don't apply.
- A guaranteed fallback prevents routing failures.

#### 5. Context Window, Short-Turn Ambiguity & Hysteresis

##### The "200" Problem

Stateless single-message routing fails catastrophically on short, context-dependent replies. Consider:

1. **Agent A (Payments):** "How much do you want to pay?"
2. **User:** "200"

A stateless router seeing only `"200"` has no signal—it could be a payment amount, an error code, a balance inquiry, or nonsense. The current `AgenticRouter` passes only recent history text to the LLM, but:
- History alone doesn't encode which agent asked the question.
- The LLM may switch agents mid-transaction, losing the payment flow.
- Short replies like `"yes"`, `"no"`, `"ok"`, or `"that one"` are maximally ambiguous.

##### Solution: Enriched `RoutingContext`

Extend `RoutingContext` to carry stateful routing metadata:

```python
@dataclass
class RoutingContext:
    """Normalized input for routing decisions."""
    lead: ConversationLead
    text: str                      # Always a normalized string
    raw_message: Message | None    # Original Message reference
    state: dict
    history: list
    assistants: list[BaseAssistant]
    
    # Stateful routing context (new)
    active_agent: BaseAssistant | None = None   # Currently assigned agent
    flow_lock: str | None = None                # e.g., "payment_confirmation"
    last_turn_at: datetime | None = None        # For session timeout detection
    context_window: list[dict] | None = None    # Compact rolling window (see below)
```

The `RouterAssistant` persists `active_agent`, `flow_lock`, and `last_turn_at` in the session state store, and builds `context_window` from recent history before invoking the strategy.

##### Context Window Construction

Never pass the raw isolated message to routing. Instead, build a compact rolling context window:

```python
def build_context_window(history: list, state: dict, n_turns: int = 3) -> list[dict]:
    """Extract last N turns + active_agent + relevant state keys."""
    recent = history[-n_turns * 2:]  # 2 messages per turn (user + assistant)
    return [
        {"role": msg.role, "text": msg.content[:200], "agent": msg.metadata.get("agent")}
        for msg in recent
    ] + [{"active_agent": state.get("active_agent"), "flow_lock": state.get("flow_lock")}]
```

This window (2–4 turns) gives strategies enough context to understand `"200"` as a continuation of the payment flow, without the cost of passing full history.

##### Hysteresis / Stickiness

**Default behavior:** Stay on `active_agent`. Switching to another agent requires crossing a higher confidence threshold or an explicit handoff signal.

```python
@dataclass
class DecisionModelRoutingStrategy:
    """Fast typed decision model with hysteresis."""
    adapter: DecisionModelAdapter              # See Section 6 for adapter protocol
    switch_threshold: float = 0.80             # Must exceed this to switch agents
    continuation_threshold: float = 0.70       # BoolAnswer probability threshold
    frustration_threshold: float = 0.70        # ScoreAnswer level threshold
    
    async def select(self, ctx: RoutingContext) -> RouteDecision | None:
        # Build typed questions for batched call
        questions = {
            "is_continuation": BoolQuestion(),   # noul/predicate → BoolAnswer(probability)
            "target_agent": ChoiceQuestion(options=[a.name for a in ctx.assistants]),
            "frustration": ScoreQuestion(levels=5),  # → ScoreAnswer(value, level, probabilities)
        }
        
        try:
            result = await self.adapter.decide(
                state=DecisionState(context=ctx.context_window),
                questions=questions,
                timeout=0.5  # Fast timeout for routing decisions
            )
        except (DecisionTimeoutError, DecisionProviderError, DecisionAuthError):
            # On any error, abstain so cascade continues safely
            return None
        
        # Check for refusals/safety blocks → abstain
        if any(a.refused for a in result.answers.values() if hasattr(a, 'refused') and a.refused):
            return None
        
        # High frustration → escalate
        # ScoreAnswer returns level (0-4) and probabilities; compute weighted frustration
        frustration_answer = result.answers["frustration"]
        frustration_score = sum(
            p * (i / (len(frustration_answer.probabilities) - 1))
            for i, p in enumerate(frustration_answer.probabilities)
        )
        if frustration_score >= self.frustration_threshold:
            return RouteDecision(
                assistant=self.human_escalation_handler,
                confidence=frustration_score,  # Cel.ai computes confidence from raw probabilities
                reason="high_frustration",
                signals={"frustration": frustration_score}
            )
        
        # Continuation of current flow → stay on active_agent
        # BoolAnswer.probability is P(yes); compare against threshold, not raw bool
        continuation_answer = result.answers["is_continuation"]
        if continuation_answer.probability >= self.continuation_threshold and ctx.active_agent:
            return RouteDecision(
                assistant=ctx.active_agent,
                confidence=continuation_answer.probability,
                reason="continuation"
            )
        
        # Switch only if confidence exceeds threshold
        # ChoiceAnswer.probabilities is dict[option, probability]
        choice_answer = result.answers["target_agent"]
        best_option = max(choice_answer.probabilities, key=choice_answer.probabilities.get)
        best_prob = choice_answer.probabilities[best_option]
        
        if best_prob >= self.switch_threshold:
            target = self.find_assistant(best_option, ctx.assistants)
            return RouteDecision(
                assistant=target,
                confidence=best_prob,  # Cel.ai computes confidence from raw probabilities
                reason="intent_switch"
            )
        
        # Below threshold → abstain, let next tier decide
        return None
```

**Key invariant:** Staying on `active_agent` is cheap (no model call needed if `is_continuation` is obvious from state); switching requires positive evidence.

##### Smooth Handoffs (Without Breaking Streaming)

When Agent A hands off to Agent B mid-conversation:

1. **Shared history store:** Both agents read from the same `history_store`, so B sees what A discussed. No re-asking the user.

2. **Flow lock handling:** If A is in a locked transactional flow (e.g., `flow_lock="payment_confirmation"`):
   - **Option 1 (hold):** Tier 1 `LogicRoutingStrategy` blocks the switch until the flow completes or times out.
   - **Option 2 (park + handoff):** `RouterAssistant` parks A's flow state and passes a brief `handoff_context` to B:
     ```python
     handoff_context = {
         "from_agent": "PaymentAgent",
         "parked_flow": "payment_confirmation",
         "parked_state": {"amount": 200, "recipient": "Maria"},
         "reason": "user_requested_balance"
     }
     ```
   - B can reference this context or offer to resume A's flow later.

3. **Streaming preservation:** Unlike PR #90's `ConciergeRouter`, handoffs happen *between* messages, not mid-stream. The `RouterAssistant`:
   - Completes the current `async for chunk in ast.new_message()` stream.
   - Updates `active_agent` in state.
   - Routes the *next* message to B.
   - Never buffers or interrupts an in-flight response.

```python
class RouterAssistant(BaseAssistant):
    async def new_message(self, message: Message, local_state: dict = {}):
        ctx = await self._build_routing_context(message)
        decision = await self.strategy.select(ctx)
        
        # Update active_agent BEFORE dispatching (but after selection)
        if decision.assistant != ctx.active_agent:
            await self._handle_handoff(ctx.active_agent, decision.assistant, ctx)
        
        # Stream response from selected assistant WITHOUT buffering
        async for chunk in decision.assistant.new_message(message, local_state):
            yield chunk
        
        # Persist active_agent after successful response
        await self._state_store.set_key(
            message.lead.get_session_id(), 
            "active_agent", 
            decision.assistant.name
        )
```

#### 6. Supported Decision Models & `DecisionModelAdapter` Specification

##### Native Decision Model Providers

All providers below are **native typed decision APIs** returning calibrated probabilities in a single batched call—none are logprobs/structured-output wrappers.

| Provider | Models | Endpoint | Modes | Latency | Pricing | Auth | Notes |
|----------|--------|----------|-------|---------|---------|------|-------|
| **TypeSafe Jev** | `jev-1.14.0`, `jev-1.16.0` (LTSafe 24-mo) | `POST https://api.typesafe.ai/v1/systemone` or OpenRouter `/api/v1/decisions` | `choice`, `noul`, `score`, `box` | p50 ~69–86 ms | $0.042/M in (output free) | `TYPESAFE_API_KEY` / `OPENROUTER_API_KEY` | Pin versioned IDs for threshold stability; `httpx` or MIT `typesafe-sdk` |
| **Google Gemini Decisions** | `gemini-decision-2`, `gemini-decision-1` | `POST https://generativelanguage.googleapis.com/v1beta/decisions` | `noul`, `choice`, `score` | — | $0.10/M in + free tier | `x-goog-api-key` header; `GOOGLE_API_KEY` / `GEMINI_API_KEY` | Multimodal (text, image, audio, video, PDF); uses `input` not `state`; handle `prompt_feedback.block_reason` as abstention |
| **OpenAI Decisions** | `gpt-6-luna` (GA) | `POST /v1/decisions` | `predicate`, `choice`, `score`, `refusal` | — | $0.10/M in ($0.01/M cached) | `OPENAI_API_KEY` | SDK requires `openai>=3.26.0` (conflicts with `celai`'s `>=1.30.1`)—use `httpx`; `questions`/`answers` are lists indexed by `name`; handle `type: "refusal"` as abstention |
| **Perplexity Decider** | `pplx-decider-v1.3` (27B), `flash-v1.3` (4B) | `POST https://api.perplexity.ai/v1/decisions` | `noul`, `choice`, `score`, `locate` | — | $0.02/M (27B), $0.01/M (flash) | `PERPLEXITY_API_KEY` | System One format (share adapter code with Jev); **self-hosted** via SGLang (`perplexity-ai/pplx-decider-v1-27b` at `/v1/systemone`, no key) |

**OSS/local alternatives** (future custom adapters): `jaredpalmer/kev`, `feder-cr/jev`, `Knowledgator/GLiClass`.

##### `DecisionModelAdapter` Protocol

```python
from typing import Protocol, Mapping
from dataclasses import dataclass

@dataclass
class DecisionState:
    """Serializable context for the decision model."""
    context: list[dict] | str      # Context window or plain text

@dataclass
class BoolQuestion:
    """Maps to noul (Jev/Gemini/Perplexity) or predicate (OpenAI)."""
    pass

@dataclass  
class ChoiceQuestion:
    """Select one option from a list."""
    options: list[str]

@dataclass
class ScoreQuestion:
    """Return a level on an ordinal scale."""
    levels: int = 5                # e.g., 5 levels → 0-4

@dataclass
class BoolAnswer:
    probability: float             # P(yes) in [0, 1]
    refused: bool = False

@dataclass
class ChoiceAnswer:
    value: str                     # Selected option
    probabilities: dict[str, float]  # Per-option probabilities
    refused: bool = False

@dataclass
class ScoreAnswer:
    value: float                   # Weighted score (provider-specific)
    level: int                     # Discrete level (0 to levels-1)
    label: str | None              # Optional level label
    probabilities: list[float]     # Per-level probabilities
    refused: bool = False

@dataclass
class DecisionResult:
    answers: dict[str, BoolAnswer | ChoiceAnswer | ScoreAnswer]

Question = BoolQuestion | ChoiceQuestion | ScoreQuestion

class DecisionTimeoutError(Exception): pass
class DecisionAuthError(Exception): pass
class DecisionRateLimitError(Exception): pass
class DecisionProviderError(Exception): pass
class DecisionMalformedResponseError(Exception): pass

class DecisionModelAdapter(Protocol):
    async def decide(
        self,
        state: DecisionState,
        questions: Mapping[str, Question],
        *,
        timeout: float | None = None
    ) -> DecisionResult:
        """Batch multiple typed questions in one call. Raises typed errors."""
        ...
```

**Design rules:**
- **Compute `confidence` in Cel.ai:** Providers calculate their own `confidence` differently; use raw `probabilities` from answers to compute routing confidence uniformly.
- **Abstain on failure:** On any error, timeout, refusal, or safety block, `DecisionModelRoutingStrategy` returns `None` so the cascade continues safely—never drop the conversation.

#### 7. Migration Path

```python
# Before (LogicRouter)
router = LogicRouter(
    assistants=[ast1, ast2],
    assistant_selector_func=my_selector
)

# After (backward-compatible)
router = RouterAssistant(
    assistants=[ast1, ast2],
    strategy=LogicRoutingStrategy(my_selector)
)

# Or using the deprecated shim
router = LogicRouter(...)  # emits DeprecationWarning, internally uses RouterAssistant
```

## Consequences

### Benefits

1. **Separation of concerns:** Routing logic is isolated in strategy classes; dispatch logic lives in one place.
2. **Testability:** Strategies are pure functions/protocols; `RouterAssistant` can be tested with mock strategies.
3. **Extensibility:** New routing approaches (semantic, ML-based, hybrid) implement one method.
4. **Bug fixes:** Centralized command handling fixes `/set`, `/prompt` bugs once.
5. **Async correctness:** `LLMIntentRoutingStrategy` properly awaits LLM calls.
6. **Confidence and signals:** `RouteDecision` carries metadata for observability and fallback decisions.

### Costs

1. **Breaking change potential:** Direct users of `LogicRouter`/`AgenticRouter` internals may need updates.
2. **Migration effort:** Existing deployments using these routers need testing with the new architecture.
3. **Additional abstraction:** One more protocol to understand for contributors.

### Migration Plan

| Phase | Description |
|-------|-------------|
| 1 | Add `RoutingStrategy` protocol and `RouterAssistant` alongside existing routers |
| 2 | Implement `LogicRoutingStrategy` wrapper; deprecate `LogicRouter` with warning |
| 3 | Implement `LLMIntentRoutingStrategy`; deprecate `AgenticRouter` |
| 4 | Add unit tests for `RouterAssistant` + all strategies |
| 5 | Remove deprecated routers in `1.0` |

### Test Coverage Requirements

- Unit tests for `RouterAssistant`: command handling, fallback behavior, store sharing
- Unit tests for each strategy: selection logic, error handling, async guarantees
- Integration tests: end-to-end message flow through router to child assistant
- Async non-blocking verification: ensure LLM strategies don't block event loop

### Non-Goals

This ADR explicitly does **not** cover:

- **LLM framework migration:** Cel.ai's coupling to LangChain is a separate concern. This ADR works with the existing `langchain` dependency and does not force a migration.
- **Pluggable AgentEngine:** A future ADR will address the `MacawAssistant` / agent engine abstraction. This routing architecture complements but does not replace that work.
- **Semantic routing implementation:** While this architecture enables `SemanticRouter` via `RoutingStrategy`, the actual semantic/embedding-based implementation is deferred.

## References

### Cel.ai Codebase
- Current `LogicRouter`: `cel/assistants/router/logic_router.py`
- Current `AgenticRouter`: `cel/assistants/router/agentic_router.py`
- PR #90 (ConciergeRouter): https://github.com/cel-ai/celai/pull/90
- BaseAssistant: `cel/assistants/base_assistant.py`
- MessageGateway integration: `cel/gateway/message_gateway.py`

### Decision Model Provider Documentation
- TypeSafe Jev: https://docs.typesafe.ai/models.md
- OpenRouter Jev Guide: https://openrouter.ai/docs/guides/community/jev
- Google Gemini Decisions: https://ai.google.dev/gemini-api/docs/models/gemini-decision-2
- OpenAI Decisions API: https://openai.com/index/decisions-api/
- Perplexity Decider: https://docs.perplexity.ai/docs/decisions/decisions
