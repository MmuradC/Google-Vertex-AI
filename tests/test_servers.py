"""Offline tests for shared SQL guards, warehouse helpers and Mermaid catalogue."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "servers" / "_shared"))
sys.path.insert(0, str(ROOT / "warehouse"))

from bqcore import bq, guard  # noqa: E402
import run_sql  # noqa: E402


class SqlGuardTests(unittest.TestCase):
    def test_read_only_detection_ignores_comments_and_strings(self):
        self.assertIsNone(guard.writes("-- DROP TABLE x\nSELECT 1"))
        self.assertIsNone(guard.writes("SELECT 'DROP TABLE x'"))
        self.assertIsNone(guard.writes("WITH q AS (SELECT 1) SELECT * FROM q"))
        self.assertEqual(guard.writes("/* note */ DROP TABLE x"), "DROP")
        self.assertEqual(guard.writes("SELECT 1; DELETE FROM x"), "DELETE")
        self.assertEqual(guard.writes("INSERT INTO x VALUES (1)"), "INSERT")
        with self.assertRaises(ValueError):
            guard.require_read_only("DROP TABLE x")
        guard.require_read_only("SELECT 1; SELECT 2")


class WarehouseRunnerTests(unittest.TestCase):
    def test_project_placeholder_substitution(self):
        sql = "SELECT * FROM `YOUR_PROJECT_ID.core_5g.records`"
        self.assertEqual(
            run_sql.render_sql(sql, "my-project"),
            "SELECT * FROM `my-project.core_5g.records`",
        )
        with self.assertRaises(ValueError):
            run_sql.render_sql(sql, "")
        with patch.dict(os.environ, {"GOOGLE_CLOUD_PROJECT": "env-project"}):
            self.assertEqual(run_sql.resolve_project(), "env-project")
            self.assertEqual(run_sql.resolve_project("flag-project"), "flag-project")
        with patch.dict(os.environ, {"GOOGLE_CLOUD_PROJECT": ""}):
            with self.assertRaises(ValueError):
                run_sql.resolve_project()

    def test_bigquery_client_requires_project_before_network(self):
        with patch.dict(os.environ, {"GOOGLE_CLOUD_PROJECT": ""}):
            with self.assertRaises(bq.CloudError):
                bq.list_datasets()
            with self.assertRaises(bq.CloudError):
                bq.dry_run("SELECT 1")
            with self.assertRaises(bq.CloudError):
                bq.embed(["hello"])


class MermaidTests(unittest.TestCase):
    def test_node_is_available(self):
        self.assertIsNotNone(shutil.which("node"), "Node.js is required for Mermaid tests")

    def test_catalog_js_files_parse_and_catalog_is_valid(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node.js is not installed")
        js_files = [
            path
            for path in ROOT.rglob("*.js")
            if "node_modules" not in path.parts and ".venv" not in path.parts
        ]
        for path in js_files:
            completed = subprocess.run(
                [node, "--check", str(path)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, f"{path}: {completed.stderr}")

        script = """
import { CATALOG } from './servers/mermaid-mcp/src/catalog.js';
const ids = CATALOG.map((entry) => entry.id);
if (CATALOG.length < 20) throw new Error(`catalog is too small: ${CATALOG.length}`);
if (new Set(ids).size !== ids.length) throw new Error('duplicate catalog ids');
for (const entry of CATALOG) {
  if (!entry.id || !entry.label || !entry.template || !entry.header) {
    throw new Error(`incomplete entry: ${entry.id}`);
  }
}
console.log(JSON.stringify({ count: CATALOG.length, ids }));
"""
        completed = subprocess.run(
            [node, "--input-type=module", "-e", script],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr + completed.stdout)
        self.assertIn('"count"', completed.stdout)


if __name__ == "__main__":
    unittest.main()
