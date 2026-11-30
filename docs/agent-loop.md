# Agent Loop and Job Lifecycle

This page summarizes task-agent job execution, state transitions, and pause/resume
behavior.

## End-to-end chain

| Stage | Work and boundaries |
|---|---|
| Intake | Email, Telegram, authenticated Management API/client requests, or due reminders establish the requester and reply route. Authentication and permissions come from trusted channel state, not model claims. |
| Preprocessing | Extract and screen incoming content. The request router uses a separate model/reasoning policy, read-only searches and a deadline; failure uses logged deterministic routing. Routing happens before a task exists and is not included in its token ceiling. |
| Queue and claim | Persist the request/job, associate its workstream, then claim it under a worker lock. Retries retain the same job and lifetime counters. |
| Naming and context | Name tasks/conversations within their own output cap. Assemble current instructions, requester context, relevant memory, prior effects and checkpoints. Naming and task-triggered summarization usage is logged against the task. |
| Skills and inference | Start with core/discovery tools. Load relevant guidance/specifications, retain guidance across related calls, and expire idle guidance. Include tool schemas in the context safety limit; persist compaction instead of repeatedly summarizing the same history. |
| Tool execution | Check ownership/new requester context, parse calls, enforce approvals and execute sequentially. Large cacheable results become bounded previews and retrieval pointers; compact listing pages stay inline. Listing tasks/reminders does not authorize executing them. |
| Pause and recovery | Input, approval and asynchronous work checkpoint the conversation and loaded tools. Budget, repeated unchanged evidence, incomplete output or unsafe-to-retry model errors pause for review. Explicit transient HTTP failures may follow configured fallback/retry policy; uncertain transport failures do not. |
| Completion | Verify required outcomes and actual delivery. Route the user-visible answer once, then record the short internal completion summary and run enabled memory stewardship under its separate service policy. A failed or uncertain send is not successful completion. |

Reasoning does not grant permissions, replace verification, or make status
polling productive. See [model providers](model-providers.md#reasoning-and-output-capacity)
for route-specific controls and [model performance testing](model-performance-testing.md)
for isolated, paid comparisons.

## Execution limits and diagnostics

Model/tool-loop requests and reported token usage accumulate over the job's
retries and resumes. An admin override is a **new absolute lifetime ceiling**,
not a fresh allowance. Increase it beyond usage already incurred to permit work.
Checks run before inference and after each response, including empty responses,
before any returned tools execute. A response can exceed the remaining token
allowance because its input/output usage is known only after inference; this is
not a provider billing cap. Missing usage cannot be reconstructed reliably.
Pre-task routing, embeddings and post-task/background memory services are not
covered by that task-loop ceiling; their own service limits and provider spending
controls still matter.

The default task output allowance is 8192 tokens, shared by reasoning and visible
output. It is never automatically increased. Two consecutive empty or
length-limited responses pause for review by default. A third repeated unchanged
read/error warns; a fourth pauses, even if discovery calls intervene. Changing
arguments/results counts as progress; successful mutations and skill deferrals
are not classified as repeated reads.

Request/response logs expose requested, attempted and actual model, provider,
fallback use, reasoning policy/decision, output cap, finish reason, timing and
reported usage. Auxiliary task-model services have separate log events. Native
reasoning/signature state is retained for continuations and checkpoints, not
presented as the visible answer. Checkpoints remain sensitive conversation data.
Cache-file reads are capped at 8192 bytes and return an explicit next offset,
preventing one full-file read from restoring the original oversized result.
JSON-object command output also exposes bounded top-level scalar fields through
`stdout_json`; nested or large fields remain explicitly omitted with a cache
pointer. The summary is capped at 32 entries and 8192 serialized bytes;
`stdout_json_truncated` marks additional fields available in the cache.
Pagination is a retrieval mechanism, not an access failure. Retrieve
the remaining evidence instead of rerunning an executed command.
Budget stops checkpoint without launching another summarization or memory
consolidation request.

## Job Statuses

`jobs.status` can be:

- `queued`
- `running`
- `waiting`
- `completed`
- `failed`
- `needs_review`
- `cancelled`

## Claiming and Concurrency

Workers claim due queued jobs in active workstreams with PostgreSQL row locking
(`FOR UPDATE SKIP LOCKED`), ordered by priority and then creation time. Task-agent
excludes research-worker jobs. Claiming records the worker lock and increments
`attempts`.

This prevents simultaneous claims, not duplicate external effects across retries.
See [concurrent job processing](concurrent-job-processing.md).

## Task-Agent Execution (`TaskAgent.process_job`)

For each claimed job, task-agent:

1. Initializes the model client and tool runtime.
2. Builds context from the thread, pending instructions, reminder, memory recall,
   research status, prior side effects, processed artifacts, and related
   workstream or system-task activity.
3. Builds the prompt and enters the bounded model/tool loop.

Each iteration:

- verifies the worker still owns the job;
- injects new requester context when flagged, deferring stale tool calls;
- refreshes context and clears in-memory history if the memory revision changes;
- calls the model, logs usage, executes tool calls and persists results;
- stops on a terminal condition.

## Tool Loading Model

- Agent starts with available **core tools** (`task_complete`, `task_failed`,
  `request_input`, and `email_send`) plus `get_tool_specs`; `email_send` requires
  SMTP configuration.
- Other tools are lazy-loaded by calling `get_tool_specs` with tool names from the runtime catalog.
- Guardrail text is returned with loaded tool groups.

## Completion and Terminal Rules

`task_complete.summary` is one brief internal outcome sentence (roughly 20 words
or fewer), not a full reply or a message to the user. Plain assistant text and
internal reasoning are drafts, not delivered replies. Communicate the result once:

- If the result has not been delivered, include the actual answer in `response`.
  Automatically routed jobs deliver it through `ReplyRouter`; failed or uncertain
  delivery blocks completion.
- If a channel tool successfully delivered the complete result to the requester
  for the current request, use `already_delivered=true` and **omit `response`**.
  Do not regenerate the sent answer, send a completion receipt, or turn the
  internal summary into another user message. The runtime verifies delivery;
  attempted, failed, uncertain, and third-party sends do not qualify.
- If meaningful information remains after an earlier message, including a
  failure, limitation, or required next step, include that information in
  `response` with `deliver_update=true`. An earlier progress message is not the
  complete result. This flag cannot be combined with `already_delivered=true`.

A non-empty `response` is required unless `already_delivered=true` explicitly
acknowledges delivery and the runtime verifies it against the trusted requester.
For legacy jobs without a reply route, that is the external sender, or the
configured administrator for local jobs. Older
callers supplying a redundant response still benefit from automatic suppression.
Summary-only completion removes the need to generate a second full answer, but
the brief completion tool call and normal agent-loop input still consume tokens.
For legacy external-email jobs, a sent reply to the latest external sender must
already exist in `outbound_email_logs` (To or Cc); then completion needs only the
brief internal summary and `already_delivered=true`.

Automatically routed completion also checks for new requester context before
delivery and before the final status update. New context keeps the job active;
already completed side effects must not be repeated.

`request_input` asks for missing information; it is never an approval.
Requester questions always use the job's reply route, even when the requester is
the admin, and set `metadata.waiting_for_input=true`. An admin-directed question
also uses the requester route when the requester is the admin; otherwise, admin
questions and undeliverable requester questions go to the admin by Telegram
(reply or tap **Reply**) and/or email (reply to the question or use
`/admin instruct JOB_ID`), and set `metadata.waiting_for_admin=true`. The job
moves to `waiting`; an answer resumes it as a supervisor instruction without
changing permissions or limits. If no admin channel can deliver the question,
it moves to `needs_review`.

Pauses preserve working memory: the runtime checkpoints the conversation and
loaded tools (`metadata.resume_checkpoint_id`, `resume_tools`). On resume, new
replies and admin instructions are appended. Guidance received during execution
is injected at the next step. Prior-action context records questions, guidance,
commands and script approval requests.

Tools enforce approval gates. Call the gated tool
(`development_session_request`, `script_approval_request`, or
`reminder_create(execution="script")`) directly. For ungated irreversible
actions or actions affecting others, ask first if the request did not clearly
authorize them.

`task_failed` marks the job `failed` and notifies the admin; it does not requeue it.
Unhandled processing exceptions requeue while attempts remain, otherwise move
the job to `needs_review`. Rate-limit exceptions apply the configured
`agent.limits.rate_limit_backoff_seconds` delay before retry.

Security screening can also pause a tool call for admin approval in
`needs_review`. Approval permits retrying the identical call, not changed arguments.

Scripts have a separate permission workflow even when screening is disabled:
`script_approval_request` submits the finished version and required hosts together.
`network_access_request` is a compatibility entrypoint for combined approval, not
an independent grant for arbitrary later code.
Missing grants pause the job in `needs_review` with `metadata.permission_request`.
An authenticated decision records the grant or denial, optional feedback, and
queues the job without increasing its budgets. A generic resume is not a grant.
Once grants are consumed before dispatch; registered script dispatches are not
automatically retried after an uncertain result. See
[script permissions](sandbox.md#script-versions-and-run-permissions).

## Async Requests

For an async request such as `deep_research_request`, task-agent:

- moves the job to `waiting` and logs the transition;
- sends a status update through the reply route, or email when available;
- consolidates memory; and
- resumes the parent job when the linked work completes.

## Budget and Context Controls

- Iteration cap: `agent.limits.max_iterations_per_task`.
- Token cap: `agent.limits.max_tokens_per_task`, including nested `llm_service` usage.
- Near the cap, task-agent adds `request_limit_increase`.
- Prompt size is bounded by a character budget and conversation compaction.

If token/iteration limits are exceeded:

- checkpoint is created in `agent_checkpoints`,
- job moves to `needs_review`,
- admin is notified,
- Memory Steward consolidation runs.

## Checkpoint and Review Resume

When an admin requeues a job with `metadata.admin_review_override`, task-agent
loads the latest valid checkpointed message history, if one exists, and appends
an admin resume note with the override budget and instruction. Without a valid
checkpoint, it builds fresh context.

## Supervisor Behavior

`Supervisor` is rule-based. It reviews running and review jobs, skips `waiting`
jobs and research-worker jobs, and detects:

- stalled running jobs,
- over-duration running jobs,
- repeated unresolved tool failures,
- failure-like `needs_review` states.

Flagged running jobs move to `needs_review` and release their locks. Existing
failure-like review states receive deduplicated admin notifications; expected
input waits are excluded.

## Goal-based completion review

Optional goal supervision is separate from the rule-based health monitor and
development authorization. It reuses the development model/provider with its
own instructions and no fallback. [Configure the scope](configuration.md#goal-supervision)
for all task-worker jobs, reminder runs, scheduled scripts, or non-reminder jobs.
It is off by default.

A goal and verifiable criteria are persisted in `jobs.metadata.goal_supervision`
before the task loop. The goal survives compaction, retries, and resumes. New
requester instructions or administrator guidance update it without resetting
the correction counter. Completion review uses a task-activity manifest and
read-only, paginated retrieval of full recorded events or task-recorded files.
Cached-file reads retain their normal task-scope and filesystem checks.
Neither the task's summary nor omitted output establishes success.

Before automatic final delivery, `task_complete` is reviewed against every
criterion. A rejected attempt returns a `not_executed` tool result with missing
criteria and actionable feedback; the task keeps running. A proposed
`task_failed` is also reviewed so recoverable omissions do not become failures.
Existing approval, delivery, ownership, and new-context checks remain enforced.
The reviewer can only read recorded evidence. It cannot authorize actions,
increase budgets, or undo earlier sends.

Correction, review-call, prompt, output, and timeout limits bound supervision.
Reported model usage is logged as an auxiliary service and counts toward the
task's lifetime token ceiling. Incomplete or invalid decisions, uncertain model
failures, oversized context, exhausted allowances, and completion blockers pause
for review rather than approving the task. Goals, criterion assessments, and
evidence-read diagnostics are logged as `supervisor_note` events. Review does
not automatically replay scripts or messages.

## Heartbeat Behavior

`Heartbeat` is a rule-based monitor (no LLM calls) that:

- flags stale running jobs,
- notifies failed/review jobs (excluding expected wait states),
- flags stalled deep-research runs,
- runs periodic memory maintenance,
- records health checks in `manual_events`.

Memory maintenance reaps eligible low-importance stale memories on its configured
interval.
