"""Which Rust functions `cargo test` runs as tests, and under which ids.

This is the Rust profile's answer to "which tests run this symbol" (see profile.py), as go_tests.py is Go's. The graph holds
the answer, decided when the files are read (the attributes, the module tree and the manifests are read off the source,
which a graph does not keep): `Graph.test_ids` maps the symbol id of each test function to the id `check` takes for it
(`<repo-relative file>::<module path inside the file>::<name>`, see rs_check.parse_wants), and `Graph.tests_withheld` maps a
function that looks like a test, and has no id, to why. RustTestCollection reads the first.

An id is given only when `cargo test --workspace` (what `check` runs with no arguments) builds and runs that test AND `check`
takes the id and runs exactly that test. Each rule below was measured against cargo 1.99 (`cargo test -- --list`, and
`ripple check` on every id given), with crates that have no dependencies (tests/test_rs_impact_tests.py):

- The attribute is the standard library's `#[test]`, on a free function of a module: written plainly, or added by a `cfg_attr`
  whose condition is true in a test build. Not a method (rustc fails every build of the crate, and so of the crates that
  depend on it), not inside another function's body (rustc does not collect it: "cannot test inner items"). Ripple reads it as
  the standard one only where the indexer proves nothing replaces it (Index.shadow_problem: a `use`, a macro of the repo, the
  prelude of the crate). Every attribute macro that may write a test (a last name with `test` in it: `#[tokio::test]`,
  `#[my_test]`, `#[test_case]`; `#[rstest]`, `#[quickcheck]`, `#[proptest]`) is withheld, and so is an attribute macro beside
  `#[test]` (`#[serial]`): ripple has not run the macro, and one keeps the name libtest shows while another writes the test
  under a new one. A test that a `macro_rules!` or `proptest!` writes is no function in any file, so it has no symbol and the
  call graph does not see it.
- `#[ignore]` is withheld (cargo test does not run it and check refuses it). `#[should_panic]` is given an id: it runs, and
  its verdict says whether the code still panics.
- A `#[cfg(..)]` on the function, on a module around it, on its `mod x;` line or inside the module as `#![cfg(..)]` is
  evaluated for `test` (true: a test build), `not`, `all` and `any`. A false one means cargo does not compile the function. A
  condition on anything else (a feature, the platform, debug_assertions) is not evaluated, and the test is withheld. A
  `cfg_attr` is read the same way; one whose condition is not known withholds the function only when its payload may change
  whether or as what the test is built (`test`, `ignore`, `bench`, `cfg`, `path`, an attribute macro), not for a lint, `no_std`
  or `feature`.
- The target must be one `cargo test` builds with libtest and runs: a lib, a bin or a test target with no `test = false`, no
  `harness = false` and every `required-features` on by default, or an example whose table says `test = true` (cargo test builds
  an example and runs none of its tests otherwise). A bench or a build script is never run by check.
- The package must be a member of a workspace `cargo test --workspace` runs: one an `exclude` leaves out, a workspace of its
  own inside another's directory, or one the members list does not name is withheld (check runs it only when asked for it).
- A function the crate compiles twice is withheld: the same file is a module of two targets (`src/util.rs` under both
  lib.rs and main.rs, `tests/common/mod.rs` under two test files, a file that is a test target and a module of another), or
  of one target twice (`#[path]`). check asks each target for the test and runs it in each, so one id would run two. So are
  two functions of one module that give one id.
- A signature rustc refuses (parameters, generics, `async`, `unsafe`) fails the test build of that crate: no test of the crate
  has an id (its integration tests are other crates and keep theirs). A return type ripple cannot read as a `Termination`
  is withheld for that function alone.
- A path check cannot carry (`::` in it, a leading `-` or `@`), and a file that is not in the directory of its package.

Doc tests are not read: a doc test is a code block in a comment, not a symbol, so one that calls a symbol is neither listed
nor named. The test a `harness = false` target is (its own `main`) is named when a question reaches it, with the file to pass
to `check`.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field

from . import rs_modules
from .model import Graph

# attribute macros whose name says they write a test (a last name with `test` in it is one too: is_test_macro)
TEST_MACROS = frozenset("rstest test_case testcase quickcheck proptest wasm_bindgen_test bench".split())
IDENT = re.compile(r"^[^\W\d]\w*$")

MACRO = (
    "{what}: an attribute macro ripple has not run, so the name libtest gives the test, and whether it is one, is not known "
    "(a macro may rename it, wrap it or expand it into several tests)"
)
BENCH = "`#[bench]` makes a benchmark: `cargo test` does not run it and `check` takes no benchmark"
INNER = "`#[test]` inside the body of another item: rustc does not collect it (`cannot test inner items`), so `cargo test` never runs it"
METHOD = (
    "`#[test]` on a method or an associated function: where `test` is the standard attribute, rustc fails the build "
    "(`the test attribute may only be used on a free function`), and where another macro has that name ripple has not run it"
)
CFG_FALSE = "its `#[cfg({cond})]` is false in a test build, so `cargo test` does not compile it"
CFG_UNKNOWN = (
    "{where} is under `#[cfg({cond})]`, and which tests exist then depends on a feature, the platform or the profile, "
    "which ripple does not evaluate (it evaluates `test`, `not`, `all` and `any`)"
)
ATTR_UNKNOWN = "{where} has `#[{written}]`, whose condition ripple cannot evaluate and whose payload may add `test`, `ignore` or a macro"
IGNORED = "marked `#[ignore]`: `cargo test` does not run it, and `check` refuses an ignored test it is asked for"
REWRITTEN = "it is inside an item an attribute macro may have rewritten (ripple cannot read what the macro leaves)"
SHADOWED = "`#[test]` may not be the standard library's here: {why}"
MALFORMED = "it is {what}: rustc fails the build of {target}, so no test of that target runs"
BROKEN_TARGET = "`cargo test` cannot build the test binary of {target}: `{name}` is {what}"
BROKEN_ANY = (
    "`cargo test` does not build {target}: `{name}` in {file} is a `#[test]` on a method, which rustc refuses in every build of its "
    "crate and so of every crate that depends on it"
)
BROKEN_MAYBE = (
    "`cargo test` may not build {target}: `{name}` in {file} is a `#[test]` on a method under a cfg ripple does not evaluate, and "
    "rustc refuses that in every build that has it, of its crate and of every crate that depends on it"
)
RETURN = (
    "its return type `{ty}` is not one ripple can read as a `Termination` (nothing, `()`, `!`, a path ending in `Result`, "
    "`ExitCode`): rustc fails the build for any other type, so whether it runs is not known"
)
ONLY_BENCH = "its file is compiled only into {kinds}, and `check` runs neither"
TWICE = (
    "the file is declared {count} times ({where}): `check` asks each target for the test and runs it in each that builds the file, "
    "so one id would run it once for each, and `cargo test` lists the name once for each"
)
TEST_OFF = "the target {target} has `test = false`, so `cargo test` builds no test binary for it"
HARNESS_OFF = "the target {target} has `harness = false`: it has its own main and no libtest, so it has no test names for `check` to take"
FEATURES_OFF = (
    "the target {target} requires the features {features}, which are not on by default: `check` passes no `--features`, so cargo skips "
    "the target and `check` refuses its tests (a workspace run may turn them on through another member)"
)
EXAMPLE = "it is in the {target}: `cargo test` builds an example and runs none of its tests unless the example's table sets `test = true`"
OUTSIDE = (
    "the package {package} is not known to be run by `cargo test --workspace` ({why}); `check` runs a package outside the "
    "workspace only when it is asked for it"
)
ODD_PATH = "the path {rel} cannot be written in an id `check` takes (`::` in it, or a name starting with `-` or `@`)"
ELSEWHERE = "{rel} is not in the directory of the package {package} ({directory}), and `check` places a file by its directory"
SAME_ID = "{count} functions of this file give the id {id}: one name declared {count} times in a module, which rustc rejects, so the target does not build"
HARNESS_MAIN = (
    "the `main` of {target}, a test target with `harness = false`: it is the test, and `cargo test` runs it as one program, "
    "which has no test names to give. Pass its file ({file}) to `check` to run it"
)

INERT_HEADS = frozenset("allow warn deny forbid expect doc must_use inline cold deprecated track_caller".split())


# what a `cfg_attr` whose condition is not known may add that changes whether, or under which name, a test is built and run
MATTERS = frozenset({"test", "ignore", "bench", "cfg", "cfg_attr", "path"})


def is_test_macro(path: str) -> bool:
    """Whether an attribute path is one that may write a test: its last name has `test` in it (`test`, `tokio::test`, `my_test`,
    `test_case`), or is a known test macro (`rstest`, `quickcheck`, `proptest`)."""
    last = path.split("::")[-1]
    return "test" in last.lower() or last in TEST_MACROS


# ---- cfg: the three-valued reading ripple has of a condition -----------------------------------------------


class _Unreadable(Exception):
    pass


def _leaves(nodes, src: bytes) -> list[str]:
    """The tokens under these nodes, in order (comments are nothing)."""
    out: list[str] = []
    stack = list(reversed(list(nodes)))
    while stack:
        node = stack.pop()
        if node.type in ("line_comment", "block_comment"):
            continue
        if node.type == "token_tree":
            stack.extend(reversed(node.children))
        else:
            out.append(src[node.start_byte : node.end_byte].decode("utf-8", "replace"))
    return out


def _evaluate(tokens: list[str], i: int) -> tuple[bool | None, int]:
    try:
        name = tokens[i]
        i += 1
        if not IDENT.match(name):
            raise _Unreadable
        if i < len(tokens) and tokens[i] == "(":
            if name not in ("all", "any", "not"):
                raise _Unreadable
            i += 1
            values: list[bool | None] = []
            while tokens[i] != ")":
                value, i = _evaluate(tokens, i)
                values.append(value)
                if tokens[i] == ",":
                    i += 1
                elif tokens[i] != ")":
                    raise _Unreadable
            i += 1
            if name == "not":
                if len(values) != 1:
                    raise _Unreadable
                return (None if values[0] is None else not values[0]), i
            if name == "all":
                return (False if False in values else None if None in values else True), i
            return (True if True in values else None if None in values else False), i
        if i < len(tokens) and tokens[i] == "=":
            return None, i + 2  # `feature = "x"`, `target_os = "linux"`: not evaluated
        return {"test": True, "true": True, "false": False}.get(name), i
    except IndexError as error:
        raise _Unreadable from error


def condition(nodes, src: bytes) -> tuple[bool | None, str]:
    """(the value of a cfg condition made of these nodes, its text): True or False when ripple knows it in a test build, else None."""
    tokens = _leaves(nodes, src)
    text = "".join(tokens)
    try:
        value, end = _evaluate(tokens, 0)
        return (value if end == len(tokens) else None), text
    except _Unreadable:
        return None, text


# ---- reading an item's attributes ---------------------------------------------------------------------------


@dataclass
class Reading:
    """What the attributes on one item say, as far as ripple can tell."""

    test: bool = False  # a `#[test]` (written, or added by a cfg_attr that is true in a test build)
    bench: bool = False
    ignore: bool = False
    macros: list[str] = field(default_factory=list)  # attribute macros, as written
    cfgs: list[tuple[bool | None, str]] = field(default_factory=list)  # (value, text) of each cfg that governs the item
    unknown: list[str] = field(default_factory=list)  # a cfg_attr ripple cannot evaluate, with a payload that is not inert
    maybe_test: bool = False  # ... and a payload of it may be `test` or a macro that writes one

    def looks_like_test(self) -> bool:
        return self.test or self.bench or self.maybe_test or any(is_test_macro(m) for m in self.macros)


def read(attributes, src: bytes, tools: frozenset) -> Reading:
    from . import rs_indexer as ri

    out = Reading()

    def one(head: str, args, plain: bool, written: str) -> None:
        if head == "cfg":
            if args is None:
                out.cfgs.append((None, ""))
            else:
                out.cfgs.append(condition(args.children[1:-1], src))
        elif head == "cfg_attr":
            if args is None:
                out.unknown.append(written)
                return
            groups = ri._token_groups(args)
            value, text = condition(groups[0], src)
            payloads = ri.attribute_payloads(args, src)
            if value is True:
                for path, tree in payloads:
                    one(path, tree, False, path)
            elif value is None:  # only what decides whether, and as what, the item exists matters: not a lint, `no_std` or `feature`
                for path, tree in payloads:
                    if path == "" or path in MATTERS or macro_like(path, tree, False):
                        out.unknown.append(f"cfg_attr({text}, {path or '..'})")
                        out.maybe_test = out.maybe_test or path == "" or path in ("test", "bench") or is_test_macro(path)
        elif head == "test":
            out.test = True
        elif head == "bench":
            out.bench = True
        elif head == "ignore":
            out.ignore = True
        elif head == "should_panic":
            return
        elif macro_like(head, args, plain):
            out.macros.append(head or written)
        # anything else is inert, or a built-in that makes nothing conditional here (`path`, `no_std`, `macro_use`, `derive`)

    def macro_like(head: str, args, plain: bool) -> bool:
        first = head.split("::")[0]
        if head in INERT_HEADS or ri.head_inert(head, args, src, tools, plain):
            return False
        return not (first in ri.BUILTIN_ATTRS and not ri._tool_is_macro(head, first, tools))

    for attribute in attributes:
        parts = ri.attribute_parts(attribute, src)
        if parts is None:
            out.macros.append("an attribute ripple cannot read")
        else:
            one(parts[0], parts[1], True, parts[0])
    return out


# ---- the manifest: what cargo does with a target ------------------------------------------------------------


def target_table(crate) -> dict | None:
    """The `[lib]` or `[[bin]]`, `[[test]]`, `[[example]]`, `[[bench]]` table of a crate, {} when it has none, None when more than one fits."""
    manifest = crate.package.manifest
    if crate.kind == "lib":
        table = manifest.get("lib")
        return table if isinstance(table, dict) else {}
    tables = manifest.get(crate.kind)
    if not isinstance(tables, list):
        return {}
    fits = []
    for table in tables:
        if not isinstance(table, dict):
            continue
        name = table.get("name", crate.package.name if crate.kind == "bin" else None)
        if isinstance(name, str) and name.replace("-", "_") == crate.name:
            fits.append(table)
    by_path = [t for t in fits if isinstance(t.get("path"), str) and rs_modules._join(crate.package.dir, t["path"]) == crate.root]
    fits = by_path or fits
    return fits[0] if len(fits) == 1 else None if fits else {}


def enabled_features(manifest: dict) -> set[str]:
    """The features a plain `cargo test` has on: `default` and what it enables."""
    features = manifest.get("features")
    if not isinstance(features, dict):
        return set()
    seen: set[str] = set()
    todo = ["default"] if "default" in features else []
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        listed = features.get(name)
        todo += [f for f in (listed if isinstance(listed, list) else []) if isinstance(f, str) and f in features]
    return seen


def target_reason(crate) -> str | None:
    """Why `cargo test` does not run the libtest tests of this target, None when it does."""
    table = target_table(crate)
    label = f"{crate.kind} {crate.name} ({crate.root})"
    if table is None:
        return f"the manifest has more than one table for the target {crate.name}, so which settings apply is not known"
    test = table.get("test")
    if test is not None and not isinstance(test, bool):
        return f"the target {crate.name} has a `test` setting ripple cannot read"
    if test is False:
        return TEST_OFF.format(target=label)
    if test is None and crate.kind == "example":
        return EXAMPLE.format(target=label)
    harness = table.get("harness", True)
    if harness is not True:
        return HARNESS_OFF.format(target=label)
    required = table.get("required-features", [])
    if not isinstance(required, list) or not all(isinstance(f, str) for f in required):
        return f"the target {crate.name} has a `required-features` ripple cannot read"
    missing = [f for f in required if f not in enabled_features(crate.package.manifest)]
    if missing:
        return FEATURES_OFF.format(target=label, features=", ".join(missing))
    return None


def workspace_reason(repo, pdir: str, name: str, data: dict[str, dict], packages: dict) -> str | None:
    """Why `cargo test --workspace`, run where `check` runs it, may not include the package at `pdir`, None when it does.

    A member is a package the `members` list names or expands to, the root package, and (cargo's rule) every package that lies in
    the workspace's directory and is a path dependency of a member. An `exclude` leaves a package out of the workspace; a package with a
    `[workspace]` of its own inside another's directory is a workspace of its own."""
    root = rs_modules._workspace_root(pdir, data)
    if root is None:
        return None  # a package nothing governs is a workspace of its own
    if root == pdir:
        above = pdir
        while above:
            above = posixpath.dirname(above)
            if above in data and "workspace" in data[above]:
                return OUTSIDE.format(package=name, why=f"it is a workspace of its own inside the workspace at {above or '.'}")
        return None
    manifest = rs_modules._join(root, "Cargo.toml")
    if rs_modules._excluded(data[root], root, pdir):
        return OUTSIDE.format(package=name, why=f"`exclude` in {manifest} leaves it out (or has a glob that may)")
    table = data[root].get("workspace")
    members = rs_modules._member_dirs(repo, root, table if isinstance(table, dict) else {})
    if None in members:
        return OUTSIDE.format(package=name, why=f"`members` in {manifest} has an entry ripple cannot read")
    member = {m for m in members if m is not None}
    if root in packages:
        member.add(root)
    todo = list(member)
    while todo:
        package = packages.get(todo.pop())
        for dep in package.deps.values() if package is not None else ():
            if dep in rs_modules.UNRESOLVED_DEPS:
                if pdir not in member:
                    return OUTSIDE.format(package=name, why="a member has a dependency ripple cannot resolve, which may be this one by path")
            elif dep is not None and dep in packages and dep not in member and (root == "" or dep == root or dep.startswith(root + "/")):
                member.add(dep)
                todo.append(dep)
    if pdir not in member:
        return OUTSIDE.format(package=name, why=f"`members` in {manifest} does not name it and no member depends on it by path")
    return None


# ---- one function -------------------------------------------------------------------------------------------


@dataclass
class Instance:
    """The function as one crate compiles it: the module whose body holds it."""

    ctx: object
    module: object


@dataclass
class Found:
    sid: str
    name: str
    file: str
    node: object
    src: bytes
    reading: Reading
    instances: list[Instance]
    placement: str  # module | method | inner
    reason: str | None = None  # why it has no id; None while it may still get one
    ident: str | None = None
    broken: str | None = None  # the test build of its crate certainly fails on it (rustc refuses the signature of a test)
    broken_any: list[tuple[Instance, bool]] = field(default_factory=list)  # (crate, whether it is certain) in which every build fails on it (`#[test]` on a method)
    holders: list = field(default_factory=list)  # a method: the impl or trait items around it, up to its module
    crate: object = None


def chain_reading(instance: Instance, tools: frozenset) -> tuple[Reading, list[str]]:
    """What the attributes on the way from the crate root to the function's module say: each `mod` declaration's and each module's own
    inner attributes. The second part says what ripple cannot read there (an inner attribute tree-sitter takes for a shebang)."""
    from . import rs_indexer as ri

    out = Reading()
    problems: list[str] = []
    module = instance.module
    while module is not None:
        if module.decl is not None and module.parent is not None:
            _merge(out, read(rs_modules._attributes(module.decl), module.parent.src, tools))
        inner = [c for c in module.node.named_children if c.type == "inner_attribute_item"]
        _merge(out, read(inner, module.src, tools))
        if module.node.type == "source_file" and ri.hidden_inner_attributes(module.node, module.src, tools):
            problems.append(f"{module.file} begins with an inner attribute ripple cannot read")
        module = module.parent
    return out, problems


def _merge(into: Reading, part: Reading) -> None:
    into.macros += part.macros
    into.cfgs += part.cfgs
    into.unknown += part.unknown


def signature_problem(node, src: bytes) -> tuple[str | None, str | None]:
    """(what makes rustc fail the build of a target that has this as a test, the return type ripple cannot read as a `Termination`).
    At most one is set."""
    modifiers = [g.type for c in node.children if c.type == "function_modifiers" for g in c.children]
    if "async" in modifiers:
        return "an async function (`async functions cannot be used for tests`)", None
    if "unsafe" in modifiers:
        return "an unsafe function (`unsafe functions cannot be used for tests`)", None
    params = node.child_by_field_name("parameters")
    if params is not None and any(c.is_named for c in params.children):
        return "a function with parameters (`functions used as tests can not have any arguments`)", None
    generics = node.child_by_field_name("type_parameters")
    if generics is not None and any(c.type in ("type_parameter", "const_parameter", "constrained_type_parameter", "optional_type_parameter") for c in generics.named_children):
        return "a generic function (`functions used as tests can not have any non-lifetime generic parameters`)", None
    result = node.child_by_field_name("return_type")
    if result is not None:
        written = "".join(src[result.start_byte : result.end_byte].decode("utf-8", "replace").split())
        last = re.sub(r"<.*", "", written).split("::")[-1]
        if written not in ("()", "!") and last not in ("Result", "ExitCode"):
            return None, written
    return None, None


def attribute_label(reading: Reading) -> str:
    named = [m for m in reading.macros if is_test_macro(m)] or reading.macros
    return f"`#[{named[0]}]`" if named else "an attribute"


# ---- collecting ---------------------------------------------------------------------------------------------


def enclosing(node):
    """(the body of the module around a method, the impl and trait items between), the first None inside a function's body."""
    holders = []
    n = node.parent
    while n is not None:
        if n.type == "source_file" or (n.type == "declaration_list" and n.parent is not None and n.parent.type == "mod_item"):
            return n, holders
        if n.type in ("impl_item", "trait_item"):
            holders.append(n)
        elif n.type == "block":
            return None, holders
        n = n.parent
    return None, holders


def affected(crate, trees) -> list:
    """The crates whose every build fails when `crate` does not build in any profile: itself and, for a library, the other targets of its
    package and every crate of a package that may depend on it (a dependency ripple cannot resolve may be it)."""
    if crate.kind != "lib":
        return [crate]
    packages = {c.package.dir: c.package for c, _ in trees}
    hit = {crate.package.dir}
    changed = True
    while changed:
        changed = False
        for pdir, package in packages.items():
            if pdir not in hit and any(dep in hit or dep in rs_modules.UNRESOLVED_DEPS for dep in package.deps.values()):
                hit.add(pdir)
                changed = True
    return [c for c, _ in trees if c.package.dir in hit]


def collect(repo, files, index, trees, parsed) -> tuple[dict[str, str], dict[str, str]]:
    """(symbol id -> the id `check` takes, symbol id -> why a function that looks like a test has none) of a Rust repo, from what the
    indexer read: its crates and their module trees, the proof of what each `#[test]` is (Index.decide_trust), the parsed files."""
    data, _, _ = rs_modules._read_manifests(repo, rs_modules.manifests(repo, files))
    containers: dict[tuple[str, int], list[Instance]] = {}
    for ctx in index.ctxs:
        for module in ctx.modules:
            containers.setdefault((module.file, module.node.id), []).append(Instance(ctx, module))
    sites = {}
    for position, ctx in enumerate(index.ctxs):
        for site in ctx.trust_sites:
            if site.item.type == "function_item":
                sites[(position, site.file, site.item.start_byte)] = site
    position_of = {id(ctx): position for position, ctx in enumerate(index.ctxs)}
    packages = {c.package.dir: c.package for c, _ in trees}
    package_dirs = sorted(packages, key=len, reverse=True)
    found: list[Found] = []
    for key, (_, kind, file, node) in index.raw.items():
        if node.type != "function_item" or kind not in ("function", "method") or parsed.get(file) is None:
            continue
        attributes = rs_modules._attributes(node)
        if not attributes:
            continue
        src = parsed[file][0]
        parent = node.parent
        above = parent.parent if parent is not None else None
        if parent is not None and (parent.type == "source_file" or (parent.type == "declaration_list" and above is not None and above.type == "mod_item")):
            placement, instances = "module", containers.get((file, parent.id), [])
            if not instances:
                continue  # in a file no crate reads: no symbol of the graph
        elif parent is not None and parent.type == "declaration_list" and above is not None and above.type in ("impl_item", "trait_item"):
            container, holders = enclosing(node)
            placement, instances = "method", (containers.get((file, container.id), []) if container is not None else [])
        else:
            placement, instances, holders = "inner", [], []
        tools = frozenset().union(*(i.ctx.tools for i in instances)) if instances else frozenset()
        reading = read(attributes, src, tools)
        if reading.looks_like_test():
            name = rs_modules._name(src, node.child_by_field_name("name"))
            item = Found(index.final[key], name, file, node, src, reading, instances, placement)
            item.holders = holders if placement == "method" else []
            found.append(item)
    for item in found:
        _judge(item, repo, data, index, position_of, sites, package_dirs, packages)
    broken = {id(item.crate): (item, BROKEN_TARGET) for item in found if item.broken is not None}
    for certain in (True, False):  # a build that certainly fails is the reason given, over one that may
        for item in found:
            for instance, sure in item.broken_any:
                if sure is certain:
                    for crate in affected(instance.ctx.crate, trees):
                        broken.setdefault(id(crate), (item, BROKEN_ANY if certain else BROKEN_MAYBE))
    for item in found:
        if item.ident is not None and id(item.crate) in broken:
            culprit, text = broken[id(item.crate)]
            crate = item.crate
            what = culprit.broken or ""
            item.reason = text.format(target=f"{crate.kind} {crate.name} ({crate.root})", name=culprit.name, what=what, file=culprit.file)
            item.ident = None
    twins: dict[str, list[Found]] = {}
    for item in found:
        if item.ident is not None:
            twins.setdefault(item.ident, []).append(item)
    for ident, items in twins.items():
        if len(items) > 1:
            for item in items:
                item.reason, item.ident = SAME_ID.format(count=len(items), id=ident), None
    ids = {item.sid: item.ident for item in found if item.ident is not None}
    withheld = {item.sid: item.reason for item in found if item.ident is None}
    withheld.update(_harness_mains(index, data, repo))
    return ids, withheld


def _harness_mains(index, data, repo) -> dict[str, str]:
    """The `main` of each test target with `harness = false`: it is the test, with no name to give."""
    out: dict[str, str] = {}
    for ctx in index.ctxs:
        crate = ctx.crate
        table = target_table(crate)
        if crate.kind != "test" or not table or table.get("harness", True) is not False or table.get("test") is False:
            continue
        if target_reason(crate) != HARNESS_OFF.format(target=f"{crate.kind} {crate.name} ({crate.root})"):
            continue  # off for another reason too (features, test = false): not run at all
        for d in ctx.root.items.get("main", []) if ctx.root is not None else []:
            if d.kind == "fn" and d.key[0] == crate.root and d.key in index.final:
                out[index.final[d.key]] = HARNESS_MAIN.format(target=f"{crate.kind} {crate.name}", file=crate.root)
    return out


def _judge(item: Found, repo, data, index, position_of, sites, package_dirs, packages) -> None:
    """Decide one function that looks like a test: set `ident` (the id check takes), or `reason` (why it has none). The order is the
    order of what is certain: what the function is, where it is compiled, whether it is compiled, what it is run by."""
    reading = item.reading
    if reading.macros or reading.unknown or reading.bench or not reading.test:
        if reading.unknown and not reading.macros:
            item.reason = ATTR_UNKNOWN.format(where="the function", written=reading.unknown[0])
        elif reading.bench and not reading.macros:
            item.reason = BENCH
        else:
            item.reason = MACRO.format(what=attribute_label(reading))
        return
    if item.placement == "method":
        item.reason = METHOD
        for instance in item.instances:  # where `test` is the standard attribute and the method is built, rustc fails every build of the crate
            ctx = instance.ctx
            scope = ctx.scopes.get(id(instance.module))
            if scope is None or index.shadow_problem(ctx, scope, "test") is not None:
                continue
            chain, problems = chain_reading(instance, ctx.tools)
            for holder in item.holders:
                _merge(chain, read(rs_modules._attributes(holder), instance.module.src, ctx.tools))
            _merge(chain, item.reading)
            if not any(value is False for value, _ in chain.cfgs):  # compiled, or under a cfg ripple cannot evaluate
                certain = not (problems or chain.macros or chain.unknown) and all(value is True for value, _ in chain.cfgs)
                item.broken_any.append((instance, certain))
        return
    if item.placement == "inner":
        item.reason = INNER
        return
    pick = [i for i in item.instances if i.ctx.crate.kind not in ("bench", "build")]
    if not pick:
        kinds = " and ".join(sorted({i.ctx.crate.kind for i in item.instances}))
        item.reason = ONLY_BENCH.format(kinds=f"a {kinds} target")
        return
    if len(pick) > 1:
        where = ", ".join(sorted(f"{i.ctx.crate.kind} {i.ctx.crate.name}" + (f" as `{'::'.join(i.module.path)}`" if i.module.path else "") for i in pick))
        item.reason = TWICE.format(count=len(pick), where=where)
        return
    instance = pick[0]
    ctx = instance.ctx
    crate = item.crate = ctx.crate
    chain, problems = chain_reading(instance, ctx.tools)
    reading_cfgs = reading.cfgs
    if problems:
        item.reason = CFG_UNKNOWN.format(where="a module around it", cond=problems[0])
    elif chain.macros:
        item.reason = REWRITTEN
    elif chain.unknown:
        item.reason = ATTR_UNKNOWN.format(where="a module around it", written=chain.unknown[0])
    else:
        for value, text in [*reading_cfgs, *chain.cfgs]:
            if value is False:
                item.reason = CFG_FALSE.format(cond=text)
                return
        for value, text in reading_cfgs:
            if value is None:
                item.reason = CFG_UNKNOWN.format(where="the function", cond=text)
                return
        for value, text in chain.cfgs:
            if value is None:
                item.reason = CFG_UNKNOWN.format(where="a module around it, or its `mod` line,", cond=text)
                return
    if item.reason is not None:
        return
    site = sites.get((position_of[id(ctx)], item.file, item.node.start_byte))
    if site is not None and site.refused is not None:
        item.reason = SHADOWED.format(why=site.refused)
        return
    scope = ctx.scopes.get(id(instance.module))
    defs = [d for d in (scope.items.get(item.name, []) if scope is not None else []) if d.key == (item.file, item.node.start_byte)]
    if site is None or "test" not in site.shadow or scope is None or scope.rewritten or any(d.extra.get("rw") for d in defs):
        item.reason = REWRITTEN
        return
    what, unproven = signature_problem(item.node, item.src)
    if what is not None:
        item.broken = what  # the function is certainly compiled, and rustc refuses it
        item.reason = MALFORMED.format(target=f"{crate.kind} {crate.name}", what=what)
        return
    if reading.ignore:
        item.reason = IGNORED
        return
    reason = target_reason(crate)
    if reason is not None:
        item.reason = reason
        return
    owner = next((p for p in package_dirs if p == "" or item.file == p or item.file.startswith(p + "/")), None)
    if owner != crate.package.dir:
        item.reason = ELSEWHERE.format(rel=item.file, package=crate.package.name, directory=crate.package.dir or ".")
        return
    reason = workspace_reason(repo, crate.package.dir, crate.package.name, data, packages)
    if reason is not None:
        item.reason = reason
        return
    if "::" in item.file or item.file.startswith(("-", "@")) or any(ord(c) < 0x20 or ord(c) == 0x7F for c in item.file):
        item.reason = ODD_PATH.format(rel=item.file)
        return
    if unproven is not None:
        item.reason = RETURN.format(ty=unproven)
        return
    item.ident = f"{item.file}::" + "::".join((*instance.module.inline, item.name))


class RustTestCollection:
    """The Rust profile's test collection: the ids the indexer decided on (Graph.test_ids), read per symbol."""

    def __init__(self, graph: Graph):
        self.graph = graph

    def node_ids(self, symbol_id: str) -> list[str]:
        found = self.graph.test_ids.get(symbol_id)
        return [found] if found else []
