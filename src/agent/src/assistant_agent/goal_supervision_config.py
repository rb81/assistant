"""Goal-supervision policy shared by workers and lightweight configuration clients."""

from typing import Any

from .config import AppConfig


SCOPES = {"off", "all", "reminders", "scheduled_scripts", "requests"}
LIMITS = {
    "max_corrections": (2, 0, 10),
    "max_review_calls": (8, 1, 32),
    "max_prompt_chars": (64000, 8192, 200000),
    "max_tokens": (2048, 256, 8192),
    "timeout_seconds": (60, 5, 300),
}


class GoalSupervisionError(RuntimeError):
    """The goal or completion review is not safe to accept."""


def configuration_errors(config: AppConfig) -> list[str]:
    errors = []
    scope = config.get("agent.goal_supervision.scope", "off")
    if not isinstance(scope, str) or scope not in SCOPES:
        errors.append("agent.goal_supervision.scope must be off, all, reminders, scheduled_scripts or requests")
    for key, (default, minimum, maximum) in LIMITS.items():
        value = config.get("agent.goal_supervision." + key, default)
        if (isinstance(value, bool) or not isinstance(value, (int, str))
                or not str(value).isdigit() or not minimum <= int(value) <= maximum):
            errors.append("agent.goal_supervision.%s must be an integer from %s to %s" %
                          (key, minimum, maximum))
    return errors


def selected(config: AppConfig, job: dict[str, Any]) -> bool:
    scope = config.get("agent.goal_supervision.scope", "off")
    if not isinstance(scope, str) or scope not in SCOPES:
        raise GoalSupervisionError("Invalid goal-supervision scope")
    metadata = job.get("metadata") or {}
    reminder = bool(metadata.get("reminder_id") or metadata.get("scheduled_script")
                    or metadata.get("source_channel") == "reminder"
                    or str(job.get("thread_id") or "").startswith("reminder:"))
    return (scope == "all" or (scope == "reminders" and reminder)
            or (scope == "scheduled_scripts" and bool(metadata.get("scheduled_script")))
            or (scope == "requests" and not reminder))
