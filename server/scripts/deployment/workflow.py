# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
"""Ordered deployment steps. This module knows nothing about Docker or the CLI."""
from dataclasses import dataclass
from enum import Enum
from typing import Callable
import subprocess


class Decision(Enum):
    APPLY = 'apply'
    SKIP = 'skip'
    DEFER = 'deferred until execution'


class Outcome(Enum):
    COMPLETED = 'completed'
    SKIPPED = 'skipped'
    DEFERRED = 'deferred'
    CANCELLED = 'cancelled'
    FAILED = 'failed'


@dataclass(frozen=True)
class Result:
    outcome: Outcome
    steps: tuple[tuple[str, Outcome], ...]

    @property
    def exit_code(self) -> int:
        return 1 if self.outcome is Outcome.FAILED else 0


def when(enabled: bool | None) -> Decision:
    """Pure skip/variant policy; None means prerequisite observations are absent."""
    if enabled is None:
        return Decision.DEFER
    return Decision.APPLY if enabled else Decision.SKIP


@dataclass(frozen=True)
class Step:
    key: str
    action: Callable[[], int | Outcome | None]
    decide: Callable[[], Decision] = lambda: Decision.APPLY
    mutates: bool = False
    remedy: str = 'Correct the reported problem and rerun the same command.'


class WorkflowError(RuntimeError):
    """A safe operation error annotated with the step that failed."""


def run(steps: list[Step], *, preview: bool = False) -> Result:
    """Run declared order; every rerun reobserves live state, never a saved cursor.

    Actions return None to continue or an exit code to terminate (including a
    declined confirmation). Preview never invokes a mutating action.
    """
    history = []
    for step in steps:
        try:
            decision = step.decide()
            if decision is Decision.SKIP:
                history.append((step.key, Outcome.SKIPPED))
                continue
            if decision is Decision.DEFER and not preview:
                raise WorkflowError('Required observations are unavailable; cannot safely execute this step.')
            if decision is Decision.DEFER or (preview and step.mutates):
                print(f'{step.key}: deferred until execution.', flush=True)
                history.append((step.key, Outcome.DEFERRED))
                continue
            result = step.action()
            outcome = result if isinstance(result, Outcome) else (Outcome.FAILED if result else Outcome.COMPLETED)
            history.append((step.key, outcome))
            if result is not None:
                return Result(outcome, tuple(history))
        except (OSError, ValueError, EOFError, RuntimeError, subprocess.SubprocessError) as error:
            # JSON decode errors can include input containing a pairing token.
            import json
            message = ('Cannot read the installation input. Check paths and file format.'
                       if isinstance(error, (OSError, json.JSONDecodeError)) else str(error))
            raise WorkflowError(f'{step.key}: {message}\n{step.remedy}') from None
    return Result(Outcome.COMPLETED, tuple(history))


class ConsoleUI:
    """Single input boundary, replaceable by a scripted UI in scenario tests."""

    def text(self, prompt: str) -> str:
        return input(prompt)
