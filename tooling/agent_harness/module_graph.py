"""Module-level import facts for the affected verification ladder.

The package closure in ``impact_scope`` answers "which owners' tests does a
change owe". This module answers the finer question the affected ladder needs:
which modules import a changed module, directly or through other modules, so
the ladder runs the tests that can reach the change and names why it skipped
the rest. Every selected test still executes against the current tree; nothing
here is a result cache (ADR 0010 forbids one for verification). The only cached
value is each file's parsed imports, keyed by the file's content hash.

Edges come from the AST only: absolute and relative imports of workspace
modules; ``import_module``/``__import__`` calls with a literal target;
``spec_from_file_location`` calls whose target is named by a literal in the
same file; and string constants that name a workspace module or file or carry
the ``import`` lines of code a test starts in another process. A test file
whose dynamic target, or the code it starts, the AST cannot read is always
selected. When such an opaque file is not a test and a change reaches it, the
selection cannot see through it and the caller must fall back to the full gate.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import tempfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

_SOURCE_ROOT = re.compile(r"^(?:packages/[^/]+|apps/backend)/src/")
SCAN_ROOTS = (
    "apps/backend/src",
    "apps/backend/tests",
    "packages",
    "scripts",
    "tests",
    "tooling",
)
_SKIPPED_DIRS = frozenset({"__pycache__", "build", "dist", "node_modules", ".venv"})
_DYNAMIC_MODULE_CALLS = frozenset({"import_module", "__import__"})
_DYNAMIC_FILE_CALLS = frozenset({"spec_from_file_location", "run_path"})
_CODE_FLAGS = frozenset({"-m", "-c"})
_DOTTED = re.compile(r"^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*$")
_EMBEDDED_IMPORT = re.compile(
    r"(?:^|[;\n])\s*(?:from\s+[\w.]+\s+import\s+|import\s)([\w.]+)"
)
_CACHE_VERSION = 5
_RECORD_FIELDS = 9
_IMPORT_FIELDS = 3
_CACHE_PATH = PurePosixPath(".cache/ditto-agent-harness/module-graph.json")


def is_test_path(path: str) -> bool:
    """Whether a path is a test module (``test_*.py`` under a ``tests`` tree)."""
    return (
        path.endswith(".py")
        and PurePosixPath(path).name.startswith("test_")
        and ("/tests/" in path or path.startswith("tests/"))
    )


def is_production_source(path: str) -> bool:
    """Whether a path is a production module under a ``src`` root."""
    return path.endswith(".py") and bool(_SOURCE_ROOT.match(path))


def import_statements(source: bytes) -> frozenset[tuple[int, str, tuple[str, ...]]]:
    """The import statements of one module, for comparing two versions of it."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return frozenset()
    return frozenset((item.level, item.base, item.names) for item in _parse(tree)[0])


def _is_test_side(path: str) -> bool:
    """Whether a file belongs to a test tree, where an opaque load only widens."""
    return "/tests/" in path or path.startswith("tests/")


def module_names(path: str) -> tuple[str, ...]:
    """Dotted names by which a workspace file can be imported.

    Files under a ``src`` root are imported by their package-relative name;
    everything else by its repository-relative name (the repository root is on
    the test path). ``__init__.py`` stands for its package.
    """
    parts = (path[:-3] if path.endswith(".py") else path).split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    if source_root := _SOURCE_ROOT.match(path):
        return (".".join(parts[source_root.group(0).count("/") :]),)
    return (".".join(parts),)


@dataclass(frozen=True)
class _Import:
    """One import statement as written; resolution needs every file's names."""

    level: int
    base: str
    names: tuple[str, ...]


@dataclass(frozen=True)
class _Parsed:
    digest: str
    names: tuple[str, ...]
    package: bool
    imports: tuple[_Import, ...]
    modules: tuple[str, ...]
    file_names: tuple[str, ...]
    unparsed: bool
    # a test starts Python with code the AST cannot read
    spawned: bool
    pit: bool

    def dumps(self) -> list[object]:
        return [
            self.digest,
            list(self.names),
            self.package,
            [[item.level, item.base, list(item.names)] for item in self.imports],
            list(self.modules),
            list(self.file_names),
            self.unparsed,
            self.spawned,
            self.pit,
        ]


def _strings(value: object) -> tuple[str, ...] | None:
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return tuple(value)
    return None


def _loads(record: object) -> _Parsed | None:
    """Rehydrate a cache record; any unexpected shape discards it."""
    if not isinstance(record, list) or len(record) != _RECORD_FIELDS:
        return None
    names = _strings(record[1])
    raw_imports = record[3]
    modules = _strings(record[4])
    file_names = _strings(record[5])
    if (
        names is None
        or modules is None
        or file_names is None
        or not isinstance(raw_imports, list)
    ):
        return None
    imports: list[_Import] = []
    for item in raw_imports:
        item_names = (
            _strings(item[2])
            if isinstance(item, list) and len(item) == _IMPORT_FIELDS
            else None
        )
        if (
            item_names is None
            or not isinstance(item[0], int)
            or not isinstance(item[1], str)
        ):
            return None
        imports.append(_Import(item[0], item[1], item_names))
    return _Parsed(
        digest=str(record[0]),
        names=names,
        package=record[2] is True,
        imports=tuple(imports),
        modules=modules,
        file_names=file_names,
        unparsed=record[6] is True,
        spawned=record[7] is True,
        pit=record[8] is True,
    )


def _python_files(root: Path) -> Iterator[Path]:
    for name in SCAN_ROOTS:
        base = root / name
        if not base.is_dir():
            continue
        for current, directories, files in base.walk():
            directories[:] = sorted(d for d in directories if d not in _SKIPPED_DIRS)
            for file in sorted(files):
                if file.endswith(".py"):
                    yield current / file


def _literal(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _called_name(node: ast.Call) -> str | None:
    """The function name of a call, whether it is ``mod.fn`` or a bare ``fn``."""
    function = node.func
    if isinstance(function, ast.Attribute):
        return function.attr
    if isinstance(function, ast.Name):
        return function.id
    return None


def _prefixes(stem: str) -> list[str]:
    """A dotted name and each of its ancestors, shortest first."""
    parts = stem.split(".")
    return [".".join(parts[:length]) for length in range(1, len(parts) + 1)]


def _names_a_path(tree: ast.AST) -> frozenset[str]:
    """Names assigned an expression that names a Python file."""
    return frozenset(
        element.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None
        for element in (node.targets if isinstance(node, ast.Assign) else [node.target])
        if isinstance(element, ast.Name)
        and any(
            isinstance(child, ast.Constant)
            and isinstance(child.value, str)
            and child.value.endswith(".py")
            for child in ast.walk(node.value)
        )
    )


def _unread_target(node: ast.Call, named: frozenset[str]) -> bool:
    """Whether a dynamic import call names its target only at runtime.

    A literal target, one that carries a ``.py`` literal, or a name assigned
    such an expression is read: the literal is a mention the file records.
    Anything else, such as a module name built at runtime, may reach any file.
    """
    arguments = node.args
    if _called_name(node) == "run_path":
        target = arguments[0] if arguments else None
    elif _called_name(node) == "spec_from_file_location":
        target = arguments[1] if len(arguments) > 1 else None
    else:
        target = arguments[0] if arguments else None
    if isinstance(target, ast.Constant):
        return False
    # A name assigned such a path, inside an expression such as str(path).
    return target is None or not any(
        (
            isinstance(child, ast.Constant)
            and isinstance(child.value, str)
            and child.value.endswith(".py")
        )
        or (isinstance(child, ast.Name) and child.id in named)
        for child in ast.walk(target)
    )


def _is_interpreter(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "executable"
        and isinstance(node.value, ast.Name)
        and node.value.id == "sys"
    )


def _literal_assigned(tree: ast.AST) -> frozenset[str]:
    """Names a file assigns a string literal to."""
    return frozenset(
        element.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign | ast.AnnAssign)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
        for element in (node.targets if isinstance(node, ast.Assign) else [node.target])
        if isinstance(element, ast.Name)
    )


def _readable(target: ast.expr | None, tree: ast.AST) -> bool:
    """Whether started code is a string in this file, or a name it assigns one to.

    The code a test starts usually sits in a string of the same file, whose
    imports ``_mentions`` reads.
    """
    if isinstance(target, ast.Name):
        return target.id in _literal_assigned(tree)
    return target is not None and any(
        isinstance(child, ast.Constant) and isinstance(child.value, str)
        for child in ast.walk(target)
    )


def _starts_unread_code(container: ast.List | ast.Tuple, tree: ast.AST) -> bool:
    """Whether a command starts Python with ``-m``/``-c`` and unreadable code."""
    elements = container.elts
    start = next(
        (index + 1 for index, item in enumerate(elements) if _is_interpreter(item)),
        None,
    )
    if start is None:
        return False
    for index in range(start, len(elements) - 1):
        flag = _literal(elements[index])
        # Interpreter options such as -u or -O precede the code flag.
        if flag is None or not flag.startswith("-"):
            break
        if flag in _CODE_FLAGS:
            return not _readable(elements[index + 1], tree)
    return False


def _mention(text: str, modules: list[str], files: list[str]) -> None:
    """Record the modules and files a string constant names.

    A test may name what it reads, runs or imports in another process only as
    a string; a variable-built path usually still names its file.
    """
    if "import" in text:
        modules.extend(_EMBEDDED_IMPORT.findall(text))
    if "." in text and _DOTTED.match(text):
        modules.append(text)
    if text.endswith(".py"):
        files.append(text)


def _parse(
    tree: ast.Module,
) -> tuple[tuple[_Import, ...], tuple[str, ...], tuple[str, ...], bool, bool]:
    """Return (imports, module mentions, file reads, unparsed, spawned)."""
    imports: list[_Import] = []
    modules: list[str] = []
    files: list[str] = []
    unparsed = False
    spawned = False
    named: frozenset[str] | None = None
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.extend(_Import(0, alias.name, ()) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imports.append(
                _Import(
                    node.level,
                    node.module or "",
                    tuple(alias.name for alias in node.names),
                )
            )
        elif isinstance(node, ast.Call) and _called_name(node) in (
            _DYNAMIC_MODULE_CALLS | _DYNAMIC_FILE_CALLS
        ):
            named = _names_a_path(tree) if named is None else named
            unparsed = unparsed or _unread_target(node, named)
        elif isinstance(node, ast.List | ast.Tuple):
            spawned = spawned or _starts_unread_code(node, tree)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            _mention(node.value, modules, files)
    return (
        tuple(imports),
        tuple(modules),
        tuple(sorted(set(files))),
        unparsed,
        spawned,
    )


def _read(path: Path, relative: str, cached: _Parsed | None) -> _Parsed | None:
    """Parse one file, reusing the cached record only for identical bytes."""
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    digest = hashlib.sha256(raw).hexdigest()
    if cached is not None and cached.digest == digest:
        return cached
    try:
        tree = ast.parse(raw)
    except SyntaxError:
        return None
    imports, modules, file_names, unparsed, spawned = _parse(tree)
    return _Parsed(
        digest=digest,
        names=module_names(relative),
        package=PurePosixPath(relative).name == "__init__.py",
        imports=imports,
        modules=modules,
        file_names=file_names,
        unparsed=unparsed,
        spawned=spawned,
        # A PIT lane is only owed when a selected file carries the marker.
        pit=b"mark.pit" in raw,
    )


def _file_target(
    name: str, importer: str, by_name: dict[str, list[str]], paths: set[str]
) -> list[str]:
    """Files a literal path can mean: repository-relative, or next to the importer."""
    if name in paths:
        return [name]
    if "/" in name or name.startswith("."):
        parts: list[str] = []
        for part in (*importer.rsplit("/", 1)[:-1], *name.split("/")):
            if part == ".." and parts:
                parts.pop()
            elif part not in ("", "."):
                parts.append(part)
        candidate = "/".join(parts)
        found = [candidate] if candidate in paths else []
        return found if found or "/" in name[: len(name) - 3] else by_name.get(name, [])
    candidates = by_name.get(name, [])
    if len(candidates) == 1:
        return candidates
    # A bare name such as "conftest.py" means the one nearest the importer.
    directory = importer.rsplit("/", 1)[0]
    while directory:
        if nearest := [
            path for path in candidates if path.rsplit("/", 1)[0] == directory
        ]:
            return nearest
        directory = directory.rsplit("/", 1)[0] if "/" in directory else ""
    return []


def _resolve(
    parsed: _Parsed,
    path: str,
    known: set[str],
    by_name: dict[str, list[str]],
    paths: set[str],
) -> tuple[frozenset[str], frozenset[str], bool]:
    """Resolve one file's parsed imports against the current set of names.

    Returns (imported names, undefined names, opaque). The undefined names are
    imports the tree no longer satisfies, that is of a module that was
    deleted or renamed: its importers still have to run.
    """
    own = parsed.names[0].split(".")
    targets: set[str] = set()
    missing: set[str] = set()
    for statement in parsed.imports:
        stem = statement.base
        if statement.level:
            package = own[: len(own) - statement.level + int(parsed.package)]
            stem = ".".join((*package, statement.base) if statement.base else package)
        # `import a.b.c` and `from a.b import c` run every ancestor package.
        parts = stem.split(".")
        prefixes = [".".join(parts[:length]) for length in range(1, len(parts) + 1)]
        targets.update(prefix for prefix in prefixes if prefix in known)
        missing.update(prefix for prefix in prefixes if prefix not in known)
        for name in statement.names:
            # `from a.b import c`: c may be a module or a plain name.
            member = f"{stem}.{name}"
            (targets if member in known else missing).add(member)
    for name in parsed.modules:
        targets.update(prefix for prefix in _prefixes(name) if prefix in known)
    for name in parsed.file_names:
        for target in _file_target(name, path, by_name, paths):
            targets.update(module_names(target))
    return frozenset(targets), frozenset(missing), parsed.unparsed or parsed.spawned


@dataclass(frozen=True)
class FileFacts:
    """What one file is imported as, what it imports, and whether it is opaque."""

    digest: str
    names: tuple[str, ...]
    imports: frozenset[str]
    # imported names the tree does not define: a deleted or renamed module
    undefined: frozenset[str]
    opaque: bool
    pit: bool


@dataclass(frozen=True)
class ModuleGraph:
    """Import facts for every workspace Python file at one moment."""

    facts: dict[str, FileFacts]
    test_files: frozenset[str]
    # module name -> the files that import it, here or before a deletion
    importers: dict[str, frozenset[str]]
    always_selected: frozenset[str]


def _load_cache(path: Path) -> dict[str, _Parsed]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict) or payload.get("version") != _CACHE_VERSION:
        return {}
    files = payload.get("files")
    if not isinstance(files, dict):
        return {}
    return {
        path: parsed
        for path, record in files.items()
        if isinstance(path, str) and (parsed := _loads(record)) is not None
    }


def _conftests(path: str, paths: set[str]) -> Iterator[str]:
    """The ``conftest.py`` files pytest loads for a module, nearest first."""
    directory = path.rsplit("/", 1)[0]
    while directory:
        candidate = f"{directory}/conftest.py"
        if candidate in paths:
            yield candidate
        directory = directory.rsplit("/", 1)[0] if "/" in directory else ""


def _link_conftests(
    paths: set[str], facts: dict[str, FileFacts], importers: dict[str, set[str]]
) -> None:
    """A test runs on the fixtures its conftests build: it imports what they do."""
    for path in paths:
        if is_test_path(path):
            for conftest in _conftests(path, paths):
                for name in facts[conftest].names:
                    importers.setdefault(name, set()).add(path)


def _write_cache(cache_path: Path, parsed_by_path: dict[str, _Parsed]) -> None:
    """Replace the parse cache atomically; a cache that cannot be written is skipped."""
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(
            dir=cache_path.parent, prefix="module-graph-", suffix=".tmp"
        )
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "version": _CACHE_VERSION,
                    "files": {
                        path: parsed.dumps()
                        for path, parsed in sorted(parsed_by_path.items())
                    },
                },
                handle,
                sort_keys=True,
            )
        Path(name).replace(cache_path)
    except OSError:
        pass


def load_module_graph(root: Path, *, cache: Path | None = None) -> ModuleGraph:
    """Parse every workspace Python file once and index who imports whom.

    ``cache`` names where parsed imports are kept; it defaults to a path under
    the root, and a replay of several trees shares one to parse only what
    changed between them.
    """
    cache_path = cache or root / _CACHE_PATH
    cached = _load_cache(cache_path)
    parsed_by_path: dict[str, _Parsed] = {}
    for file in _python_files(root):
        relative = file.relative_to(root).as_posix()
        if parsed := _read(file, relative, cached.get(relative)):
            parsed_by_path[relative] = parsed
    paths = set(parsed_by_path)
    known = {name for parsed in parsed_by_path.values() for name in parsed.names}
    by_name: dict[str, list[str]] = {}
    for path in sorted(paths):
        by_name.setdefault(PurePosixPath(path).name, []).append(path)
    facts: dict[str, FileFacts] = {}
    importers: dict[str, set[str]] = {}
    undefined: dict[str, set[str]] = {}
    always: set[str] = set()
    for path, parsed in parsed_by_path.items():
        targets, missing, opaque = _resolve(parsed, path, known, by_name, paths)
        facts[path] = FileFacts(
            parsed.digest, parsed.names, targets, missing, opaque, parsed.pit
        )
        for target in targets:
            importers.setdefault(target, set()).add(path)
        for target in missing:
            undefined.setdefault(target, set()).add(path)
        if opaque and is_test_path(path):
            always.add(path)
    for target, files in undefined.items():
        importers.setdefault(target, set()).update(files)
    _link_conftests(paths, facts, importers)
    if parsed_by_path != cached:
        _write_cache(cache_path, parsed_by_path)
    return ModuleGraph(
        facts=facts,
        test_files=frozenset(path for path in paths if is_test_path(path)),
        importers={name: frozenset(files) for name, files in importers.items()},
        always_selected=frozenset(always),
    )


@dataclass(frozen=True)
class AffectedTests:
    """Test files a change set can reach, grouped by the reason they were kept."""

    selected: tuple[str, ...]
    changed: tuple[str, ...]
    dependents: tuple[str, ...]
    conftest: tuple[str, ...]
    always: tuple[str, ...]
    # every changed or importing workspace file, test or not
    affected: tuple[str, ...]
    changed_modules: int
    opaque: bool


def select_affected_tests(
    graph: ModuleGraph, changed_paths: Sequence[str]
) -> AffectedTests:
    """Select the test files that import a changed module, however indirectly.

    A changed module, its importers and their importers are affected, and so
    are the importers of a module the change deleted or renamed. A test file
    is kept when it changed itself, when it is affected, when a
    ``conftest.py`` above it changed, or, for a change outside the tests,
    when its dynamic target cannot be read. ``opaque`` reports an affected
    non-test file the AST cannot see through: the selection may be incomplete
    and the caller must widen.
    """
    changed = {
        path.replace("\\", "/") for path in changed_paths if path.endswith(".py")
    }
    seeds = {name for path in changed for name in module_names(path)}
    affected: set[str] = set()
    reached = set(seeds)
    frontier = list(seeds)
    while frontier:
        for path in graph.importers.get(frontier.pop(), ()):
            if path not in affected:
                affected.add(path)
                for name in graph.facts[path].names:
                    if name not in reached:
                        reached.add(name)
                        frontier.append(name)
    directories = {
        path.rsplit("/", 1)[0] + "/" if "/" in path else ""
        for path in changed
        if path.rsplit("/", 1)[-1] == "conftest.py"
    }
    changed_tests = {path for path in changed if path in graph.test_files}
    from_conftest = {
        path
        for path in graph.test_files
        if any(path.startswith(directory) for directory in directories)
    }
    # A test-only change cannot reach what an opaque test reads or starts.
    always = (
        graph.always_selected
        if any(path not in graph.test_files for path in changed)
        else frozenset()
    )
    dependent = {path for path in affected if path in graph.test_files}
    return AffectedTests(
        selected=tuple(sorted(changed_tests | dependent | from_conftest | always)),
        changed=tuple(sorted(changed_tests)),
        dependents=tuple(sorted(dependent - changed_tests)),
        conftest=tuple(sorted(from_conftest - changed_tests - dependent)),
        always=tuple(sorted(always)),
        affected=tuple(sorted(set(changed) & set(graph.facts) | affected)),
        changed_modules=len(seeds),
        opaque=any(
            graph.facts[path].opaque for path in affected if not _is_test_side(path)
        ),
    )
