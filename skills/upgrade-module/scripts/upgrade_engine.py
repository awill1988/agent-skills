#!/usr/bin/env python3
"""Declarative module and package upgrade auditor driven by Nix metadata and workflow configs."""

from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass, field
import difflib
from enum import Enum
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]


class ReleaseChannel(str, Enum):
    STABLE_ONLY = "stable_only"


class HashMode(str, Enum):
    SKIP = "skip"
    EXTRACT_OR_COMPUTE = "extract_or_compute"


class ChangelogMode(str, Enum):
    INCLUDE = "include"
    SKIP = "skip"


class SchemaScope(str, Enum):
    SCHEMA_KEYS = "schema_keys"
    USER_NAMED_CHILDREN = "user_named_children"


class TelemetryPolicy(str, Enum):
    LOCKDOWN = "lockdown"
    PRESERVE = "preserve"


class DevModePolicy(str, Enum):
    SAFE_AUTO_ENABLE = "safe_auto_enable"
    REPORT_ONLY = "report_only"
    DISABLED = "disabled"


class VendoredDiffPolicy(str, Enum):
    DIFF_UPSTREAM = "diff_upstream"
    SKIP = "skip"


class ApprovalMode(str, Enum):
    AUDIT_FIRST = "audit_first"
    APPLY_IMMEDIATE = "apply_immediate"


class ProbeKind(str, Enum):
    BINARY_SURFACE = "binary-surface"
    PYTHON_PYDANTIC_SETTINGS = "python-pydantic-settings"
    CLI_HELP = "cli-help"
    SERVICE_HEALTH = "service-health"
    NONE = "none"


class OutputFormat(str, Enum):
    JSON = "json"
    MARKDOWN = "markdown"


@dataclass(frozen=True)
class UpstreamPackage:
    name: str
    ecosystem: str = "pypi"
    pinned_version: str | None = None
    repo: str | None = None
    tag_prefix: str = "v"
    changelog_paths: tuple[str, ...] = ("CHANGELOG.md",)


@dataclass(frozen=True)
class VendoredArtifact:
    local_path: str
    upstream_path: str
    notes: str = ""


@dataclass(frozen=True)
class TargetSpec:
    target_id: str
    display_name: str
    purpose: str
    tags: tuple[str, ...]
    update_strategy: str = "nix-overlay-github"
    pinned_version: str | None = None
    ecosystem: str = "github"
    repo: str | None = None
    tag_prefix: str = "v"
    changelog_paths: tuple[str, ...] = ("CHANGELOG.md",)
    packages: tuple[UpstreamPackage, ...] = ()
    declaration_paths: tuple[str, ...] = ()
    runtime_config_paths: tuple[str, ...] = ()
    xdg_config_relpaths: tuple[str, ...] = ()
    home_config_relpaths: tuple[str, ...] = ()
    profile_subdir: str = ""
    vendored_artifacts: tuple[VendoredArtifact, ...] = ()
    probe_kind: ProbeKind = ProbeKind.NONE
    binaries: tuple[str, ...] = ()
    settings_module: str | None = None
    python_env_path: str | None = None
    health_url: str | None = None
    telemetry_policy: TelemetryPolicy = TelemetryPolicy.LOCKDOWN
    dev_mode_policy: DevModePolicy = DevModePolicy.DISABLED
    mutable_config: str = "managed_readonly"
    flake_checks: tuple[str, ...] = ()
    smoke_commands: tuple[str, ...] = ()


@dataclass(frozen=True)
class WorkflowConfig:
    schema_version: int
    workflow_id: str
    display_name: str
    default_selectors: tuple[str, ...]
    release_channel: ReleaseChannel = ReleaseChannel.STABLE_ONLY
    approval_mode: ApprovalMode = ApprovalMode.AUDIT_FIRST
    telemetry_policy: TelemetryPolicy = TelemetryPolicy.LOCKDOWN
    dev_mode_policy: DevModePolicy = DevModePolicy.DISABLED
    vendored_diff_policy: VendoredDiffPolicy = VendoredDiffPolicy.DIFF_UPSTREAM
    probe_default: ProbeKind = ProbeKind.CLI_HELP
    signal_rules: dict[str, tuple[str, ...]] = field(default_factory=dict)
    fallback_targets: dict[str, TargetSpec] = field(default_factory=dict)


PRERELEASE_TOKEN_RE = re.compile(
    r"(?:^|[-._+])(alpha|beta|rc|dev|nightly|canary|preview|insiders|pre|snapshot|experimental)(?:[-._+\d]|$)",
    re.IGNORECASE,
)
PYPI_PRERELEASE_RE = re.compile(r"(?:^|\d)(a|b|rc|dev|alpha|beta|pre)\d*$", re.IGNORECASE)
SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+([0-9A-Za-z.-]+))?$")
VERSION_EXTRACT_RE = re.compile(r"\b(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)\b")

SECRET_KEY_RE = re.compile(
    r"(api[_-]?key|secret|token|password|passwd|credential|auth[_-]?header|bearer|"
    r"private[_-]?key|client[_-]?secret|webhook|dsn|connection[_-]?string|session[_-]?key)",
    re.IGNORECASE,
)
SECRET_VALUE_RE = re.compile(
    r"^(sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"AIza[0-9A-Za-z_-]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|"
    r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}|https?://[^/\s:@]+:[^/\s@]+@)",
)

ENV_PRIVACY_RE = re.compile(
    r"(TELEMETRY|OTEL|OBSERVABILITY|ANALYTICS|STATSIG|GROWTHBOOK|SENTRY|POSTHOG|SEGMENT|DATADOG|"
    r"ERROR_REPORTING|CRASH|BUGSNAG|DO_NOT_TRACK|SURVEY|FEEDBACK|NONESSENTIAL|"
    r"NON_ESSENTIAL|AUTO_?UPDATE|UPDATE_CHECK|UPDATES|AUTO_?MEMORY|DATA_COLLECTION|"
    r"OFFLINE|ATTRIBUTION|PROACTIVITY|GOTELEMETRY|CPEX_CONTROL_TELEMETRY)",
    re.IGNORECASE,
)
ENV_DEV_RE = re.compile(
    r"(DEV_MODE|DEVELOPER|DEBUG|EXPERIMENTAL|INSPECTOR|CODE_MODE|MISSION_CONTROL|"
    r"INTERNAL|UNSAFE|TRACE|PROFILE|SANDBOX|FEATURE)",
    re.IGNORECASE,
)

DEFAULT_SIGNAL_PATTERNS: dict[str, tuple[str, ...]] = {
    "stale_and_deprecated": (
        r"\b(deprecat\w*|remov\w*|renam\w*|obsolet\w*|drop\w*|retir\w*|legacy|migrated?|"
        r"replaced\s+by|no\s+longer\s+supported|unrecognized|invalid\s+config)\b",
    ),
    "privacy_and_telemetry": (
        r"\b(telemetry|analytics|otel|opentelemetry|observability|statsig|growthbook|sentry|posthog|"
        r"privacy|data\s+collection|opt[- ]?out|opt[- ]?in|tracking|do_not_track|"
        r"crash\s+report\w*|error\s+report\w*|survey\w*|feedback|auto[- ]?memory|"
        r"cloud\s+sync|auto[- ]?updat\w*|attribution|co-authored-by|usage\s+stat\w*)\b",
    ),
    "dev_mode_and_features": (
        r"\b(dev\s+mode|developer\s+mode|--dev\b|debug\s+mode|inspector|code[-_ ]mode|"
        r"experimental|feature\s+flag\w*|power[- ]user|headless|local[- ]only|offline\s+mode|"
        r"toolpreset)\b",
    ),
    "breaking_changes": (
        r"(\bbreaking\b|!:|\bbackwards?[- ]incompatible\b|\bpermission\w*\s+change|\bsandbox\b|\balembic\b)",
    ),
}

USER_NAMED_CONTAINERS = frozenset({
    "mcpServers",
    "mcp_servers",
    "projects",
    "providerOptions",
    "profiles",
    "env",
    "sessionEnv",
    "enabledPlugins",
    "model_migrations",
    "model_availability_nux",
})

SHELL_EXPORT_RE = re.compile(
    r"""^\s*(?:export\s+)?([A-Z][A-Z0-9_]{2,80})=(?:"([^"$]*)"|'([^']*)'|([^\s;#]+))""",
    re.MULTILINE,
)
WRAP_SET_RE = re.compile(
    r"""--set(?:-default)?\s+([A-Z][A-Z0-9_]{2,80})\s+(?:"([^"]*)"|'([^']*)'|([^\s\\]+))"""
)
EXEC_PATH_RE = re.compile(r"""(/[A-Za-z0-9._+-]+(?:/[A-Za-z0-9._+-]+)+)""")
UPPER_ENV_TOKEN_RE = re.compile(rb"(?<![A-Za-z0-9_])([A-Z][A-Z0-9_]{4,80})(?![A-Za-z0-9_])")


def detect_nix_system() -> str:
    """Return the Nix host system triple for the current machine."""
    machine = platform.machine().lower()
    sys_name = platform.system().lower()
    arch = "aarch64" if machine in ("arm64", "aarch64") else "x86_64"
    os_part = "darwin" if sys_name == "darwin" else "linux"
    return f"{arch}-{os_part}"


def redact_value(key_path: str, value: object) -> object:
    """Redact sensitive scalar values while preserving booleans, numbers, and safe enums."""
    leaf = key_path.rsplit(".", 1)[-1]
    if SECRET_KEY_RE.search(leaf):
        if isinstance(value, bool):
            return value
        return "<REDACTED>"
    if isinstance(value, str):
        stripped = value.strip()
        if SECRET_VALUE_RE.match(stripped):
            return "<REDACTED>"
        if len(stripped) > 40 and re.fullmatch(r"[A-Za-z0-9+/=_-]+", stripped):
            return "<REDACTED>"
    return value


def flatten_config(
    node: object,
    prefix: str = "",
    schema_scope: SchemaScope = SchemaScope.SCHEMA_KEYS,
) -> list[dict[str, object]]:
    """Flatten nested mapping structures into redacted key/value entries with schema hints."""
    entries: list[dict[str, object]] = []
    if isinstance(node, dict):
        for raw_key, child in node.items():
            key = str(raw_key)
            dotted = f"{prefix}.{key}" if prefix else key
            is_user_key = schema_scope is SchemaScope.USER_NAMED_CHILDREN
            next_scope = (
                SchemaScope.USER_NAMED_CHILDREN
                if key in USER_NAMED_CONTAINERS
                else SchemaScope.SCHEMA_KEYS
            )
            if isinstance(child, dict):
                if not child:
                    entries.append({
                        "key": dotted,
                        "value": {},
                        "schema_candidate": not is_user_key,
                    })
                else:
                    entries.extend(flatten_config(child, dotted, schema_scope=next_scope))
            elif isinstance(child, list):
                safe_list = [
                    redact_value(dotted, item) if not isinstance(item, (dict, list)) else "<nested>"
                    for item in child[:10]
                ]
                entries.append({
                    "key": dotted,
                    "value": safe_list,
                    "schema_candidate": not is_user_key,
                })
            else:
                entries.append({
                    "key": dotted,
                    "value": redact_value(dotted, child),
                    "schema_candidate": not is_user_key,
                })
    return entries


def target_from_dict(target_id: str, raw: dict[str, object]) -> TargetSpec:
    """Convert a Nix upgradeCatalog entry or workflow fallback dict into TargetSpec."""
    upstream = raw.get("upstream") if isinstance(raw.get("upstream"), dict) else {}
    probe = raw.get("probe") if isinstance(raw.get("probe"), dict) else {}
    policy = raw.get("policy") if isinstance(raw.get("policy"), dict) else {}
    verification = raw.get("verification") if isinstance(raw.get("verification"), dict) else {}

    packages_list: list[UpstreamPackage] = []
    raw_packages = upstream.get("packages") if isinstance(upstream, dict) else []
    if isinstance(raw_packages, list):
        for pkg in raw_packages:
            if not isinstance(pkg, dict) or not pkg.get("name"):
                continue
            packages_list.append(
                UpstreamPackage(
                    name=str(pkg["name"]),
                    ecosystem=str(pkg.get("ecosystem") or "pypi"),
                    pinned_version=str(pkg["pinned_version"]) if pkg.get("pinned_version") else None,
                    repo=str(pkg["repo"]) if pkg.get("repo") else None,
                    tag_prefix=str(pkg.get("tag_prefix") if pkg.get("tag_prefix") is not None else "v"),
                    changelog_paths=tuple(str(p) for p in (pkg.get("changelog_paths") or ("CHANGELOG.md",))),
                )
            )

    vendored_list: list[VendoredArtifact] = []
    raw_vendored = raw.get("vendored_artifacts")
    if isinstance(raw_vendored, list):
        for item in raw_vendored:
            if not isinstance(item, dict) or not item.get("local_path") or not item.get("upstream_path"):
                continue
            vendored_list.append(
                VendoredArtifact(
                    local_path=str(item["local_path"]),
                    upstream_path=str(item["upstream_path"]),
                    notes=str(item.get("notes") or ""),
                )
            )

    raw_probe_kind = str(probe.get("kind") or "none") if isinstance(probe, dict) else "none"
    try:
        probe_kind = ProbeKind(raw_probe_kind)
    except ValueError:
        probe_kind = ProbeKind.NONE

    raw_telemetry = str(policy.get("telemetry") or "lockdown") if isinstance(policy, dict) else "lockdown"
    try:
        telemetry_policy = TelemetryPolicy(raw_telemetry)
    except ValueError:
        telemetry_policy = TelemetryPolicy.LOCKDOWN

    raw_dev = str(policy.get("dev_mode") or "disabled") if isinstance(policy, dict) else "disabled"
    try:
        dev_mode_policy = DevModePolicy(raw_dev)
    except ValueError:
        dev_mode_policy = DevModePolicy.DISABLED

    tags = tuple(str(t) for t in (raw.get("tags") or (target_id,)))
    if target_id not in tags:
        tags = (*tags, target_id)

    return TargetSpec(
        target_id=target_id,
        display_name=str(raw.get("display_name") or target_id),
        purpose=str(raw.get("purpose") or target_id),
        tags=tags,
        update_strategy=str(raw.get("update_strategy") or "nix-overlay-github"),
        pinned_version=str(raw["pinned_version"]) if raw.get("pinned_version") else None,
        ecosystem=str(upstream.get("ecosystem") or "github") if isinstance(upstream, dict) else "github",
        repo=str(upstream["repo"]) if isinstance(upstream, dict) and upstream.get("repo") else None,
        tag_prefix=str(upstream.get("tag_prefix") if isinstance(upstream, dict) and upstream.get("tag_prefix") is not None else "v"),
        changelog_paths=tuple(str(p) for p in (upstream.get("changelog_paths") or ("CHANGELOG.md",))) if isinstance(upstream, dict) else ("CHANGELOG.md",),
        packages=tuple(packages_list),
        declaration_paths=tuple(str(p) for p in (raw.get("declaration_paths") or ())),
        runtime_config_paths=tuple(str(p) for p in (raw.get("runtime_config_paths") or ())),
        xdg_config_relpaths=tuple(str(p) for p in (raw.get("xdg_config_relpaths") or ())),
        home_config_relpaths=tuple(str(p) for p in (raw.get("home_config_relpaths") or ())),
        profile_subdir=str(raw.get("profile_subdir") or ""),
        vendored_artifacts=tuple(vendored_list),
        probe_kind=probe_kind,
        binaries=tuple(str(b) for b in (probe.get("binaries") or ())) if isinstance(probe, dict) else (),
        settings_module=str(probe["settings_module"]) if isinstance(probe, dict) and probe.get("settings_module") else None,
        python_env_path=str(probe["python_env_path"]) if isinstance(probe, dict) and probe.get("python_env_path") else None,
        health_url=str(probe["health_url"]) if isinstance(probe, dict) and probe.get("health_url") else None,
        telemetry_policy=telemetry_policy,
        dev_mode_policy=dev_mode_policy,
        mutable_config=str(policy.get("mutable_config") or "managed_readonly") if isinstance(policy, dict) else "managed_readonly",
        flake_checks=tuple(str(c) for c in (verification.get("flake_checks") or ())) if isinstance(verification, dict) else (),
        smoke_commands=tuple(str(c) for c in (verification.get("smoke_commands") or ())) if isinstance(verification, dict) else (),
    )


def validate_workflow_data(data: object) -> list[str]:
    """Validate a parameterized workflow JSON mapping against schema v1."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["workflow document must be a JSON object"]

    if data.get("schema_version") != 1:
        errors.append("schema_version must equal 1")
    for req_str in ("workflow_id", "display_name"):
        val = data.get(req_str)
        if not isinstance(val, str) or not val.strip():
            errors.append(f"{req_str} must be a non-empty string")

    selectors = data.get("default_selectors")
    if not isinstance(selectors, list) or not selectors or not all(isinstance(s, str) and s.strip() for s in selectors):
        errors.append("default_selectors must be a non-empty list of strings")

    policy = data.get("policy", {})
    if not isinstance(policy, dict):
        errors.append("policy must be an object")
    else:
        enum_checks = (
            ("release_channel", ReleaseChannel),
            ("approval_mode", ApprovalMode),
            ("telemetry", TelemetryPolicy),
            ("dev_mode", DevModePolicy),
            ("vendored_diff", VendoredDiffPolicy),
        )
        for field_name, enum_cls in enum_checks:
            if field_name in policy:
                val = policy[field_name]
                if isinstance(val, bool) or not isinstance(val, str):
                    errors.append(f"policy.{field_name} must be an enum string, not a boolean")
                else:
                    try:
                        enum_cls(val)
                    except ValueError:
                        allowed = ", ".join(m.value for m in enum_cls)
                        errors.append(f"policy.{field_name} '{val}' not in {{{allowed}}}")

    probe_defaults = data.get("probe_defaults", {})
    if not isinstance(probe_defaults, dict):
        errors.append("probe_defaults must be an object")
    elif "kind" in probe_defaults:
        try:
            ProbeKind(str(probe_defaults["kind"]))
        except ValueError:
            errors.append(f"probe_defaults.kind '{probe_defaults['kind']}' is invalid")

    signal_rules = data.get("signal_rules", {})
    if not isinstance(signal_rules, dict):
        errors.append("signal_rules must be an object mapping bucket names to regex lists")
    else:
        for bucket, patterns in signal_rules.items():
            if not isinstance(patterns, list) or not all(isinstance(p, str) for p in patterns):
                errors.append(f"signal_rules.{bucket} must be a list of regex strings")
                continue
            for pat in patterns:
                try:
                    re.compile(pat)
                except re.error as exc:
                    errors.append(f"signal_rules.{bucket} invalid regex '{pat}': {exc}")

    fallback = data.get("fallback_targets", {})
    if not isinstance(fallback, dict):
        errors.append("fallback_targets must be an object")
    else:
        for tid, raw_target in fallback.items():
            if not isinstance(raw_target, dict):
                errors.append(f"fallback_targets.{tid} must be an object")

    return errors


def load_workflow(path: Path) -> WorkflowConfig:
    """Load and validate a parameterized workflow JSON file."""
    data = json.loads(path.read_text(encoding="utf-8"))
    errors = validate_workflow_data(data)
    if errors:
        raise ValueError(f"invalid workflow config {path}: " + "; ".join(errors))

    policy = data.get("policy", {})
    probe_defaults = data.get("probe_defaults", {})
    raw_rules = data.get("signal_rules", {})
    merged_rules: dict[str, tuple[str, ...]] = {
        k: tuple(v) for k, v in DEFAULT_SIGNAL_PATTERNS.items()
    }
    for bucket, patterns in raw_rules.items():
        existing = merged_rules.get(bucket, ())
        merged_rules[bucket] = (*existing, *(str(p) for p in patterns))

    fallback_targets: dict[str, TargetSpec] = {}
    for tid, raw_target in (data.get("fallback_targets") or {}).items():
        fallback_targets[str(tid)] = target_from_dict(str(tid), raw_target)

    return WorkflowConfig(
        schema_version=int(data["schema_version"]),
        workflow_id=str(data["workflow_id"]),
        display_name=str(data["display_name"]),
        default_selectors=tuple(str(s) for s in data["default_selectors"]),
        release_channel=ReleaseChannel(policy.get("release_channel", ReleaseChannel.STABLE_ONLY.value)),
        approval_mode=ApprovalMode(policy.get("approval_mode", ApprovalMode.AUDIT_FIRST.value)),
        telemetry_policy=TelemetryPolicy(policy.get("telemetry", TelemetryPolicy.LOCKDOWN.value)),
        dev_mode_policy=DevModePolicy(policy.get("dev_mode", DevModePolicy.DISABLED.value)),
        vendored_diff_policy=VendoredDiffPolicy(policy.get("vendored_diff", VendoredDiffPolicy.DIFF_UPSTREAM.value)),
        probe_default=ProbeKind(probe_defaults.get("kind", ProbeKind.CLI_HELP.value)),
        signal_rules=merged_rules,
        fallback_targets=fallback_targets,
    )


def load_nix_upgrade_catalog(workspace: Path, nix_system: str | None = None) -> dict[str, TargetSpec]:
    """Evaluate `.#upgradeCatalog.<system>` from a Nix flake workspace when available."""
    flake_file = workspace / "flake.nix"
    nix_bin = shutil.which("nix")
    if not flake_file.is_file() or not nix_bin:
        return {}

    system = nix_system or detect_nix_system()
    attr = f".#upgradeCatalog.{system}"
    try:
        proc = subprocess.run(
            [nix_bin, "eval", "--json", attr],
            cwd=str(workspace),
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=45,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return {}
        raw = json.loads(proc.stdout)
        if not isinstance(raw, dict):
            return {}
        return {
            str(tid): target_from_dict(str(tid), entry)
            for tid, entry in raw.items()
            if isinstance(entry, dict)
        }
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return {}


def parse_adhoc_target(raw: str) -> TargetSpec:
    """Parse an inline custom selector `<id>=<owner/repo>[:<tag_prefix>]`."""
    name_part, rhs = raw.split("=", 1)
    target_id = name_part.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", target_id):
        raise ValueError(f"invalid target identifier: {target_id}")
    if ":" in rhs:
        repo, tag_prefix = rhs.split(":", 1)
    else:
        repo, tag_prefix = rhs, "v"
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo.strip()):
        raise ValueError(f"invalid GitHub repository '{repo}'; expected owner/repo")
    return TargetSpec(
        target_id=target_id,
        display_name=target_id,
        purpose=f"Ad-hoc GitHub target ({repo.strip()})",
        tags=(target_id,),
        repo=repo.strip(),
        tag_prefix=tag_prefix,
        probe_kind=ProbeKind.BINARY_SURFACE,
        binaries=(target_id,),
        xdg_config_relpaths=(f"{target_id}/config.json", f"{target_id}/config.toml", f"{target_id}/settings.json"),
        home_config_relpaths=(f".{target_id}/config.json", f".{target_id}/settings.json"),
        profile_subdir=target_id,
    )


def resolve_targets(
    catalog: dict[str, TargetSpec],
    selectors: list[str],
) -> list[TargetSpec]:
    """Resolve `<xyz>` selectors against target IDs, package names, Nix tags, and purposes."""
    if not selectors:
        return list(catalog.values())

    resolved: dict[str, TargetSpec] = {}
    for raw_selector in selectors:
        sel = raw_selector.strip()
        if not sel:
            continue
        if "=" in sel:
            spec = parse_adhoc_target(sel)
            resolved[spec.target_id] = spec
            continue

        lower = sel.lower()
        if lower == "all":
            for tid, spec in catalog.items():
                resolved[tid] = spec
            continue

        if lower.startswith("tag:"):
            wanted_tag = lower.split(":", 1)[1].strip()
            for tid, spec in catalog.items():
                if wanted_tag in {t.lower() for t in spec.tags}:
                    resolved[tid] = spec
            continue

        if lower.startswith("purpose:"):
            wanted_term = lower.split(":", 1)[1].strip()
            for tid, spec in catalog.items():
                if wanted_term in spec.purpose.lower() or wanted_term in spec.display_name.lower():
                    resolved[tid] = spec
            continue

        # Bare <xyz>: match target ID, tracked package name, exact tag, or purpose substring.
        matched_any = False
        if lower in catalog:
            resolved[lower] = catalog[lower]
            matched_any = True
        if not matched_any:
            for tid, spec in catalog.items():
                pkg_names = {p.name.lower() for p in spec.packages}
                if lower in pkg_names or lower in {t.lower() for t in spec.tags}:
                    resolved[tid] = spec
                    matched_any = True
        if not matched_any:
            for tid, spec in catalog.items():
                if lower in spec.purpose.lower() or lower in spec.display_name.lower():
                    resolved[tid] = spec
                    matched_any = True
        if not matched_any:
            raise ValueError(
                f"selector '{sel}' matched no target ID, package, tag, or purpose in catalog "
                f"(available IDs: {', '.join(sorted(catalog.keys())) or 'none'})"
            )

    return list(resolved.values())


def parse_semver_tag(tag: str, tag_prefix: str = "") -> tuple[tuple[int, int, int] | None, str, bool]:
    """Return ((major, minor, patch), normalized_version, is_stable) for a Git tag."""
    cleaned = tag.strip()
    if not cleaned:
        return None, "", False
    if tag_prefix:
        if not cleaned.startswith(tag_prefix):
            return None, "", False
        version_part = cleaned[len(tag_prefix):]
    else:
        if re.match(r"^[A-Za-z0-9_-]+-v?\d", cleaned) and not cleaned.startswith("v"):
            return None, "", False
        version_part = cleaned[1:] if cleaned.startswith("v") else cleaned

    match = SEMVER_RE.match(version_part)
    if not match:
        return None, "", False

    major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
    prerelease = match.group(4)
    build_meta = match.group(5)

    is_stable = prerelease is None and not PRERELEASE_TOKEN_RE.search(cleaned)
    if build_meta and PRERELEASE_TOKEN_RE.search(build_meta):
        is_stable = False

    normalized = f"{major}.{minor}.{patch}" + (f"-{prerelease}" if prerelease else "")
    return (major, minor, patch), normalized, is_stable


def parse_plain_semver(raw: str) -> tuple[int, int, int] | None:
    """Parse a plain X.Y.Z version string for comparison."""
    cleaned = raw.strip().lstrip("v")
    match = SEMVER_RE.match(cleaned)
    if not match:
        found = VERSION_EXTRACT_RE.search(cleaned)
        if not found:
            return None
        match = SEMVER_RE.match(found.group(1))
        if not match:
            return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def parse_pypi_stable_version(raw: str) -> tuple[int, int, int] | None:
    """Parse a stable PyPI X.Y.Z version, rejecting PEP 440 prereleases and post-releases."""
    cleaned = raw.strip()
    if PRERELEASE_TOKEN_RE.search(cleaned) or PYPI_PRERELEASE_RE.search(cleaned) or ".post" in cleaned.lower():
        return None
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", cleaned)
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def hex_or_digest_to_sri(digest_or_hex: str) -> str | None:
    """Convert 'sha256:<hex>' or 64-char SHA-256 hex into Nix SRI 'sha256-<base64>'."""
    raw = digest_or_hex.strip()
    if raw.startswith("sha256-"):
        return raw
    if raw.startswith("sha256:"):
        raw = raw.split(":", 1)[1].strip()
    if not re.fullmatch(r"[0-9a-fA-F]{64}", raw):
        return None
    encoded = base64.b64encode(bytes.fromhex(raw)).decode("ascii")
    return f"sha256-{encoded}"


def compute_url_hashes(url: str, timeout_secs: int = 30, max_bytes: int = 300 * 1024 * 1024) -> dict[str, str]:
    """Stream an asset URL and return hex + Nix SRI SHA-256 hashes."""
    req = urllib.request.Request(url, headers={"User-Agent": "agent-skills-upgrade-module/1.0"})
    hasher = hashlib.sha256()
    total = 0
    with urllib.request.urlopen(req, timeout=timeout_secs) as resp:
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"asset exceeds {max_bytes} byte safety limit: {url}")
            hasher.update(chunk)
    digest_hex = hasher.hexdigest()
    sri = hex_or_digest_to_sri(digest_hex) or ""
    return {"sha256_hex": digest_hex, "sri": sri}


def http_get_json(url: str, timeout_secs: int = 20) -> object:
    """Fetch JSON over HTTPS with a descriptive User-Agent."""
    req = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "agent-skills-upgrade-module/1.0"},
    )
    with urllib.request.urlopen(req, timeout=timeout_secs) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def github_api_get_json(endpoint: str, timeout_secs: int = 20) -> object:
    """Fetch GitHub API JSON using authenticated `gh api` when available, else urllib."""
    gh_bin = shutil.which("gh")
    if gh_bin:
        proc = subprocess.run(
            [gh_bin, "api", endpoint],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout_secs,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return json.loads(proc.stdout)

    url = endpoint if endpoint.startswith("https://") else f"https://api.github.com/{endpoint.lstrip('/')}"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "agent-skills-upgrade-module/1.0",
    }
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout_secs) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def github_fetch_raw_file(repo: str, path: str, ref: str = "HEAD", timeout_secs: int = 15) -> str | None:
    """Fetch a raw UTF-8 text file from a GitHub repository at a specific ref."""
    encoded_path = "/".join(urllib.parse.quote(part) for part in path.split("/"))
    endpoint = f"repos/{repo}/contents/{encoded_path}?ref={urllib.parse.quote(ref)}"
    try:
        data = github_api_get_json(endpoint, timeout_secs=timeout_secs)
        if isinstance(data, dict) and data.get("encoding") == "base64" and isinstance(data.get("content"), str):
            return base64.b64decode(data["content"]).decode("utf-8", errors="replace")
    except Exception:
        pass
    return None


def classify_release_notes(
    body: str,
    tag: str,
    signal_rules: dict[str, tuple[str, ...]] | None = None,
) -> dict[str, list[dict[str, str]]]:
    """Classify release note lines into configured signal buckets."""
    rules = signal_rules or DEFAULT_SIGNAL_PATTERNS
    compiled = {
        bucket: [re.compile(pat, re.IGNORECASE) for pat in patterns]
        for bucket, patterns in rules.items()
    }
    buckets: dict[str, list[dict[str, str]]] = {bucket: [] for bucket in compiled}
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("<!--"):
            continue
        cleaned = re.sub(r"^[-*+]\s+", "", line)
        if len(cleaned) > 320:
            cleaned = cleaned[:317] + "..."
        item = {"release": tag, "note": cleaned}
        for bucket, regexes in compiled.items():
            if any(rx.search(cleaned) for rx in regexes):
                buckets[bucket].append(item)
    return buckets


def extract_changelog_delta(
    changelog_text: str,
    since_tuple: tuple[int, int, int] | None,
    latest_tuple: tuple[int, int, int],
) -> str:
    """Slice versioned sections from CHANGELOG.md strictly newer than `since_tuple` up to `latest_tuple`."""
    header_re = re.compile(r"^#{1,3}\s+\[?v?(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)\]?")
    collected: list[str] = []
    capturing = False
    sections_captured = 0

    for line in changelog_text.splitlines():
        m = header_re.match(line.strip())
        if m:
            ver_str = m.group(1)
            parsed, _, is_stable = parse_semver_tag(ver_str, "")
            if parsed is None:
                capturing = False
                continue
            if since_tuple is not None and parsed <= since_tuple:
                break
            if is_stable and parsed <= latest_tuple:
                capturing = True
                sections_captured += 1
                if sections_captured > 25:
                    break
            else:
                capturing = False
        if capturing:
            collected.append(line)
    return "\n".join(collected)


def audit_github_releases(
    target_id: str,
    repo: str,
    tag_prefix: str,
    changelog_paths: tuple[str, ...],
    since_version: str | None = None,
    max_releases: int = 30,
    hash_mode: HashMode = HashMode.SKIP,
    changelog_mode: ChangelogMode = ChangelogMode.INCLUDE,
    signal_rules: dict[str, tuple[str, ...]] | None = None,
) -> dict[str, object]:
    """Query GitHub releases, resolve latest stable version, and scour version-delta changelogs."""
    per_page = min(max(max_releases * 2, 40), 100)
    raw_releases = github_api_get_json(f"repos/{repo}/releases?per_page={per_page}")
    if not isinstance(raw_releases, list):
        raise ValueError(f"unexpected GitHub releases payload for {repo}")

    since_tuple = parse_plain_semver(since_version) if since_version else None
    stable_releases: list[tuple[tuple[int, int, int], dict[str, object]]] = []
    skipped_prereleases: list[dict[str, str]] = []

    for rel in raw_releases:
        if not isinstance(rel, dict) or rel.get("draft"):
            continue
        tag = str(rel.get("tag_name") or "")
        sem_tuple, normalized, is_tag_stable = parse_semver_tag(tag, tag_prefix)
        if sem_tuple is None:
            continue
        if rel.get("prerelease") or not is_tag_stable:
            skipped_prereleases.append({
                "tag": tag,
                "version": normalized,
                "published_at": str(rel.get("published_at") or ""),
            })
            continue
        stable_releases.append((sem_tuple, {
            "tag": tag,
            "version": normalized,
            "published_at": str(rel.get("published_at") or ""),
            "html_url": str(rel.get("html_url") or ""),
            "body": str(rel.get("body") or ""),
            "assets": rel.get("assets") if isinstance(rel.get("assets"), list) else [],
        }))

    stable_releases.sort(key=lambda item: item[0], reverse=True)
    if not stable_releases:
        return {
            "target_id": target_id,
            "repo": repo,
            "latest_stable": None,
            "skipped_newer_prereleases": skipped_prereleases[:10],
            "error": f"no stable releases matching prefix '{tag_prefix}' found in recent releases",
        }

    latest_tuple, latest_rel = stable_releases[0]
    newer_prereleases = [
        p for p in skipped_prereleases
        if (parse_plain_semver(p["version"]) or (0, 0, 0)) >= latest_tuple
    ]

    delta_releases: list[dict[str, object]] = []
    for sem_tuple, rel_info in stable_releases:
        if since_tuple is not None and sem_tuple <= since_tuple:
            break
        delta_releases.append(rel_info)
        if len(delta_releases) >= max_releases:
            break
    if not delta_releases:
        delta_releases = [latest_rel]

    active_rules = signal_rules or DEFAULT_SIGNAL_PATTERNS
    aggregated_signals: dict[str, list[dict[str, str]]] = {bucket: [] for bucket in active_rules}
    for rel_info in delta_releases:
        classified = classify_release_notes(str(rel_info["body"]), str(rel_info["tag"]), signal_rules=active_rules)
        for key, items in classified.items():
            aggregated_signals.setdefault(key, []).extend(items)

    if changelog_mode is ChangelogMode.INCLUDE:
        for ch_path in changelog_paths:
            raw_ch = github_fetch_raw_file(repo, ch_path, ref=str(latest_rel["tag"]))
            if not raw_ch:
                raw_ch = github_fetch_raw_file(repo, ch_path, ref="HEAD")
            if raw_ch:
                changelog_excerpt = extract_changelog_delta(raw_ch, since_tuple, latest_tuple)
                if changelog_excerpt:
                    ch_signals = classify_release_notes(
                        changelog_excerpt,
                        f"{ch_path}@{latest_rel['tag']}",
                        signal_rules=active_rules,
                    )
                    for key, items in ch_signals.items():
                        existing_notes = {x["note"] for x in aggregated_signals.get(key, [])}
                        for item in items:
                            if item["note"] not in existing_notes:
                                aggregated_signals.setdefault(key, []).append(item)
                break

    assets_out: list[dict[str, object]] = []
    for asset in latest_rel["assets"]:  # type: ignore[index]
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        dl_url = str(asset.get("browser_download_url") or "")
        digest = str(asset.get("digest") or "")
        sri = hex_or_digest_to_sri(digest) if digest else None
        entry: dict[str, object] = {
            "name": name,
            "url": dl_url,
            "size": asset.get("size"),
            "sri": sri,
        }
        if (
            not sri
            and hash_mode is HashMode.EXTRACT_OR_COMPUTE
            and dl_url
            and name.endswith((".tar.gz", ".tgz", ".zip", ".tar.xz"))
        ):
            try:
                computed = compute_url_hashes(dl_url)
                entry["sri"] = computed["sri"]
                entry["sha256_hex"] = computed["sha256_hex"]
            except Exception as exc:
                entry["hash_error"] = str(exc)
        assets_out.append(entry)

    update_available = bool(since_tuple is not None and latest_tuple > since_tuple)
    return {
        "target_id": target_id,
        "ecosystem": "github",
        "repo": repo,
        "since_version": since_version,
        "latest_stable": {
            "version": latest_rel["version"],
            "tag": latest_rel["tag"],
            "published_at": latest_rel["published_at"],
            "url": latest_rel["html_url"],
            "assets": assets_out,
        },
        "update_available": update_available,
        "skipped_newer_prereleases": newer_prereleases[:10],
        "releases_scanned": [
            {"tag": r["tag"], "version": r["version"], "published_at": r["published_at"]}
            for r in delta_releases
        ],
        "signals": aggregated_signals,
    }


def audit_pypi_package(
    pkg: UpstreamPackage,
    since_version: str | None = None,
    max_releases: int = 30,
    changelog_mode: ChangelogMode = ChangelogMode.INCLUDE,
    signal_rules: dict[str, tuple[str, ...]] | None = None,
) -> dict[str, object]:
    """Query PyPI JSON API for latest stable version and enrich with GitHub changelog signals."""
    raw = http_get_json(f"https://pypi.org/pypi/{urllib.parse.quote(pkg.name)}/json")
    if not isinstance(raw, dict):
        raise ValueError(f"unexpected PyPI payload for {pkg.name}")

    releases = raw.get("releases") if isinstance(raw.get("releases"), dict) else {}
    stable_versions: list[tuple[tuple[int, int, int], str]] = []
    skipped_prereleases: list[str] = []
    for ver_str, files in releases.items():
        if not isinstance(files, list) or not files:
            continue
        if all(isinstance(f, dict) and f.get("yanked") for f in files):
            continue
        parsed = parse_pypi_stable_version(str(ver_str))
        if parsed is None:
            skipped_prereleases.append(str(ver_str))
            continue
        stable_versions.append((parsed, str(ver_str)))

    stable_versions.sort(key=lambda pair: pair[0], reverse=True)
    if not stable_versions:
        return {
            "package": pkg.name,
            "ecosystem": "pypi",
            "latest_stable": None,
            "error": f"no stable PyPI releases found for {pkg.name}",
        }

    latest_tuple, latest_ver = stable_versions[0]
    effective_since = since_version or pkg.pinned_version
    since_tuple = parse_plain_semver(effective_since) if effective_since else None
    update_available = bool(since_tuple is not None and latest_tuple > since_tuple)

    result: dict[str, object] = {
        "package": pkg.name,
        "ecosystem": "pypi",
        "since_version": effective_since,
        "latest_stable": {
            "version": latest_ver,
            "tag": f"{pkg.tag_prefix}{latest_ver}",
            "url": f"https://pypi.org/project/{pkg.name}/{latest_ver}/",
        },
        "update_available": update_available,
        "skipped_prereleases_sample": sorted(skipped_prereleases)[-10:],
    }

    if pkg.repo:
        try:
            gh_report = audit_github_releases(
                target_id=pkg.name,
                repo=pkg.repo,
                tag_prefix=pkg.tag_prefix,
                changelog_paths=pkg.changelog_paths,
                since_version=effective_since,
                max_releases=max_releases,
                hash_mode=HashMode.SKIP,
                changelog_mode=changelog_mode,
                signal_rules=signal_rules,
            )
            result["github_repo"] = pkg.repo
            result["releases_scanned"] = gh_report.get("releases_scanned", [])
            result["signals"] = gh_report.get("signals", {})
        except Exception as exc:
            result["github_audit_error"] = str(exc)

    return result


def audit_npm_package(
    pkg: UpstreamPackage,
    since_version: str | None = None,
) -> dict[str, object]:
    """Query npm registry metadata for latest stable version."""
    raw = http_get_json(f"https://registry.npmjs.org/{urllib.parse.quote(pkg.name)}")
    if not isinstance(raw, dict):
        raise ValueError(f"unexpected npm payload for {pkg.name}")

    versions = raw.get("versions") if isinstance(raw.get("versions"), dict) else {}
    stable_versions: list[tuple[tuple[int, int, int], str]] = []
    for ver_str in versions.keys():
        parsed, normalized, is_stable = parse_semver_tag(str(ver_str), "")
        if parsed is not None and is_stable:
            stable_versions.append((parsed, normalized))

    stable_versions.sort(key=lambda pair: pair[0], reverse=True)
    if not stable_versions:
        return {"package": pkg.name, "ecosystem": "npm", "latest_stable": None, "error": "no stable npm versions"}

    latest_tuple, latest_ver = stable_versions[0]
    effective_since = since_version or pkg.pinned_version
    since_tuple = parse_plain_semver(effective_since) if effective_since else None
    return {
        "package": pkg.name,
        "ecosystem": "npm",
        "since_version": effective_since,
        "latest_stable": {
            "version": latest_ver,
            "tag": f"{pkg.tag_prefix}{latest_ver}",
            "url": f"https://www.npmjs.com/package/{pkg.name}/v/{latest_ver}",
        },
        "update_available": bool(since_tuple is not None and latest_tuple > since_tuple),
    }


def audit_target_releases(
    spec: TargetSpec,
    since_version: str | None = None,
    max_releases: int = 30,
    hash_mode: HashMode = HashMode.SKIP,
    changelog_mode: ChangelogMode = ChangelogMode.INCLUDE,
    signal_rules: dict[str, tuple[str, ...]] | None = None,
) -> dict[str, object]:
    """Audit all upstream releases for a single TargetSpec across GitHub, PyPI, or npm."""
    if spec.update_strategy == "local-stub":
        return {
            "target_id": spec.target_id,
            "update_strategy": spec.update_strategy,
            "update_available": False,
            "note": "intentional local stub; skipping remote upstream upgrade unless explicitly overridden",
        }

    if spec.packages:
        package_reports: list[dict[str, object]] = []
        for idx, pkg in enumerate(spec.packages):
            pkg_since = since_version if (since_version and idx == 0) else pkg.pinned_version
            if pkg.ecosystem == "pypi":
                package_reports.append(
                    audit_pypi_package(
                        pkg,
                        since_version=pkg_since,
                        max_releases=max_releases,
                        changelog_mode=changelog_mode,
                        signal_rules=signal_rules,
                    )
                )
            elif pkg.ecosystem == "npm":
                package_reports.append(audit_npm_package(pkg, since_version=pkg_since))
            elif pkg.repo:
                package_reports.append(
                    audit_github_releases(
                        target_id=pkg.name,
                        repo=pkg.repo,
                        tag_prefix=pkg.tag_prefix,
                        changelog_paths=pkg.changelog_paths,
                        since_version=pkg_since,
                        max_releases=max_releases,
                        hash_mode=hash_mode,
                        changelog_mode=changelog_mode,
                        signal_rules=signal_rules,
                    )
                )
        any_update = any(bool(r.get("update_available")) for r in package_reports)
        return {
            "target_id": spec.target_id,
            "display_name": spec.display_name,
            "update_strategy": spec.update_strategy,
            "update_available": any_update,
            "packages": package_reports,
        }

    if not spec.repo:
        return {
            "target_id": spec.target_id,
            "error": "target defines neither upstream.repo nor upstream.packages",
        }

    return audit_github_releases(
        target_id=spec.target_id,
        repo=spec.repo,
        tag_prefix=spec.tag_prefix,
        changelog_paths=spec.changelog_paths,
        since_version=since_version or spec.pinned_version,
        max_releases=max_releases,
        hash_mode=hash_mode,
        changelog_mode=changelog_mode,
        signal_rules=signal_rules,
    )


def diff_vendored_artifacts(
    spec: TargetSpec,
    workspace: Path,
    upstream_ref: str,
) -> dict[str, object]:
    """Diff vendored local files against upstream files at a specific Git tag or ref."""
    if not spec.vendored_artifacts:
        return {"target_id": spec.target_id, "upstream_ref": upstream_ref, "artifacts": []}
    if not spec.repo:
        raise ValueError(f"target '{spec.target_id}' has vendored_artifacts but no upstream.repo")

    import_line_re = re.compile(r"^\s*(?:from\s+[A-Za-z0-9_.]+\s+)?import\s+.+$")
    results: list[dict[str, object]] = []
    for artifact in spec.vendored_artifacts:
        local_file = workspace / artifact.local_path
        local_text = local_file.read_text(encoding="utf-8", errors="replace") if local_file.is_file() else ""
        upstream_text = github_fetch_raw_file(spec.repo, artifact.upstream_path, ref=upstream_ref)
        if upstream_text is None:
            results.append({
                "local_path": artifact.local_path,
                "upstream_path": artifact.upstream_path,
                "status": "upstream_not_found",
                "notes": artifact.notes,
            })
            continue

        local_imports = {line.strip() for line in local_text.splitlines() if import_line_re.match(line)}
        upstream_imports = {line.strip() for line in upstream_text.splitlines() if import_line_re.match(line)}
        diff_lines = list(
            difflib.unified_diff(
                local_text.splitlines(),
                upstream_text.splitlines(),
                fromfile=f"local/{artifact.local_path}",
                tofile=f"upstream@{upstream_ref}/{artifact.upstream_path}",
                lineterm="",
                n=2,
            )
        )
        results.append({
            "local_path": artifact.local_path,
            "upstream_path": artifact.upstream_path,
            "status": "identical" if not diff_lines else "diverged",
            "notes": artifact.notes,
            "imports_added_upstream": sorted(upstream_imports - local_imports),
            "imports_removed_upstream": sorted(local_imports - upstream_imports),
            "diff_line_count": len(diff_lines),
            "diff_preview": diff_lines[:80],
        })
    return {
        "target_id": spec.target_id,
        "repo": spec.repo,
        "upstream_ref": upstream_ref,
        "artifacts": results,
    }


def extract_wrapper_details(script_text: str, expected_names: tuple[str, ...]) -> tuple[dict[str, object], list[str]]:
    """Extract exported env vars and candidate wrapped binary paths from a shell wrapper."""
    dynamic_prefixes = tuple(f"{n.upper().replace('-', '_')}_" for n in expected_names if n)
    known_prefixes = ("CLAUDE_", "CODEX_", "AGY_", "ANTIGRAVITY_", "OPENCODE_", "GEMINI_", "AIDER_", "FASTMCP_", "MCPGATEWAY_") + dynamic_prefixes
    env_vars: dict[str, object] = {}
    for match in SHELL_EXPORT_RE.finditer(script_text):
        key = match.group(1)
        val = next((g for g in match.groups()[1:] if g is not None), "")
        if ENV_PRIVACY_RE.search(key) or ENV_DEV_RE.search(key) or key.startswith(known_prefixes):
            env_vars[key] = redact_value(key, val)
    for match in WRAP_SET_RE.finditer(script_text):
        key = match.group(1)
        val = next((g for g in match.groups()[1:] if g is not None), "")
        env_vars[key] = redact_value(key, val)

    candidates: list[str] = []
    for line in script_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if "exec " in stripped or "--add-flags" in stripped or "wrapProgram" in stripped:
            for path_match in EXEC_PATH_RE.finditer(stripped):
                candidates.append(path_match.group(1))

    expected_set = set(expected_names) | {f".{n}-wrapped" for n in expected_names}
    prioritized: list[str] = []
    secondary: list[str] = []
    for cand in candidates:
        base = os.path.basename(cand)
        if base in expected_set or base.endswith(".js"):
            prioritized.append(cand)
        elif "profile-router" not in base:
            secondary.append(cand)
    return env_vars, prioritized + secondary


def classify_install_owner(chain: list[str]) -> str:
    """Classify which package manager or installer owns an executable chain."""
    for item in chain:
        if item.startswith("/nix/store/"):
            return "nix"
    for item in chain:
        lower = item.lower()
        if "/cellar/" in lower or "/homebrew/" in lower or "linuxbrew" in lower:
            return "homebrew"
        if "/node_modules/" in lower or "/.npm" in lower or "/pnpm/" in lower or "/.bun/" in lower:
            return "npm"
        if "/uv/tools/" in lower or "/pipx/venvs/" in lower:
            return "uv-or-pipx"
        if "/.cargo/bin/" in lower:
            return "cargo"
    if chain:
        home = str(Path.home())
        if any(p.startswith(f"{home}/.local/") or p.startswith(f"{home}/.") for p in chain):
            return "vendor-local"
    return "system"


def trace_executable(entry_path: Path, expected_names: tuple[str, ...]) -> dict[str, object]:
    """Follow symlinks and shell wrappers to locate the underlying payload binary."""
    chain: list[str] = []
    wrapper_env: dict[str, object] = {}
    visited: set[str] = set()
    current = entry_path

    for _ in range(12):
        curr_str = str(current)
        if curr_str in visited or not current.exists():
            break
        visited.add(curr_str)
        chain.append(curr_str)

        if current.is_symlink():
            try:
                resolved_step = (current.parent / os.readlink(current)).resolve()
                current = resolved_step
                continue
            except OSError:
                break

        if not current.is_file():
            break

        try:
            size = current.stat().st_size
            with current.open("rb") as fh:
                head = fh.read(4096)
        except OSError:
            break

        is_shell_wrapper = head.startswith(b"#!") and any(
            sh in head.splitlines()[0] for sh in (b"sh", b"bash", b"zsh", b"dash")
        )
        if is_shell_wrapper and size <= 262144:
            text = current.read_text(encoding="utf-8", errors="replace")
            envs, next_paths = extract_wrapper_details(text, expected_names)
            wrapper_env.update(envs)

            wrapped_sibling = current.parent / f".{current.name}-wrapped"
            if wrapped_sibling.is_file():
                current = wrapped_sibling
                continue

            advanced = False
            for cand in next_paths:
                cand_path = Path(cand)
                if cand_path.is_file() and str(cand_path) not in visited:
                    current = cand_path
                    advanced = True
                    break
            if advanced:
                continue
        break

    payload = chain[-1] if chain else str(entry_path)
    return {
        "entrypoint": str(entry_path),
        "payload_binary": payload,
        "chain": chain,
        "install_owner": classify_install_owner(chain),
        "wrapper_env": wrapper_env,
    }


def safe_probe_env() -> dict[str, str]:
    """Build a telemetry-disabled environment for read-only CLI version/help probes."""
    env = os.environ.copy()
    env.update({
        "DO_NOT_TRACK": "1",
        "OTEL_SDK_DISABLED": "true",
        "OTEL_TRACES_EXPORTER": "none",
        "OTEL_METRICS_EXPORTER": "none",
        "OTEL_LOGS_EXPORTER": "none",
        "DISABLE_TELEMETRY": "1",
        "DISABLE_AUTOUPDATER": "1",
        "CODEX_DISABLE_TELEMETRY": "1",
        "CODEX_DISABLE_UPDATE_CHECK": "1",
        "AGY_CLI_DISABLE_TELEMETRY": "true",
        "AGY_CLI_DISABLE_UPDATE_CHECK": "true",
        "OPENCODE_TELEMETRY_ENABLED": "false",
        "FASTMCP_ENABLE_TELEMETRY": "false",
        "GOTELEMETRY": "off",
        "CI": "1",
        "TERM": "dumb",
    })
    return env


def query_installed_version(binary_path: str) -> dict[str, str | None]:
    """Run `<binary> --version` safely and parse a semantic version."""
    try:
        proc = subprocess.run(
            [binary_path, "--version"],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            env=safe_probe_env(),
            timeout=5,
            check=False,
        )
        combined = f"{proc.stdout}\n{proc.stderr}".strip()
        first_line = combined.splitlines()[0].strip() if combined else ""
        match = VERSION_EXTRACT_RE.search(combined)
        return {
            "raw": first_line or None,
            "semver": match.group(1) if match else None,
        }
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"raw": f"error: {exc}", "semver": None}


def expand_config_path(raw: str) -> Path:
    """Expand `~` and `$XDG_CONFIG_HOME` style paths safely."""
    home = Path.home()
    xdg_config = Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
    if raw.startswith("~/.config/"):
        return xdg_config / raw[len("~/.config/"):]
    if raw.startswith("~/"):
        return home / raw[2:]
    return Path(raw).expanduser()


def load_config_file(path: Path) -> dict[str, object]:
    """Parse JSON, TOML, dotenv, or YAML-like config file into redacted flattened entries."""
    suffix = path.suffix.lower()
    raw_text = path.read_text(encoding="utf-8", errors="replace")
    fmt = suffix.lstrip(".") or "text"

    if suffix == ".json":
        parsed = json.loads(raw_text)
        if path.name == ".claude.json" and isinstance(parsed, dict):
            parsed = {k: v for k, v in parsed.items() if k in ("mcpServers", "telemetry", "autoUpdates", "hasCompletedOnboarding")}
        return {
            "path": str(path),
            "format": fmt,
            "is_symlink": path.is_symlink(),
            "entries": flatten_config(parsed),
        }
    if suffix == ".toml" and tomllib is not None:
        parsed = tomllib.loads(raw_text)
        return {
            "path": str(path),
            "format": fmt,
            "is_symlink": path.is_symlink(),
            "entries": flatten_config(parsed),
        }

    entries: list[dict[str, object]] = []
    for line in raw_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        m = re.match(r"^([A-Za-z0-9_.-]+)\s*[:=]\s*(.*)$", stripped)
        if m:
            k, v = m.group(1), m.group(2).strip().strip("\"'")
            entries.append({
                "key": k,
                "value": redact_value(k, v),
                "schema_candidate": True,
            })
    return {
        "path": str(path),
        "format": fmt,
        "is_symlink": path.is_symlink(),
        "entries": entries,
    }


def discover_config_files(spec: TargetSpec) -> list[dict[str, object]]:
    """Locate active runtime configuration files for a target across explicit, XDG, and profile paths."""
    home = Path.home()
    xdg_config = Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
    candidates: list[Path] = [expand_config_path(p) for p in spec.runtime_config_paths]

    for rel in spec.xdg_config_relpaths:
        candidates.append(xdg_config / rel)
    for rel in spec.home_config_relpaths:
        candidates.append(home / rel)

    profiles_root = xdg_config / "profiles"
    if spec.profile_subdir and profiles_root.is_dir():
        for prof_dir in sorted(profiles_root.iterdir()):
            sub = prof_dir / spec.profile_subdir
            if sub.is_dir():
                for fname in ("settings.json", "config.toml", "opencode.json", "config.json", ".claude.json"):
                    candidates.append(sub / fname)

    seen_paths: set[str] = set()
    results: list[dict[str, object]] = []
    for cand in candidates:
        key = str(cand)
        if key in seen_paths or not cand.is_file():
            continue
        seen_paths.add(key)
        try:
            results.append(load_config_file(cand))
        except Exception as exc:
            results.append({
                "path": key,
                "format": cand.suffix.lstrip("."),
                "is_symlink": cand.is_symlink(),
                "parse_error": str(exc),
                "entries": [],
            })
    return results


def scan_workspace_declarations(workspace: Path, specs: list[TargetSpec]) -> dict[str, list[dict[str, object]]]:
    """Scan a declarative repository for target pins when Nix catalog declarations are absent."""
    declarations: dict[str, list[dict[str, object]]] = {s.target_id: [] for s in specs}
    if not workspace.is_dir():
        return declarations

    for spec in specs:
        for rel in spec.declaration_paths:
            fpath = workspace / rel
            if not fpath.is_file():
                continue
            text = fpath.read_text(encoding="utf-8", errors="replace")
            ver_match = re.search(r'\bversion\s*=\s*"([^"]+)"', text)
            declarations[spec.target_id].append({
                "file": rel,
                "declared_version": spec.pinned_version or (ver_match.group(1) if ver_match else None),
                "update_strategy": spec.update_strategy,
                "is_local_stub": spec.update_strategy == "local-stub",
            })

    missing_specs = [s for s in specs if not declarations[s.target_id]]
    if not missing_specs:
        return declarations

    candidate_files: list[Path] = []
    for root, dirs, files in os.walk(workspace):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("node_modules", "result", "target", "dist", "venv", ".venv")]
        if len(Path(root).relative_to(workspace).parts) > 5:
            dirs[:] = []
            continue
        for fname in files:
            if fname.endswith(".nix") or fname in ("Brewfile", "mise.toml", ".tool-versions", "package.json", "pyproject.toml"):
                candidate_files.append(Path(root) / fname)

    for fpath in sorted(candidate_files):
        try:
            if fpath.stat().st_size > 512 * 1024:
                continue
            text = fpath.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rel = str(fpath.relative_to(workspace))
        for spec in missing_specs:
            fname_stem = fpath.stem.lower()
            mentions_repo = bool(spec.repo and spec.repo.lower() in text.lower())
            mentions_pname = bool(re.search(rf'\bpname\s*=\s*"{re.escape(spec.target_id)}"', text))
            is_named_overlay = fpath.suffix == ".nix" and fname_stem in (spec.target_id, *spec.binaries)
            if not (mentions_repo or mentions_pname or is_named_overlay):
                continue
            ver_match = re.search(r'\bversion\s*=\s*"([^"]+)"', text)
            has_fetch = "fetchurl" in text or "fetchFromGitHub" in text or "releases/download" in text
            is_stub = bool(mentions_pname and not has_fetch and ("writeText" in text or "writeShell" in text))
            declarations[spec.target_id].append({
                "file": rel,
                "declared_version": ver_match.group(1) if ver_match else spec.pinned_version,
                "update_strategy": "local-stub" if is_stub else spec.update_strategy,
                "is_local_stub": is_stub,
            })

    return declarations


def discover_targets(
    specs: list[TargetSpec],
    workspace: Path | None = None,
) -> dict[str, object]:
    """Discover installed binaries, provenance, configs, and declarative pins for resolved targets."""
    home = Path.home()
    extra_bins = [home / ".local" / "bin"]
    ws_decls = scan_workspace_declarations(workspace, specs) if workspace else {}

    report: list[dict[str, object]] = []
    for spec in specs:
        found_bins: list[dict[str, object]] = []
        seen_entries: set[str] = set()
        for bname in spec.binaries:
            which_hit = shutil.which(bname)
            candidates = [Path(which_hit)] if which_hit else []
            for extra in extra_bins:
                cand = extra / bname
                if cand.exists():
                    candidates.append(cand)
            for entry in candidates:
                key = str(entry)
                if key in seen_entries:
                    continue
                seen_entries.add(key)
                trace = trace_executable(entry, spec.binaries)
                payload_name = os.path.basename(str(trace["payload_binary"]))
                if spec.target_id == "gemini" and "agy" in payload_name:
                    trace["delegates_to"] = "agy"
                ver_info = query_installed_version(str(trace["payload_binary"]))
                if not ver_info["semver"] and str(trace["entrypoint"]) != str(trace["payload_binary"]):
                    ver_info = query_installed_version(str(trace["entrypoint"]))
                trace["version"] = ver_info
                found_bins.append(trace)

        configs = discover_config_files(spec)
        decls = ws_decls.get(spec.target_id, [])
        report.append({
            "target_id": spec.target_id,
            "display_name": spec.display_name,
            "purpose": spec.purpose,
            "tags": list(spec.tags),
            "update_strategy": spec.update_strategy,
            "pinned_version": spec.pinned_version,
            "upstream_repo": spec.repo,
            "tag_prefix": spec.tag_prefix,
            "upstream_packages": [
                {"name": p.name, "ecosystem": p.ecosystem, "pinned_version": p.pinned_version, "repo": p.repo}
                for p in spec.packages
            ],
            "probe_kind": spec.probe_kind.value,
            "installed_binaries": found_bins,
            "config_files": configs,
            "workspace_declarations": decls,
            "vendored_artifacts": [
                {"local_path": v.local_path, "upstream_path": v.upstream_path, "notes": v.notes}
                for v in spec.vendored_artifacts
            ],
            "verification": {
                "flake_checks": list(spec.flake_checks),
                "smoke_commands": list(spec.smoke_commands),
            },
        })

    return {"targets": report}


def scan_binary_surface(
    binary_path: Path,
    candidate_needles: set[str],
    max_bytes: int = 250 * 1024 * 1024,
) -> tuple[set[str], set[str]]:
    """Stream a binary to collect uppercase env tokens and match candidate config keys."""
    env_tokens: set[str] = set()
    remaining: dict[str, bytes] = {
        needle: needle.encode("ascii", errors="ignore")
        for needle in candidate_needles
        if needle
    }
    matched_needles: set[str] = set()
    overlap = b""
    read_bytes = 0

    with binary_path.open("rb") as fh:
        while read_bytes < max_bytes:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            read_bytes += len(chunk)
            buf = overlap + chunk
            safe_end = len(buf) - 128 if len(chunk) == 1024 * 1024 else len(buf)
            window = buf[:safe_end]
            for m in UPPER_ENV_TOKEN_RE.finditer(window):
                env_tokens.add(m.group(1).decode("ascii"))

            if remaining:
                buf_lower = buf.lower()
                newly_found = [key for key, pat in remaining.items() if pat in buf_lower]
                for key in newly_found:
                    matched_needles.add(key)
                    del remaining[key]

            overlap = buf[max(0, len(buf) - 128):]

    return env_tokens, matched_needles


def capture_cli_help(binary_path: str) -> dict[str, object]:
    """Capture `--help` flags safely without triggering interactive sessions or telemetry."""
    try:
        proc = subprocess.run(
            [binary_path, "--help"],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            env=safe_probe_env(),
            timeout=5,
            check=False,
        )
        text = f"{proc.stdout}\n{proc.stderr}"
        flags = sorted(set(re.findall(r"(--[a-z0-9][a-z0-9-]{1,50})", text, flags=re.IGNORECASE)))
        dev_flags = [f for f in flags if re.search(r"(dev|debug|inspect|experimen|feature|offline|local|code-mode|mcp)", f, re.I)]
        privacy_flags = [f for f in flags if re.search(r"(telemet|analytic|update|privacy|survey|memory|otel|track)", f, re.I)]
        return {
            "exit_code": proc.returncode,
            "all_flags_count": len(flags),
            "dev_and_feature_flags": dev_flags,
            "privacy_and_update_flags": privacy_flags,
        }
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"error": str(exc), "dev_and_feature_flags": [], "privacy_and_update_flags": []}


def probe_binary_surface(
    spec: TargetSpec | None,
    binary_override: Path | None = None,
    extra_config_files: list[Path] | None = None,
) -> dict[str, object]:
    """Inspect a binary's CLI flags, env switches, and potentially stale config keys."""
    trace: dict[str, object] | None = None
    if binary_override:
        expected = spec.binaries if spec else (binary_override.name,)
        trace = trace_executable(binary_override, expected)
    elif spec:
        for bname in spec.binaries:
            hit = shutil.which(bname) or (
                str(Path.home() / ".local" / "bin" / bname)
                if (Path.home() / ".local" / "bin" / bname).exists()
                else None
            )
            if hit:
                trace = trace_executable(Path(hit), spec.binaries)
                break

    if not trace:
        raise ValueError("target binary not found; specify --binary PATH or install the target first")

    payload = Path(str(trace["payload_binary"]))
    configs: list[dict[str, object]] = discover_config_files(spec) if spec else []
    for extra in extra_config_files or []:
        if extra.is_file():
            configs.append(load_config_file(extra))

    candidate_variants: dict[str, tuple[str, ...]] = {}
    all_needles: set[str] = set()
    for cfg in configs:
        entries = cfg.get("entries", [])
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict) or not entry.get("schema_candidate", True):
                continue
            key_path = str(entry.get("key") or "")
            if key_path.startswith("env.") or not key_path:
                continue
            leaf = key_path.rsplit(".", 1)[-1]
            snake_leaf = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", leaf).lower()
            camel_leaf = re.sub(r"_([a-z])", lambda m: m.group(1).upper(), leaf).lower()
            kebab_leaf = snake_leaf.replace("_", "-")
            variants = tuple(dict.fromkeys(v for v in (leaf.lower(), snake_leaf, camel_leaf, kebab_leaf) if len(v) >= 3))
            candidate_variants[key_path] = variants
            all_needles.update(variants)

    env_tokens, matched_needles = scan_binary_surface(payload, all_needles)

    agent_prefixes = (
        "CLAUDE_", "CODEX_", "AGY_", "ANTIGRAVITY_", "OPENCODE_", "GEMINI_", "AIDER_",
        "OTEL_", "DO_NOT_TRACK", "DISABLE_", "ENABLE_", "GOTELEMETRY", "FASTMCP_",
    )
    privacy_env_candidates = sorted(
        tok for tok in env_tokens
        if ENV_PRIVACY_RE.search(tok) and (tok.startswith(agent_prefixes) or "_" in tok)
    )
    dev_env_candidates = sorted(
        tok for tok in env_tokens
        if ENV_DEV_RE.search(tok) and tok.startswith(agent_prefixes)
    )

    configured_env: dict[str, object] = dict(trace.get("wrapper_env", {}))  # type: ignore[arg-type]
    unmatched_keys: list[dict[str, object]] = []
    for cfg in configs:
        entries = cfg.get("entries", [])
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            key_path = str(entry.get("key") or "")
            if key_path.startswith("env."):
                configured_env[key_path.split(".", 1)[1]] = entry.get("value")
                continue
            if not entry.get("schema_candidate", True):
                continue
            variants = candidate_variants.get(key_path, ())
            if variants and not any(v in matched_needles for v in variants):
                unmatched_keys.append({
                    "config_file": cfg.get("path"),
                    "key": key_path,
                    "value": entry.get("value"),
                    "reason": "leaf identifier not found in payload binary strings; verify against schema/changelog",
                })

    return {
        "target_id": spec.target_id if spec else payload.name,
        "probe_kind": ProbeKind.BINARY_SURFACE.value,
        "trace": trace,
        "cli_help": capture_cli_help(str(payload)),
        "configured_env_switches": configured_env,
        "binary_privacy_env_candidates": privacy_env_candidates[:120],
        "unset_privacy_env_candidates": [t for t in privacy_env_candidates if t not in configured_env][:80],
        "binary_dev_env_candidates": dev_env_candidates[:120],
        "unset_dev_env_candidates": [t for t in dev_env_candidates if t not in configured_env][:80],
        "unmatched_config_keys": unmatched_keys,
    }


def probe_python_pydantic_settings(
    spec: TargetSpec,
    extra_config_files: list[Path] | None = None,
) -> dict[str, object]:
    """Introspect a Python Pydantic BaseSettings class against active dotenv/config files."""
    if not spec.settings_module or ":" not in spec.settings_module:
        raise ValueError(f"target '{spec.target_id}' missing settings_module (expected module:Class)")

    python_bin = Path(spec.python_env_path) / "bin" / "python" if spec.python_env_path else Path(sys.executable)
    if not python_bin.is_file():
        python_bin = Path(sys.executable)

    inspector = (
        "import importlib, importlib.metadata, json, sys\n"
        "specs = [s.strip() for s in sys.argv[1].split(',') if ':' in s]\n"
        "fields = {}\n"
        "for spec in specs:\n"
        "    mod_name, cls_name = spec.split(':', 1)\n"
        "    mod = importlib.import_module(mod_name)\n"
        "    cls = getattr(mod, cls_name)\n"
        "    prefix = str((getattr(cls, 'model_config', None) or {}).get('env_prefix') or '').upper()\n"
        "    for name, field in cls.model_fields.items():\n"
        "        env_key = f'{prefix}{name.upper()}'\n"
        "        aliases = [env_key]\n"
        "        if getattr(field, 'alias', None):\n"
        "            aliases.append(str(field.alias).upper())\n"
        "        va = getattr(field, 'validation_alias', None)\n"
        "        if va is not None:\n"
        "            for c in getattr(va, 'choices', [va]):\n"
        "                aliases.append(str(c).upper())\n"
        "        default_val = None if str(field.default) == 'PydanticUndefined' else repr(field.default)\n"
        "        fields[env_key] = {\n"
        "            'aliases': sorted(set(aliases)),\n"
        "            'default': default_val,\n"
        "            'description': (field.description or '')[:200],\n"
        "        }\n"
        "versions = {}\n"
        "for pkg in sys.argv[2:]:\n"
        "    try:\n"
        "        versions[pkg] = importlib.metadata.version(pkg)\n"
        "    except importlib.metadata.PackageNotFoundError:\n"
        "        versions[pkg] = None\n"
        "print(json.dumps({'fields': fields, 'installed_packages': versions}))\n"
    )

    pkg_names = [p.name for p in spec.packages]
    proc = subprocess.run(
        [str(python_bin), "-c", inspector, spec.settings_module, *pkg_names],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        env=safe_probe_env(),
        timeout=20,
        check=False,
    )
    if proc.returncode != 0:
        raise ValueError(f"failed to introspect {spec.settings_module} using {python_bin}: {proc.stderr.strip()}")

    introspected = json.loads(proc.stdout)
    fields_map: dict[str, dict[str, object]] = introspected.get("fields", {})
    all_valid_env: set[str] = set()
    for fname, meta in fields_map.items():
        all_valid_env.add(fname)
        for alias in meta.get("aliases", []):  # type: ignore[union-attr]
            all_valid_env.add(str(alias).upper())

    configs = discover_config_files(spec)
    for extra in extra_config_files or []:
        if extra.is_file():
            configs.append(load_config_file(extra))

    wrapper_allowed = {"DO_NOT_TRACK", "OTEL_SDK_DISABLED", "OTEL_TRACES_EXPORTER", "OTEL_METRICS_EXPORTER", "OTEL_LOGS_EXPORTER"}
    configured_env: dict[str, object] = {}
    unmatched_env_keys: list[dict[str, object]] = []

    for cfg in configs:
        if cfg.get("format") not in ("env", "dotenv", "text"):
            continue
        for entry in cfg.get("entries", []):  # type: ignore[union-attr]
            if not isinstance(entry, dict):
                continue
            key = str(entry.get("key") or "").upper()
            configured_env[key] = entry.get("value")
            if key not in all_valid_env and key not in wrapper_allowed:
                unmatched_env_keys.append({
                    "config_file": cfg.get("path"),
                    "key": key,
                    "value": entry.get("value"),
                    "reason": f"not present in {spec.settings_module}.model_fields or aliases",
                })

    privacy_fields = sorted(k for k in fields_map if ENV_PRIVACY_RE.search(k))
    unset_privacy = [k for k in privacy_fields if k not in configured_env]
    meta_fields = {k: configured_env.get(k, f"<default:{fields_map[k]['default']}>") for k in sorted(fields_map) if k.startswith("META_MAX_")}

    health_status = check_loopback_health(spec.health_url) if spec.health_url else None
    return {
        "target_id": spec.target_id,
        "probe_kind": ProbeKind.PYTHON_PYDANTIC_SETTINGS.value,
        "settings_module": spec.settings_module,
        "python_bin": str(python_bin),
        "installed_packages": introspected.get("installed_packages", {}),
        "configured_env": configured_env,
        "unmatched_env_keys": unmatched_env_keys,
        "meta_limits_effective": meta_fields,
        "privacy_fields_count": len(privacy_fields),
        "unset_privacy_fields": unset_privacy[:60],
        "health": health_status,
    }


def check_loopback_health(url: str) -> dict[str, object]:
    """Query a local loopback health endpoint without contacting remote hosts."""
    parsed = urllib.parse.urlparse(url)
    if parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        return {"url": url, "status": "skipped_non_loopback"}
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "agent-skills-upgrade-module/1.0"})
        with urllib.request.urlopen(req, timeout=3) as resp:
            body = resp.read(1024).decode("utf-8", errors="replace").strip()
            return {"url": url, "http_status": resp.status, "body_preview": body[:200]}
    except Exception as exc:
        return {"url": url, "status": "unreachable", "error": str(exc)}


def probe_target(
    spec: TargetSpec | None,
    binary_override: Path | None = None,
    extra_config_files: list[Path] | None = None,
) -> dict[str, object]:
    """Dispatch runtime probing according to the target's configured ProbeKind."""
    if binary_override is not None:
        return probe_binary_surface(spec, binary_override=binary_override, extra_config_files=extra_config_files)
    if spec is None:
        raise ValueError("probe requires a resolved target or --binary PATH")
    if spec.probe_kind is ProbeKind.PYTHON_PYDANTIC_SETTINGS:
        return probe_python_pydantic_settings(spec, extra_config_files=extra_config_files)
    if spec.probe_kind is ProbeKind.BINARY_SURFACE:
        return probe_binary_surface(spec, extra_config_files=extra_config_files)
    if spec.probe_kind is ProbeKind.CLI_HELP:
        for bname in spec.binaries:
            hit = shutil.which(bname)
            if hit:
                trace = trace_executable(Path(hit), spec.binaries)
                return {
                    "target_id": spec.target_id,
                    "probe_kind": ProbeKind.CLI_HELP.value,
                    "trace": trace,
                    "version": query_installed_version(str(trace["payload_binary"])),
                    "cli_help": capture_cli_help(str(trace["payload_binary"])),
                }
        return {"target_id": spec.target_id, "probe_kind": ProbeKind.CLI_HELP.value, "status": "binary_not_found"}
    if spec.probe_kind is ProbeKind.SERVICE_HEALTH:
        return {
            "target_id": spec.target_id,
            "probe_kind": ProbeKind.SERVICE_HEALTH.value,
            "configs": discover_config_files(spec),
            "health": check_loopback_health(spec.health_url) if spec.health_url else None,
        }
    return {"target_id": spec.target_id, "probe_kind": ProbeKind.NONE.value, "configs": discover_config_files(spec)}


def render_markdown(data: dict[str, object], mode: str) -> str:
    """Render concise Markdown output for human review."""
    lines: list[str] = []
    if mode == "discover":
        targets = data.get("targets", [])
        lines.append(f"# Discovered Upgrade Targets ({len(targets) if isinstance(targets, list) else 0})")
        for item in targets if isinstance(targets, list) else []:
            if not isinstance(item, dict):
                continue
            tags = ", ".join(f"`{t}`" for t in item.get("tags", []))
            lines.append(f"\n## `{item['target_id']}` — {item['display_name']}")
            lines.append(f"- **Purpose**: {item['purpose']}")
            lines.append(f"- **Tags**: {tags} | **Strategy**: `{item['update_strategy']}` | **Pinned**: `{item.get('pinned_version')}`")
            for b in item.get("installed_binaries", []):
                ver = b.get("version", {})
                lines.append(
                    f"- **Binary**: `{b['entrypoint']}` → `{b['payload_binary']}` "
                    f"(owner: `{b['install_owner']}`, version: `{ver.get('semver') or ver.get('raw') or 'unknown'}`)"
                )
            for cfg in item.get("config_files", []):
                lines.append(f"- **Config**: `{cfg['path']}` ({len(cfg.get('entries', []))} entries)")
        return "\n".join(lines) + "\n"
    return "```json\n" + json.dumps(data, indent=2) + "\n```\n"


def build_catalog(
    workspace: Path | None,
    workflow: WorkflowConfig | None,
    nix_system: str | None = None,
) -> dict[str, TargetSpec]:
    """Assemble the target catalog by merging workflow fallbacks with live Nix upgradeCatalog metadata."""
    catalog: dict[str, TargetSpec] = {}
    if workflow:
        catalog.update(workflow.fallback_targets)
    if workspace:
        nix_targets = load_nix_upgrade_catalog(workspace, nix_system=nix_system)
        catalog.update(nix_targets)
    return catalog


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workflow", type=Path, help="path to parameterized workflow JSON config")
    parser.add_argument("--nix-system", help="override Nix system triple (e.g. aarch64-darwin)")
    sub = parser.add_subparsers(dest="command", required=True)

    disc = sub.add_parser("discover", help="resolve and inventory targets by ID, package, or Nix tag")
    disc.add_argument("--workspace", type=Path, help="declarative repo/dotfiles root")
    disc.add_argument("--selector", action="append", default=[], help="target ID, package name, tag:<tag>, purpose:<term>, or id=owner/repo[:prefix]")
    disc.add_argument("--format", choices=[m.value for m in OutputFormat], default=OutputFormat.JSON.value)

    rel = sub.add_parser("releases", help="audit stable upstream releases across GitHub, PyPI, or npm")
    rel.add_argument("--workspace", type=Path, help="declarative repo/dotfiles root")
    rel.add_argument("--selector", action="append", default=[], help="target selector(s)")
    rel.add_argument("--since", help="override installed semver to bound changelog delta")
    rel.add_argument("--max-releases", type=int, default=30)
    rel.add_argument("--hash-mode", choices=[m.value for m in HashMode], default=HashMode.SKIP.value)
    rel.add_argument("--changelog-mode", choices=[m.value for m in ChangelogMode], default=ChangelogMode.INCLUDE.value)
    rel.add_argument("--format", choices=[m.value for m in OutputFormat], default=OutputFormat.JSON.value)

    probe = sub.add_parser("probe", help="probe runtime binary, Pydantic settings, CLI help, or service health")
    probe.add_argument("--workspace", type=Path, help="declarative repo/dotfiles root")
    probe.add_argument("--selector", action="append", default=[], help="target selector(s)")
    probe.add_argument("--binary", type=Path, help="explicit binary path override")
    probe.add_argument("--config-file", type=Path, action="append", default=[], help="additional config file to cross-check")
    probe.add_argument("--format", choices=[m.value for m in OutputFormat], default=OutputFormat.JSON.value)

    vdiff = sub.add_parser("vendored-diff", help="diff vendored upstream artifacts against a target release tag")
    vdiff.add_argument("--workspace", type=Path, required=True, help="declarative repo/dotfiles root")
    vdiff.add_argument("--selector", action="append", default=[], help="target selector(s)")
    vdiff.add_argument("--ref", required=True, help="upstream Git tag or ref (e.g. v1.1.4)")
    vdiff.add_argument("--format", choices=[m.value for m in OutputFormat], default=OutputFormat.JSON.value)

    val = sub.add_parser("validate-workflow", help="validate a parameterized workflow JSON config")
    val.add_argument("workflow_path", type=Path, help="workflow JSON file to validate")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "validate-workflow":
            raw = json.loads(args.workflow_path.read_text(encoding="utf-8"))
            errors = validate_workflow_data(raw)
            if errors:
                for err in errors:
                    sys.stderr.write(f"error: {err}\n")
                return 1
            sys.stdout.write(json.dumps({"valid": True, "workflow": str(args.workflow_path)}, indent=2) + "\n")
            return 0

        workflow = load_workflow(args.workflow.expanduser().resolve()) if args.workflow else None
        ws = args.workspace.expanduser().resolve() if getattr(args, "workspace", None) else None
        catalog = build_catalog(ws, workflow, nix_system=args.nix_system)
        selectors = list(args.selector) if args.selector else (list(workflow.default_selectors) if workflow else [])

        if args.command == "discover":
            specs = resolve_targets(catalog, selectors)
            result: dict[str, object] = discover_targets(specs, workspace=ws)
            if workflow:
                result["workflow_id"] = workflow.workflow_id
        elif args.command == "releases":
            specs = resolve_targets(catalog, selectors)
            hash_mode = HashMode(args.hash_mode)
            changelog_mode = ChangelogMode(args.changelog_mode)
            rules = workflow.signal_rules if workflow else None
            reports = [
                audit_target_releases(
                    spec,
                    since_version=args.since,
                    max_releases=args.max_releases,
                    hash_mode=hash_mode,
                    changelog_mode=changelog_mode,
                    signal_rules=rules,
                )
                for spec in specs
            ]
            result = reports[0] if len(reports) == 1 else {"reports": reports}
        elif args.command == "vendored-diff":
            specs = resolve_targets(catalog, selectors)
            diffs = [diff_vendored_artifacts(spec, ws, args.ref) for spec in specs]  # type: ignore[arg-type]
            result = diffs[0] if len(diffs) == 1 else {"diffs": diffs}
        else:
            bpath = args.binary.expanduser().resolve() if args.binary else None
            extra_cfgs = [p.expanduser().resolve() for p in args.config_file]
            if bpath is not None and not selectors:
                result = probe_target(None, binary_override=bpath, extra_config_files=extra_cfgs)
            else:
                specs = resolve_targets(catalog, selectors)
                probes = [probe_target(spec, binary_override=bpath, extra_config_files=extra_cfgs) for spec in specs]
                result = probes[0] if len(probes) == 1 else {"probes": probes}

        if OutputFormat(args.format) is OutputFormat.MARKDOWN:
            sys.stdout.write(render_markdown(result, args.command))
        else:
            json.dump(result, sys.stdout, indent=2)
            sys.stdout.write("\n")
        return 0
    except (OSError, ValueError, urllib.error.URLError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
