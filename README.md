# agent-skills

Agent Skills for coding agents — packaged for Claude Code, Codex, and
Antigravity (AGY), and portable to any
tool that implements the [Agent Skills](https://agentskills.io) standard.

## Install

### Claude Code

1. Register the collection and install one skill in Claude Code:

```
/plugin marketplace add awill1988/agent-skills
/plugin install adr-authoring@awill1988-agent-skills
```

2. Open `/plugin` and confirm `adr-authoring` is installed. Restart the session
   if the skill does not appear.
3. Ask: “Use the adr-authoring skill to decide whether these two architectural
   choices belong in one ADR.” Supply the choices or document paths.

Replace `adr-authoring` with any identifier in the skills table to install
another skill individually.

### Codex

1. Install the collection from your terminal:

```sh
codex --enable plugins plugin marketplace add awill1988/agent-skills
codex --enable plugins plugin add awill1988-agent-skills@awill1988-agent-skills
```

2. Run `codex --enable plugins plugin list` to verify installation, then start
   `codex --enable plugins` and open `/skills`.
3. Ask: “Use $adr-authoring to decide whether these two architectural choices
   belong in one ADR.” Supply the choices or document paths.

Codex installs the complete bundle. The commands enable plugin support for
clients where that feature is gated.

### Antigravity (AGY)

1. Install the collection from your terminal:

```sh
agy plugin install https://github.com/awill1988/agent-skills
```

2. Run `agy plugin list` and confirm the `awill1988-agent-skills` bundle and its
   skills appear. Start a new session if needed.
3. Ask: “Use the adr-authoring skill to decide whether these two architectural
   choices belong in one ADR.” Supply the choices or document paths.

AGY installs the complete bundle. These commands install from GitHub; they do
not depend on an official directory listing. Requires the relevant client
installed and configured; the creator additionally needs Python 3, Git, and uv.

## Skills

| Display name | Identifier | Purpose |
|---|---|---|
| New Agent Skill (awill1988) | [`new-agent-skill`](skills/new-agent-skill) | Interview, scaffold, and register a new skill in your remembered local clone. |
| Architecture Decision Records | [`adr-authoring`](skills/adr-authoring) | Author or consolidate ADRs while preserving independent decisions and history. |
| Technical Documentation | [`publishing-docs`](skills/publishing-docs) | Simplify and consolidate technical documents without changing decisions or evidence. |
| Code Comments and Docstrings | [`code-documentation-simplification`](skills/code-documentation-simplification) | Distill source comments into domain invariants and design intent. |
| Daily Standup | [`daily-standup`](skills/daily-standup) | Reconstruct your working day or prepare a catch-up after absence. |
| Stacked Pull Requests | [`pr-stacks`](skills/pr-stacks) | Explain stack review order and draft review requests. |
| Home Manager Module Upgrade Engine | [`upgrade-module`](skills/upgrade-module) | Upgrade any Nix-tagged Home Manager module or package group via parameterized workflow configs. |
| Agent Program Upgrades and Hardening | [`upgrade-agents`](skills/upgrade-agents) | Parameterized workflow auditing coding agent CLIs against stable releases, stale configs, telemetry, and safe dev modes. |
| ContextForge MCP Gateway Upgrades | [`upgrade-contextforge`](skills/upgrade-contextforge) | Parameterized workflow auditing ContextForge MCP gateway, `fastmcp-remote`, vendored plugins, and `gateway.env` settings. |
| Repository Criticality Index | [`repo-criticality-index`](skills/repo-criticality-index) | Rank files for investigation and trace what would break if they moved or disappeared. |

## Create a skill

In Claude, first install `new-agent-skill@awill1988-agent-skills`; Codex and AGY
already include it in the bundle. Ask:

> Use the new-agent-skill skill to interview me and create a reusable workflow
> for reviewing database migrations in my agent-skills collection.

In Codex, you can explicitly select `$new-agent-skill`. On first use the skill
asks where this repository is cloned and remembers the location across clients
on the same machine. If you need a clone, it helps choose the destination.
It creates boilerplate, interviews you about the workflow, registers the
finished skill, and validates it. Committing and publishing remain explicit.

## Existing installations

The Claude marketplace identifier changed from `agent-skills` to
`awill1988-agent-skills`; repository and skill identifiers remain stable.
Uninstall old `<skill>@agent-skills` installations, remove the old marketplace
with `/plugin marketplace remove agent-skills`, then use the installation
commands above.

## Manual installation

**Individual skill folders:** copy the chosen `skills/<slug>/` directory,
including its supporting files, into the appropriate workspace directory:

| Client | Workspace skill directory |
|---|---|
| Claude Code | `.claude/skills/` |
| Codex | `.agents/skills/` |
| AGY | `.agents/skills/` |

Maintainers: see [the publication ADR](docs/adr/0001-publish-portable-agent-skills.md)
for packaging, release verification, and CI gates.

## pr-stacks

A stack of pull requests is cheap to open and expensive to ask for. Each layer
is a separate review, GitHub dismisses approvals as lower PRs merge, and the
person you are asking has to reconstruct the order from base refs. This skill
does the reconstruction and writes the ask.

```bash
# what it reads
bash skills/pr-stacks/scripts/index-stacks.sh --org acme > /tmp/stacks.json
```

It derives everything live — your login from `gh api user`, the repos from what
the search returns, stack edges from base/head refs, ticket keys from PR titles,
and each repo's review policy from its rulesets. There is no list of repos to
maintain.

**Three renderings:** a team-facing `digest`, a `split` with one self-contained
message per PR, and a `nudge` that names only what has genuinely gone quiet.

**It stops before it wastes someone's time.** A preflight gate halts on a
failing check or a push inside the last three minutes and asks whether you knew,
rather than shipping an ask for a PR that is red or about to move. It discards
the two false alarms that would otherwise make such a gate useless: cancelled
runs, and jobs belonging to a run a force-push superseded.

**It is opinionated about the ask itself.** Idle time decides whether to write,
and never appears in what a reviewer reads. The ask names the smallest
reviewable unit. Every message offers an exit. `--urgent` refuses to escalate
without a named deadline and consequence, because an urgent framing nobody can
check is what makes the next real one ignorable.

**Output is Slack mrkdwn**, budgeted in words — informational text (urls, sizes,
states) is free, authored prose is capped, and `check-budget.sh` enforces it
rather than asking a model to count.

### Requirements

- [`gh`](https://cli.github.com), authenticated (`gh auth login`)
- `jq`
- optional: `gh extension install github/gh-stack` (needs gh 2.90.0+) for native
  stack linking
- optional: a tracker MCP (Linear, Jira) for ticket enrichment

### Arguments

```
--org ORG                              required; the org or user to search
digest | split | nudge                 rendering, default digest
--description-length short|medium|long per-line-item detail, default medium
--stack repo#number                    limit to one stack
--idle 30m                             nudge threshold
--urgent                               escalate; asks for a deadline first
```

`--org` is required rather than defaulted: an unscoped search reaches every org
an account can see, which on a machine with work and personal access quietly
reports a stack spanning both.

## daily-standup

Most standup tooling reports what the API says *now*. A PR opened as a draft on
Tuesday and merged Wednesday reads as "merged", so a Tuesday standup describes a
day that did not happen. This one reconstructs each item's state **as of the
target day's end**, using the governing timestamp for each transition rather
than `updatedAt`.

It is strict about what counts. A bumped `updatedAt` is not activity: pushing
commits, syncing a branch, a label edit, or someone else's comment all move the
timestamp without you having crossed a milestone, and none of them earn a place
in the report.

**Catch-up mode** is the part worth stealing. Rather than special-casing Monday,
it measures the gap since your last activity across every source. Past the
threshold (24h by default) the report inverts: one line naming the gap, then
what moved *while you were away* — merges into your branches, reviews aimed at
you, tickets reassigned, decisions that change your plans — and then what you
are picking up today, written as already-accounted-for. A weekend is one
instance of a gap; so is leave, a conference, or illness. Keying on the data
handles all of them without a new rule each time.

### Requirements

- [`gh`](https://cli.github.com), authenticated
- `python3` for the session scanner
- optional: a tracker MCP (Linear, Jira) for ticket transitions

## publishing-docs

A published document outlives the conversation that produced it, and most of its
readers were not in that conversation. The natural failure modes sit on either
side: the **spec**, which buries the reader in decision tables before they know
what the system is, and the **pitch**, which compresses everything into a
named-enemy headline and teaches nothing. This skill steers a draft into a third
register — the one a good textbook introduction uses: **summarize, introduce,
invite.**

It first inspects document ownership and consolidates overlapping drafts so a
reader can follow a decision without reconstructing it across files. Deferred
research can remain inside the record owning the current decision; independent
decisions and relied-upon history retain their own records.

It then applies eight ordered transformations: teach before
claiming, picture → mechanism → number, find the narrative turn, survey
alternatives instead of dispatching them, demote detail to an appendix, hedge as
content, cite only where it teaches, end with invitations. A typical draft needs
three or four of them.

**Rewrites must be substance-preserving.** Before publishing a rewrite, the
skill has you compare components, contracts, scope, qualifications, and source
evidence, and repair links when material moves. Substantive decision changes
are identified separately from editorial changes; a separate file is warranted
by independent decision ownership or historical supersession.

A full worked before/after in a generic domain lives in
[`references/example-rewrite.md`](skills/publishing-docs/references/example-rewrite.md).
No scripts, no requirements — the skill is entirely steering.

## code-documentation-simplification

Code comments easily drift into chronological play-by-play narration of implementation mechanics, duplicating what running code already specifies. This skill operationalizes Eric Evans' *Domain-Driven Design* principles (Intention-Revealing Interfaces, Ubiquitous Language, Supple Design, Assertions) to audit and simplify code comments and docstrings across polyglot repositories.

```bash
# Scan a directory and print an audit report
python3 skills/code-documentation-simplification/scripts/scan_comments.py --path src --min-lines 2

# Summary metrics across the codebase
python3 skills/code-documentation-simplification/scripts/scan_comments.py --format summary
```

**The 4 evaluation gates:**
1. *Does the code already say this?* -> Delete the comment.
2. *Can an Intention-Revealing Interface or type express this?* -> Rename identifier/type and delete the comment.
3. *Does this narrate procedural steps ("how/what")?* -> Strip procedural narrative.
4. *Does this inform a domain invariant, seam contract, or architectural rationale ("why")?* -> Distill to a single high-density invariant or rationale statement.

Includes an automated scanner ([`scripts/scan_comments.py`](skills/code-documentation-simplification/scripts/scan_comments.py)), foundational DDD analysis ([`references/domain-driven-design-principles.md`](skills/code-documentation-simplification/references/domain-driven-design-principles.md)), an anti-pattern taxonomy ([`references/comment-anti-patterns.md`](skills/code-documentation-simplification/references/comment-anti-patterns.md)), and polyglot before/after transformations across Rust, Swift, Python, and TypeScript ([`examples/transformations.md`](skills/code-documentation-simplification/examples/transformations.md)).

## upgrade-module, upgrade-agents, and upgrade-contextforge

Declaratively managed Nix / Home Manager modules share one upgrade lifecycle: resolve pinned packages, scour stable upstream deltas, diff vendored files, probe runtime configs for deprecations and telemetry knobs, and gate mutations behind a redacted diff.

`upgrade-module` owns the shared zero-dependency Python engine ([`scripts/upgrade_engine.py`](skills/upgrade-module/scripts/upgrade_engine.py)) and Nix `upgradeCatalog.<system>` tag resolver (`upgrade-module <xyz>` matches target IDs, package names, tags like `tag:mcp-servers` or `tag:ai-agents`, or software purposes). `upgrade-agents` and `upgrade-contextforge` supply domain-specialized `workflow.json` configs and rubrics over that engine:

```bash
# Resolve any Nix-tagged module group directly
python3 skills/upgrade-module/scripts/upgrade_engine.py discover --workspace "$PWD" --selector tag:mcp-servers

# Run the parameterized coding-agent workflow
python3 skills/upgrade-agents/scripts/audit_agents.py discover --workspace "$PWD"
python3 skills/upgrade-agents/scripts/audit_agents.py releases --agent codex --workspace "$PWD" --since 0.160.0 --hash-mode extract_or_compute

# Run the parameterized ContextForge gateway workflow
python3 skills/upgrade-contextforge/scripts/audit_contextforge.py discover --workspace "$PWD"
python3 skills/upgrade-contextforge/scripts/audit_contextforge.py vendored-diff --workspace "$PWD" --ref v1.1.4
python3 skills/upgrade-contextforge/scripts/audit_contextforge.py probe-settings --workspace "$PWD"
```

- **Stable-only multi-ecosystem auditing**: Rejects drafts, prereleases, and yanked versions across GitHub Releases, PyPI, and npm, while respecting `local-stub` derivations.
- **Nix metadata & vendored artifact diffs**: Consumes `nix eval --json .#upgradeCatalog.<system>` when present and diffs vendored files against upstream release tags to catch dependency/API changes (such as `orjson` → `meteorjson`).
- **Surface probing & confirmation gate**: Supports both binary string/CLI probing (`binary-surface`) and live Python Pydantic `BaseSettings` introspection (`python-pydantic-settings`), presenting redacted diffs before mutating packages or configurations.

## Contributing

Skills follow the [Agent Skills](https://agentskills.io) layout: a kebab-case
folder containing `SKILL.md` with YAML frontmatter, plus optional `scripts/`,
`references/`, and `assets/`. Keep `SKILL.md` focused and move depth into
`references/` — it is loaded into context every time the skill triggers.

Shell scripts are `shellcheck`-clean.

Validate local changes with:

```sh
uv run --with-requirements tools/requirements.txt python tools/validate_collection.py
uv run --with-requirements tools/requirements.txt python -m unittest discover -s tools -p 'test_*.py'
uv run --with-requirements tools/requirements.txt python -m unittest discover -s tools/skill_reviewer -p 'test_*.py'
python3 -m unittest discover -s skills/code-documentation-simplification/scripts -p 'test_*.py'
python3 -m unittest discover -s skills/upgrade-module/scripts -p 'test_*.py'
python3 -m unittest discover -s skills/upgrade-agents/scripts -p 'test_*.py'
python3 -m unittest discover -s skills/upgrade-contextforge/scripts -p 'test_*.py'
```

CI runs deterministic collection checks on pull requests, including drafts.
The separate skill review evaluates non-draft pull requests with a local model.

## License

MIT — see [LICENSE](LICENSE).
