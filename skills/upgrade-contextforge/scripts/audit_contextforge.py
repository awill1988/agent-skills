#!/usr/bin/env python3
"""Composite workflow launcher for upgrade-contextforge delegating to the upgrade-module engine."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import sys
from types import ModuleType
import urllib.error

SKILL_DIR = Path(__file__).resolve().parent.parent
WORKFLOW_PATH = SKILL_DIR / "workflow.json"


def _load_engine() -> ModuleType:
    """Locate and import upgrade_engine.py from the sibling or staged upgrade-module skill."""
    home = Path.home()
    xdg_data = Path(os.environ.get("XDG_DATA_HOME") or (home / ".local" / "share"))
    candidates = [
        SKILL_DIR.parent / "upgrade-module" / "scripts" / "upgrade_engine.py",
        xdg_data / "agent-skills" / "upgrade-module" / "scripts" / "upgrade_engine.py",
        home / ".gemini" / "skills" / "upgrade-module" / "scripts" / "upgrade_engine.py",
        home / ".codex" / "skills" / "upgrade-module" / "scripts" / "upgrade_engine.py",
        home / ".claude" / "skills" / "upgrade-module" / "scripts" / "upgrade_engine.py",
    ]
    for path in candidates:
        if path.is_file():
            spec = importlib.util.spec_from_file_location("upgrade_engine", path)
            if spec and spec.loader:
                module = importlib.util.module_from_spec(spec)
                sys.modules["upgrade_engine"] = module
                spec.loader.exec_module(module)
                return module
    raise FileNotFoundError(
        "upgrade-module engine not found; install the upgrade-module skill alongside upgrade-contextforge"
    )


engine = _load_engine()
WORKFLOW = engine.load_workflow(WORKFLOW_PATH)
ChangelogMode = engine.ChangelogMode
HashMode = engine.HashMode
OutputFormat = engine.OutputFormat


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    disc = sub.add_parser("discover", help="inventory ContextForge pins, configs, vendored plugins, and runtime")
    disc.add_argument("--workspace", type=Path, help="declarative dotfiles root")
    disc.add_argument("--format", choices=[m.value for m in OutputFormat], default=OutputFormat.JSON.value)

    rel = sub.add_parser("releases", help="audit latest stable mcp-contextforge-gateway and fastmcp-remote releases")
    rel.add_argument("--workspace", type=Path, help="declarative dotfiles root")
    rel.add_argument("--since", help="override installed gateway semver")
    rel.add_argument("--max-releases", type=int, default=30)
    rel.add_argument("--changelog-mode", choices=[m.value for m in ChangelogMode], default=ChangelogMode.INCLUDE.value)
    rel.add_argument("--format", choices=[m.value for m in OutputFormat], default=OutputFormat.JSON.value)

    vdiff = sub.add_parser("vendored-diff", help="diff vendored ContextForge plugins against target upstream tag")
    vdiff.add_argument("--workspace", type=Path, required=True, help="declarative dotfiles root")
    vdiff.add_argument("--ref", required=True, help="target IBM/mcp-context-forge tag (e.g. v1.1.4)")
    vdiff.add_argument("--format", choices=[m.value for m in OutputFormat], default=OutputFormat.JSON.value)

    probe = sub.add_parser("probe-settings", help="introspect mcpgateway.config:Settings against gateway.env")
    probe.add_argument("--workspace", type=Path, help="declarative dotfiles root")
    probe.add_argument("--config-file", type=Path, action="append", default=[], help="extra env file to validate")
    probe.add_argument("--format", choices=[m.value for m in OutputFormat], default=OutputFormat.JSON.value)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        ws = args.workspace.expanduser().resolve() if getattr(args, "workspace", None) else None
        catalog = engine.build_catalog(ws, WORKFLOW)
        specs = engine.resolve_targets(catalog, list(WORKFLOW.default_selectors))

        if args.command == "discover":
            result = engine.discover_targets(specs, workspace=ws)
            result["workflow_id"] = WORKFLOW.workflow_id
        elif args.command == "releases":
            reports = [
                engine.audit_target_releases(
                    spec,
                    since_version=args.since,
                    max_releases=args.max_releases,
                    hash_mode=HashMode.SKIP,
                    changelog_mode=ChangelogMode(args.changelog_mode),
                    signal_rules=WORKFLOW.signal_rules,
                )
                for spec in specs
            ]
            result = reports[0] if len(reports) == 1 else {"reports": reports}
        elif args.command == "vendored-diff":
            diffs = [engine.diff_vendored_artifacts(spec, ws, args.ref) for spec in specs]  # type: ignore[arg-type]
            result = diffs[0] if len(diffs) == 1 else {"diffs": diffs}
        else:
            extra_cfgs = [p.expanduser().resolve() for p in args.config_file]
            probes = [engine.probe_target(spec, extra_config_files=extra_cfgs) for spec in specs]
            result = probes[0] if len(probes) == 1 else {"probes": probes}

        if OutputFormat(args.format) is OutputFormat.MARKDOWN:
            sys.stdout.write(engine.render_markdown(result, "discover" if args.command == "discover" else args.command))
        else:
            json.dump(result, sys.stdout, indent=2)
            sys.stdout.write("\n")
        return 0
    except (OSError, ValueError, urllib.error.URLError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
