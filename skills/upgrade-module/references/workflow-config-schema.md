# Workflow Config and Nix Metadata Contract

This reference specifies the parameterized workflow JSON schema consumed by
`scripts/upgrade_engine.py` and the Nix `upgradeCatalog` metadata contract
exposed by Home Manager flakes.

## Architecture Overview

### Structure

```mermaid
flowchart TD
    OV["overlays/*.nix\npassthru.upgrade"] --> HM["Home Manager Module\nupgrade.targets.<id>"]
    HM --> CAT["flake.nix\nupgradeCatalog.<system>"]
    WF["workflow.json\nParameterized Profile"] --> ENG["upgrade_engine.py"]
    CAT -->|"nix eval --json"| ENG
    ENG --> AUDIT["Release & Vendored Diff Audit"]
    ENG --> PROBE["Surface Probe\n(binary | pydantic | cli | health)"]
```

### Interactions

```mermaid
sequenceDiagram
    participant Caller as upgrade-<xyz> Skill / User
    participant Engine as upgrade_engine.py
    participant Nix as flake.nix upgradeCatalog
    participant Upstream as GitHub / PyPI / npm

    Caller->>Engine: discover / releases / probe / vendored-diff
    Engine->>Nix: nix eval --json .#upgradeCatalog.<system>
    Nix-->>Engine: target specs + tags + declaration_paths + vendored_artifacts
    Engine->>Upstream: stable-only release & changelog query
    Upstream-->>Engine: version delta + signals + SRI hashes + upstream files
    Engine-->>Caller: redacted JSON / Markdown audit report
```

### Lifecycle

```mermaid
stateDiagram-v2
    [*] --> Discover
    Discover --> AuditUpstream: targets resolved
    Discover --> Abstain: local-stub or empty match
    AuditUpstream --> ProbeRuntime: stable delta collected
    ProbeRuntime --> GateConfirmation: report + redacted diff ready
    GateConfirmation --> Apply: user confirms
    GateConfirmation --> [*]: user declines
    Apply --> ReProbe: package + config updated
    ReProbe --> Verified: checks + post-probe pass
    Verified --> [*]
```

## Selector Resolution (`--selector <xyz>`)

`upgrade_engine.py` resolves selectors in deterministic order:

1. `id=owner/repo[:tag_prefix]` — constructs an ad-hoc GitHub target.
2. `all` — selects every target in the assembled catalog.
3. `tag:<tag>` — matches targets whose Nix `tags` list contains `<tag>`.
4. `purpose:<term>` — matches targets whose `purpose` or `display_name` contains `<term>`.
5. Bare `<xyz>` — matches exact `target_id`, then tracked `upstream.packages[].name`, then exact tag in `tags`, then substring in `purpose` / `display_name`.

## Parameterized Workflow JSON Schema (`schema_version: 1`)

Workflow configs avoid boolean policy flags; every policy uses explicit domain enum strings:

| Field | Type | Allowed Values / Contract |
|---|---|---|
| `schema_version` | integer | `1` |
| `workflow_id` | string | Stable workflow identifier (e.g. `agents`, `contextforge`, `generic`) |
| `display_name` | string | Human-readable workflow title |
| `default_selectors` | list[string] | Default `<xyz>` selectors when none are passed on the CLI |
| `policy.release_channel` | enum | `stable_only` |
| `policy.approval_mode` | enum | `audit_first`, `apply_immediate` |
| `policy.telemetry` | enum | `lockdown`, `preserve` |
| `policy.dev_mode` | enum | `safe_auto_enable`, `report_only`, `disabled` |
| `policy.vendored_diff` | enum | `diff_upstream`, `skip` |
| `probe_defaults.kind` | enum | `binary-surface`, `python-pydantic-settings`, `cli-help`, `service-health`, `none` |
| `signal_rules` | map[string, list[regex]] | Extra regex patterns appended to default changelog classification buckets |
| `fallback_targets` | map[string, TargetSpec] | Fallback specs used outside a Nix flake exposing `upgradeCatalog` |

Validate any workflow file with:

```bash
python3 "<skill-dir>/scripts/upgrade_engine.py" validate-workflow path/to/workflow.json
```

## Nix `upgradeCatalog.<system>` Contract

Home Manager flakes expose `upgradeCatalog.<system>` mapping `<target_id>` to an object containing:

- `display_name`, `purpose`, `tags` (non-empty list of strings)
- `update_strategy`: `nix-overlay-github` | `nix-overlay-npm` | `uv2nix-pyproject` | `flake-input` | `nixpkgs` | `local-stub`
- `pinned_version`: current version string or `null`
- `upstream`: `{ ecosystem, repo, tag_prefix, changelog_paths, packages }`
- `declaration_paths`: repo-relative paths owning pins/overlays/modules
- `runtime_config_paths`: active runtime config paths (`~/` or XDG)
- `vendored_artifacts`: list of `{ local_path, upstream_path, notes }`
- `probe`: `{ kind, binaries, settings_module, python_env_path, health_url }`
- `policy`: `{ release_channel, telemetry, dev_mode, mutable_config }`
- `verification`: `{ flake_checks, smoke_commands }`

Attach package-level metadata on Nix overlays under `passthru.upgrade` so Home Manager modules inherit provenance without altering derivation hashes.
