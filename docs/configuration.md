# Configuration

## Setup

Follow [Running Assistant](running-assistant.md) to install and open setup.
The setup forms write configuration only after **Review & save** and
confirmation.
Saving settings and applying them to running services are separate steps.

In the terminal, use **Settings > Safety & Approvals > Approvals** for
approval delivery and the administrator email address. Use **Settings >
Models & Voice** for the short-task model used for titles and email summaries.

Open a section directly when needed:

```bash
./run.sh --section email
./run.sh --section calendar
./run.sh --section telegram
./run.sh secrets status
./run.sh secrets update AGENT_LLM_OPENROUTER_API_KEY
```

Use the forms for managed settings and credentials. Do not edit tracked defaults
to configure an installation.

## Local and tracked files

| Path | Purpose |
|---|---|
| `src/config/agent.yaml` | Tracked application defaults, included in each image |
| `src/config/AGENT.md.example` | Example agent instructions |
| `data/.env` | Ignored deployment settings and Compose bootstrap, including the absolute `COMPOSE_FILE` |
| `data/overrides.env` | Optional ignored expert application overrides |
| `data/.secrets/` | Protected, ignored credential files and setup metadata |
| `data/.compose-secrets.yaml` | Setup-generated Compose secret mounts |
| `data/config/AGENT.md` | Local runtime instructions |
| `data/.setup.lock`, `data/backups/` | Setup locking and local backups |

Other runtime state, including PostgreSQL and the shared workspace, lives
under `data/`. Do not commit that directory. Defaults are read
from the shipped `src/config/agent.yaml`; there is no runtime copy. Review and
save the example instructions in Settings, or create a nonempty
`data/config/AGENT.md` before starting task agents.

Start or rebuild the stack from the installation root:

```bash
docker compose --env-file data/.env up -d --build
```

## Overrides

Put supported non-secret expert settings in `data/overrides.env`, one
`NAME=value` per line. Compose loads this file after `data/.env` into application
containers, but explicit Compose `environment:` entries take precedence. This
file is not used for Compose interpolation: settings such as
`TASK_AGENT_WORKERS` belong in `data/.env`.

Setup rejects unknown names, invalid types, credentials, and deployment-only
keys in application overrides. Managed forms also write to `overrides.env`;
the file is not limited to settings absent from the UI.
Never put credentials in either environment file; use the
`secrets` commands. Defaults and supported override rules are documented in
[configuration files and overrides](env-overrides.md). Recreate affected
services after changing runtime configuration.

## Credentials and safety

Setup stores credentials in protected, gitignored files and grants only
authorized services read-only mounts. Alternatively, select the dedicated
unencrypted Docker credential volume in **Settings > Server > Storage & recovery**.
Back up that volume separately and retain `data/.secrets/state.json`.
Compose secret mounts do not encrypt credentials; protect the host, Docker
daemon, disks, and backups. Never put credentials in the shared workspace,
tracked files, shell arguments, or logs. See [Docker secrets](security.md#docker-secrets).

Use a dedicated assistant mailbox. Set sender and recipient restrictions before
enabling email intake or outbound email. See
[email administration](email-administration.md) and [security](security.md).

## Goal supervision

Open **Goal supervision** from the model/workflow settings pages in the terminal
or macOS app. Choose the shared model in **Development & goal supervisor** in the
model overview. Goal review uses separate instructions from development
authorization and cannot grant permissions.

| Scope | Tasks reviewed |
|---|---|
| Off (`off`, default) | None |
| All tasks (`all`) | All task-worker jobs |
| All reminder runs (`reminders`) | Scheduled reminder jobs, including scripts |
| Scheduled script runs (`scheduled_scripts`) | Only reminder jobs with an approved script binding |
| On-demand tasks (`requests`) | Task-worker jobs that are not reminder runs |

The supervisor sets and persists a goal before task execution, then reviews
`task_complete` and proposed `task_failed` calls against recorded evidence.
Recoverable omissions return feedback to the task assistant. Unfinished reviews,
blocked completion attempts, and exhausted correction allowances pause for human
review. Automatically routed final replies are sent only after completion review
passes. Earlier channel sends cannot be undone; existing delivery verification
and deduplication remain in place. Research
workers are not reviewed independently; their parent task's completion is reviewed.

Advanced controls default to two correction turns across the job's retries,
eight model calls per review, a 64,000-character context limit, 2,048 output
tokens per request, and a 60-second request timeout. Goal updates do not reset
the correction allowance. Increase **Maximum goal corrections** to permit more
corrections after a limit pause. All reported goal-supervisor usage counts toward
the task's existing lifetime token ceiling. Model review adds cost and latency
and is not a guarantee of correctness.

Review, save, and apply settings to activate changes. Expert overrides use
`AGENT_GOAL_SUPERVISION_SCOPE`, `AGENT_GOAL_SUPERVISION_MAX_CORRECTIONS`,
`AGENT_GOAL_SUPERVISION_MAX_REVIEW_CALLS`, `AGENT_GOAL_SUPERVISION_MAX_PROMPT_CHARS`,
`AGENT_GOAL_SUPERVISION_MAX_TOKENS`, and `AGENT_GOAL_SUPERVISION_TIMEOUT_SECONDS`.
See [the agent lifecycle](agent-loop.md#goal-based-completion-review) for recovery
and evidence boundaries.

## Integrations

- [Calendar and Zoom](calendar-providers.md)
- [Dropbox](dropbox.md)
- [Telegram and voice](telegram-and-voice.md)
- [Memory and embeddings](memory-system.md)
- [OpenRouter](openrouter.md)
- [Native model providers](model-providers.md)

Older schema/layout installations may need the separate
[layout transition release](https://github.com/rb81/assistant/releases/tag/layout-transition)
before current deployment migrations can run.
