import os
from pathlib import Path
from typing import Any

from .config import AppConfig, agent_email, database_url
from .time_utils import default_timezone
from .secret_store import read_secret
from .llm_providers import parse_model_reference, provider_credential_name, provider_is_disabled, route_fallbacks, route_provider
from .openrouter_policy import require_zdr_eligibility


EXAMPLE_VALUES = {
    "",
    "change-me",
    "REPLACE-WITH-A-STRONG-PASSWORD",
    "imap.example.com",
    "smtp.example.com",
    "user@example.com",
    "agent@example.com",
    "admin@example.com",
}

# Passwords that are known-weak placeholders and should trigger a warning.
# This list is checked at startup; the application still starts but logs an error.
WEAK_PASSWORDS = {
    "change-me",
    "REPLACE-WITH-A-STRONG-PASSWORD",
    "password",
    "postgres",
    "assistant",
    "secret",
    "changeme",
}


def postgres_password_is_weak() -> bool:
    """Return True if AGENT_DATABASE_PASSWORD is unset or matches a known weak/placeholder value."""
    password = read_secret("AGENT_DATABASE_PASSWORD", "") or ""
    return not password.strip() or password.strip() in WEAK_PASSWORDS


def is_set(value: Any) -> bool:
    if value is None:
        return False
    text = str(value).strip()
    return bool(text) and text not in EXAMPLE_VALUES


def has_model_api_key(config: AppConfig) -> bool:
    try:
        provider = route_provider(config, "task")
        return is_set(read_secret(provider_credential_name(provider, read_secret)))
    except ValueError:
        return False


def uses_openrouter(config: AppConfig) -> bool:
    try:
        return route_provider(config, "task") == "openrouter"
    except ValueError:
        return False


def openrouter_configured(config: AppConfig) -> bool:
    return uses_openrouter(config) and is_set(read_secret("AGENT_LLM_OPENROUTER_API_KEY"))


def smtp_configured(config: AppConfig) -> bool:
    host = config.get("agent.email.smtp_host")
    from_address = config.get("agent.email.smtp_from") or config.get("agent.email.smtp_username") or agent_email(config)
    return is_set(host) and is_set(from_address)


def admin_configured(config: AppConfig) -> bool:
    return is_set(config.get("agent.admin.email"))


def imap_configured(config: AppConfig) -> bool:
    return all(
        is_set(config.get(path))
        for path in (
            "agent.email.imap_host",
            "agent.email.imap_username",
            "agent.email.imap_password",
        )
    )


def shared_root_status(config: AppConfig) -> dict[str, Any]:
    configured = config.get("agent.filesystem.shared_root")
    if not is_set(configured):
        return {"configured": False, "available": False, "path": configured, "reason": "not configured"}
    path = Path(str(configured))
    if not path.exists():
        return {"configured": True, "available": False, "path": str(path), "reason": "path does not exist"}
    if not path.is_dir():
        return {"configured": True, "available": False, "path": str(path), "reason": "path is not a directory"}
    if config.get_bool("agent.filesystem.require_mount", True) and not os.path.ismount(path):
        return {"configured": True, "available": False, "path": str(path), "reason": "path is not mounted"}
    return {"configured": True, "available": True, "path": str(path), "reason": None}


def sandbox_configured(config: AppConfig) -> bool:
    return config.get_bool("agent.sandbox.enabled", True) and is_set(config.get("agent.sandbox.base_url"))


def search_configured(config: AppConfig) -> bool:
    return bool(search_providers(config))


def search_providers(config: AppConfig) -> tuple[str, ...]:
    if not config.get_bool("agent.search.enabled", True):
        return ()
    primary = config.get("agent.search.primary_provider", "openrouter")
    if primary not in ("openrouter", "exa"):
        return ()
    available = []
    if config.get_bool("agent.search.exa_enabled", False):
        available.append("exa")
    if config.get_bool("agent.search.openrouter_enabled", True) and not provider_is_disabled(config, "openrouter"):
        try:
            has_key = is_set(read_secret("AGENT_LLM_OPENROUTER_API_KEY"))
        except RuntimeError:
            has_key = False
        if has_key:
            available.append("openrouter")
    return tuple(sorted(available, key=lambda provider: provider != primary))


def fusion_configured(config: AppConfig) -> bool:
    if not config.get_bool("agent.fusion.enabled", True):
        return False
    try:
        return (
            route_provider(config, "task") == "openrouter"
            and not provider_is_disabled(config, "openrouter")
            and is_set(read_secret("AGENT_LLM_OPENROUTER_API_KEY"))
        )
    except ValueError:
        return False


def calendar_configured(config: AppConfig) -> bool:
    if not config.get_bool("agent.calendar.enabled", False):
        return False
    return any(
        is_set(read_secret(f"AGENT_CALENDAR_{provider}_CLIENT_ID"))
        for provider in ("GOOGLE", "OUTLOOK", "ZOHO")
    )


def validate_role_config(role: str, config: AppConfig) -> list[str]:
    errors: list[str] = []
    from .time_utils import default_timezone

    try:
        default_timezone(config)
    except ValueError as exc:
        errors.append(str(exc))
    try:
        database_url(config)
    except RuntimeError as exc:
        errors.append(str(exc))

    if role in ("downloader", "all") and not imap_configured(config):
        errors.append("IMAP is required for downloader: set AGENT_EMAIL_IMAP_HOST, AGENT_EMAIL_IMAP_USERNAME, and AGENT_EMAIL_IMAP_PASSWORD")
    if role == "all" and config.get_bool("agent.telegram.enabled", False):
        errors.append("Telegram requires independent telegram-receiver and request-preprocessor roles; use managed Compose rather than sequential AGENT_ROLE=all")

    if role in ("telegram-receiver", "request-preprocessor"):
        from .telegram import telegram_configured, telegram_identities, TelegramError
        if not telegram_configured(config):
            errors.append("Telegram receiver requires enablement, bot token and allowed numeric user IDs")
        if any(not value.isdigit() for value in config.get_list("agent.telegram.allowed_user_ids")):
            errors.append("Telegram allowed user IDs must be positive numeric IDs")
        try:
            identities = telegram_identities(config)
            if any(str(value) not in config.get_list("agent.telegram.allowed_user_ids") for value in identities.values()):
                errors.append("Telegram identity mappings must refer to allowed user IDs")
        except TelegramError as exc:
            errors.append(str(exc))
    if role in ("request-preprocessor", "downloader") and config.get_bool("agent.transcription.enabled", False):
        if len(str(config.get("agent.transcription.api_token") or "")) < 32:
            errors.append("Transcription requires AGENT_TRANSCRIPTION_API_TOKEN of at least 32 characters")
        if config.get("agent.transcription.language", "auto") not in {"auto", "en", "ar"}:
            errors.append("Transcription language must be auto, en or ar")

    if role in ("downloader", "task-agent", "all"):
        if config.get_bool("agent.security.decision_model.enabled", False):
            from .security_screening import DecisionClient, DecisionError
            try:
                DecisionClient(config)
            except DecisionError as exc:
                errors.append("Security decision model: %s" % exc)

    if role in ("task-agent", "all"):
        from .goal_supervision_config import configuration_errors as goal_configuration_errors
        errors.extend(goal_configuration_errors(config))
        from .development_supervisor import configuration_errors
        errors.extend(configuration_errors(config))
        try:
            development_provider = route_provider(config, "development")
            credential_name = provider_credential_name(development_provider, read_secret)
            if not is_set(read_secret(credential_name)):
                errors.append("Development supervisor requires %s for the selected %s provider" %
                              (credential_name, development_provider))
        except ValueError as exc:
            errors.append("Development supervisor: %s" % exc)

    deep_research_role_enabled = role in ("deep-research-agent", "deep-research-cron", "all") and config.get_bool("agent.deep_research.enabled", True)
    heartbeat_role_enabled = role in ("heartbeat", "heartbeat-cron") and config.get_bool("agent.heartbeat.enabled", True)
    model_required = role in ("task-agent", "all") or deep_research_role_enabled or heartbeat_role_enabled
    if model_required:
        routes = [("task", "agent.llm.model")]
        if deep_research_role_enabled:
            routes.append(("research", "agent.deep_research.model"))
        for route, path in routes:
            try:
                provider = route_provider(config, route)
                credential_name = provider_credential_name(provider, read_secret)
                if not is_set(read_secret(credential_name)):
                    errors.append("%s requires %s for the selected %s provider" % (role, credential_name, provider))
                model = config.get(path)
                if not is_set(model):
                    errors.append("%s requires %s" % (role, path))
                elif config.get_bool("agent.llm.zdr_only", False):
                    require_zdr_eligibility(config, provider, str(model))
                if config.get_bool("agent.llm.zdr_only", False):
                    for fallback in route_fallbacks(config, route, provider):
                        fallback_provider, fallback_model = parse_model_reference(fallback)
                        require_zdr_eligibility(config, fallback_provider, fallback_model)
            except ValueError as exc:
                errors.append(str(exc))

    if role in ("task-agent", "all") and config.get_bool("agent.search.enabled", True) and not search_configured(config):
        errors.append("Web search is enabled but no search provider is available")
    if role in ("task-agent", "deep-research-agent", "deep-research-cron", "heartbeat", "heartbeat-cron", "all"):
        from .web_pages import configuration_errors as web_fetch_configuration_errors
        errors.extend(web_fetch_configuration_errors(config))

    if role in ("workspace-indexer", "workspace-index-cron") and not shared_root_status(config)["available"]:
        errors.append("workspace indexer requires an available shared workspace root")

    if role in ("task-agent", "all") and config.get_bool("agent.fusion.enabled", True):
        try:
            fusion_uses_openrouter = route_provider(config, "task") == "openrouter"
        except ValueError:
            fusion_uses_openrouter = False
        if (fusion_uses_openrouter and
                (provider_is_disabled(config, "openrouter")
                 or not is_set(read_secret("AGENT_LLM_OPENROUTER_API_KEY")))):
            errors.append("OpenRouter fusion is enabled but OpenRouter is not configured")

    # Note: AGENT_ADMIN_EMAIL and SMTP are recommended for task-agent but not required.
    # The agent can function via the workspace/dashboard without email.
    # Runtime methods handle missing email config gracefully by logging notes instead of crashing.

    if role in ("deep-research-agent", "deep-research-cron", "all") and config.get_bool("agent.deep_research.enabled", True):
        if not search_configured(config):
            errors.append("deep research requires web search with at least one available provider")
        if not smtp_configured(config):
            errors.append("deep research requires SMTP config so it can request human guidance by email")
        if not admin_configured(config):
            errors.append("deep research requires AGENT_ADMIN_EMAIL as a fallback guidance recipient")

    heartbeat_digest_enabled = config.get_int("agent.heartbeat.admin_digest_interval_hours", 0) > 0
    if role in ("heartbeat", "heartbeat-cron", "all") and config.get_bool("agent.heartbeat.enabled", True) and heartbeat_digest_enabled:
        if not admin_configured(config):
            errors.append("heartbeat requires AGENT_ADMIN_EMAIL so it can send queue-health digests")
        if not smtp_configured(config):
            errors.append("heartbeat requires SMTP config so it can send queue-health digests")

    return errors


def tool_status(config: AppConfig) -> dict[str, Any]:
    shared = shared_root_status(config)
    return {
        "terminal_tools": ["task_complete", "task_failed", "request_input"],
        "email_tools": {
            "available": True,
            "tools": ["email_search", "email_read"] + (["email_send"] if smtp_configured(config) else []),
            "smtp_configured": smtp_configured(config),
        },
        "memory_tools": {
            "available": config.get_bool("agent.memory.steward.enabled", True),
            "managed_by": "memory_steward",
            "model": config.get("agent.memory.steward.model", "openai/gpt-4.1-mini"),
            "mode": config.get("agent.memory.steward.mode", "best_effort"),
            "main_agent_tools_exposed": False,
            "steward_tools": [
                "memory_keyword_search",
                "memory_semantic_search",
                "memory_get",
                "memory_create",
                "memory_update",
                "memory_delete",
            ],
            "embeddings": {
                "available": config.get_bool("agent.embeddings.enabled", True),
                "base_url": config.get("agent.embeddings.base_url", "http://ollama:11434"),
                "model": config.get("agent.embeddings.model", "embeddinggemma"),
            },
        },

        "reminder_tools": {
            "available": True,
            "tools": ["reminder_create", "reminder_list", "reminder_update", "reminder_cancel"],
            "default_timezone": default_timezone(config)[1],
        },
        "calendar_tools": {
            "available": calendar_configured(config),
            "tools": [
                "calendar_sync",
                "calendar_list_busy",
                "calendar_list_events",
                "calendar_list_calendars",
                "calendar_create_event",
                "calendar_update_event",
                "calendar_delete_event",
            ]
            if calendar_configured(config)
            else [],
            "providers": [
                p
                for p, var in (
                    ("google", "AGENT_CALENDAR_GOOGLE_CLIENT_ID"),
                    ("outlook", "AGENT_CALENDAR_OUTLOOK_CLIENT_ID"),
                    ("zoho", "AGENT_CALENDAR_ZOHO_CLIENT_ID"),
                )
                if is_set(read_secret(var))
            ],
            "default_provider": os.getenv("AGENT_CALENDAR_DEFAULT_PROVIDER") or config.get("agent.calendar.default_provider"),
            "default_alert_minutes": config.get_int("agent.calendar.default_alert_minutes", 30),
            "policy": {
                "allow_read_event_details": config.get_bool("agent.calendar.policy.allow_read_event_details", False),
                "writes_managed_only": True,
            },
        },

        "deep_research_tools": {
            "available": config.get_bool("agent.deep_research.enabled", True) and search_configured(config),
            "tools": ["deep_research_request", "deep_research_status", "web_search"]
            if config.get_bool("agent.deep_research.enabled", True) and search_configured(config)
            else [],
            "max_tool_calls": config.get_int("agent.deep_research.max_tool_calls", 40),
            "max_iterations": config.get_int("agent.deep_research.max_iterations", 30),
            "search_available": search_configured(config),
        },
        "file_tools": {
            "available": shared["available"],
            "shared_root": shared,
            "tools": [
                "file_list",
                "file_read",
                "file_write",
                "file_append",
                "file_move",
                "file_copy",
                "file_convert",
                "file_delete",
                "file_search",
                "file_semantic_search",
            ]
            if shared["available"]
            else [],
            "workspace_index": {
                "enabled": config.get_bool("agent.workspace.index.enabled", True),
                "document_text_extraction": True,
                "convertible_document_extensions": config.get_list("agent.workspace.convertible_document_extensions"),
            },
            "conversion": {
                "pandoc_path": config.get("agent.conversion.pandoc_path", "pandoc"),
                "pdf_engine": config.get("agent.conversion.pdf_engine", "weasyprint"),
                "timeout_seconds": config.get_int("agent.conversion.timeout_seconds", 120),
            },
        },
        "tool_result_cache": {
            "enabled": config.get_bool("agent.tool_result_cache.enabled", True),
            "root": config.get("agent.tool_result_cache.root", ".assistant/cache/tool-results"),
            "min_bytes": config.get_int("agent.tool_result_cache.min_bytes", 4096),
            "retention_days": config.get_int("agent.tool_result_cache.retention_days", 7),
        },
        "artifact_processing": {
            "available": config.get_bool("agent.artifacts.enabled", True),
            "raw_root": config.get("agent.artifacts.raw_root", "/data/private/artifacts"),
            "processed_root": config.get("agent.artifacts.processed_root", "processed"),
            "max_attachment_bytes": config.get_int("agent.artifacts.max_attachment_bytes", 25 * 1024 * 1024),
            "clamav": {
                "enabled": config.get_bool("agent.artifacts.clamav.enabled", True),
                "required": config.get_bool("agent.artifacts.clamav.required", True),
                "host": config.get("agent.artifacts.clamav.host", "clamav"),
                "port": config.get_int("agent.artifacts.clamav.port", 3310),
            },
        },
        "command_tools": {
            "available": sandbox_configured(config),
            "base_url": config.get("agent.sandbox.base_url"),
            "tools": ["command_execute"] if sandbox_configured(config) else [],
        },
        "search_tools": {
            "available": search_configured(config),
            "provider": next(iter(search_providers(config)), None),
            "providers": list(search_providers(config)),
            "tools": ["web_search"] if search_configured(config) else [],
        },
        "fusion_tools": {
            "available": fusion_configured(config),
            "provider": "openrouter:fusion",
            "tools": ["openrouter:fusion"] if fusion_configured(config) else [],
        },
        "admin": {
            "available": admin_configured(config),
            "email": config.get("agent.admin.email"),
        },
        "org": {
            "security_email": config.get("agent.org.security_email"),
            "internal_email_domains": config.get_list("agent.org.internal_email_domains"),
        },
        "llm": {
            "available": has_model_api_key(config),
            "model": config.get("agent.llm.model"),
            "base_url": config.get("agent.llm.base_url"),
            "uses_openrouter": uses_openrouter(config),
        },
        "limits": {
            "max_iterations_per_task": config.get_int("agent.limits.max_iterations_per_task", 50),
            "max_tokens_per_task": config.get_int("agent.limits.max_tokens_per_task", 1000000),
            "max_tokens_per_call": config.get_int("agent.llm.max_tokens_per_call", 8192),
        },
    }
