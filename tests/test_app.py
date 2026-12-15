"""Offline tests for configuration, validation, chat state, registry and HTTP routes."""

from __future__ import annotations

import asyncio
import atexit
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
TEMP_ROOT = Path(tempfile.mkdtemp(prefix="vertex-agent-test-"))
atexit.register(shutil.rmtree, TEMP_ROOT, ignore_errors=True)

os.environ["CHAT_DATA_DIR"] = str(TEMP_ROOT / "data")
os.environ["CHAT_WORKSPACE"] = str(TEMP_ROOT / "workspace")
os.environ["CHAT_ENV_FILE"] = str(TEMP_ROOT / ".env")
os.environ["CHAT_ALLOWED_HOSTS"] = "testserver,127.0.0.1,localhost"
os.environ["GOOGLE_CLOUD_PROJECT"] = ""

sys.path.insert(0, str(ROOT / "app"))

import catalog  # noqa: E402
import chat  # noqa: E402
import config  # noqa: E402
import env as env_module  # noqa: E402
import registry as registry_module  # noqa: E402
import server  # noqa: E402
import specs  # noqa: E402
import worker  # noqa: E402
from env import EnvResolver, looks_like_literal_secret  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402


class EnvResolverTests(unittest.TestCase):
    def make_resolver(self, content: str):
        directory = Path(tempfile.mkdtemp(dir=TEMP_ROOT))
        path = directory / ".env"
        path.write_text(content, encoding="utf-8")
        path.chmod(0o600)
        return path, EnvResolver(path)

    def test_load_expand_optional_and_report(self):
        path, resolver = self.make_resolver(
            "A=one\nB='two words'\nexport C=three\nEMPTY=\nTOKEN=secretvalue123\n"
        )
        self.assertEqual(resolver.names, ["A", "B", "C", "TOKEN"])
        self.assertEqual(resolver.expand("${A}-${B}"), "one-two words")
        self.assertEqual(resolver.expand("${MISSING?}x"), "x")
        with self.assertRaises(env_module.MissingSecret):
            resolver.expand("${MISSING}")
        self.assertEqual(resolver.missing({"value": "${MISSING}-${A}"}), ["MISSING"])
        report = resolver.report({"value": "${A}-${OPTIONAL?}-${MISSING}"})
        self.assertEqual(
            report,
            [
                {"name": "A", "resolved": True, "optional": False},
                {"name": "MISSING", "resolved": False, "optional": False},
                {"name": "OPTIONAL", "resolved": False, "optional": True},
            ],
        )
        self.assertEqual(resolver.redact("token=secretvalue123"), "token=${TOKEN}")
        event = resolver.redact_event({"text": "secretvalue123", "nested": ["secretvalue123"]})
        self.assertEqual(event["text"], "${TOKEN}")
        self.assertEqual(event["nested"], ["${TOKEN}"])
        self.assertIsNone(resolver.insecure_mode())
        path.chmod(0o644)
        self.assertIn("chmod 600", resolver.insecure_mode() or "")

    def test_literal_secret_detection(self):
        self.assertTrue(looks_like_literal_secret("GITHUB_TOKEN", "ghp_literal"))
        self.assertFalse(looks_like_literal_secret("GITHUB_TOKEN", "${GITHUB_TOKEN}"))
        self.assertFalse(looks_like_literal_secret("DISPLAY", "hello"))


class SpecTests(unittest.TestCase):
    def test_parse_merge_and_invalid_values(self):
        spec = specs.from_dict(
            {
                "id": "demo",
                "label": "Demo",
                "transport": {"kind": "stdio", "command": "python3", "args": ["--version"]},
            }
        )
        self.assertEqual(spec.id, "demo")
        self.assertEqual(spec.label, "Demo")
        merged = specs.merge(spec, {"label": "Updated"})
        self.assertEqual(merged.label, "Updated")
        self.assertIsNotNone(specs.from_dict({"id": "demo"}))
        invalid = [
            {"id": "UPPER"},
            {"id": "demo", "category": "unknown"},
            {"id": "demo", "transport": []},
            {"id": "demo", "transport": {"kind": "stdio", "args": "not-a-list"}},
            {"id": "demo", "transport": {"kind": "stdio", "timeout": "slow"}},
            {"id": "demo", "transport": {"kind": "stdio", "timeout": -1}},
            {"id": "demo", "transport": {"kind": "http", "auth": "bad"}},
            {"id": "demo", "policy": []},
            {"id": "demo", "policy": {"confirm": "maybe"}},
            {"id": "demo", "policy": {"tool_allow": "one"}},
        ]
        for raw in invalid:
            with self.assertRaises(specs.SpecError, msg=str(raw)):
                specs.from_dict(raw)

    def test_validation_rejects_launchers_secrets_and_unsafe_urls(self):
        with self.assertRaises(specs.SpecError):
            specs.validate(specs.from_dict({"id": "bad", "transport": {"command": "bash"}}))
        with self.assertRaises(specs.SpecError):
            specs.validate(
                specs.from_dict(
                    {
                        "id": "secret",
                        "transport": {"command": "python3", "env": {"GITHUB_TOKEN": "ghp_literal"}},
                    }
                )
            )
        with self.assertRaises(specs.SpecError):
            specs.validate(
                specs.from_dict({"id": "remote", "transport": {"kind": "http", "url": "http://example.com/mcp"}})
            )
        specs.validate(
            specs.from_dict({"id": "local", "transport": {"kind": "http", "url": "http://127.0.0.1:9000/mcp"}})
        )
        with self.assertRaises(specs.SpecError):
            specs.validate(
                specs.from_dict(
                    {"id": "bearer", "transport": {"kind": "http", "url": "https://example.com", "auth": "bearer"}}
                )
            )

    def test_path_guards(self):
        old_workspace = config.WORKSPACE
        old_root = config.ROOT
        workspace = Path(tempfile.mkdtemp(dir=TEMP_ROOT))
        root = Path(tempfile.mkdtemp(dir=TEMP_ROOT))
        try:
            config.WORKSPACE = workspace
            config.ROOT = root
            specs.validate(
                specs.from_dict(
                    {"id": "dir", "transport": {"command": "python3", "args": [str(workspace)]}}
                )
            )
            with self.assertRaises(specs.SpecError):
                specs.validate(
                    specs.from_dict(
                        {"id": "private", "transport": {"command": "python3", "args": [str(workspace / ".env")]}}
                    )
                )
            fd, outside_name = tempfile.mkstemp(dir=TEMP_ROOT)
            os.close(fd)
            outside = Path(outside_name)
            outside.write_text("x")
            with self.assertRaises(specs.SpecError):
                specs.validate(
                    specs.from_dict(
                        {"id": "outside", "transport": {"command": "python3", "args": [outside]}}
                    )
                )
        finally:
            config.WORKSPACE = old_workspace
            config.ROOT = old_root


class CatalogAndWorkerTests(unittest.TestCase):
    def test_catalog_is_unique_and_contains_no_literal_secrets(self):
        items = catalog.builtin()
        self.assertGreaterEqual(len(items), 15)
        ids = [item.id for item in items]
        self.assertEqual(len(ids), len(set(ids)))
        enabled = {item.id for item in items if item.enabled}
        self.assertTrue({"sql-report", "bigquery", "excel", "mermaid"}.issubset(enabled))
        for item in items:
            self.assertEqual(item.source, "builtin")
            self.assertTrue(item.label)
            for mapping in (item.transport.env, item.transport.headers):
                for key, value in mapping.items():
                    self.assertFalse(looks_like_literal_secret(key, value), (item.id, key))
        self.assertEqual(catalog.CATEGORY_LABELS["custom"], "Your own")

    def test_worker_result_helpers(self):
        result = SimpleNamespace(
            content=[SimpleNamespace(text="hello"), SimpleNamespace(type="image", data="abc", mime_type="image/png")],
            is_error=False,
        )
        self.assertEqual(worker.result_text(result), "hello")
        self.assertEqual(worker.images_of(result), [{"mime": "image/png", "data": "abc"}])
        error_result = SimpleNamespace(content=[SimpleNamespace(text="bad")], is_error=True)
        self.assertTrue(worker.is_error(error_result))
        self.assertEqual(worker.result_text(error_result), "ERROR: bad")
        self.assertEqual(worker.result_text(SimpleNamespace(content=[SimpleNamespace(text="x" * 20)]), limit=5), "xxxxx\n... [15 more characters truncated; narrow the arguments if you need the rest]")
        self.assertEqual(worker.schema_of(SimpleNamespace(inputSchema={"type": "object"})), {"type": "object"})


class ChatAndRegistryTests(unittest.TestCase):
    def test_hints_and_confirmation_modes(self):
        self.assertIn("gcloud auth", chat.hint_for("Your default credentials were not found"))
        self.assertIn("GOOGLE_CLOUD_PROJECT", chat.hint_for("permission denied"))
        destructive = registry_module.ToolRef(
            qualified="s__delete", server="s", tool="delete_row", description="", schema={},
            annotations=SimpleNamespace(destructive_hint=True, read_only_hint=False),
        )
        readonly = registry_module.ToolRef(
            qualified="s__list", server="s", tool="list_rows", description="", schema={},
            annotations=SimpleNamespace(destructive_hint=False, read_only_hint=True),
        )
        self.assertTrue(destructive.destructive)
        self.assertTrue(readonly.read_only)
        self.assertIn("destructive", chat.needs_confirmation(destructive, "destructive"))
        self.assertEqual(chat.needs_confirmation(destructive, "never"), "")
        self.assertIn("every call", chat.needs_confirmation(readonly, "always"))
        self.assertEqual(chat.needs_confirmation(readonly, "destructive"), "")

    def test_conversation_roundtrip_and_listing(self):
        old_dir = config.CONVERSATIONS
        config.CONVERSATIONS = Path(tempfile.mkdtemp(dir=TEMP_ROOT))
        try:
            conversation = chat.Conversation("c_unit_test", "Unit test")
            conversation.turns = [{"role": "user", "text": "hello"}]
            conversation.save()
            loaded = chat.Conversation.load("c_unit_test")
            self.assertEqual(loaded.title, "Unit test")
            self.assertEqual(loaded.turns, conversation.turns)
            listing = chat.Conversation.listing()
            self.assertEqual(listing[0]["id"], "c_unit_test")
            self.assertEqual(listing[0]["turns"], 1)
        finally:
            config.CONVERSATIONS = old_dir

    def test_registry_user_spec_crud(self):
        old_data = config.DATA
        old_file = config.SERVERS_FILE
        config.DATA = Path(tempfile.mkdtemp(dir=TEMP_ROOT))
        config.SERVERS_FILE = config.DATA / "servers.json"
        try:
            resolver = EnvResolver(Path(tempfile.mkdtemp(dir=TEMP_ROOT)) / ".env")
            registry = registry_module.Registry(resolver)
            self.assertIn("sql-report", {item.id for item in registry.specs()})
            added = asyncio.run(
                registry.add({"id": "custom", "label": "Custom", "transport": {"command": "python3"}})
            )
            self.assertEqual(added.id, "custom")
            self.assertIn("custom", {item.id for item in registry.specs()})
            updated = asyncio.run(registry.update("custom", {"label": "Renamed"}))
            self.assertEqual(updated.label, "Renamed")
            asyncio.run(registry.remove("custom"))
            self.assertNotIn("custom", {item.id for item in registry.specs()})
            self.assertIn("overrides", json.loads(config.SERVERS_FILE.read_text()))
        finally:
            config.DATA = old_data
            config.SERVERS_FILE = old_file

    def test_qualify_truncates_to_provider_limit(self):
        full = registry_module.qualify("server-id", "x" * 100)
        self.assertLessEqual(len(full), registry_module.NAME_LIMIT)
        self.assertTrue(full.startswith("server-id__"))


class ServerHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(server.app)

    def test_health_and_config(self):
        health = self.client.get("/health")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json(), {"status": "ok", "version": "1.0.0"})
        config_response = self.client.get("/api/config")
        self.assertEqual(config_response.status_code, 200)
        self.assertEqual(config_response.json()["version"], "1.0.0")
        self.assertEqual(config_response.json()["project"], "")
        self.assertIn("categories", config_response.json())

    def test_index_tutorial_and_servers(self):
        index = self.client.get("/")
        self.assertEqual(index.status_code, 200)
        self.assertIn(b"Vertex", index.content)
        tutorial = self.client.get("/api/tutorial")
        self.assertEqual(tutorial.status_code, 200)
        self.assertIn("How to use this", tutorial.json()["markdown"])
        servers = self.client.get("/api/servers")
        self.assertEqual(servers.status_code, 200)
        self.assertGreaterEqual(len(servers.json()["servers"]), 15)
        self.assertEqual(servers.json()["running"], 0)


if __name__ == "__main__":
    unittest.main()
