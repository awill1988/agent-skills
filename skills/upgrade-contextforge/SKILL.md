---
name: upgrade-contextforge
description: >-
  Audits and upgrades declaratively managed ContextForge MCP gateway stacks
  (`mcp-contextforge-gateway`, `fastmcp-remote`, `uv2nix` lockfiles,
  `gateway.env`, and vendored CPEX plugins) against latest stable PyPI and
  GitHub releases. Introspects `mcpgateway.config:Settings` for deprecated or
  missing environment keys, diffs vendored plugins against upstream tags,
  enforces telemetry/observability lockdown and inbound `_meta` bounds, and
  presents an audit report and proposed diff before applying changes. Use when
  upgrading ContextForge, refreshing `uv.lock`, auditing `gateway.env`, or
  investigating `_meta` / protocol / plugin regressions after a release. Do NOT
  use for coding agent CLIs or unrelated application Python packages.
argument-hint: "[--workspace PATH] [--since VERSION] [--apply]"
license: MIT
compatibility: Requires Python 3.11+; uses nix, uv, and gh CLIs when available.
metadata:
  version: "1.0.0"
---

# ContextForge MCP Gateway Upgrades and Hardening

Upgrade and harden a declaratively managed ContextForge MCP gateway
(`mcp-contextforge-gateway`, `fastmcp-remote`, `gateway.env`, and vendored
plugins) to the latest **stable** releases via the parameterized
`upgrade-module` workflow (`workflow.json`).

Resolve `<skill-dir>` from this loaded `SKILL.md` directory and run
`<skill-dir>/scripts/audit_contextforge.py`, never assuming the working
directory is the skill directory. Consult
[references/contextforge-upgrade-rubric.md](references/contextforge-upgrade-rubric.md)
during Step 3 for `_meta` limits, Pydantic `Settings` drift, vendored plugin
compatibility, telemetry lockdown, and Alembic rollback checks.

---

## Core Invariants and Abstention

1. **Stable Releases Only**: Reject prerelease and yanked distributions on PyPI
   and GitHub (`alpha`, `beta`, `rc`, `dev`, `post` pre-tags) for both
   `mcp-contextforge-gateway` and `fastmcp-remote`.
2. **Audit-First Confirmation Gate**: Execute Steps 1–4 and wait for explicit
   user confirmation before modifying `pyproject.toml`, `uv.lock`, Nix modules,
   or vendored plugins, unless immediate application was requested (`--apply`).
3. **Vendored Plugin Import Guard**: Always diff declared vendored plugins
   against the target `IBM/mcp-context-forge` release tag and verify imports
   inside the target Python virtualenv before activation.
4. **Telemetry & Observability Lockdown**: Enforce explicit opt-outs across
   both `gateway.env` and the `fastmcp-remote` client wrapper (`OBSERVABILITY_ENABLED=false`,
   `OTEL_ENABLE_OBSERVABILITY=false`, `OTEL_SDK_DISABLED=true`,
   `CPEX_CONTROL_TELEMETRY_ENABLED=false`, `FASTMCP_ENABLE_TELEMETRY=false`,
   `DO_NOT_TRACK=1`).
5. **Bounded `_meta` Limits**: Never revert `META_MAX_DEPTH` to the upstream
   default of `2` on multi-client proxy gateways; preserve bounded CWE-400
   limits (`META_MAX_DEPTH >= 8`, `META_MAX_KEYS >= 64`, `META_MAX_BYTES >= 16384`).
6. **Zero Credential Exposure**: Never print `JWT_SECRET_KEY`,
   `AUTH_ENCRYPTION_SECRET`, gateway tokens, or `mcpgw-bridge.env` secrets.

---

## Workflow

### Step 1 — Discover ContextForge Pins, Configs, and Vendored Plugins

```bash
python3 "<skill-dir>/scripts/audit_contextforge.py" discover --workspace "$PWD"
```

Verify the resolved `contextforge` target from Nix `upgradeCatalog` (or
fallback config): pinned `mcp-contextforge-gateway` and `fastmcp-remote`
versions, `declaration_paths`, `runtime_config_paths`, `vendored_artifacts`,
and `verification.flake_checks`.

### Step 2 — Audit Upstream Stable Releases and Vendored Plugin Drift

Query PyPI + GitHub releases across `(installed, latest_stable]` for both
`mcp-contextforge-gateway` and `fastmcp-remote`:

```bash
python3 "<skill-dir>/scripts/audit_contextforge.py" releases --workspace "$PWD"
```

Diff vendored plugins against the target upstream tag:

```bash
python3 "<skill-dir>/scripts/audit_contextforge.py" vendored-diff \
  --workspace "$PWD" --ref "v<target_gateway_version>"
```

Inspect all breaking-change signals (`META_MAX_*`, `PROMPT_RENDER_*`, `UAID_*`,
`A2A`, `alembic`, `meteorjson`/`orjson`, protocol modes) and any added/removed
imports in vendored plugins.

### Step 3 — Introspect Pydantic `Settings` and Runtime Health

Cross-check `gateway.env` against the virtualenv's `mcpgateway.config:Settings`:

```bash
python3 "<skill-dir>/scripts/audit_contextforge.py" probe-settings --workspace "$PWD"
```

Evaluate findings against
[references/contextforge-upgrade-rubric.md](references/contextforge-upgrade-rubric.md):
- Flag and plan removal/migration of any `unmatched_env_keys`.
- Verify `meta_limits_effective`, telemetry opt-outs, platform-specific knobs
  (such as macOS `PROMPT_RENDER_ALLOW_INPROCESS_DEV=true`), and A2A routing.

### Step 4 — Present Audit Report and Proposed Diff (Confirmation Gate)

Present a structured report covering:
1. **Package Delta**: `mcp-contextforge-gateway` and `fastmcp-remote` old → new
   stable versions, skipped prereleases, and Alembic migration/rollback notes.
2. **Vendored Plugin Delta**: Import/API changes required while preserving local
   plugin behavior.
3. **Config & Privacy Delta**: `gateway.env` and `client-wrapper.sh.tpl`
   additions, removals, and `_meta` bounds.
4. **Proposed Diff & Verification Commands**: Exact `uv lock`, `nix fmt`,
   `nix flake check`, and post-activation smoke checks (`mcpgw-diag`,
   `mcpgw-status`, `mcpgw-bridges`).

Wait for explicit confirmation unless immediate application was requested.

### Step 5 — Apply, Re-Probe, and Verify

Once confirmed:
1. Update `pyproject.toml`, run `uv lock`, adapt vendored plugins, and update
   Nix module options/templates.
2. Format (`nix fmt`) and run contract checks (`nix flake check`, including
   `checks.<system>.contextforge` and `checks.<system>.upgrade-catalog`).
3. Re-run `probe-settings` against the newly built virtualenv to confirm zero
   unrecognized `gateway.env` keys and clean plugin imports.
4. Report live host activation (`darwin-rebuild switch` / `home-manager switch`)
   and post-activation `mcpgw-diag` + MCP tool call verification status explicitly.

---

## Representative Examples

- **Default audit-first invocation**: *"Audit my ContextForge gateway setup for latest stable updates, vendored plugin breaks, `_meta` limits, and telemetry lockdowns."* → Runs Steps 1–4 across `mcp-contextforge-gateway` and `fastmcp-remote`, surfaces `orjson` → `meteorjson` and `PROMPT_RENDER_ALLOW_INPROCESS_DEV` deltas, and waits for confirmation.
- **Immediate upgrade**: *"Upgrade ContextForge in this dotfiles repo to latest stable, refresh uv.lock, and run flake checks."* → Applies updates, regenerates `uv.lock`, runs `nix flake check`, and reports activation steps.
- **Boundary case (prerelease + Alembic migration)**: PyPI publishes `1.2.0a1` above `1.1.4` and `1.1.4` includes an Alembic migration requiring `alembic downgrade <rev>` on rollback. The skill targets `1.1.4` (skipping `1.2.0a1`) and calls out the backup and downgrade revision before apply.
- **Out of scope**: *"Upgrade Claude Code and Codex CLIs"* → Do not activate; route coding agent CLIs to `upgrade-agents` or `upgrade-module`.
