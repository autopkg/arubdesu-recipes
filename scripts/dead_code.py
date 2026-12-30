#!/usr/bin/env python3
"""Fail on Python that nothing runs, or that only its own tests run.

    python3 scripts/dead_code.py            # this checkout
    python3 scripts/dead_code.py <folder>   # another one, such as a worktree

A port of downtimer's tools/dead_code.py. Here a program is a processor AutoPkg loads, a script,
or an auditor run standalone. AutoPkg finds a processor's class by the file's name and calls its
main(), and reads input_variables, output_variables and description itself, so those count as run.

Code is live when a program can reach it: from the statements a module runs when it is started or
imported, through every name, attribute and import those statements lead to. `tests/` is followed
apart from the rest, so a function whose last caller went away is named even though its test still
passes. ruff sees one file at a time and reports neither.

It reads the source and runs none of it, and errs toward silence. A method or a field counts as
used when any live code has its name as an attribute, a keyword or a word in a string, whatever
object that was. So a name reported here is worth removing, and a clean run does not prove that
nothing is dead.

A name kept on purpose is in `KEPT` with its reason. An entry that is no longer needed fails too.
"""

import ast
import pathlib
import re
import symtable
import sys
from typing import Dict, Iterator, List, Mapping, NamedTuple, Sequence, Set, Tuple

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
KEPT: Dict[str, str] = {}
# Every folder holding Python that AutoPkg or a person runs; tests/ is read apart.
SHIPPED = ("MSMAU", "SharedProcessors", "scripts")
# What AutoPkg's Processor reads from a processor class itself.
AUTOPKG_READS = ("main", "input_variables", "output_variables", "description")
TESTS = ("tests",)
FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)
IDENTIFIER = re.compile(r"[A-Za-z_]\w*")
# Longer strings are prose, whose every word would count as a use.
LONGEST_NAMING_STRING = 200
# Bases that never call a method of the class. Any other base from outside this repository may.
PASSIVE_BASES = frozenset({"NamedTuple", "TypedDict", "Protocol", "object"})
# (module, name) or (module, "Class.member"), or (ANY_OWNER, word) for a word any member may match.
Key = Tuple[str, str]
ANY_OWNER = "*"


def main(arguments: Sequence[str]) -> int:
    root = pathlib.Path(arguments[0]).resolve() if arguments else REPO_ROOT
    found = problems(root, KEPT)
    for problem in found:
        print("{}:{}: {}".format(*problem))
    if found:
        print("Remove each one, or add it to KEPT in scripts/dead_code.py with the reason.")
        return 1
    print("no dead Python found; {} names kept on purpose".format(len(KEPT)))
    return 0


class Problem(NamedTuple):
    """One thing to fix, printed as `path:line: text`."""

    path: str
    line: int
    text: str


class Module(NamedTuple):
    """One parsed file, and what its imports named."""

    name: str
    path: str
    tree: ast.Module
    # {local name: module} for `import x`, {local name: (module, name)} for `from x import y`.
    modules: Dict[str, str]
    imported: Dict[str, Key]


class Definition(NamedTuple):
    """One name a module or a class defines."""

    path: str
    line: int
    kind: str


class Graph(NamedTuple):
    """What every definition refers to, and what each module runs by itself."""

    definitions: Dict[Key, Definition]
    uses: Dict[Key, Set[Key]]
    # {member name: every class member with it}, since the class behind `thing.name` is not known.
    members: Dict[str, Set[Key]]
    runs: Dict[str, Set[Key]]
    classes: Set[str]


def problems(root: pathlib.Path, kept: Mapping[str, str]) -> List[Problem]:
    """Each shipped name no program reaches and `kept` does not excuse, then each stale excuse."""
    shipped, tests = parse(root, SHIPPED), parse(root, TESTS)
    graph = build_graph([*shipped, *tests])
    # unittest finds its classes by itself, so everything a test module defines counts as run.
    for module in tests:
        graph.runs[module.name].update(key for key in graph.definitions if key[0] == module.name)
    for module in shipped:
        processor = (module.name, module.name)
        if processor in graph.definitions:
            graph.runs[module.name].add(processor)
            # A set comprehension: the members AutoPkg itself reads or calls.
            graph.runs[module.name].update(
                {(module.name, module.name + "." + name) for name in AUTOPKG_READS}
            )
    live, tested = reached(graph, shipped), reached(graph, [*shipped, *tests])
    # A set comprehension: a test module's own names are never reported.
    shipped_names = {module.name for module in shipped}
    found, excused = [], set()
    for key, (path, line, kind) in graph.definitions.items():
        if key[0] not in shipped_names or key in live:
            continue
        # Python reads a module's __all__ and its like itself.
        if key[1].startswith("__") and key[1].endswith("__"):
            continue
        name = path + ":" + key[1]
        if name in kept:
            excused.add(name)
            continue
        who = "only the tests use it" if key in tested else "nothing uses it"
        found.append(Problem(path, line, "{} {}: {}".format(kind, key[1], who)))
    for name in set(kept) - excused:
        text = "KEPT has {}, which is used now or no longer exists".format(name)
        found.append(Problem("scripts/dead_code.py", 1, text))
    return sorted(found)


def parse(root: pathlib.Path, folders: Sequence[str]) -> List[Module]:
    """Every Python file under the folders, in path order."""
    found = []
    for folder in folders:
        for path in sorted((root / folder).rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
            modules: Dict[str, str] = {}
            imported: Dict[str, Key] = {}
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for name in node.names:
                        modules[name.asname or name.name] = name.name
                elif isinstance(node, ast.ImportFrom) and node.module:
                    for name in node.names:
                        imported[name.asname or name.name] = (node.module, name.name)
            module_path = str(path.relative_to(root))
            found.append(Module(path.stem, module_path, tree, modules, imported))
    return found


def build_graph(modules: Sequence[Module]) -> Graph:
    graph = Graph({}, {}, {}, {}, set())
    for module in modules:
        for node in statements(module.tree.body):
            if isinstance(node, ast.ClassDef):
                graph.classes.add(node.name)
    for module in modules:
        graph.runs[module.name] = set()
        # A name imported here and read as `this_module.name` elsewhere leads to its own module.
        for local, origin in module.imported.items():
            graph.uses[(module.name, local)] = {origin}
        for node in statements(module.tree.body):
            add_statement(graph, module, node)
    return graph


def statements(body: Sequence[ast.stmt]) -> Iterator[ast.stmt]:
    """A module's own statements, those inside a top-level `if`, `try`, `with` or loop included."""
    for node in body:
        yield node
        if isinstance(node, (*FUNCTION, ast.ClassDef)):
            continue
        for part in ("body", "orelse", "finalbody"):
            yield from statements(getattr(node, part, []))
        for handler in getattr(node, "handlers", []):
            yield from statements(handler.body)


def add_statement(graph: Graph, module: Module, node: ast.stmt) -> None:
    runs = graph.runs[module.name]
    names = assigned(node)
    if isinstance(node, FUNCTION):
        define(graph, module, node.name, node.lineno, "function", references(module, node))
    elif isinstance(node, ast.ClassDef):
        add_class(graph, module, node)
    elif names:
        uses = references(module, node)
        for name in names:
            define(graph, module, name, node.lineno, "constant", uses)
    elif isinstance(node, (ast.If, ast.While)):
        runs.update(references(module, node.test))
    elif isinstance(node, ast.For):
        runs.update(references(module, node.iter))
    elif isinstance(node, ast.With):
        for item in node.items:
            runs.update(references(module, item.context_expr))
    elif not isinstance(node, (ast.Import, ast.ImportFrom, ast.Try)):
        runs.update(references(module, node))


def assigned(node: ast.stmt) -> List[str]:
    """The names an assignment gives a value, or a type alone."""
    targets: List[ast.expr] = []
    if isinstance(node, ast.AnnAssign):
        targets = [node.target]
    elif isinstance(node, ast.Assign):
        targets = list(node.targets)
    # Through a tuple's elements, but not into `record["key"] = …` or `thing.field = …`.
    names = []
    while targets:
        target = targets.pop()
        if isinstance(target, ast.Name):
            names.append(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            targets.extend(target.elts)
    return names


def define(graph: Graph, module: Module, name: str, line: int, kind: str, uses: Set[Key]) -> None:
    key = (module.name, name)
    graph.definitions[key] = Definition(module.path, line, kind)
    graph.uses.setdefault(key, set()).update(uses)


def references(module: Module, node: ast.AST) -> Set[Key]:
    """What one piece of code refers to."""
    names = global_names(node) | annotation_names(node)
    # A set comprehension: each bare name, as this module's own or one it imported.
    found = {(module.name, name) for name in names}
    for part in ast.walk(node):
        if isinstance(part, ast.Attribute):
            owner = part.value.id if isinstance(part.value, ast.Name) else ""
            found.add((module.modules.get(owner, ANY_OWNER), part.attr))
        elif isinstance(part, ast.keyword) and part.arg:
            found.add((ANY_OWNER, part.arg))
        elif isinstance(part, ast.Constant) and isinstance(part.value, str):
            if len(part.value) < LONGEST_NAMING_STRING:
                found.update((ANY_OWNER, word) for word in IDENTIFIER.findall(part.value))
        elif isinstance(part, ast.ImportFrom) and part.module:
            found.update((part.module, name.name) for name in part.names)
    return found


def global_names(node: ast.AST) -> Set[str]:
    """The names this code reads from its module, so not one a local of the same name hides."""
    source = ast.unparse(node)
    # In parentheses, so an expression that was written over several lines still parses.
    if isinstance(node, ast.expr):
        source = "(" + source + ")"
    tables = [symtable.symtable(source, "<node>", "exec")]
    names = set()
    while tables:
        table = tables.pop()
        tables.extend(table.get_children())
        at_module_level = table.get_type() == "module"
        for symbol in table.get_symbols():
            if symbol.is_referenced() and (at_module_level or symbol.is_global()):
                names.add(symbol.get_name())
    return names


def annotation_names(node: ast.AST) -> Set[str]:
    """Every name in a type annotation, quoted ones included."""
    names = set()
    for part in ast.walk(node):
        for field in ("annotation", "returns"):
            annotation = getattr(part, field, None)
            if isinstance(annotation, ast.AST):
                text = ast.unparse(annotation)
                names.update(IDENTIFIER.findall(text))
    return names


def add_class(graph: Graph, module: Module, node: ast.ClassDef) -> None:
    """The class with what its body runs, and each member it may be asked for by name."""
    define(graph, module, node.name, node.lineno, "class", set())
    key = (module.name, node.name)
    own = graph.uses[key]
    keywords = [keyword.value for keyword in node.keywords]
    for expression in [*node.bases, *node.decorator_list, *keywords]:
        own.update(references(module, expression))
    # A set comprehension: `Generic` for `typing.Generic[Item]`.
    bases = {ast.unparse(base).split("[")[0].split(".")[-1] for base in node.bases}
    called_by_its_base = bool(bases - PASSIVE_BASES - graph.classes)
    for member in node.body:
        uses = references(module, member)
        is_method = isinstance(member, FUNCTION)
        names = [member.name] if isinstance(member, FUNCTION) else assigned(member)
        # Python calls `__init__` and its like, and ctypes reads `_fields_`.
        reserved = any(name.startswith("_") and name.endswith("_") for name in names)
        if reserved or not is_method:
            own.update(uses)
        # A TypedDict may describe a record another program wrote, unread fields included, and a
        # NamedTuple's fields are read by unpacking it, which names no field.
        if reserved or bases & {"TypedDict", "NamedTuple"}:
            continue
        for name in names:
            member_name = node.name + "." + name
            kind = "method" if is_method else "field"
            define(graph, module, member_name, member.lineno, kind, uses)
            graph.members.setdefault(name, set()).add((module.name, member_name))
            if called_by_its_base and is_method:
                own.add((module.name, member_name))


def reached(graph: Graph, modules: Sequence[Module]) -> Set[Key]:
    """Every key that the code these modules run by themselves leads to."""
    seen: Set[Key] = set()
    waiting: List[Key] = []
    for module in modules:
        waiting.extend(graph.runs[module.name])
    while waiting:
        key = waiting.pop()
        if key in seen:
            continue
        seen.add(key)
        waiting.extend(graph.uses.get(key, ()))
        if key[0] == ANY_OWNER:
            waiting.extend(graph.members.get(key[1], ()))
    return seen


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
