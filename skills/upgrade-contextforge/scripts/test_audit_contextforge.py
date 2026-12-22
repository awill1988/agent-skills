#!/usr/bin/env python3
"""Unit tests for audit_contextforge.py and upgrade-contextforge workflow config."""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

import audit_contextforge  # noqa: E402


class ContextForgeWorkflowTests(unittest.TestCase):
    def test_workflow_config_validates_against_engine_schema(self) -> None:
        raw = json.loads(audit_contextforge.WORKFLOW_PATH.read_text(encoding="utf-8"))
        self.assertEqual(audit_contextforge.engine.validate_workflow_data(raw), [])
        self.assertEqual(audit_contextforge.WORKFLOW.workflow_id, "contextforge")
        self.assertEqual(audit_contextforge.WORKFLOW.default_selectors, ("tag:contextforge",))

    def test_fallback_target_tracks_gateway_and_fastmcp_remote(self) -> None:
        target = audit_contextforge.WORKFLOW.fallback_targets["contextforge"]
        pkg_names = [pkg.name for pkg in target.packages]
        self.assertEqual(pkg_names, ["mcp-contextforge-gateway", "fastmcp-remote"])
        self.assertEqual(target.probe_kind.value, "python-pydantic-settings")
        self.assertEqual(
            target.settings_module,
            "mcpgateway.config:Settings,cpex.framework.settings:PluginsSettings",
        )

    def test_no_hardcoded_home_paths_or_ai_attribution(self) -> None:
        home_re = re.compile(r"/(Users|home)/[A-Za-z0-9._-]+")
        ai_re = re.compile(r"(co-authored-by|generated-by|assisted-by):", re.IGNORECASE)
        for path in SKILL_ROOT.rglob("*"):
            if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
                continue
            if path.resolve() == Path(__file__).resolve():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            self.assertIsNone(home_re.search(text), f"hardcoded home path found in {path}")
            self.assertIsNone(ai_re.search(text), f"AI attribution found in {path}")


if __name__ == "__main__":
    unittest.main()
