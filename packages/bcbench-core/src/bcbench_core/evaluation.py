"""Harness-neutral contract for evaluating one task: prepare its workspace, run the agent, grade the outcome.

Applications implement ``Category`` once per kind of task; which categories exist, their datasets and their
result types are application policy and stay out of this package.
"""

import logging
from collections.abc import Callable
from typing import Protocol

from bcbench_core.agent.harness import AgentHarness, AgentRequest, AgentResult
from bcbench_core.exceptions import AgentError, AgentFailedError, AgentTimeoutError

__all__ = ["Category", "evaluate_task"]

logger = logging.getLogger(__name__)


class Category[C, R](Protocol):
    """Prepares a task for an agent and grades its work into a result of type ``R``.

    Categories hold only configuration; everything about one evaluation (the task, its workspace and so on) comes in
    its context of type ``C``. ``grade`` returns a result for every agent-attributable outcome and raises only for infrastructure or
    dataset errors, which must fail the evaluation.
    """

    def prepare_workspace(self, context: C) -> None:
        """Prepare what the agent sees, without building; used to only run the agent."""
        ...

    def prepare(self, context: C) -> None:
        """Prepare for a full evaluation, which may build; owns the ordering of all setup steps."""
        ...

    def grade(self, context: C, result: AgentResult) -> R: ...


def evaluate_task[C, A, R, N: str](
    category: Category[C, R],
    context: C,
    harness: AgentHarness[A, N],
    request: AgentRequest[A],
    *,
    on_timeout: Callable[[C, AgentResult], R],
    on_failure: Callable[[C, AgentResult, AgentFailedError], R],
) -> R:
    """Prepare the task in ``context``, run the agent on ``request`` and grade its work.

    An agent that failed on its own is not graded: it is scored from what was observed (never a response), by
    ``on_timeout`` if it timed out and by ``on_failure`` for any other ``AgentFailedError``. Any other ``AgentError``
    propagates: the attempt could not be evaluated.
    """
    category.prepare(context)

    try:
        result: AgentResult = harness.run(request)
    except AgentTimeoutError as e:
        _log_failure(e)
        return on_timeout(context, _observed(e))
    except AgentFailedError as e:
        _log_failure(e)
        return on_failure(context, _observed(e), e)
    except AgentError:
        logger.exception("Agent execution failed")
        raise

    _log_result(result)
    return category.grade(context, result)


def _observed(error: AgentFailedError) -> AgentResult:
    return AgentResult(metrics=error.metrics, experiment=error.config, transcript=error.transcript)


def _log_failure(error: AgentFailedError) -> None:
    _log_result(_observed(error))
    logger.info(f"Agent failed during execution, counting as failure: {error}")


def _log_result(result: AgentResult) -> None:
    logger.info(f"Agent metrics: {result.metrics}")
    logger.info(f"Experiment configuration: {result.experiment}")
