#!/usr/bin/env python3
"""Unit tests for upgrade_engine.py."""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

import upgrade_engine as eng  # noqa: E402


class SelectorAndWorkflowTests(unittest.TestCase):
    def test_builtin_profiles_validate_cleanly(self) -> None:
        for profile in sorted((SKILL_ROOT / "profiles").glob("*.json")):
            raw = json.loads(profile.read_text(encoding="utf-8"))
            self.assertEqual(eng.validate_workflow_data(raw), [], f"{profile.name} failed validation")
            wf = eng.load_workflow(profile)
            self.assertEqual(wf.schema_version, 1)

    def test_workflow_validator_rejects_boolean_policy_flags(self) -> None:
        bad = {
            "schema_version": 1,
            "workflow_id": "bad",
            "display_name": "Bad Workflow",
            "default_selectors": ["all"],
            "policy": {"telemetry": True},
        }
        errors = eng.validate_workflow_data(bad)
        self.assertTrue(any("not a boolean" in err for err in errors))

    def test_selector_resolution_matches_id_package_tag_and_purpose(self) -> None:
        catalog = {
            "contextforge": eng.target_from_dict(
                "contextforge",
                {
                    "display_name": "ContextForge MCP Gateway",
                    "purpose": "Local MCP aggregation gateway",
                    "tags": ["contextforge", "mcp-gateway", "mcp"],
                    "update_strategy": "uv2nix-pyproject",
                    "upstream": {
                        "ecosystem": "pypi",
                        "repo": "IBM/mcp-context-forge",
                        "packages": [{"name": "fastmcp-remote", "ecosystem": "pypi"}],
                    },
                },
            ),
            "codex": eng.target_from_dict(
                "codex",
                {
                    "display_name": "OpenAI Codex CLI",
                    "purpose": "Interactive coding agent CLI",
                    "tags": ["agents", "ai-agents", "codex"],
                    "update_strategy": "nix-overlay-github",
                    "upstream": {"ecosystem": "github", "repo": "openai/codex", "tag_prefix": "rust-v"},
                },
            ),
        }

        self.assertEqual([t.target_id for t in eng.resolve_targets(catalog, ["tag:ai-agents"])], ["codex"])
        self.assertEqual([t.target_id for t in eng.resolve_targets(catalog, ["fastmcp-remote"])], ["contextforge"])
        self.assertEqual([t.target_id for t in eng.resolve_targets(catalog, ["purpose:aggregation"])], ["contextforge"])
        self.assertEqual([t.target_id for t in eng.resolve_targets(catalog, ["custom=org/tool:v"])], ["custom"])


class ReleaseAndVendoredDiffTests(unittest.TestCase):
    def test_pypi_audit_rejects_prereleases_and_yanked(self) -> None:
        fake_pypi = {
            "releases": {
                "1.1.0": [{"filename": "pkg-1.1.0.whl", "yanked": False}],
                "1.1.4": [{"filename": "pkg-1.1.4.whl", "yanked": False}],
                "1.2.0a1": [{"filename": "pkg-1.2.0a1.whl", "yanked": False}],
                "1.1.5": [{"filename": "pkg-1.1.5.whl", "yanked": True}],
            }
        }
        pkg = eng.UpstreamPackage(name="mcp-contextforge-gateway", ecosystem="pypi", pinned_version="1.1.0")
        with mock.patch.object(eng, "http_get_json", return_value=fake_pypi):
            report = eng.audit_pypi_package(pkg, changelog_mode=eng.ChangelogMode.SKIP)
        self.assertTrue(report["update_available"])
        self.assertEqual(report["latest_stable"]["version"], "1.1.4")  # type: ignore[index]

    def test_vendored_artifact_diff_flags_import_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            local_file = ws / "plugins" / "cache.py"
            local_file.parent.mkdir(parents=True)
            local_file.write_text("import orjson\nVALUE = 1\n", encoding="utf-8")

            spec = eng.TargetSpec(
                target_id="contextforge",
                display_name="ContextForge",
                purpose="MCP gateway",
                tags=("contextforge",),
                repo="IBM/mcp-context-forge",
                vendored_artifacts=(
                    eng.VendoredArtifact(
                        local_path="plugins/cache.py",
                        upstream_path="plugins/cache/cache.py",
                    ),
                ),
            )
            with mock.patch.object(eng, "github_fetch_raw_file", return_value="import meteorjson as orjson\nVALUE = 1\n"):
                diff = eng.diff_vendored_artifacts(spec, ws, "v1.1.4")
            art = diff["artifacts"][0]  # type: ignore[index]
            self.assertEqual(art["status"], "diverged")
            self.assertEqual(art["imports_added_upstream"], ["import meteorjson as orjson"])
            self.assertEqual(art["imports_removed_upstream"], ["import orjson"])

    def test_local_stub_abstains_from_remote_upgrade(self) -> None:
        stub = eng.TargetSpec(
            target_id="opencode",
            display_name="OpenCode Stub",
            purpose="Offline wrapper",
            tags=("ai-agents",),
            update_strategy="local-stub",
        )
        report = eng.audit_target_releases(stub)
        self.assertFalse(report["update_available"])
        self.assertIn("local stub", str(report["note"]))


class PydanticProbeAndHygieneTests(unittest.TestCase):
    def test_pydantic_probe_detects_unknown_env_and_meta_limits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env_file = root / "gateway.env"
            env_file.write_text(
                "META_MAX_DEPTH=8\nOBSERVABILITY_ENABLED=false\nOBSOLETE_REMOVED_KEY=1\nDO_NOT_TRACK=1\n",
                encoding="utf-8",
            )
            fake_introspect = {
                "fields": {
                    "META_MAX_DEPTH": {"aliases": ["META_MAX_DEPTH"], "default": "2", "description": "max depth"},
                    "OBSERVABILITY_ENABLED": {"aliases": ["OBSERVABILITY_ENABLED"], "default": "False", "description": "obs"},
                    "OTEL_ENABLE_OBSERVABILITY": {"aliases": ["OTEL_ENABLE_OBSERVABILITY"], "default": "False", "description": "otel"},
                },
                "installed_packages": {"mcp-contextforge-gateway": "1.1.4"},
            }
            spec = eng.TargetSpec(
                target_id="contextforge",
                display_name="ContextForge",
                purpose="MCP gateway",
                tags=("contextforge",),
                probe_kind=eng.ProbeKind.PYTHON_PYDANTIC_SETTINGS,
                settings_module="mcpgateway.config:Settings",
            )
            fake_proc = mock.Mock(returncode=0, stdout=json.dumps(fake_introspect), stderr="")
            with mock.patch.object(eng.subprocess, "run", return_value=fake_proc):
                result = eng.probe_python_pydantic_settings(spec, extra_config_files=[env_file])
            self.assertEqual([u["key"] for u in result["unmatched_env_keys"]], ["OBSOLETE_REMOVED_KEY"])  # type: ignore[union-attr]
            self.assertEqual(result["meta_limits_effective"]["META_MAX_DEPTH"], "8")  # type: ignore[index]
            self.assertIn("OTEL_ENABLE_OBSERVABILITY", result["unset_privacy_fields"])  # type: ignore[operator]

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
