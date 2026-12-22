"""Index one committed Git tree and query evidence for layout changes."""
import argparse
import ast
from collections import defaultdict, deque
from datetime import date, datetime, timezone
import hashlib
import fnmatch
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import subprocess
import sys
import tempfile


MAX_TEXT = 2 * 1024 * 1024  # 2 MiB per text blob
CONVENTIONS = {
    "Cargo.toml": "Cargo package or workspace discovery", "Cargo.lock": "locked Rust dependencies",
    "package.json": "npm package discovery", "package-lock.json": "locked npm dependencies",
    "LICENSE": "license distribution", "NOTICE": "attribution distribution",
    ".gitattributes": "Git attribute discovery", ".gitignore": "Git ignore discovery",
    "pyproject.toml": "Python project discovery", "tsconfig.json": "TypeScript project discovery",
    "CMakeLists.txt": "CMake project discovery", "rust-toolchain.toml": "rustup toolchain selection",
}
MANIFESTS = {"package.json", "Cargo.toml", "pyproject.toml", "go.mod"}
PATH_TOKEN = re.compile(r"(?:[.\w@+-]+/)+[.\w@+-]+|[.\w@+-]+\.[\w+-]+|\b(?:LICENSE|NOTICE|README)\b")
ACTIVE = {"imports", "compiles", "invokes", "ships", "configures"}
DOC = {".md", ".rst", ".txt"}


def prose(path):
    return posixpath.basename(path) != "CMakeLists.txt" and PurePosixPath(path).suffix in DOC


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args])


def day(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).date()


def history(repo, rev, paths):
    """Walk integration history once, carrying names backwards over exact renames."""
    tokens = git(repo, "log", "--first-parent", "--diff-merges=first-parent", "-M100%",
                 "--format=%x00commit:%H:%ct", "--name-status", "-z", rev).split(b"\0")
    shallow_file = git(repo, "rev-parse", "--path-format=absolute", "--git-path", "shallow").decode().strip()
    boundaries = set(Path(shallow_file).read_text().split()) if Path(shallow_file).exists() else set()
    pending = {path: path for path in paths}
    dates, moves = {}, []
    it = iter(tokens)
    renames = {}
    for field in it:
        field = field.lstrip(b"\n")
        if not field:
            continue
        if field.startswith(b"commit:"):
            pending.update(renames)
            renames.clear()
            _, commit, timestamp = field.decode().split(":")
            if commit in boundaries:
                break
            continue
        path = os.fsdecode(next(it))
        if field.startswith(b"R"):
            renamed = os.fsdecode(next(it))
            if renamed in paths and posixpath.basename(path) == posixpath.basename(renamed):
                moves.append((path, renamed, commit, int(timestamp)))
            target = pending.pop(renamed, None)
            if target is not None:
                renames[path] = target
        elif path in pending and field != b"D":
            dates[pending.pop(path)] = int(timestamp)
    return dates, moves


def read_tree(repo, rev):
    nodes, texts = {}, {}
    with subprocess.Popen(["git", "-C", repo, "cat-file", "--batch"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as blobs:
        for row in git(repo, "ls-tree", "-rlz", rev).split(b"\0"):
            if not row:
                continue
            meta, raw = row.split(b"\t", 1)
            mode, kind, oid, size = meta.split()
            path = os.fsdecode(raw)
            node = nodes[path] = {"blob": oid.decode()}
            if kind != b"blob" or mode == b"120000" or int(size) > MAX_TEXT:
                node["unscanned"] = "non-regular entry or size limit"
                continue
            blobs.stdin.write(oid + b"\n")
            blobs.stdin.flush()
            length = int(blobs.stdout.readline().split()[2])
            data = blobs.stdout.read(length)
            blobs.stdout.read(1)
            try:
                if b"\0" in data:
                    node["unscanned"] = "binary"
                else:
                    texts[path] = data.decode("utf8")
            except UnicodeDecodeError:
                node["unscanned"] = "non-UTF-8"
        blobs.stdin.close()
    return nodes, texts


def module_edges(src, text, nodes):
    parent, ext = posixpath.dirname(src), PurePosixPath(src).suffix
    if ext == ".py":
        try:
            tree = ast.parse(text)
        except SyntaxError:
            nodes[src]["partial"] = "unsupported Python syntax"
            return
        for stmt in ast.walk(tree):
            if isinstance(stmt, ast.For) and isinstance(stmt.target, ast.Name) and isinstance(stmt.iter, (ast.Tuple, ast.List)):
                for call in (n for block in stmt.body for n in ast.walk(block) if isinstance(n, ast.Call)):
                    if not isinstance(call.func, ast.Attribute) or call.func.attr not in {"copy2", "copyfile", "copytree"} or not call.args:
                        continue
                    source = ast.unparse(call.args[0])
                    if source != "ROOT / " + stmt.target.id:
                        continue
                    for item in stmt.iter.elts:
                        if isinstance(item, ast.Constant) and isinstance(item.value, str):
                            for dst in sorted(p for p in nodes if p == item.value or p.startswith(item.value+"/")):
                                transport = "ships" if "package" in posixpath.basename(src) else "copies"
                                yield src, item.lineno, transport, dst, f"{call.func.attr} at line {call.lineno}; verify ROOT binding"
            if isinstance(stmt, ast.ImportFrom):
                module = (stmt.module or "").replace(".", "/")
                bases = [posixpath.join(parent, *([".."] * (stmt.level-1)))] if stmt.level else ["", parent]
                modules = [module] + [posixpath.join(module, alias.name) for alias in stmt.names]
            elif isinstance(stmt, ast.Import):
                modules = [alias.name.replace(".", "/") for alias in stmt.names]
                bases = ["", parent]
            else:
                continue
            for module in filter(None, modules):
                hits = {posixpath.normpath(posixpath.join(base, module + ending))
                        for base in bases for ending in (".py", "/__init__.py")} & nodes.keys()
                for dst in sorted(hits - {src}):
                    yield src, stmt.lineno, "imports", dst, "local module candidate; verify import roots"
    if ext == ".rs":
        base = parent if posixpath.basename(src) in {"main.rs","lib.rs","mod.rs"} else src[:-3]
        for num, line in enumerate(text.splitlines(), 1):
            match = re.match(r"\s*(?:pub(?:\([^)]*\))?\s+)?mod\s+(\w+)\s*;", line)
            if match:
                for ending in (".rs", "/mod.rs"):
                    dst = posixpath.join(base, match[1] + ending)
                    if dst in nodes:
                        yield src, num, "imports", dst, "conventional Rust module; verify cfg/path attributes"


def classify(src, dst, line, recent_lines, manifest, token):
    name = posixpath.basename(src)
    if prose(src) or "/results/" in src or "/evidence/" in src:
        return "cites"
    if {"test", "tests"} & set(PurePosixPath(src).parts) or name.startswith("test_"):
        return "tests"
    if "include_bytes!" in line or "include_str!" in line or (
        dst.endswith(".swift") and any("swiftc" in item for item in recent_lines)
    ):
        return "compiles"
    if re.search(r"\b(import|from|require)\b", line):
        return "imports"
    if name == "package.json":
        if re.search(r'":\s*"(?:[^"]*?\b)(?:python3?|node|bash|sh) ', line):
            return "invokes"
        if token in manifest.get("files", []):
            return "ships"
    tsconfig = name.endswith(".json") and (name.startswith("tsconfig") or "tsconfig" in PurePosixPath(src).parts[:-1])
    if tsconfig or src.startswith(".github/workflows/") or name == "CMakeLists.txt":
        return "configures"
    return "mentions"


def references(nodes, texts):
    names = defaultdict(list)
    directories = defaultdict(list)
    for p in nodes:
        names[posixpath.basename(p)].append(p)
        for parent in PurePosixPath(p).parents:
            directories[str(parent)+"/"].append(p)
    edges = set()
    scripts = defaultdict(lambda: defaultdict(set))
    commands = []
    for src, text in texts.items():
        parent, name = posixpath.split(src)
        edges.update(module_edges(src, text, nodes))
        lines = text.splitlines()
        manifest = {}
        if name == "package.json":
            try:
                manifest = json.loads(text)
                if not isinstance(manifest, dict) or not isinstance(manifest.get("files", []), list) or not isinstance(manifest.get("scripts", {}), dict):
                    raise ValueError("invalid manifest shape")
            except ValueError:
                manifest = {}
                nodes[src]["partial"] = "invalid manifest"
        for num, line in enumerate(lines, 1):
            if len(line) > 16384:
                nodes[src]["partial"] = "long lines skipped"
                continue
            for call in re.finditer(r"\bnpm run ([\w:.-]+)", line):
                commands.append((src, num, call[1]))
            if any(re.search(r"\bpath\.(?:startswith|startsWith)\(", s) for s in lines[max(0,num-2):num]):
                for directory in re.findall(r"""["']([\w./-]+/)["']""", line):
                    if directory in {"./", "../", "/"}:
                        continue
                    for dst in directories.get(directory, ()):
                        edges.add((src, num, "matches prefix", dst, directory))
            if name == "package.json":
                for pattern in manifest.get("files", []):
                    if not isinstance(pattern, str) or json.dumps(pattern) not in line:
                        continue
                    for dst in nodes:
                        relative = posixpath.relpath(dst, parent or ".")
                        if not relative.startswith("../") and (fnmatch.fnmatchcase(relative, pattern) or relative.startswith(pattern.rstrip("/")+"/")):
                            edges.add((src, num, "ships", dst, "npm files pattern; verify packed archive"))
            for match in PATH_TOKEN.finditer(line):
                token = match[0]
                if "://" in line[:match.start()].rsplit(" ", 1)[-1]:
                    continue
                local = posixpath.normpath(posixpath.join(parent, token))
                choices = [local, token]
                if token.startswith("."):
                    choices.extend(local + ext for ext in (".ts", ".tsx", ".js", ".mjs", ".py"))
                dst = next((p for p in choices if p in nodes), None)
                resolution = "path"
                if dst is None and "/" not in token and len(names[token]) == 1 and (
                    prose(src) or re.search(r"(?:/\s*|\b(?:include|import)\s+)[\"']?$", line[:match.start()])
                ):
                    dst, resolution = names[token][0], "unique filename; verify binding"
                if not dst or src == dst:
                    continue
                rel = classify(src, dst, line, lines[max(0,num-3):num], manifest, token)
                edges.add((src, num, rel, dst, resolution))
                if name == "package.json" and rel == "invokes":
                    key = re.match(r'\s*"([^"]+)"\s*:', line)
                    if key and key[1] in manifest.get("scripts", {}):
                        scripts[key[1]][src].add(dst)
            if re.search(r'(?:require|import)\(\s*[^\s\x22\x27]|(?:glob|rglob)\(', line):
                nodes[src].setdefault("dynamic_lines", []).append(num)
    for src, num, command in commands:
        manifests = scripts.get(command, {})
        if len(manifests) == 1:
            for dst in next(iter(manifests.values())):
                edges.add((src, num, "documents command" if prose(src) else "invokes",
                           dst, "npm run " + command))
    return sorted(edges)


def owner(path, nodes):
    for parent in PurePosixPath(path).parents:
        if any(str(parent / m) in nodes for m in MANIFESTS):
            return str(parent)
    return None


def infer_migrations(nodes, moves, as_of):
    """Two surviving peer moves to one directory suggest an unfinished migration."""
    peers = defaultdict(lambda: defaultdict(dict))
    for old, new, commit, stamp in moves:
        if not 0 <= (day(as_of) - day(stamp)).days <= 90 or old in nodes:
            continue
        parent, name = posixpath.split(old)
        suffix = PurePosixPath(name).suffix
        if suffix:
            peers[parent, suffix][posixpath.dirname(new)].setdefault(new, [commit, old, new])
    for path, node in nodes.items():
        patterns = peers.get((posixpath.dirname(path), PurePosixPath(path).suffix), {})
        if len(patterns) != 1 or "convention" in node:
            continue
        directory, observed = next(iter(patterns.items()))
        destination = posixpath.join(directory, posixpath.basename(path))
        if len(observed) >= 2 and destination not in nodes:
            node["peer_moves"] = sorted(observed.values())
            node.setdefault("candidate", [destination, "recent peers moved together; verify the same owner and consumers"])


def build(repo, rev):
    nodes, texts = read_tree(repo, rev)
    dates, moves = history(repo, rev, nodes)
    edges = references(nodes, texts)
    users = defaultdict(list)
    for src, num, rel, dst, binding in edges:
        if rel in ACTIVE:
            users[dst].append(src)
    for path, node in nodes.items():
        node["changed"] = dates.get(path)
        name = posixpath.basename(path)
        if name in CONVENTIONS:
            node["convention"] = CONVENTIONS[name]
        elif path.startswith(".github/workflows/") and path.endswith((".yml", ".yaml")):
            node["convention"] = "GitHub Actions workflow discovery"
        elif path == ".claude-plugin/plugin.json":
            node["convention"] = "Claude plugin discovery"
        if "/adr/" in "/" + path and path in texts:
            lines = texts[path].splitlines()
            for i, line in enumerate(lines):
                if line.strip().lower() == "## status":
                    status = next(((n+1, lines[n].strip()) for n in range(i+1, len(lines)) if lines[n].strip()), None)
                    if status:
                        node["decision"] = status
                    break
        consumers = sorted(set(users[path]))
        owners = {owner(src, nodes) for src in consumers}
        if path.startswith("fixtures/") and len(owners) == 1 and owners.isdisjoint({".", None}):
            dest = str(PurePosixPath(next(iter(owners))) / "fixtures" / name)
            if dest not in nodes:
                node["candidate"] = [dest, "production consumers share a package; update test and CI readers and verify build inputs"]
        if "/" not in path and name.startswith("tsconfig.") and name != "tsconfig.json" and consumers:
            dest = "tsconfig/" + name.removeprefix("tsconfig.")
            if dest not in nodes and any(p.startswith("tsconfig/") for p in nodes):
                node["candidate"] = [dest, "config siblings live under tsconfig/; compare resolved compiler inputs"]
    # Keep explicit decision text and both readers available to the investigator.
    copies = defaultdict(list)
    for path, node in nodes.items():
        if users[path] and re.search(r"(?:schema\.json|\.proto|contract\.json)$", path):
            copies[node["blob"]].append(path)
    for paths in copies.values():
        if len({owner(p, nodes) for p in paths}) > 1:
            for path in paths:
                nodes[path]["contract_copies"] = sorted(p for p in paths if p != path)
    for src, num, rel, dst, _ in edges:
        if rel != "cites" or not users[dst] or "decision" not in nodes[src]:
            continue
        status = nodes[src]["decision"][1].lower()
        if not status.startswith(("accepted", "active", "implemented")):
            continue
        line = texts[src].splitlines()[num-1]
        if re.search(r"\b(?:retire|remove|decommission)\s+`?" + re.escape(dst) + r"(?:`|\s|[.,;]|$)", line, re.I):
            nodes[dst].setdefault("retirement_claims", []).append([src, num, line.strip()])
    infer_migrations(nodes, moves, int(git(repo, "show", "-s", "--format=%ct", rev)))
    return {"revision": rev, "shallow": git(repo,"rev-parse","--is-shallow-repository").strip()==b"true",
            "nodes": nodes, "edges": edges}


def cache_file(repo, rev):
    extractor = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:12]
    path = Path(".cache/repo-criticality-index") / f"{rev}-{extractor}.json"
    if subprocess.run(["git", "-C", repo, "check-ignore", "-q", str(path)]).returncode == 0:
        return repo / path
    private = git(repo, "rev-parse", "--path-format=absolute", "--git-path", "repo-criticality-index")
    return Path(os.fsdecode(private).strip()) / path.name


def uses(paths, incoming):
    roles = {edge[2] for p in paths for edge in incoming[p]}
    names = {"ships": "distribution", "compiles": "build", "imports": "module",
             "invokes": "command", "configures": "configuration", "tests": "test",
             "matches prefix": "selection", "documents command": "runbook", "cites": "citation"}
    return ", ".join(label for role, label in names.items() if role in roles) or "unresolved"


def describe(data, path, incoming):
    nodes = data["nodes"]
    if path not in nodes:
        raise SystemExit("unknown tracked path: " + path)
    node = nodes[path]
    print(path, "@", data["revision"])
    print("Last content change:", day(node["changed"]) if node["changed"] is not None else "unknown")
    print("Observed uses:", uses([path], incoming))
    for key in ("convention", "unscanned", "partial", "dynamic_lines", "contract_copies", "retirement_claims", "peer_moves"):
        if key in node:
            print(key, json.dumps(node[key], ensure_ascii=False))
    if "candidate" in node:
        destination, reason = node["candidate"]
        print(f"Investigate move to {destination}: {reason}")
    elif node.get("retirement_claims"):
        print("Disposition: reconcile the explicit retirement decision with active consumers before removal.")
    elif node.get("contract_copies"):
        print("Disposition: compare package ownership and distribution of the identical contracts before consolidation.")
    elif any(e[2] in ACTIVE for e in incoming[path]) or node.get("convention"):
        print("Disposition: retain while the consumers below depend on this entry.")
    else:
        print("Disposition: ownership unresolved; inspect callers and distribution before changing.")
    print("Recorded references only. Resolve generated paths, globs and external consumers before removal.")
    queue = deque([(path, 0)])
    seen = {path}
    while queue:
        target, depth = queue.popleft()
        for src, num, rel, _, binding in incoming[target]:
            if depth and rel in {"mentions", "matches prefix"}:
                continue
            print("  " * depth + f"{src}:{num}  {rel} -> {target}  [{binding}]")
            if "decision" in nodes[src]:
                line, status = nodes[src]["decision"]
                print(f"  {src}:{line}  {status}")
            if depth < 2 and rel not in {"mentions", "matches prefix"} and src not in seen and posixpath.basename(src) != "package.json":
                queue.append((src, depth+1))
                seen.add(src)
    for src, num, rel, dst, binding in data["edges"]:
        if src == path:
            print(f"{src}:{num}  {rel} -> {dst}  [{binding}]")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    parser.add_argument("--rev", default="HEAD")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("build")
    listing = sub.add_parser("list")
    listing.add_argument("--root", action="store_true")
    listing.add_argument("--as-of", type=date.fromisoformat)
    listing.add_argument("--limit", type=int, default=30)
    sub.add_parser("explain").add_argument("path")
    args = parser.parse_args()
    if args.command == "list" and args.limit < 1:
        parser.error("--limit must be positive")
    repo = Path(os.fsdecode(git(args.repo, "rev-parse", "--show-toplevel")).strip())
    rev = git(repo, "rev-parse", "--verify", "--end-of-options", args.rev+"^{commit}").decode().strip()
    cache = cache_file(repo, rev)
    if args.command == "build" or not cache.exists():
        data = build(repo, rev)
        cache.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=cache.parent, delete=False) as tmp:
            json.dump(data, tmp, sort_keys=True, separators=(",", ":"))
        os.replace(tmp.name, cache)
    else:
        data = json.loads(cache.read_text())
    if args.command == "build":
        print(f"{rev}: {len(data['nodes'])} files, {len(data['edges'])} references; {cache}")
        return
    incoming = defaultdict(list)
    for edge in data["edges"]:
        incoming[edge[3]].append(edge)
    if args.command == "explain":
        describe(data, args.path, incoming)
        return
    as_of = args.as_of or day(int(git(repo, "show", "-s", "--format=%ct", rev)))
    groups = defaultdict(list)
    for path in data["nodes"]:
        groups[path.split("/")[0] if args.root else path].append(path)
    rows = []
    for key, paths in groups.items():
        nodes = [data["nodes"][p] for p in paths]
        stamps = [n["changed"] for n in nodes if n["changed"] is not None]
        age = (as_of - day(max(stamps))).days if len(stamps)==len(nodes) else None
        conflicts = sum(any(k in n for k in ("candidate", "contract_copies", "retirement_claims")) for n in nodes)
        readers = {src for p in paths for src, _, rel, _, _ in incoming[p] if rel in ACTIVE and src not in paths}
        implicit = sorted({n["convention"] for n in nodes if "convention" in n})
        rows.append((not conflicts, age is None, -(age or 0), key, conflicts, age, len(readers), implicit))
    print("days\tconflicts\tlive_callers\tentry\tobserved_uses\ttool_discovery")
    for _, _, _, key, conflicts, age, callers, implicit in sorted(rows)[:args.limit]:
        print(age if age is not None else "?", conflicts, callers, key, uses(groups[key], incoming), ", ".join(implicit), sep="\t")
    if len(rows) > args.limit:
        print(f"Showing {args.limit} of {len(rows)} entries. Increase --limit for more.", file=sys.stderr)


if __name__ == "__main__":
    main()
