#!/usr/bin/env python3
"""Composite workflow launcher for upgrade-agents delegating to the upgrade-module engine."""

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
        "upgrade-module engine not found; install the upgrade-module skill alongside upgrade-agents"
    )


engine = _load_engine()
WORKFLOW = engine.load_workflow(WORKFLOW_PATH)
KNOWN_AGENTS = WORKFLOW.fallback_targets

# Re-export core engine helpers and domain enums for unit tests and direct imports.
ChangelogMode = engine.ChangelogMode
HashMode = engine.HashMode
OutputFormat = engine.OutputFormat
SchemaScope = engine.SchemaScope
flatten_config = engine.flatten_config
hex_or_digest_to_sri = engine.hex_or_digest_to_sri
parse_semver_tag = engine.parse_semver_tag


def parse_agent_override(raw: str) -> object:
    """Resolve a built-in agent ID or custom `id=owner/repo[:tag_prefix]` override."""
    if "=" in raw:
        return engine.parse_adhoc_target(raw)
    key = raw.strip().lower()
    if key not in KNOWN_AGENTS:
        raise ValueError(f"unknown agent '{key}'; pass {key}=owner/repo to audit a custom GitHub repo")
    return KNOWN_AGENTS[key]


def audit_releases(
    spec: object,
    since_version: str | None = None,
    max_releases: int = 30,
    hash_mode: object = HashMode.SKIP,
    changelog_mode: object = ChangelogMode.INCLUDE,
) -> dict[str, object]:
    """Audit stable upstream releases for an agent TargetSpec via the shared engine."""
    return engine.audit_target_releases(
        spec,
        since_version=since_version,
        max_releases=max_releases,
        hash_mode=hash_mode,
        changelog_mode=changelog_mode,
        signal_rules=WORKFLOW.signal_rules,
    )


def probe_agent_binary(
    spec: object | None,
    binary_override: Path | None = None,
    extra_config_files: list[Path] | None = None,
) -> dict[str, object]:
    """Probe an agent payload binary via the shared upgrade-module engine."""
    return engine.probe_binary_surface(
        spec,
        binary_override=binary_override,
        extra_config_files=extra_config_files,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    disc = sub.add_parser("discover", help="inventory coding agent CLIs via Nix catalog or workflow defaults")
    disc.add_argument("--workspace", type=Path, help="declarative repo/dotfiles root")
    disc.add_argument("--agent", action="append", default=[], help="filter agent ID or add id=owner/repo[:prefix]")
    disc.add_argument("--format", choices=[m.value for m in OutputFormat], default=OutputFormat.JSON.value)

    rel = sub.add_parser("releases", help="fetch latest stable GitHub releases and scour changelogs")
    rel.add_argument("--agent", required=True, help="agent ID or custom id=owner/repo[:tag_prefix]")
    rel.add_argument("--workspace", type=Path, help="optional declarative repo/dotfiles root")
    rel.add_argument("--since", help="installed semver to bound changelog delta")
    rel.add_argument("--max-releases", type=int, default=30)
    rel.add_argument("--hash-mode", choices=[m.value for m in HashMode], default=HashMode.SKIP.value)
    rel.add_argument("--changelog-mode", choices=[m.value for m in ChangelogMode], default=ChangelogMode.INCLUDE.value)
    rel.add_argument("--format", choices=[m.value for m in OutputFormat], default=OutputFormat.JSON.value)

    probe = sub.add_parser("probe-binary", help="inspect payload binary flags, privacy/dev env vars, and stale config keys")
    probe.add_argument("--agent", help="agent ID or custom id=owner/repo")
    probe.add_argument("--workspace", type=Path, help="optional declarative repo/dotfiles root")
    probe.add_argument("--binary", type=Path, help="explicit path to executable or payload binary")
    probe.add_argument("--config-file", type=Path, action="append", default=[], help="additional config file to cross-check")
    probe.add_argument("--format", choices=[m.value for m in OutputFormat], default=OutputFormat.JSON.value)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        ws = args.workspace.expanduser().resolve() if getattr(args, "workspace", None) else None
        catalog = engine.build_catalog(ws, WORKFLOW)

        if args.command == "discover":
            selectors = list(args.agent) if args.agent else list(WORKFLOW.default_selectors)
            specs = engine.resolve_targets(catalog, selectors)
            result = engine.discover_targets(specs, workspace=ws)
            result["workflow_id"] = WORKFLOW.workflow_id
        elif args.command == "releases":
            specs = engine.resolve_targets(catalog, [args.agent])
            result = audit_releases(
                specs[0],
                since_version=args.since,
                max_releases=args.max_releases,
                hash_mode=HashMode(args.hash_mode),
                changelog_mode=ChangelogMode(args.changelog_mode),
            )
        else:
            if not args.agent and not args.binary:
                parser.error("probe-binary requires --agent or --binary")
            spec = engine.resolve_targets(catalog, [args.agent])[0] if args.agent else None
            bpath = args.binary.expanduser().resolve() if args.binary else None
            extra_cfgs = [p.expanduser().resolve() for p in args.config_file]
            result = probe_agent_binary(spec, binary_override=bpath, extra_config_files=extra_cfgs)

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
