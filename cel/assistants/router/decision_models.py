"""Typed decision models (ADR-0001, section 6).

A decision model answers typed questions about a state with calibrated
probabilities, in one batched call. ``DecisionModelAdapter`` is the provider
boundary; ``DecisionModelRoutingStrategy`` only sees these types.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Optional, Protocol, Union, runtime_checkable


@dataclass
class DecisionState:
    """Serializable context for the decision model."""
    context: Union[list, str, dict]


@dataclass
class BoolQuestion:
    """Yes/no question. Maps to ``noul`` (Jev, Gemini, Perplexity) or ``predicate`` (OpenAI)."""
    instructions: str = ""


@dataclass
class ChoiceQuestion:
    """Select one option from a list."""
    options: list
    instructions: str = ""
    descriptions: Optional[dict] = None


@dataclass
class ScoreQuestion:
    """Return a level on an ordinal scale."""
    levels: int = 5
    instructions: str = ""
    labels: Optional[list] = None

    def __post_init__(self):
        if self.levels < 2:
            raise ValueError("ScoreQuestion needs at least two levels")
        if self.labels is not None and len(self.labels) != self.levels:
            raise ValueError("ScoreQuestion.labels must have one label per level")


@dataclass
class BoolAnswer:
    probability: float
    refused: bool = False


@dataclass
class ChoiceAnswer:
    value: Optional[str]
    probabilities: dict
    refused: bool = False


@dataclass
class ScoreAnswer:
    value: float
    level: int
    label: Optional[str]
    probabilities: list
    refused: bool = False


Answer = Union[BoolAnswer, ChoiceAnswer, ScoreAnswer]
Question = Union[BoolQuestion, ChoiceQuestion, ScoreQuestion]


@dataclass
class DecisionResult:
    answers: dict = field(default_factory=dict)
    model: Optional[str] = None


class DecisionModelError(Exception):
    """Base class of the typed errors a ``DecisionModelAdapter`` raises."""


class DecisionTimeoutError(DecisionModelError):
    pass


class DecisionAuthError(DecisionModelError):
    pass


class DecisionRateLimitError(DecisionModelError):
    pass


class DecisionProviderError(DecisionModelError):
    pass


class DecisionMalformedResponseError(DecisionModelError):
    pass


@runtime_checkable
class DecisionModelAdapter(Protocol):
    async def decide(self,
                     state: DecisionState,
                     questions: Mapping[str, Question],
                     *,
                     timeout: Optional[float] = None) -> DecisionResult:
        """Batch multiple typed questions in one call. Raises ``DecisionModelError`` subclasses."""
        ...
