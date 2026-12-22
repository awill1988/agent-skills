---
name: repo-criticality-index
description: Ranks tracked files for repository cleanup using Git age, ownership, build and package dependencies, and architecture decisions. Use to investigate root sprawl, stale components, or retirement candidates and to qualify specific moves or removals.
license: MIT
---

# Repository criticality index

Run `scripts/index.py` from this skill with Python 3.10+ and Git. Select the repository and commit explicitly when comparing branches. The extractor reads committed blobs, including when the working tree has edits.

```sh
python3 "$skill_dir/scripts/index.py" --repo "$repo" --rev HEAD build
python3 "$skill_dir/scripts/index.py" --repo "$repo" --rev HEAD list --root
python3 "$skill_dir/scripts/index.py" --repo "$repo" --rev HEAD list --as-of 2026-12-10 --limit 20
python3 "$skill_dir/scripts/index.py" --repo "$repo" --rev HEAD explain path/to/file
```

The compact JSON index contains a node for each tracked path and relationships with source path, line, kind, target and resolution method. The cache lives under an ignored `.cache/repo-criticality-index/`, falling back to Git’s private directory when the checkout would expose cache files. Rebuild after deepening a shallow clone. A branch update selects a new index automatically.

## Read the ranking

The default comparison date is the selected commit’s UTC day. Age counts days since the last first-parent change to the file, following exact-content renames. A directory uses its most recently changed descendant. Shallow boundaries can leave ages unknown. Use a fixed comparison date for comparisons across revisions.

Start with evidence-backed conflicts, then investigate the oldest paths. The index looks for several kinds of conflict:

- Two or more same-suffix peers moved from the same directory to one destination in the preceding 90 days. Inspect the recorded commits to decide whether the remaining file belongs with them.
- A fixture’s production consumers share a package, or a root config has an established config directory.
- Separate packages use duplicate contract blobs, or an accepted decision explicitly calls for retiring a path that still has consumers.

Treat each as a hypothesis. Read the decision in context, follow explicit supersession links and compare dates. A replacement signing identity may retire a release lane while its runtime and rehearsal still have callers.

Read caller count alongside the kinds of use. A compiler input, installed file, workflow or license can be essential with one or zero textual callers. Historical evidence records what a previous release used. Preserve its original paths and digests when moving current source.

## Qualify the action

Follow the chain back to a real command, package, product or published interface. Check quoted filename matches against their directory bindings. Check package globs, generated code, tool discovery, CI filters, runtime dispatch and public consumers in the owner’s configuration. The extractor recognizes literal references and selected language conventions. Unresolved dynamic expressions, omitted blobs and missing callers leave coverage open.

For each candidate, record the proposed action and destination or retirement unit, the exact readers with file and line, the changed behavior if the file vanished, and the smallest check that can disprove the proposal. For a move, compare resolved compiler inputs or published archive contents, and exercise affected change-detection paths. For retirement, separate exclusive code from shared code and historical records; verify replacement coverage before removing a supported capability. When evidence is insufficient, name the missing consumer or decision.

Report tracked root entries before and after. Keep the index and investigation output out of the target’s source tree. An investigation by itself authorizes no cleanup.
