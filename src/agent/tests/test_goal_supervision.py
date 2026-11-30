import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from assistant_agent.config import AppConfig
from assistant_agent.goal_supervision import (
    GoalSupervisor, TaskEvidence, strict_object, validate_review,
)
from assistant_agent.goal_supervision_config import (
    GoalSupervisionError, configuration_errors, selected,
)
from assistant_agent.tool_result_cache import ToolResultCache
from assistant_agent.tools import ToolError, ToolRuntime


GOAL = {"objective": "Verify the monitor result", "criteria": [
    {"id": "c1", "description": "Verify the change flag and model count"},
]}


def response(value, finish_reason="stop"):
    return {"choices": [{"finish_reason": finish_reason,
                         "message": {"role": "assistant", "content": json.dumps(value)}}]}


def decision(status="met", kind="complete"):
    return {"decision": kind, "criteria": [
        {"id": "c1", "status": status, "evidence": "Recorded output contains the required fields"
         if status == "met" else "The remaining cached output has not been read"},
    ], "feedback": "" if kind == "complete" else "Read the remaining cached output; do not rerun the command"}


@pytest.fixture
def supervision():
    db = MagicMock()
    db.fetch_one.return_value = {"id": 1}
    db.fetch_all.return_value = []
    config = AppConfig({"agent": {"goal_supervision": {"scope": "all"}}})
    chat = MagicMock()
    supervisor = GoalSupervisor(db, config, "worker", chat, lambda: True)
    job = {"id": 1, "thread_id": "thread", "metadata": {"reply_request_id": 2}}
    with patch("assistant_agent.goal_supervision.supervisor_client", return_value=MagicMock()):
        yield supervisor, job, chat


@pytest.mark.parametrize("scope,expected", [
    ("off", [False, False, False]), ("all", [True, True, True]),
    ("reminders", [False, True, True]), ("scheduled_scripts", [False, False, True]),
    ("requests", [True, False, False]),
])
def test_scopes_distinguish_on_demand_reminders_and_scheduled_scripts(scope, expected):
    config = AppConfig({"agent": {"goal_supervision": {"scope": scope}}})
    jobs = [
        {"metadata": {"source_channel": "client"}},
        {"metadata": {"source_channel": "reminder"}},
        {"metadata": {"scheduled_script": {"version_id": 1}}},
    ]
    assert [selected(config, job) for job in jobs] == expected
    assert selected(config, {"thread_id": "reminder:4"}) == expected[1]
    assert selected(config, {"metadata": {"reminder_id": 4}}) == expected[1]


def test_invalid_policy_is_rejected_instead_of_silently_disabling_supervision():
    for values in ({"scope": False}, {"scope": []}, {"max_corrections": -1},
                   {"max_review_calls": 0}, {"max_tokens": True}, {"timeout_seconds": "no"}):
        assert configuration_errors(AppConfig({"agent": {"goal_supervision": values}}))
    assert not configuration_errors(AppConfig({}))


def test_goal_survives_resume_and_conversation_growth_but_updates_for_new_instructions(supervision):
    supervisor, job, chat = supervision
    chat.side_effect = [response(GOAL), response(GOAL)]
    source = {"request_id": 2, "current_request": "Run the monitor",
              "conversation_context": ["Earlier request"]}
    assert supervisor.prepare(job, source) == GOAL
    supervisor.correct(job, "Read the result")
    assert supervisor.prepare(job, {**source, "conversation_context": ["A completed command"]}) == GOAL
    assert chat.call_count == 1
    supervisor.prepare(job, {**source, "request_id": 3, "current_request": "Also verify the count"})
    assert chat.call_count == 2
    assert job["metadata"]["goal_supervision"]["corrections"] == 1


def test_goal_is_not_saved_if_request_context_or_ownership_changes(supervision):
    supervisor, job, chat = supervision
    chat.return_value = response(GOAL)
    supervisor.db.fetch_one.return_value = None
    with pytest.raises(GoalSupervisionError, match="context or ownership"):
        supervisor.prepare(job, {"current_request": "Run the monitor"})
    assert "goal_supervision" not in job["metadata"]


def test_review_reads_recorded_cached_output_in_pages_without_executing_again(supervision, tmp_path):
    supervisor, job, chat = supervision
    config = AppConfig({"agent": {"filesystem": {"shared_root": str(tmp_path), "require_mount": False}}})
    cache = ToolResultCache(config)
    original = {"stdout": json.dumps({"changed": False, "count": 400, "models": ["x" * 50000]}),
                "exit_code": 0}
    cached = cache.model_result(job["id"], "command_execute", original)
    supervisor.db.fetch_all.return_value = [
        {"sequence": 1, "event_type": "tool_result", "tool_name": "command_execute",
         "input_data": None, "output_data": cache.redact_result("command_execute", cached)},
    ]
    job["metadata"]["goal_supervision"] = {"goal": GOAL, "corrections": 0, "reviews": 0}
    runtime = ToolRuntime(supervisor.db, config, job)
    calls = []
    for offset in (0, 8192):
        calls.append({"choices": [{"finish_reason": "tool_calls", "message": {
            "role": "assistant", "tool_calls": [{"id": str(offset), "type": "function", "function": {
                "name": "read_task_evidence",
                "arguments": json.dumps({"kind": "file", "path": cached["cached_output_path"], "offset": offset}),
            }}],
        }}]})
    chat.side_effect = [*calls, response(decision())]
    assert supervisor.review(job, {"tool": "task_complete"}, runtime)["decision"] == "complete"
    assert chat.call_count == 3
    pages = [json.loads(call.args[1][-1]["content"]) for call in chat.call_args_list[1:]]
    assert pages[0]["bytes_read"] == 8192 and pages[0]["truncated"]
    assert pages[1]["offset"] == 8192 and pages[1]["bytes_read"] == 8192
    assert json.loads(Path(cached["cached_output_path"]).read_text())["result"] == original


def test_evidence_retrieval_cannot_read_unrecorded_files_or_events(supervision, tmp_path):
    supervisor, job, _ = supervision
    config = AppConfig({"agent": {"filesystem": {"shared_root": str(tmp_path), "require_mount": False}}})
    recorded = tmp_path / "recorded.txt"
    recorded.write_text("a" * 9000)
    supervisor.db.fetch_all.return_value = [
        {"sequence": 1, "event_type": "tool_result", "tool_name": "file_read",
         "input_data": None, "output_data": {"path": str(recorded), "content": "a" * 9000}},
    ]
    evidence = TaskEvidence(supervisor.db, job, ToolRuntime(supervisor.db, config, job))
    page = evidence.read({"kind": "event", "sequence": 1})
    following = evidence.read({"kind": "event", "sequence": 1, "offset": page["next_offset"]})
    assert page["truncated"] and following["offset"] == 8192
    assert evidence.read({"kind": "file", "path": "recorded.txt"})["content"] == "a" * 8192
    for args in ({"kind": "event", "sequence": 2},
                 {"kind": "file", "path": "unrecorded.txt"},
                 {"kind": "event", "sequence": 1, "offset": -1}):
        with pytest.raises(ToolError):
            evidence.read(args)


def test_review_call_and_correction_limits_never_become_success(supervision):
    supervisor, job, chat = supervision
    supervisor.config.values["agent"]["goal_supervision"].update(max_review_calls=1, max_corrections=1)
    job["metadata"]["goal_supervision"] = {"goal": GOAL, "corrections": 0, "reviews": 0}
    chat.return_value = {"choices": [{"finish_reason": "tool_calls", "message": {
        "role": "assistant", "tool_calls": [{"id": "call", "function": {
            "name": "read_task_evidence", "arguments": '{"kind":"event","sequence":1}',
        }}],
    }}]}
    with pytest.raises(GoalSupervisionError, match="call limit"):
        supervisor.review(job, {}, MagicMock())
    assert "last_review" not in job["metadata"]["goal_supervision"]
    supervisor.correct(job, "Read the result")
    with pytest.raises(GoalSupervisionError, match="correction limit"):
        supervisor.correct(job, "Read the result")
    assert job["metadata"]["goal_supervision"]["corrections"] == 1


def test_budget_and_context_limits_stop_before_inference(supervision):
    supervisor, job, chat = supervision
    supervisor.can_continue = lambda: False
    with pytest.raises(GoalSupervisionError, match="budget"):
        supervisor.prepare(job, {"current_request": "Run the monitor"})
    chat.assert_not_called()
    supervisor.can_continue = lambda: True
    with pytest.raises(GoalSupervisionError, match="context limit"):
        supervisor.prepare(job, {"current_request": "x" * 100000})
    chat.assert_not_called()


def test_budget_exhausted_by_supervision_stops_before_accepting_the_goal(supervision):
    supervisor, job, chat = supervision
    available = iter([True, False])
    supervisor.can_continue = lambda: next(available)
    chat.return_value = response(GOAL)
    with pytest.raises(GoalSupervisionError, match="during goal supervision"):
        supervisor.prepare(job, {"current_request": "Run the monitor"})
    chat.assert_called_once()
    assert "goal_supervision" not in job["metadata"]


@pytest.mark.parametrize("change", [
    {"criteria": []}, {"decision": "complete", "criteria": [
        {"id": "c1", "status": "unknown", "evidence": "Not read"}]},
    {"criteria": [{"id": "other", "status": "met", "evidence": "Claim"}]},
    {"decision": "continue", "feedback": ""},
])
def test_invalid_or_incomplete_assessments_cannot_approve(change):
    with pytest.raises(GoalSupervisionError):
        validate_review({**decision(), **change}, GOAL)
    with pytest.raises(ValueError, match="Duplicate"):
        strict_object('{"decision":"complete","decision":"continue"}')


@pytest.mark.parametrize("finish_reason", ["length", "tool_calls"])
def test_incomplete_provider_output_cannot_save_a_goal(supervision, finish_reason):
    supervisor, job, chat = supervision
    chat.return_value = response(GOAL, finish_reason=finish_reason)
    with pytest.raises(GoalSupervisionError, match="incomplete|did not finish"):
        supervisor.prepare(job, {"current_request": "Run the monitor"})
    assert "goal_supervision" not in job["metadata"]


def test_reviewer_cannot_invoke_a_mutating_task_tool(supervision):
    supervisor, job, chat = supervision
    job["metadata"]["goal_supervision"] = {"goal": GOAL, "corrections": 0, "reviews": 0}
    chat.return_value = {"choices": [{"finish_reason": "tool_calls", "message": {
        "role": "assistant", "tool_calls": [{"id": "call", "function": {
            "name": "command_execute", "arguments": '{"command":"example"}',
        }}],
    }}]}
    runtime = MagicMock()
    with pytest.raises(GoalSupervisionError, match="unavailable tool"):
        supervisor.review(job, {}, runtime)
    assert not runtime.mock_calls
    assert "last_review" not in job["metadata"]["goal_supervision"]
