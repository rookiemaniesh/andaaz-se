"""Deployment settings shared by the constructs: stage sizing, Bedrock models, context values."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

from aws_cdk import Duration, Size
from constructs import Construct

REPO_ROOT = Path(__file__).resolve().parents[2]
RUNTIME_PY = REPO_ROOT / "andaaz" / "runtime.py"

# Regions the "us." cross-region inference profiles route to (aws bedrock get-inference-profile).
BEDROCK_ROUTED_REGIONS = ("us-east-1", "us-east-2", "us-west-2")
# Profiles the code may be switched to with ANDAAZ_MODEL_<ROLE> without a redeploy of IAM.
EXTRA_BEDROCK_PROFILES = ("us.anthropic.claude-sonnet-4-6",)


def default_models() -> list[str]:
    """Bedrock model/profile IDs from ``DEFAULT_MODELS`` in andaaz/runtime.py (single source of truth)."""
    tree = ast.parse(RUNTIME_PY.read_text())
    for node in tree.body:
        target = node.target if isinstance(node, ast.AnnAssign) else (
            node.targets[0] if isinstance(node, ast.Assign) else None)
        if isinstance(target, ast.Name) and target.id == "DEFAULT_MODELS":
            value = ast.literal_eval(node.value)
            return sorted(set(value.values()))
    raise RuntimeError("DEFAULT_MODELS not found in andaaz/runtime.py")


def bedrock_profiles() -> list[str]:
    return sorted(set(default_models()) | set(EXTRA_BEDROCK_PROFILES))


def bedrock_resource_arns(account: str, region: str) -> list[str]:
    """Inference-profile ARNs plus the foundation-model ARNs in every region they route to."""
    arns: list[str] = []
    for model_id in bedrock_profiles():
        geo, _, base = model_id.partition(".")
        if geo in {"us", "eu", "apac", "global"} and base:
            arns.append(f"arn:aws:bedrock:{region}:{account}:inference-profile/{model_id}")
            arns += [f"arn:aws:bedrock:{r}::foundation-model/{base}" for r in BEDROCK_ROUTED_REGIONS]
        else:  # plain on-demand model ID
            arns.append(f"arn:aws:bedrock:{region}::foundation-model/{model_id}")
    return sorted(set(arns))


@dataclass(frozen=True)
class StageSpec:
    """One Lambda function of the pipeline (all from the same image, CMD = handler)."""

    name: str
    handler: str
    memory_mb: int
    timeout: Duration
    ephemeral: Size
    bedrock: bool = False
    transcribe: bool = False


def _h(name: str) -> str:
    return f"andaaz.cloud.handlers.{name}"


STAGES: tuple[StageSpec, ...] = (
    StageSpec("ingest", _h("ingest"), 10240, Duration.minutes(15), Size.gibibytes(10)),
    StageSpec("transcribe", _h("transcribe"), 1024, Duration.minutes(15), Size.gibibytes(2), transcribe=True),
    StageSpec("frame_index", _h("frame_index"), 10240, Duration.minutes(15), Size.gibibytes(10)),
    StageSpec("discovery", _h("discovery"), 3008, Duration.minutes(15), Size.gibibytes(4), bedrock=True),
    StageSpec("extraction", _h("extraction"), 2048, Duration.minutes(15), Size.gibibytes(1), bedrock=True),
    StageSpec("requests", _h("requests"), 1024, Duration.minutes(5), Size.gibibytes(1)),
    StageSpec("inspection", _h("inspection"), 3008, Duration.minutes(10), Size.gibibytes(2), bedrock=True),
    StageSpec("verification", _h("verification"), 2048, Duration.minutes(15), Size.gibibytes(1), bedrock=True),
    StageSpec("resolution", _h("resolution"), 2048, Duration.minutes(15), Size.gibibytes(1), bedrock=True),
    StageSpec("finalize", _h("finalize"), 2048, Duration.minutes(15), Size.gibibytes(2), bedrock=True),
    StageSpec("mark_failed", _h("mark_failed"), 512, Duration.minutes(1), Size.mebibytes(512)),
)

INSPECTION_MAX_CONCURRENCY = 4  # account Lambda concurrency is 10


@dataclass(frozen=True)
class Settings:
    alert_email: str | None
    max_memory_mb: int
    web_dev_origins: list[str]
    demo_recording_id: str
    demo_run_id: str
    demo_title: str
    github_repo: str
    github_branch: str
    budget_usd: int
    max_inspection_requests: int

    @classmethod
    def from_context(cls, scope: Construct) -> Settings:
        def ctx(key: str, default: str = "") -> str:
            value = scope.node.try_get_context(key)
            return default if value is None else str(value)

        return cls(
            alert_email=ctx("alertEmail") or None,
            max_memory_mb=int(ctx("maxMemoryMb", "10240")),
            web_dev_origins=[o for o in ctx("webDevOrigins", "http://localhost:5173").split(",") if o],
            demo_recording_id=ctx("demoRecordingId"),
            demo_run_id=ctx("demoRunId"),
            demo_title=ctx("demoTitle"),
            github_repo=ctx("githubRepo", "rookiemaniesh/andaaz-se"),
            github_branch=ctx("githubBranch", "main"),
            budget_usd=int(ctx("budgetUsd", "50")),
            max_inspection_requests=int(ctx("maxInspectionRequests", "30")),
        )
