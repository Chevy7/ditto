"""Module-level import facts for the affected verification ladder.

The package closure in ``impact_scope`` answers "which owners' tests does a
change owe". This module answers the finer question the affected ladder needs:
which modules import a changed module, directly or through other modules, so
the ladder runs the tests that can reach the change and names why it skipped
the rest. Every selected test still executes against the current tree; nothing
here is a result cache (ADR 0010 forbids one for verification). The only cached
value is each file's parsed imports, keyed by the file's content hash.

Edges come from the AST only: absolute and relative imports of workspace
modules (including test-tree helpers imported via ``conftest.py`` ``sys.path``
entries); ``import_module``/``__import__`` calls with a literal target;
``spec_from_file_location``/``run_path`` calls whose target is a static path
expression naming a Python file; and string constants that name a workspace
module or file or carry the ``import`` lines of code a test starts in another
process. A test file whose dynamic target, or the code it starts, the AST
cannot read is always selected. When such an opaque file is not a test and a
change reaches it, or when any workspace Python file cannot be read or parsed,
the selection cannot see through it and the caller must fall back to the full
gate.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import sys
import tempfile
import textwrap
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

_SOURCE_ROOT = re.compile(r"^(?:packages/[^/]+|apps/backend)/src/")
SCAN_ROOTS = (
    "conftest.py",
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
_ARG_FLAGS = frozenset({"-W", "-X"})
_DOTTED = re.compile(r"^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*$")
_IMPORT_HINT = re.compile(
    r"(?:^|[;\n])\s*(?:from\s+[A-Za-z_][\w.]*\s+import\b|import\s+[A-Za-z_])"
)
_EMBEDDED_FROM = re.compile(
    r"(?:^|[;\n])\s*from\s+([A-Za-z_][\w.]*)\s+import\s+(\([^)]*\)|[^\n;#]+)"
)
_EMBEDDED_PLAIN = re.compile(r"(?:^|[;\n])\s*import\s+([^\n;#]+)")
_PATH_WRAPPER_CALLS = frozenset({"str", "fspath", "resolve", "expanduser", "absolute"})
_PATH_JOIN_CALLS = frozenset(
    {"Path", "PurePath", "PurePosixPath", "join", "joinpath", "with_name"}
)
_STRING_WRAPPER_CALLS = frozenset({"dedent", "strip", "lstrip", "rstrip"})
_PY_SUFFIX_LEN = len(".py")
_MAX_FIXED_POINT_PASSES = 4
_OWNER_ROOT_DEPTH = 2
_CACHE_VERSION = 6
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


def is_test_side(path: str) -> bool:
    """Whether a file belongs to a test tree (tests, helpers, conftests, fixtures)."""
    return "/tests/" in path or path.startswith("tests/")


def import_statements(source: bytes) -> frozenset[tuple[int, str, tuple[str, ...]]]:
    """The import statements of one module, for comparing two versions of it."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return frozenset()
    return frozenset((item.level, item.base, item.names) for item in _parse(tree)[0])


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
        if base.is_file():
            if base.name.endswith(".py"):
                yield base
            continue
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


def _keyword(node: ast.Call, name: str) -> ast.expr | None:
    return next((kw.value for kw in node.keywords if kw.arg == name), None)


def _prefixes(stem: str) -> list[str]:
    """A dotted name and each of its ancestors, shortest first."""
    parts = stem.split(".")
    return [".".join(parts[:length]) for length in range(1, len(parts) + 1)]


def _is_py_file_literal(value: str) -> bool:
    """Whether a string names a concrete Python file (not ``.py`` or a glob)."""
    name = PurePosixPath(value).name
    return (
        value.endswith(".py")
        and len(name) > _PY_SUFFIX_LEN
        and not any(ch in value for ch in "*?[]")
    )


_DUNDER_IMPORT_FROMLIST_INDEX = 3
_DUNDER_IMPORT_LEVEL_INDEX = 4


def _is_path_call(node: ast.Call, named: frozenset[str]) -> bool:
    callee = _called_name(node)
    if callee in _PATH_WRAPPER_CALLS:
        arg = (
            node.args[0]
            if node.args
            else (node.func.value if isinstance(node.func, ast.Attribute) else None)
        )
        return arg is not None and _is_path_expr(arg, named)
    return (
        callee in _PATH_JOIN_CALLS
        and bool(node.args)
        and _is_path_expr(node.args[-1], named)
    )


def _is_path_expr(node: ast.AST, named: frozenset[str] = frozenset()) -> bool:
    """Whether an AST expression statically constructs a concrete ``.py`` path."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return _is_py_file_literal(node.value)
    if isinstance(node, ast.Name):
        return node.id in named
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return _is_path_expr(node.right, named)
    return isinstance(node, ast.Call) and _is_path_call(node, named)


def _bound_names(tree: ast.AST) -> tuple[list[tuple[str, ast.expr]], set[str]]:
    """Collect simple assignments and names rebound outside simple assignment."""
    assignments: list[tuple[str, ast.expr]] = []
    non_static: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    assignments.append((target.id, node.value))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.value is not None:
                assignments.append((node.target.id, node.value))
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            non_static.add(node.target.id)
        elif isinstance(node, ast.arg):
            non_static.add(node.arg)
        elif isinstance(node, ast.For | ast.AsyncFor) and isinstance(
            node.target, ast.Name
        ):
            non_static.add(node.target.id)
    return assignments, non_static


def _names_a_path(tree: ast.AST) -> frozenset[str]:
    """Names whose every binding in ``tree`` statically names a Python file."""
    assignments, non_static = _bound_names(tree)
    by_name: dict[str, list[ast.expr]] = {}
    for name, value in assignments:
        if name not in non_static:
            by_name.setdefault(name, []).append(value)
    known: set[str] = set()
    for _ in range(_MAX_FIXED_POINT_PASSES):
        updated = {
            name
            for name, values in by_name.items()
            if all(_is_path_expr(value, frozenset(known)) for value in values)
        }
        if updated == known:
            break
        known = updated
    return frozenset(known)


def _literal_fromlist(node: ast.expr | None) -> tuple[str, ...]:
    if not isinstance(node, ast.List | ast.Tuple):
        return ()
    names = [_literal(element) for element in node.elts]
    if all(isinstance(item, str) for item in names):
        return tuple(item for item in names if item)
    return ()


def _dunder_import(node: ast.Call, target: str) -> tuple[_Import | None, bool]:
    level_node = (
        node.args[_DUNDER_IMPORT_LEVEL_INDEX]
        if len(node.args) > _DUNDER_IMPORT_LEVEL_INDEX
        else _keyword(node, "level")
    )
    if level_node is not None and not (
        isinstance(level_node, ast.Constant) and level_node.value == 0
    ):
        return None, True
    if target.startswith(".") or not _DOTTED.match(target):
        return None, True
    fromlist_node = (
        node.args[_DUNDER_IMPORT_FROMLIST_INDEX]
        if len(node.args) > _DUNDER_IMPORT_FROMLIST_INDEX
        else _keyword(node, "fromlist")
    )
    return _Import(0, target, _literal_fromlist(fromlist_node)), False


def _relative_import_module(node: ast.Call, target: str) -> tuple[_Import | None, bool]:
    level = len(target) - len(target.lstrip("."))
    rest = target[level:]
    if rest and not _DOTTED.match(rest):
        return None, True
    pkg_node = node.args[1] if len(node.args) > 1 else _keyword(node, "package")
    if isinstance(pkg_node, ast.Name) and pkg_node.id == "__package__":
        return _Import(level, rest, ()), False
    pkg = _literal(pkg_node)
    if not pkg or not _DOTTED.match(pkg):
        return None, True
    parts = pkg.split(".")
    trim = level - 1
    if trim >= len(parts):
        return None, True
    base_parts = parts[: len(parts) - trim]
    full = ".".join((*base_parts, rest) if rest else base_parts)
    return _Import(0, full, ()), False


def _dynamic_module_import(node: ast.Call) -> tuple[_Import | None, bool]:
    """Read a literal ``import_module`` / ``__import__`` call, else mark opaque."""
    name_node = node.args[0] if node.args else _keyword(node, "name")
    target = _literal(name_node)
    if not target:
        return None, True
    if _called_name(node) == "__import__":
        return _dunder_import(node, target)
    if target.startswith("."):
        return _relative_import_module(node, target)
    return (_Import(0, target, ()), False) if _DOTTED.match(target) else (None, True)


def _unread_file_target(node: ast.Call, named: frozenset[str]) -> bool:
    """Whether ``spec_from_file_location`` / ``run_path`` targets a runtime path."""
    if _called_name(node) == "run_path":
        target = node.args[0] if node.args else _keyword(node, "path_name")
    else:
        target = node.args[1] if len(node.args) > 1 else _keyword(node, "location")
    return target is None or not _is_path_expr(target, named)


def _is_interpreter(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "executable"
        and isinstance(node.value, ast.Name)
        and node.value.id == "sys"
    )


def _is_readable_string_call(node: ast.Call, literal_names: frozenset[str]) -> bool:
    callee = _called_name(node)
    if callee in _STRING_WRAPPER_CALLS:
        if callee == "dedent":
            return len(node.args) == 1 and _is_readable_string(
                node.args[0], literal_names
            )
        return isinstance(node.func, ast.Attribute) and _is_readable_string(
            node.func.value, literal_names
        )
    return (
        isinstance(node.func, ast.Attribute)
        and node.func.attr == "join"
        and _literal(node.func.value) is not None
        and len(node.args) == 1
        and isinstance(node.args[0], ast.List | ast.Tuple)
        and all(
            _is_readable_string(element, literal_names) for element in node.args[0].elts
        )
    )


def _is_readable_string(node: ast.expr, literal_names: frozenset[str]) -> bool:
    """Whether an AST expression evaluates to string literals present in this file."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return True
    if isinstance(node, ast.Name):
        return node.id in literal_names
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _is_readable_string(node.left, literal_names) and _is_readable_string(
            node.right, literal_names
        )
    return isinstance(node, ast.Call) and _is_readable_string_call(node, literal_names)


def _literal_assigned(tree: ast.AST) -> frozenset[str]:
    """Names whose every binding in ``tree`` is a statically readable string."""
    assignments, non_static = _bound_names(tree)
    by_name: dict[str, list[ast.expr]] = {}
    for name, value in assignments:
        if name not in non_static:
            by_name.setdefault(name, []).append(value)
    known: set[str] = set()
    for _ in range(_MAX_FIXED_POINT_PASSES):
        updated = {
            name
            for name, values in by_name.items()
            if all(_is_readable_string(value, frozenset(known)) for value in values)
        }
        if updated == known:
            break
        known = updated
    return frozenset(known)


def _invocation_is_unread(
    elements: Sequence[ast.expr],
    start: int,
    named: frozenset[str],
    literal_names: frozenset[str],
) -> bool:
    """Inspect arguments after one ``sys.executable`` element in an argv list."""
    index = start
    while index < len(elements):
        item = elements[index]
        flag = _literal(item)
        if flag is not None and flag.startswith("-"):
            if flag == "--":
                return False
            if flag in _CODE_FLAGS:
                return index + 1 >= len(elements) or not _is_readable_string(
                    elements[index + 1], literal_names
                )
            if flag in _ARG_FLAGS:
                index += 2
                continue
            index += 1
            continue
        # First positional argument after interpreter flags is a script path.
        return not _is_path_expr(item, named)
    return False


def _starts_unread_code(
    container: ast.List | ast.Tuple,
    named: frozenset[str],
    literal_names: frozenset[str],
) -> bool:
    """Whether a command starts Python with code or a script the AST cannot read."""
    elements = container.elts
    return any(
        _invocation_is_unread(elements, index + 1, named, literal_names)
        for index, item in enumerate(elements)
        if _is_interpreter(item)
    )


def _fallback_embedded_imports(text: str) -> list[str]:
    found: list[str] = []
    for stem, rhs in _EMBEDDED_FROM.findall(text):
        found.append(stem)
        cleaned = re.sub(r"\bas\s+\w+", "", rhs)
        found.extend(f"{stem}.{name}" for name in re.findall(r"[A-Za-z_]\w*", cleaned))
    for rhs in _EMBEDDED_PLAIN.findall(text):
        for chunk in rhs.split(","):
            module = chunk.strip().split()[0] if chunk.strip() else ""
            if _DOTTED.match(module):
                found.append(module)
    return found


def _extract_embedded_imports(text: str) -> list[str]:
    """Read ``import`` and ``from ... import ...`` statements inside a string."""
    if "import" not in text or _IMPORT_HINT.search(text) is None:
        return []
    try:
        embedded = ast.parse(textwrap.dedent(text))
    except (SyntaxError, ValueError):
        return _fallback_embedded_imports(text)
    found: list[str] = []
    for node in ast.walk(embedded):
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.append(node.module)
            found.extend(
                f"{node.module}.{alias.name}"
                for alias in node.names
                if alias.name != "*"
            )
    return found


def _mention(text: str, modules: list[str], files: list[str]) -> None:
    """Record the modules and files a string constant names.

    A test may name what it reads, runs or imports in another process only as
    a string; a variable-built path usually still names its file.
    """
    modules.extend(_extract_embedded_imports(text))
    if "." in text and _DOTTED.match(text):
        modules.append(text)
    if _is_py_file_literal(text):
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
    literal_names: frozenset[str] | None = None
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
        elif isinstance(node, ast.Call):
            callee = _called_name(node)
            if callee in _DYNAMIC_MODULE_CALLS:
                recorded, is_opaque = _dynamic_module_import(node)
                if recorded is not None:
                    imports.append(recorded)
                unparsed = unparsed or is_opaque
            elif callee in _DYNAMIC_FILE_CALLS:
                named = _names_a_path(tree) if named is None else named
                unparsed = unparsed or _unread_file_target(node, named)
        elif isinstance(node, ast.List | ast.Tuple) and any(
            _is_interpreter(item) for item in node.elts
        ):
            named = _names_a_path(tree) if named is None else named
            literal_names = (
                _literal_assigned(tree) if literal_names is None else literal_names
            )
            spawned = spawned or _starts_unread_code(node, named, literal_names)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            _mention(node.value, modules, files)
    return (
        tuple(imports),
        tuple(modules),
        tuple(sorted(set(files))),
        unparsed,
        spawned,
    )


def _read(path: Path, relative: str, cached: _Parsed | None) -> tuple[_Parsed, bool]:
    """Parse one file, reusing cached facts only for identical bytes.

    Returns ``(parsed, ok)``. An unreadable or unparseable file returns an
    opaque record with ``ok=False`` so callers fail closed rather than silently
    dropping nodes and edges.
    """
    package = PurePosixPath(relative).name == "__init__.py"
    try:
        raw = path.read_bytes()
    except OSError:
        return (
            _Parsed(
                digest="",
                names=module_names(relative),
                package=package,
                imports=(),
                modules=(),
                file_names=(),
                unparsed=True,
                spawned=False,
                pit=True,
            ),
            False,
        )
    digest = hashlib.sha256(raw).hexdigest()
    if cached is not None and cached.digest == digest:
        return cached, True
    try:
        tree = ast.parse(raw)
    except (SyntaxError, ValueError):
        return (
            _Parsed(
                digest="",
                names=module_names(relative),
                package=package,
                imports=(),
                modules=(),
                file_names=(),
                unparsed=True,
                spawned=False,
                pit=b"mark.pit" in raw,
            ),
            False,
        )
    imports, modules, file_names, unparsed, spawned = _parse(tree)
    return (
        _Parsed(
            digest=digest,
            names=module_names(relative),
            package=package,
            imports=imports,
            modules=modules,
            file_names=file_names,
            unparsed=unparsed,
            spawned=spawned,
            # A PIT lane is only owed when a selected file carries the marker.
            pit=b"mark.pit" in raw,
        ),
        True,
    )


def _normalize_relative(importer: str, name: str) -> str:
    parts: list[str] = []
    for part in (*importer.rsplit("/", 1)[:-1], *name.split("/")):
        if part == ".." and parts:
            parts.pop()
        elif part not in ("", "."):
            parts.append(part)
    return "/".join(parts)


def _file_target(
    name: str, importer: str, by_name: dict[str, list[str]], paths: set[str]
) -> list[str]:
    """Files a literal path can mean: repository-relative, or next to the importer."""
    if name in paths:
        return [name]
    if "/" in name or name.startswith("."):
        candidate = _normalize_relative(importer, name)
        found = [candidate] if candidate in paths else []
        return found if found or "/" in name[: len(name) - 3] else by_name.get(name, [])
    candidates = by_name.get(name, [])
    if len(candidates) == 1:
        return candidates
    # A bare name such as "conftest.py" means the one nearest the importer.
    directory = importer.rsplit("/", 1)[0] if "/" in importer else ""
    while directory:
        if nearest := [
            path for path in candidates if path.rsplit("/", 1)[0] == directory
        ]:
            return nearest
        directory = directory.rsplit("/", 1)[0] if "/" in directory else ""
    return []


def _unresolved_file_candidates(name: str, importer: str) -> list[str]:
    """Workspace paths an unresolved ``.py`` literal could name after deletion."""
    candidates: list[str] = []
    if "/" in name and not name.startswith("."):
        candidates.append(name.lstrip("/"))
    if "/" in name or name.startswith("."):
        normalized = _normalize_relative(importer, name)
        if normalized and normalized not in candidates:
            candidates.append(normalized)
    else:
        directory = importer.rsplit("/", 1)[0] if "/" in importer else ""
        candidates.append(f"{directory}/{name}" if directory else name)
    return candidates


def _test_sys_path_roots(path: str) -> tuple[str, ...]:
    """Ancestor dotted prefixes a conftest under the same owner may add to sys.path."""
    parts = path.split("/")[:-1]
    if not parts:
        return ()
    stop = (
        _OWNER_ROOT_DEPTH
        if parts[0] in {"packages", "apps", "tooling"}
        and len(parts) >= _OWNER_ROOT_DEPTH
        else 1
    )
    return tuple(".".join(parts[:length]) for length in range(len(parts), stop - 1, -1))


def _resolve_test_local(
    stem: str,
    names: tuple[str, ...],
    path: str,
    known: set[str],
    targets: set[str],
    missing: set[str],
    *,
    record_missing: bool,
) -> None:
    """Resolve an import enabled by a test tree's ``conftest.py`` ``sys.path``."""
    if not stem:
        return
    roots = _test_sys_path_roots(path)
    prefixes = _prefixes(stem)
    for prefix_root in roots:
        local_prefixes = [f"{prefix_root}.{prefix}" for prefix in prefixes]
        local_members = [f"{prefix_root}.{stem}.{name}" for name in names]
        matched = [item for item in (*local_prefixes, *local_members) if item in known]
        if matched:
            targets.update(matched)
            missing.update(
                item for item in (*local_prefixes, *local_members) if item not in known
            )
            return
    # Record deleted local helper candidates without indexing stdlib names.
    if record_missing and stem.split(".", 1)[0] not in sys.stdlib_module_names:
        for prefix_root in roots:
            missing.add(f"{prefix_root}.{stem}")
            for name in names:
                missing.add(f"{prefix_root}.{stem}.{name}")


def _resolve_statement(
    statement: _Import,
    own: list[str],
    parsed: _Parsed,
    path: str,
    known: set[str],
    targets: set[str],
    missing: set[str],
) -> None:
    stem = statement.base
    if statement.level:
        package = own[: len(own) - statement.level + int(parsed.package)]
        stem = ".".join((*package, statement.base) if statement.base else package)
    # `import a.b.c` and `from a.b import c` run every ancestor package.
    for prefix in _prefixes(stem) if stem else ():
        (targets if prefix in known else missing).add(prefix)
    for name in statement.names:
        # `from a.b import c`: c may be a module or a plain name.
        member = f"{stem}.{name}" if stem else name
        (targets if member in known else missing).add(member)
    if is_test_side(path) and not statement.level:
        _resolve_test_local(
            stem,
            statement.names,
            path,
            known,
            targets,
            missing,
            record_missing=stem not in known,
        )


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
        _resolve_statement(statement, own, parsed, path, known, targets, missing)
    for name in parsed.modules:
        for prefix in _prefixes(name):
            (targets if prefix in known else missing).add(prefix)
    for name in parsed.file_names:
        found = _file_target(name, path, by_name, paths)
        for target in found:
            targets.update(module_names(target))
        if not found:
            for candidate in _unresolved_file_candidates(name, path):
                missing.update(module_names(candidate))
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
    # True when any workspace file could not be read or parsed
    incomplete: bool = False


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
    directory = path.rsplit("/", 1)[0] if "/" in path else ""
    while directory:
        candidate = f"{directory}/conftest.py"
        if candidate in paths:
            yield candidate
        directory = directory.rsplit("/", 1)[0] if "/" in directory else ""
    if "conftest.py" in paths:
        yield "conftest.py"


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
    tmp_path: Path | None = None
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(
            dir=cache_path.parent, prefix="module-graph-", suffix=".tmp"
        )
        tmp_path = Path(name)
        try:
            handle = os.fdopen(descriptor, "w", encoding="utf-8")
        except OSError:
            os.close(descriptor)
            raise
        with handle:
            json.dump(
                {
                    "version": _CACHE_VERSION,
                    "files": {
                        path: parsed.dumps()
                        for path, parsed in sorted(parsed_by_path.items())
                        if parsed.digest
                    },
                },
                handle,
                sort_keys=True,
            )
        tmp_path.replace(cache_path)
        tmp_path = None
    except OSError:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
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
    incomplete = False
    for file in _python_files(root):
        relative = file.relative_to(root).as_posix()
        parsed, ok = _read(file, relative, cached.get(relative))
        parsed_by_path[relative] = parsed
        if not ok:
            incomplete = True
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
    cacheable = {
        path: parsed for path, parsed in parsed_by_path.items() if parsed.digest
    }
    if cacheable != cached:
        _write_cache(cache_path, cacheable)
    return ModuleGraph(
        facts=facts,
        test_files=frozenset(path for path in paths if is_test_path(path)),
        importers={name: frozenset(files) for name, files in importers.items()},
        always_selected=frozenset(always),
        incomplete=incomplete,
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
    non-test file the AST cannot see through, or a workspace file that could
    not be parsed: the selection may be incomplete and the caller must widen.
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
    affected_all = (set(changed) & set(graph.facts)) | affected
    return AffectedTests(
        selected=tuple(sorted(changed_tests | dependent | from_conftest | always)),
        changed=tuple(sorted(changed_tests)),
        dependents=tuple(sorted(dependent - changed_tests)),
        conftest=tuple(sorted(from_conftest - changed_tests - dependent)),
        always=tuple(sorted(always)),
        affected=tuple(sorted(affected_all)),
        changed_modules=len(seeds),
        opaque=graph.incomplete
        or any(
            graph.facts[path].opaque for path in affected_all if not is_test_side(path)
        ),
    )
