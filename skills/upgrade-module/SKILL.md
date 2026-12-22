---
name: upgrade-module
description: >-
  Upgrades and hardens declaratively managed Home Manager modules and packages
  selected by package ID, Nix metadata tag, or software purpose (`upgrade-xyz`).
  Resolves Nix `upgradeCatalog` metadata or workspace declarations, audits
  stable upstream releases across GitHub, PyPI, and npm, diffs vendored
  artifacts, probes binaries or Pydantic settings for deprecated keys and
  telemetry knobs, and presents an audit report and redacted diff before
  applying changes. Use when upgrading any managed Nix/Home Manager module,
  MCP server, gateway, or tagged package group (for example `mcp-servers`,
  `ai-agents`, or `contextforge`). Do NOT use for authoring system prompts,
  creating Agent Skills, or updating general application library dependencies.
argument-hint: "<selector...> [--workflow PATH] [--workspace PATH] [--apply]"
license: MIT
compatibility: Requires Python 3.11+; uses nix and gh CLIs when available.
metadata:
  version: "1.0.0"
---

# Home Manager Module Upgrade Engine

Audit, upgrade, and harden declaratively managed Home Manager modules and
packages to their latest **stable** releases using Nix metadata tagging
(`upgradeCatalog.<system>`) and parameterized workflow configs.

Resolve `<skill-dir>` from this loaded `SKILL.md` directory and run
`<skill-dir>/scripts/upgrade_engine.py`, never assuming the working directory
is the skill directory. For workflow config schema details and Nix catalog
conventions, read [references/workflow-config-schema.md](references/workflow-config-schema.md).

---

## Core Invariants and Abstention

1. **Stable Releases Only**: Reject drafts, prereleases, and prerelease tags
   (`alpha`, `beta`, `rc`, `canary`, `nightly`, `preview`, `dev`, `insiders`,
   `snapshot`) across GitHub, PyPI, and npm.
2. **Audit-First Confirmation Gate**: Execute Steps 1–4 and wait for explicit
   user confirmation before mutating overlays, lockfiles, or configs, unless
   the user explicitly requested immediate application (`--apply`).
3. **Respect Installation Provenance**: Upgrade exclusively through the owning
   mechanism (`nix-overlay-github`, `nix-overlay-npm`, `uv2nix-pyproject`,
   `flake-input`, `nixpkgs`, or package manager). Never overwrite an intentional
   `local-stub` derivation without explicit instruction.
4. **Vendored Artifact Guard**: Whenever a target declares `vendored_artifacts`,
   diff every vendored file against the target upstream release tag before
   bumping versions to catch import or API breaks (such as `orjson` → `meteorjson`).
5. **Privacy and Config Hygiene**: Enforce the workflow's telemetry policy
   (`lockdown` disables outbound telemetry, OTEL exporters, analytics, and
   auto-updaters) and purge deprecated config keys from both declarative
   templates and mutable activation-merged runtime files.
6. **Zero Credential Exposure**: Never print unredacted secrets, tokens,
   passwords, or credentialed URLs in reports or diffs.

---

## Workflow

### Step 1 — Resolve Targets via Nix Metadata or Workflow Profile

Run discovery against the current workspace using a `<xyz>` selector (target
ID, package name, `tag:<tag>`, `purpose:<term>`, or `id=owner/repo[:prefix]`),
optionally passing a parameterized `--workflow` config (built-in profiles live
under `<skill-dir>/profiles/{generic,agents,contextforge}.json`):

```bash
python3 "<skill-dir>/scripts/upgrade_engine.py" \
  --workflow "<skill-dir>/profiles/generic.json" \
  discover --workspace "$PWD" --selector "<xyz>"
```

Inspect each resolved target's `update_strategy`, `pinned_version`,
`upstream_packages`, `declaration_paths`, `runtime_config_paths`,
`vendored_artifacts`, `probe_kind`, and `verification.flake_checks`.

### Step 2 — Audit Upstream Stable Releases and Vendored Drift

Query upstream releases across `(installed_version, latest_stable]`:

```bash
python3 "<skill-dir>/scripts/upgrade_engine.py" \
  --workflow "<workflow-path>" \
  releases --workspace "$PWD" --selector "<xyz>" \
  --hash-mode extract_or_compute
```

For targets with `vendored_artifacts`, diff local vendored files against the
target upstream release tag:

```bash
python3 "<skill-dir>/scripts/upgrade_engine.py" \
  --workflow "<workflow-path>" \
  vendored-diff --workspace "$PWD" --selector "<xyz>" --ref "<target-tag>"
```

Inspect all extracted changelog signal buckets (`stale_and_deprecated`,
`privacy_and_telemetry`, `dev_mode_and_features`, `breaking_changes`) across
every intermediate version, plus `imports_added_upstream` /
`imports_removed_upstream` on vendored files.

### Step 3 — Probe Runtime Surface

Run the target's configured probe (`binary-surface`, `python-pydantic-settings`,
`cli-help`, or `service-health`):

```bash
python3 "<skill-dir>/scripts/upgrade_engine.py" \
  --workflow "<workflow-path>" \
  probe --workspace "$PWD" --selector "<xyz>"
```

Reconcile `unmatched_config_keys` / `unmatched_env_keys`, unset telemetry or
observability switches, and breaking defaults against Step 2's changelog notes.

### Step 4 — Present Audit Report and Proposed Diff (Confirmation Gate)

Present a structured report per target before modifying files:
1. **Release & Provenance Summary**: Installed → latest stable version, skipped
   prereleases, owning strategy/files, and verified SRI hashes or lockfile delta.
2. **Stale Config & Migration Plan**: Deprecated/removed keys, required
   platform/runtime knobs, and vendored artifact adaptations.
3. **Privacy & Safety Delta**: Telemetry/observability controls and dev-mode
   decisions (when enabled by the workflow policy).
4. **Proposed Diff & Verification Plan**: Redacted diff preview, upgrade
   commands, and declared `flake_checks` / `smoke_commands`.

Wait for explicit confirmation unless immediate application was requested.

### Step 5 — Apply, Re-Probe, and Verify

Once confirmed:
1. Apply updates via the owning mechanism (`overlays/*.nix`, `uv lock`,
   `flake.lock`, or module options) and adapt any diverged `vendored_artifacts`.
2. Run repository formatting and declared verification checks (`nix fmt`,
   `nix flake check`, and unit tests).
3. Re-run `probe` against the upgraded artifact to verify zero newly
   deprecated keys or newly introduced outbound telemetry switches.
4. Report verified vs unverified runtime checks explicitly (e.g., if host
   activation via `darwin-rebuild switch` remains pending).

---

## Representative Examples

- **Tag-based upgrade**: *"Upgrade everything tagged `mcp-servers` in this dotfiles repo."* → Runs `discover --selector tag:mcp-servers`, audits `drawio-mcp`, `github-mcp-server`, `temporal-mcp`, `blender-mcp`, and `fivetran-mcp-server`, computes hashes, and presents the confirmation diff.
- **Specialized composite workflow**: *"Upgrade `contextforge` using the contextforge profile."* → Runs `--workflow profiles/contextforge.json` across `mcp-contextforge-gateway` and `fastmcp-remote`, diffs vendored CPEX plugins, probes `mcpgateway.config:Settings`, and checks `gateway.env` limits and telemetry.
- **Boundary case (`local-stub` target)**: Target declares `update_strategy = "local-stub"` (such as offline `opencode`). The engine reports `update_available: false` and abstains from replacing the local derivation with a remote binary.
- **Out of scope**: *"Bump `serde` and `tokio` in `Cargo.toml` for my backend service"* → Do not activate; this skill manages declarative Home Manager / system tool modules rather than application code dependencies.
