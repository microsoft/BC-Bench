"""Evaluation module for running pipelines and creating results.

Transitional: the pipelines here are replaced by `bcbench.categories` and `bcbench_core.evaluation` as categories migrate.
"""

from bcbench.evaluate.base import EvaluationPipeline
from bcbench.evaluate.bugfix import BugFixPipeline
from bcbench.evaluate.codereview import CodeReviewPipeline
from bcbench.evaluate.dataquery import DataQueryPipeline
from bcbench.evaluate.ext_request_implement import ExtRequestImplementPipeline
from bcbench.evaluate.ext_request_triage import ExtRequestTriagePipeline
from bcbench.evaluate.testgeneration import TestGenerationPipeline

__all__ = [
    "BugFixPipeline",
    "CodeReviewPipeline",
    "DataQueryPipeline",
    "EvaluationPipeline",
    "ExtRequestImplementPipeline",
    "ExtRequestTriagePipeline",
    "TestGenerationPipeline",
]
