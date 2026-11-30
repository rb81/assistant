import json
import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.modules.setdefault("yaml", types.SimpleNamespace(safe_load=lambda handle: {}))
psycopg_module = types.ModuleType("psycopg")
psycopg_module.connect = lambda *args, **kwargs: None
psycopg_module.Connection = object
sys.modules.setdefault("psycopg", psycopg_module)
rows_module = types.ModuleType("psycopg.rows")
rows_module.dict_row = object()
sys.modules.setdefault("psycopg.rows", rows_module)
json_module = types.ModuleType("psycopg.types.json")
json_module.Jsonb = lambda value: value
sys.modules.setdefault("psycopg.types", types.ModuleType("psycopg.types"))
sys.modules.setdefault("psycopg.types.json", json_module)

from assistant_agent.config import AppConfig
from assistant_agent.tool_result_cache import ToolResultCache


class ToolResultCacheTest(unittest.TestCase):
    def test_large_json_command_output_preserves_flags_without_restoring_large_lists(self):
        with tempfile.TemporaryDirectory() as root:
            cache = ToolResultCache(AppConfig({"agent": {"filesystem": {"shared_root": root}}}))
            stdout = json.dumps({"status": "ok", "changed": False, "count": 400,
                                 "models": ["x" * 50000]})
            result = cache.model_result(1, "command_execute", {"stdout": stdout, "exit_code": 0})
            self.assertEqual(result["stdout_json"]["changed"], False)
            self.assertEqual(result["stdout_json"]["count"], 400)
            self.assertTrue(result["stdout_json"]["models_omitted"])
            self.assertLess(len(json.dumps(result)), 3000)
            self.assertIn("next_offset", result["retrieval"])
            self.assertIn("Do not rerun", result["retrieval"])
            self.assertEqual(json.loads(Path(result["cached_output_path"]).read_text())["result"]["stdout"], stdout)

    def test_unstructured_command_output_does_not_invent_structured_flags(self):
        with tempfile.TemporaryDirectory() as root:
            cache = ToolResultCache(AppConfig({"agent": {"filesystem": {"shared_root": root}}}))
            result = cache.model_result(1, "command_execute", {"stdout": "Progress: done"})
            self.assertNotIn("stdout_json", result)
            self.assertIn("cached_output_path", result)

    def test_json_summary_bounds_fields_and_reserved_names_without_altering_cached_output(self):
        with tempfile.TemporaryDirectory() as root:
            cache = ToolResultCache(AppConfig({"agent": {"filesystem": {"shared_root": root}}}))
            cases = [
                {"content": "x" * 50000, "cached_output_data": ["x" * 50000]},
                {str(i): i for i in range(1000)},
                {str(i): "x" * 900 for i in range(20)},
                {"x" * 20000: 1},
            ]
            for fields in cases:
                with self.subTest(fields=list(fields)[:2]):
                    stdout = json.dumps({"changed": False, **fields})
                    result = cache.model_result(1, "command_execute", {"stdout": stdout})
                    self.assertFalse(result["stdout_json"]["changed"])
                    self.assertLessEqual(len(json.dumps(result["stdout_json"])), 8192)
                    self.assertLessEqual(len(result["stdout_json"]), 32)
                    self.assertEqual(json.loads(Path(result["cached_output_path"]).read_text())["result"]["stdout"], stdout)
                    if "content" in fields:
                        self.assertTrue(result["stdout_json"]["content_omitted"])
                        self.assertTrue(result["stdout_json"]["cached_output_data_omitted"])
                    else:
                        self.assertTrue(result["stdout_json_truncated"])

    def test_nonfinite_json_command_output_does_not_invent_structured_flags(self):
        with tempfile.TemporaryDirectory() as root:
            cache = ToolResultCache(AppConfig({"agent": {"filesystem": {"shared_root": root}}}))
            result = cache.model_result(1, "command_execute", {"stdout": '{"count":NaN}'})
            self.assertNotIn("stdout_json", result)
            self.assertIn("cached_output_path", result)

    def test_cached_file_reads_remain_bounded_even_when_full_read_is_requested(self):
        from unittest.mock import MagicMock
        from assistant_agent.tools import ToolRuntime
        with tempfile.TemporaryDirectory() as root:
            config = AppConfig({"agent": {"filesystem": {"shared_root": root, "require_mount": False}}})
            cache = ToolResultCache(config)
            result = cache.cache_result(1, "context_search", {"items": ["x" * 50000]})
            runtime = ToolRuntime(MagicMock(), config, {"id": 1})
            first = runtime.file_read(result["cached_output_path"], max_bytes=100000)
            second = runtime.file_read(result["cached_output_path"], offset=first["next_offset"])
            self.assertEqual(first["bytes_read"], 8192)
            self.assertTrue(first["truncated"])
            self.assertEqual(second["offset"], first["next_offset"])
            self.assertEqual(second["bytes_read"], 8192)

    def test_model_receives_cache_pointer_not_full_large_nested_result(self):
        with tempfile.TemporaryDirectory() as root:
            cache = ToolResultCache(AppConfig({"agent": {"filesystem": {"shared_root": root}}}))
            original = {"items": [{"body": "x" * 50000}], "complete": True}
            model = cache.model_result(1, "context_search", original)
            self.assertLess(len(json.dumps(model)), 2000)
            self.assertTrue(model["items_omitted"])
            self.assertIn("not empty", model["retrieval"])
            self.assertEqual(json.loads(Path(model["cached_output_path"]).read_text())["result"], original)

    def test_command_result_is_cached_and_redacted(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = AppConfig(
                {
                    "agent": {
                        "filesystem": {"shared_root": temp_dir},
                        "tool_result_cache": {
                            "enabled": True,
                            "root": ".cache/tool-results",
                            "min_bytes": 4096,
                            "retention_days": 7,
                        },
                    }
                }
            )
            cache = ToolResultCache(config)
            result = {"stdout": "x" * 5000, "stderr": "", "exit_code": 0, "timed_out": False}

            cached = cache.cache_result(57, "command_execute", result)
            cached_path = Path(cached["cached_output_path"])

            self.assertTrue(cached_path.exists())
            self.assertTrue(cached["cached_output_relative_path"].startswith(".cache/tool-results/job-57/"))
            self.assertEqual(cached["stdout"], "x" * 5000)

            stored = json.loads(cached_path.read_text(encoding="utf-8"))
            self.assertEqual(stored["result"]["stdout"], "x" * 5000)

            redacted = cache.redact_result("command_execute", cached)
            self.assertNotIn("x" * 50, redacted["stdout"])
            self.assertTrue(redacted["stdout_omitted"])
            self.assertEqual(redacted["stdout_bytes"], 5000)
            self.assertEqual(redacted["exit_code"], 0)
            self.assertEqual(redacted["cached_output_path"], str(cached_path))

    def test_cached_nested_result_is_reduced_to_cache_pointer(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = AppConfig(
                {
                    "agent": {
                        "filesystem": {"shared_root": temp_dir},
                        "tool_result_cache": {"enabled": True, "root": ".cache/tool-results", "min_bytes": 10},
                    }
                }
            )
            cache = ToolResultCache(config)
            result = {"items": [{"body": "x" * 1000}], "count": 1}

            cached = cache.cache_result(3, "project_status", result)
            redacted = cache.redact_result("project_status", cached)

            self.assertEqual(redacted["count"], 1)
            self.assertTrue(redacted["items_omitted"])
            self.assertIn("cached_output_path", redacted)

    def test_email_read_is_replayable_and_body_is_redacted_without_cache(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = AppConfig(
                {
                    "agent": {
                        "filesystem": {"shared_root": temp_dir},
                        "tool_result_cache": {"enabled": True, "root": ".cache/tool-results", "min_bytes": 10},
                    }
                }
            )
            cache = ToolResultCache(config)
            result = {"email": {"id": 42, "subject": "Hello", "body_text": "sensitive body"}, "processed_artifacts": []}

            cached = cache.cache_result(3, "email_read", result)
            redacted = cache.redact_result("email_read", cached)

            self.assertNotIn("cached_output_path", cached)
            self.assertNotIn("sensitive body", redacted["email"]["body_text"])
            self.assertTrue(redacted["email"]["body_text_omitted"])
            self.assertEqual(redacted["email"]["body_text_bytes"], len("sensitive body"))
            self.assertEqual(redacted["email"]["body_recall"], "call email_read with email_id 42")


if __name__ == "__main__":
    unittest.main()
