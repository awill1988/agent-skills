# ContextForge Upgrade and Hardening Rubric

Use this checklist when auditing any `mcp-contextforge-gateway` or
`fastmcp-remote` version delta.

## 1. Inbound `_meta` Limits and Proxy Compatibility

ContextForge validates inbound MCP `_meta` via `validate_meta_data()` before
dispatching tool calls to upstream servers:

| Env Var | Upstream Default | Recommended Local Bound | Why |
|---|---|---|---|
| `META_MAX_DEPTH` | `2` | `8` | `_check_depth` counts leaf primitives inside dicts; default `2` rejects any 2-level nested client `_meta` object with `-32602 INVALID_PARAMS`. |
| `META_MAX_KEYS` | `16` | `64` | Accommodates multi-client/proxy metadata keys while remaining bounded (CWE-400). |
| `META_MAX_BYTES` | `4096` | `16384` | Prevents truncation/rejection of larger client envelopes while bounding payload size. |

Also verify the `fastmcp-remote` client wrapper exports:
- `DO_NOT_TRACK=1`
- `OTEL_SDK_DISABLED=true`, `OTEL_TRACES_EXPORTER=none`, `OTEL_METRICS_EXPORTER=none`, `OTEL_LOGS_EXPORTER=none`
- `FASTMCP_ENABLE_TELEMETRY=false`

## 2. Pydantic `Settings` Surface Drift

Run `audit_contextforge.py probe-settings` against the target virtualenv to
cross-check every variable in `gateway.env` against
`mcpgateway.config.Settings.model_fields` (and aliases):

- **Unrecognized keys**: Remove retired/renamed env vars from the Nix module
  and `gateway.env` generator so startup remains warning-free.
- **Platform-specific knobs**: On macOS (`ENVIRONMENT=development`), check
  whether `PROMPT_RENDER_ALLOW_INPROCESS_DEV=true` is required (introduced in
  `v1.1.4`).
- **Unused subsystems**: Keep `MCPGATEWAY_A2A_ENABLED=false` on local personal
  gateways unless A2A cross-gateway routing is explicitly configured with
  `UAID_ALLOWED_DOMAINS`.

## 3. Vendored Plugin Compatibility

Always run `audit_contextforge.py vendored-diff --workspace "$PWD" --ref v<target>`
before bumping `pyproject.toml`:

- Check `imports_added_upstream` and `imports_removed_upstream` (for example,
  `v1.1.4` replaced `orjson` with `meteorjson`).
- Verify local enhancements (such as LRU eviction via `OrderedDict` and
  `ttl: 0`) are preserved while adopting upstream dependency/API changes.
- Verify every vendored plugin imports cleanly inside the newly built
  `contextforge-gateway-env` Python interpreter before activation.

## 4. Telemetry and Observability Lockdown

Ensure `gateway.env` explicitly locks down all observability/telemetry surfaces:
- `OBSERVABILITY_ENABLED=false`
- `OTEL_ENABLE_OBSERVABILITY=false`
- `OTEL_SDK_DISABLED=true`
- `OTEL_TRACES_EXPORTER=none`, `OTEL_METRICS_EXPORTER=none`, `OTEL_LOGS_EXPORTER=none`
- `CPEX_CONTROL_TELEMETRY_ENABLED=false`, `CPEX_CONTROL_TELEMETRY_DB_ENABLED=false`
- `DO_NOT_TRACK=1`

## 5. Database Migrations and Rollback Gate

Inspect release notes across `(installed, target]` for Alembic migrations and
backward-incompatible schema changes:
- Back up `~/.local/share/contextforge/gateway.db` before switching if a
  release notes destructive or non-reversible migrations.
- Note any required `alembic downgrade <rev>` step in the audit report if
  rollback would otherwise fail.
