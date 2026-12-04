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
  `harness = false` and every `required-features` on by default (`default` turns on an optional dependency it names, which is a
  feature of its own), or an example whose table says `test = true` (cargo test builds an example and runs none of its tests
  otherwise). A bench is built and run only when its table says `test = true` (a bare `check` runs it, and `check` takes no id and no
  file in a bench target, so its tests have no id); a build script is never run. A crate root with `#![no_main]` (written, or added by
  a `cfg_attr` true in a test build) has no libtest `main`: its tests have no id.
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

What no list can name for Rust is LIMITS (below), said once and printed by the README, the server and the CLI.

Doc tests are not read: a doc test is a code block in a comment, not a symbol, so one that calls a symbol is neither listed
nor named. Nor is a test in a file another file pulls in with `include!` (no `mod` reaches it, so no crate reads it), nor one a
`macro_rules!` writes. The test a `harness = false` target is (its own `main`; a lib, a bin, a test target, and an example or bench
with `test = true`) is named when a question reaches it, with the file to pass to `check` (not for a bench: `check` takes none).

What a question reaches that no edge proves is named by RustTestCollection.unlisted, so that a test that reaches the symbol is in a
list: a test, or a function of a test binary, with a call ripple could not resolve whose name is the symbol's or a reached caller's
(with the call site, left out where the source shows it cannot be the symbol), and a reached function of a test binary that no listed
test is known to call (a suite driven through `dyn`, a table of functions, a macro, an `.init_array` static, a `harness = false`
program), with the file to run; and a test that reaches by edges (5 calls at most) any function, test or not, with such a call, naming the
function (one round names them; the repeating search to a fixed point only counts what that round did not name, in one entry: see REPEAT). The graph holds no manifest, so "a test binary" is read off paths and ids: a `tests` directory, the
program of a `harness = false` target, an inline module that holds a test.
"""

from __future__ import annotations

import heapq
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
ATTR_UNKNOWN = (
    "{where} has `#[{written}]`, whose condition ripple cannot evaluate and whose payload may change whether the test is built or run "
    "(`test`, `ignore`, `no_main`, a macro)"
)
NO_MAIN = (
    "the crate root of {target} has `#![no_main]` in a test build: the test binary has no libtest `main`, so `cargo test` either "
    "fails to link it or runs a `main` of its own that prints no list of tests, and `check` cannot run a test of it by name"
)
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
BENCH_TESTED = (
    "its file is in the bench target {target}, whose table sets `test = true`: `cargo test` runs its tests and a bare `check` runs them "
    "too, but `check` takes no id (and no file) in a bench target"
)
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
    "the `main` of {target}, a target with `harness = false`: it is the test, and `cargo test` runs it as one program, "
    "which has no test names to give. Pass its file ({file}) to `check` to run it"
)
HARNESS_BENCH = (
    "the `main` of {target}, a bench target with `harness = false` and `test = true`: `cargo test` runs it as one program, which has no "
    "test names to give, and a bare `check` runs it, but `check` takes no id (and no file) in a bench target"
)
HARNESS_MAIN_START = "the `main` of "  # how every reason above begins: unlisted reads a withheld function that starts so as a harness program

INERT_HEADS = frozenset("allow warn deny forbid expect doc must_use inline cold deprecated track_caller".split())


# what a `cfg_attr` whose condition is not known may add that changes whether, or under which name, a test is built and run
MATTERS = frozenset({"test", "ignore", "bench", "cfg", "cfg_attr", "path", "no_main"})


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
    no_main: bool = False  # `#![no_main]`, written or added by a cfg_attr that is true in a test build (only the crate root's counts)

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
        elif head == "no_main":
            out.no_main = True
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
    """The features a plain `cargo test` has on: `default` and what it enables. A plain name `default` lists that is no key of
    `[features]` is an optional dependency, which cargo makes a feature of its own (`default = ["opt"]` with `opt = { optional = true }`),
    and `dep/feat` turns the dependency `dep` on; `dep:name` and `dep?/feat` make no feature."""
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
        for entry in listed if isinstance(listed, list) else []:
            if not isinstance(entry, str) or entry.startswith("dep:"):
                continue
            if "/" in entry:
                entry = entry.split("/", 1)[0]
                if entry.endswith("?"):
                    continue
            if entry in features:
                todo.append(entry)
            else:
                seen.add(entry)  # an optional dependency: its own feature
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


def workspace_reason(repo, pdir: str, name: str, data: dict[str, dict], packages: dict, members_memo: dict | None = None) -> str | None:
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
    if members_memo is not None and root in members_memo:
        members = members_memo[root]
    else:
        members = rs_modules._member_dirs(repo, root, table if isinstance(table, dict) else {})  # a glob is expanded on disk: once for a workspace
        if members_memo is not None:
            members_memo[root] = members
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


def chain_reading(instance: Instance, tools: frozenset, memo: dict | None = None) -> tuple[Reading, list[str]]:
    """What the attributes on the way from the crate root to the function's module say: each `mod` declaration's and each module's own
    inner attributes. The second part says what ripple cannot read there (an inner attribute tree-sitter takes for a shebang).
    The result is shared by every function of the module when `memo` is given: do not change it (copy it with `_merge` first)."""
    steps: list[tuple[Reading, list[str]]] = []
    module = instance.module
    while module is not None:
        key = id(module)
        if memo is None or key not in memo:
            part = _module_step(module, tools)
            if memo is not None:
                memo[key] = part
        else:
            part = memo[key]
        steps.append(part)
        module = module.parent
    out = Reading()
    problems: list[str] = []
    for reading, problem in steps:
        _merge(out, reading)
        problems += problem
    return out, problems


def _module_step(module, tools: frozenset) -> tuple[Reading, list[str]]:
    """One module's part of chain_reading: its `mod` declaration's attributes, its own inner attributes (the crate root's `no_main` counts)."""
    from . import rs_indexer as ri

    out = Reading()
    problems: list[str] = []
    if module.decl is not None and module.parent is not None:
        _merge(out, read(rs_modules._attributes(module.decl), module.parent.src, tools))
    inner = [c for c in module.node.named_children if c.type == "inner_attribute_item"]
    own = read(inner, module.src, tools)
    own.no_main = own.no_main and module.parent is None  # `no_main` is a crate attribute: anywhere but the root it does nothing
    _merge(out, own)
    if module.node.type == "source_file" and ri.hidden_inner_attributes(module.node, module.src, tools):
        problems.append(f"{module.file} begins with an inner attribute ripple cannot read")
    return out, problems


def _merge(into: Reading, part: Reading) -> None:
    into.macros += part.macros
    into.cfgs += part.cfgs
    into.unknown += part.unknown
    into.no_main = into.no_main or part.no_main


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
    memo: dict[str, dict] = {"chain": {}, "target": {}, "owner": {}, "workspace": {}, "members": {}}  # what is the same for every function of a module, a crate or a package
    for item in found:
        _judge(item, repo, data, index, position_of, sites, package_dirs, packages, memo)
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
    withheld.update(_harness_mains(index, data, repo, packages, memo["members"]))
    return ids, withheld


def runs_in_cargo_test(crate) -> bool:
    """Whether `cargo test` builds and runs this target: its `test` setting (cargo's default is on for a lib, a bin and a test target,
    off for an example and a bench) is on, and every `required-features` is on by default."""
    table = target_table(crate)
    if not table:
        return crate.kind in ("lib", "bin", "test")
    test = table.get("test", crate.kind in ("lib", "bin", "test"))
    required = table.get("required-features", [])
    if test is not True or not isinstance(required, list) or not all(isinstance(f, str) for f in required):
        return False
    return all(f in enabled_features(crate.package.manifest) for f in required)


def _bench_reason(instances) -> str:
    """Why a function compiled only into bench and build targets has no id."""
    for instance in instances:
        crate = instance.ctx.crate
        table = target_table(crate)
        if crate.kind == "bench" and runs_in_cargo_test(crate):
            label = f"{crate.kind} {crate.name} ({crate.root})"
            return HARNESS_OFF.format(target=label) if table and table.get("harness", True) is False else BENCH_TESTED.format(target=label)
    kinds = " and ".join(sorted({i.ctx.crate.kind for i in instances}))
    return ONLY_BENCH.format(kinds=f"a {kinds} target")


def _harness_mains(index, data, repo, packages, members_memo) -> dict[str, str]:
    """The `main` of each target `cargo test` runs with `harness = false` (a lib, a bin, a test target, and an example or a bench whose
    table sets `test = true`): it is the test, with no name to give."""
    out: dict[str, str] = {}
    memo: dict[str, dict] = {}
    for ctx in index.ctxs:
        crate = ctx.crate
        table = target_table(crate)
        if crate.kind == "build" or not table or table.get("harness", True) is not False or not runs_in_cargo_test(crate):
            continue
        outside = workspace_reason(repo, crate.package.dir, crate.package.name, data, packages, members_memo) if crate.package.dir not in memo else memo[crate.package.dir]
        memo[crate.package.dir] = outside
        label = f"{crate.kind} {crate.name}"
        text = outside or (HARNESS_BENCH if crate.kind == "bench" else HARNESS_MAIN).format(target=label, file=crate.root)
        for d in ctx.root.items.get("main", []) if ctx.root is not None else []:
            if d.kind == "fn" and d.key[0] == crate.root and d.key in index.final:
                out[index.final[d.key]] = text
    return out


def _judge(item: Found, repo, data, index, position_of, sites, package_dirs, packages, memo) -> None:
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
            shared, problems = chain_reading(instance, ctx.tools, memo["chain"])
            chain = Reading()
            _merge(chain, shared)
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
        item.reason = _bench_reason(item.instances)
        return
    if len(pick) > 1:
        where = ", ".join(sorted(f"{i.ctx.crate.kind} {i.ctx.crate.name}" + (f" as `{'::'.join(i.module.path)}`" if i.module.path else "") for i in pick))
        item.reason = TWICE.format(count=len(pick), where=where)
        return
    instance = pick[0]
    ctx = instance.ctx
    crate = item.crate = ctx.crate
    chain, problems = chain_reading(instance, ctx.tools, memo["chain"])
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
        if chain.no_main:
            item.reason = NO_MAIN.format(target=f"{crate.kind} {crate.name} ({crate.root})")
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
    if id(crate) not in memo["target"]:
        memo["target"][id(crate)] = target_reason(crate)
    reason = memo["target"][id(crate)]
    if reason is not None:
        item.reason = reason
        return
    if item.file not in memo["owner"]:
        memo["owner"][item.file] = next((p for p in package_dirs if p == "" or item.file == p or item.file.startswith(p + "/")), None)
    owner = memo["owner"][item.file]
    if owner != crate.package.dir:
        item.reason = ELSEWHERE.format(rel=item.file, package=crate.package.name, directory=crate.package.dir or ".")
        return
    if crate.package.dir not in memo["workspace"]:
        memo["workspace"][crate.package.dir] = workspace_reason(repo, crate.package.dir, crate.package.name, data, packages, memo["members"])
    reason = memo["workspace"][crate.package.dir]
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


# ---- what a question reaches that no listed test is known to call -------------------------------------------------

UNRESOLVED_CALL = (
    "calls `{call}` at {file}:{line}, which ripple could not resolve ({why}): if that is {what}, this reaches the symbol. {tail}"
)
OWN_ID = "It has the id `{ident}`, which `check` runs"
NO_ID = "It has no id: {why}"
IN_BINARY = "It is {where}, so which test runs it is not known: {how}"
RUN_FILE = "run the file with `check {file}`"
RUN_PROGRAM = "run the program with `check {root}`"
RUN_EVERY = "run every test (`check` with no arguments)"
RUN_ALL = "run every test (`check` with no arguments), since `check` takes no file in a bench target"
VIA_HELPER = (
    "{steps} call{s} of the repo lead from it to `{helper}`, which has a call `{call}` at {file}:{line} that ripple could not resolve "
    "({why}): if that is {what}, this reaches the symbol. {tail}"
)
TOO_MANY = (
    "{count} tests and functions of test binaries may reach the symbol through calls named {names} that ripple could not resolve (the "
    "first is at {first}), so a list would name the whole suite and ripple cannot narrow it: run every test (`check` with no arguments)"
)
MORE_TESTS = (
    "{count} more {tests} may reach the symbol through two or more calls ripple could not resolve (the first is {test}, through the call `{call}` at {at}): "
    "run every test (`check` with no arguments)"
)
TOO_MANY_LATER = "; {count} of them reach it only through two or more calls ripple could not resolve (the first is {test}, through the call `{call}` at {at})"
NO_ID_OF_THEM = (
    "; {count} of them have no id, and a bare `check` does not run some of those (a `#[ignore]`d test, a package outside the workspace, "
    "a test under a cfg ripple cannot evaluate)"
)
UNCALLED = (
    "{what} is {where}, and no listed or withheld test is known to call it (within the depth asked) or to hold a call of its name "
    "that ripple could not resolve, so which test runs it is not known (a suite called through `dyn` or a generic, a table of "
    "functions, a macro, a static or an `.init_array` function that runs before `main`): {how}"
)
# What ripple may leave out of the names it looks for: a call it can PROVE is no function of the repo. The proof is in the call, never in a name
# seen elsewhere in the function: a const or a static (the path resolved to one) and the value of an expression (`f()()`, `t[0]()`, `(self.f)()`,
# a call of a field or an element). A name bound by a `let` is no proof: `let x = x();` calls the function x, the binding being in effect only after
# its own initializer, and a graph holds no order of bindings; so a call of a name some `let` or parameter of the function binds (LOCAL) is looked
# up like any other, and so is `(w)()`, which is the call `w()`.
LOCAL_WHY = (
    "a name this function also binds, by a pattern, a parameter or a closure: ripple does not know whether that binding is in effect at the call "
    "(`let x = x();` calls a function x, the `let` taking effect after its own initializer)"
)
PAREN_WHY = "the callee is a path written in parentheses, `(w)()`, which ripple does not read as the call of `w`"
PLAIN_PATH = re.compile(r"(?:r#)?[A-Za-z_]\w*(?:::(?:r#)?[A-Za-z_]\w*)*")
RAW = re.compile(r"\br#(?=[A-Za-z_])")
REPEAT = False  # True: the name of a possibly reaching function joins the names looked for, until none is new. Measured: on rs-ripgrep that
# names the whole suite for 36 of 50 symbols (median 519 entries), so the walk names one round and the later rounds are only counted (MORE_TESTS)
# What `impact` cannot name for Rust, said once: README (Rust tests in `impact`), the server's instructions and `impact` tool text and the CLI print THIS
# list, and tests/test_rs_impact_tests.py pins each item against all four. A test that reaches the symbol through one of these is in no list.
LIMITS = (
    "doc tests",
    "tests written by, or calls made inside, a macro_rules!",
    "include!d files",
    "a function used as a value",
    "a main imported from another file",
    "implicit calls (operators, Drop, Display, `?`, into, parse, iterator methods, derived impls, lazy statics)",
    "a test that starts the crate's binary",
    "the search past one round (a test that reaches the symbol only through two or more calls ripple could not resolve is counted in one line, not named)",
    "renamed imports (`use .. as ..`)",
)
RUST_LIMITS = "A Rust test can reach the symbol and be in no list when it does so through " + "; ".join(LIMITS) + ", and everything is within the depth asked."
MAX_ROUNDS = 8
WALK_DEPTH = 5  # calls of the repo from a possibly reaching function up to a test, at most
CAP = 40  # more tests than this with a call of a reached name that ripple could not resolve: one counted line, not the suite


def module_path(sid: str) -> tuple[str, ...]:
    """The inline modules a symbol id of a Rust file names before the symbol's own name (`src/lib:tests::deeper::deep` is (tests, deeper))."""
    if ":" not in sid:
        return ()
    return tuple(sid.split(":", 1)[1].split("::")[:-1])


def call_form(text: str) -> str:
    """How an unresolved call is written: `method` (`x.name`), `path` (`m::name`, `Type::name`) or `bare` (`name`), by its last separator."""
    found = re.search(r"(\.|::)[^.:]*$", text)
    return "bare" if found is None else "method" if found.group(1) == "." else "path"


def could_be(form: str, kind: str) -> bool:
    """Whether a call written so may run a symbol of this kind: a method call runs a method (an associated function), a bare name a
    function (never an associated one: that takes `Type::` or `Self::`), a path anything."""
    if form == "method":
        return kind == "method"
    if form == "bare":
        return kind != "method"
    return True


def strip_parens(text: str) -> str | None:
    """The path a parenthesised callee writes, `(w32)` and `((a::w))` giving `w32` and `a::w`; None when what is inside is not a plain path
    (`(self.f)`, `(*p)`, `(f())`: an expression, the value a call runs) or when the text is not whole (the indexer cuts long text)."""
    text = text.strip()
    while text.startswith("(") and text.endswith(")"):
        text = text[1:-1].strip()
    text = re.sub(r"::<[^<>()]*>", "", text)  # a turbofish does not change what is called
    return text if PLAIN_PATH.fullmatch(text) else None


def callee_text(text: str, reason: str, value: str, const: str) -> str | None:
    """The callee of an unresolved call as it is looked up (`r#` taken off the names, as the compiler sees them), None when the call is proven
    to be no function of the repo: the call of a const or a static, or of an expression's value. `(w)()` is the call of `w`."""
    if reason == const:
        return None
    if reason == value:
        text = strip_parens(text) if text.startswith("(") else None
        if text is None:
            return None
    return RAW.sub("", text) if "r#" in text else text


class RustTestCollection:
    """The Rust profile's test collection: the ids the indexer decided on (Graph.test_ids), read per symbol, and what a question about
    a symbol reaches that runs in a test binary with no test known to call it (`unlisted`)."""

    def __init__(self, graph: Graph):
        self.graph = graph
        self._facts: tuple[dict[str, list[tuple[tuple[str, ...], str, bool]]], list[tuple[str, bool]]] | None = None

    def node_ids(self, symbol_id: str) -> list[str]:
        found = self.graph.test_ids.get(symbol_id)
        return [found] if found else []

    def facts(self) -> tuple[dict[str, list[tuple[tuple[str, ...], str, bool]]], list[tuple[str, bool]]]:
        """(file -> the (module path, name, whether it has an id) of each test the graph holds in it, the root file of each `harness = false`
        program and whether it is a bench target)."""
        if self._facts is None:
            hosts: dict[str, list[tuple[tuple[str, ...], str, bool]]] = {}
            roots: list[tuple[str, bool]] = []
            graph = self.graph
            for sid in [*graph.test_ids, *graph.tests_withheld]:
                symbol = graph.symbols.get(sid)
                if symbol is not None:
                    hosts.setdefault(symbol.file, []).append((module_path(sid), symbol.name, sid in graph.test_ids))
                    if graph.tests_withheld.get(sid, "").startswith(HARNESS_MAIN_START):
                        roots.append((symbol.file, "a bench target" in graph.tests_withheld[sid]))
            self._facts = (hosts, roots)
        return self._facts

    def in_binary(self, sid: str) -> tuple[str, str] | None:
        """(where the symbol is, what to run), when it is in code that a test build holds and a normal build does not, as far as the graph shows
        it: a file under a directory named `tests` or a module file named `tests` (test code by every convention, and for a top-level `tests`
        directory by cargo's own: it is compiled only into test targets), the program of a `harness = false` target, or an inline module that
        holds a test (a `mod tests`).

        What to run is a command that does something, never a guess. `check FILE` runs the tests in the file's modules, or the whole target when the
        file is a test target's root: it runs a test only where the file holds a test that has an id. So a file that holds none (a module the test
        files declare with `mod common;`, whose helpers a test calls; a file whose tests are all withheld) is answered with every test, and a file
        that may be a module of a `harness = false` program (it lies in the directory of the program's root) with the program's root, `check` taking
        no module of a program that has no test names. A bench target takes no file: only a bare `check` runs it."""
        file = self.graph.symbols[sid].file
        hosts, roots = self.facts()
        parts = file.split("/")
        under_tests = "tests" in parts[:-1] or parts[-1] == "tests.rs"
        ided = [name for _, name, has_id in hosts.get(file, ()) if has_id]
        for root, bench in roots:
            if file == root:
                return f"in `{file}`, the program of a target with `harness = false`", RUN_ALL if bench else RUN_FILE.format(file=file)
        if under_tests and ided:
            return f"in `{file}`, a path named `tests`, which holds test code", RUN_FILE.format(file=file)
        near = []
        for root, bench in roots:
            # the modules of a crate root lie in its own directory (whatever the file is called). In `src` they lie among the library's, which are
            # not this program's: only the root file itself is named there
            directory = root.rsplit("/", 1)[0] if "/" in root else ""
            if directory.rsplit("/", 1)[-1] not in ("src", "") and file.startswith(directory + "/"):
                near.append((root, bench))
        if near:
            roots_named = ", ".join(f"`{root}`" for root, _ in near)
            where = f"in `{file}`, which may be a module of the program of {roots_named}, a target with `harness = false` (it lies in that directory)"
            if len(near) == 1 and not near[0][1]:
                return where, RUN_PROGRAM.format(root=near[0][0])
            return where, RUN_EVERY if len(near) > 1 else RUN_ALL
        if under_tests:
            return (
                f"in `{file}`, a path named `tests`, which holds test code and no test with an id (a module that test files declare with `mod`, "
                f"or a test file whose tests have none), so checking that file alone would run no test",
                RUN_EVERY,
            )
        here = module_path(sid)
        matches = [(path, name, has_id) for path, name, has_id in hosts.get(file, ()) if path and here[: len(path)] == path]
        if not matches:
            return None
        path, name, has_id = min(matches, key=lambda m: not m[2])  # one with an id first: it is what `check FILE` runs
        where = f"in `{file}`, in the module `{'::'.join(path)}` that holds the test `{name}`"
        return where, RUN_FILE.format(file=file) if has_id else RUN_EVERY

    def unlisted(self, distance: dict[str, int], targets: set[str]) -> list[dict]:
        """The `tests_not_listed` entries for what an impact answer reached (symbol id -> hops), beyond the functions the indexer withheld
        (Graph.tests_withheld, which the query lists itself).

        The invariant: a test that reaches the symbol is in a list. Where ripple has no edge to prove it, it names the test:
          - a test (one with an id, or withheld), or a function of code only a test binary holds, with a call ripple could not resolve
            whose last name is the symbol's or a reached caller's: the call site is named. A call that the call itself proves is no
            function of the repo is left out: the value of an expression, a const or a static, a method call against a function, a bare name
            against an associated function. A name some binding of the function writes proves nothing (`let x = x();`: LOCAL_WHY);
          - a test that reaches, by edges and WALK_DEPTH calls at most, a function (a test or not) with such a call: the test is named with that
            function and its call, for the helper that makes a call ripple could not resolve;
          - a reached function that runs in a test binary (see in_binary) and that no listed or withheld test is known to call, nor any
            function with a call of its name: the file is named, for the suites that reach it through `dyn` or generics, a table of
            functions, a macro, a static or an `.init_array` function, a `harness = false` program.
        """
        from . import rs_indexer as ri
        from .queries import _CALLED_RUST
        from .registry import writes_colon_members

        graph = self.graph
        rust = {sid for sid in distance if sid in graph.symbols and writes_colon_members(graph.symbols[sid].file)}
        here = {t for t in targets if t in graph.symbols and writes_colon_members(graph.symbols[t].file)} | rust
        value, const = ri.CALLS_VALUE, ri.CALLS_CONST
        listed = {sid for sid in rust if sid in graph.test_ids or sid in graph.tests_withheld}
        is_test = lambda sid: sid in graph.test_ids or sid in graph.tests_withheld  # noqa: E731
        by_called: dict[str, list] = {}  # the unresolved calls of Rust files by the name they end with, minus those proven to be no function
        in_rust: dict[str, bool] = {}  # file -> whether a Rust file (asked once per file, not once per call)
        for u in graph.unresolved:
            if u.caller in graph.symbols:
                rust_file = in_rust.get(u.file)
                if rust_file is None:
                    rust_file = in_rust[u.file] = writes_colon_members(u.file)
                text = callee_text(u.text, u.reason, value, const) if rust_file else None
                if text is not None:
                    by_called.setdefault(_CALLED_RUST.split(text)[-1], []).append((u, text))  # the name its text ends with, as queries._called_name reads a Rust file's
        # Every function, test or not, with a call ripple could not resolve that may be the symbol or a reached caller ("possibly reaching").
        # In each further round the name of each such function that is no test joins the names looked for (a call of it may reach the symbol too).
        forms: dict[int, str] = {}  # how a matched call is written, asked once

        def search(rounds: int):
            by_name: dict[str, list[tuple[str, int]]] = {}
            for sid in here:
                by_name.setdefault(graph.symbols[sid].name, []).append((sid, distance.get(sid, 0)))
            found: dict[str, list[tuple[int, int, object, list[tuple[str, int]], str]]] = {}  # caller -> (hops, line, call, candidates, callee looked up) of each call
            held: dict[str, list[tuple[str, str]]] = {}  # a reached function -> (name, callee looked up) of its calls that may be the symbol or a reached caller
            fresh = list(by_name)
            first = None  # what the first round alone found: copied before the next round adds to it
            for _ in range(rounds):
                added: list[str] = []
                for name in fresh:
                    for u, text in by_called.get(name, ()):
                        form = forms.get(id(u))
                        if form is None:
                            form = forms[id(u)] = call_form(text)
                        candidates = [(sid, hops) for sid, hops in by_name[name] if could_be(form, graph.symbols[sid].kind)]
                        if not candidates:
                            continue
                        if u.caller in distance:  # reached by edges already: its test, if it is one, is listed, but what its call may run is run
                            held.setdefault(u.caller, []).append((name, text))
                        if u.caller in distance or u.caller in targets or u.caller in found and any(c[2] is u for c in found[u.caller]):
                            continue
                        new = u.caller not in found
                        found.setdefault(u.caller, []).append((min(h for _, h in candidates), u.line, u, candidates, text))
                        if new and not is_test(u.caller):  # a test is called by nothing: its name is no name to look for
                            symbol = graph.symbols[u.caller]
                            by_name.setdefault(symbol.name, []).append((u.caller, min(h for _, h in candidates) + 1))
                            added.append(symbol.name)
                if first is None:
                    first = ({k: list(v) for k, v in by_name.items()}, {k: list(v) for k, v in found.items()}, {k: list(v) for k, v in held.items()})
                fresh = sorted(set(added))
                if not fresh:
                    break
            return first, (by_name, found, held)

        def walk(found: dict) -> dict[str, tuple[int, str]]:
            """The tests that reach a possibly reaching function by edges: walk the callers, WALK_DEPTH calls at most, the nearest first. A function is
            visited again by a route with fewer calls behind it though a longer total: the route with the smaller total may have used its calls up
            before the test that the other one can still reach. function -> (hops from the symbol, the possibly reaching function it reaches)."""
            helpers = [(min(calls, key=lambda c: (c[0], c[1]))[0] + 1, caller) for caller, calls in sorted(found.items()) if not is_test(caller)]
            shown: dict[str, tuple[int, str]] = {}
            fewest: dict[str, int] = {}  # function -> the fewest calls any route to it has used
            todo: list[tuple[int, int, str, str]] = [(h, 0, c, c) for h, c in helpers]
            heapq.heapify(todo)
            while todo:
                total, steps, sid, helper = heapq.heappop(todo)
                if sid in distance or sid in targets or steps >= fewest.get(sid, WALK_DEPTH + 1):
                    continue
                fewest[sid] = steps
                shown.setdefault(sid, (total, helper))
                if steps < WALK_DEPTH:
                    for edge in graph.callers_index.get(sid, ()):
                        if edge.caller in graph.symbols:
                            heapq.heappush(todo, (total + 1, steps + 1, edge.caller, helper))
            return shown

        one_round, fixed_point = search(MAX_ROUNDS)  # one search: its first round is what the entries use, its end what is counted
        by_name, found, held = fixed_point if REPEAT else one_round
        entries: dict[str, dict] = {}

        def why_of(u) -> str:
            if u.reason == ri.LOCAL:
                return LOCAL_WHY
            return PAREN_WHY if u.reason == ri.CALLS_VALUE else u.reason.rstrip(".")  # a value call is in the lists only where it is a parenthesised path

        def what_of(candidates: list[tuple[str, int]]) -> str:
            ranked = sorted(candidates, key=lambda c: (c[1], c[0]))
            what = ", or ".join(f"`{sid}`" + (f" ({h} hop{'s' if h != 1 else ''} from the symbol)" if h else "") for sid, h in ranked[:2])
            return what + (f", or one of {len(candidates) - 2} more" if len(candidates) > 2 else "")

        def tail_of(sid: str) -> str:
            if sid in graph.test_ids:
                return OWN_ID.format(ident=graph.test_ids[sid]) + "."
            if sid in graph.tests_withheld:
                return NO_ID.format(why=graph.tests_withheld[sid])
            where, how = self.in_binary(sid)
            return IN_BINARY.format(where=where, how=how) + "."

        named_callers: dict[str, bool] = {}  # caller -> whether it is named itself: a test, or code only a test binary holds
        for caller, calls in sorted(found.items()):
            hops, _, u, candidates, _ = min(calls, key=lambda c: (c[0], c[1]))
            own = is_test(caller)
            if own or self.in_binary(caller) is not None:
                named_callers[caller] = True
                more = f" ({len(calls) - 1} more such call{'s' if len(calls) > 2 else ''} in it.)" if len(calls) > 1 else ""
                entries[caller] = {
                    "symbol": caller, "line": u.line, "distance": hops + 1, "file": u.file,
                    "reason": UNRESOLVED_CALL.format(call=u.text, file=u.file, line=u.line, why=why_of(u), what=what_of(candidates), tail=tail_of(caller) + more),
                }
        shown = walk(found)
        for sid, (total, helper) in sorted(shown.items(), key=lambda kv: (kv[1][0], kv[0])):
            if sid == helper or not is_test(sid) or sid in entries:
                continue
            hops, _, u, candidates, _ = min(found[helper], key=lambda c: (c[0], c[1]))
            entries[sid] = {
                "symbol": sid, "line": u.line, "distance": total, "file": u.file,
                "reason": VIA_HELPER.format(
                    helper=helper, steps=total - (hops + 1), s="" if total - (hops + 1) == 1 else "s", call=u.text, file=u.file, line=u.line, why=why_of(u),
                    what=what_of(candidates), tail=tail_of(sid),
                ),
            }
        # The repeating search, run to a fixed point: a test it reaches that is neither listed nor named above reaches the symbol, if it does, through two or
        # more calls ripple could not resolve. It names the whole suite on rs-ripgrep, so those tests are counted, not named.
        later: dict[str, tuple[int, object]] = {}  # test -> (hops, the call it is reached through)
        if not REPEAT:
            found_all = fixed_point[1]
            for caller, calls in found_all.items():
                if is_test(caller) and caller not in entries:
                    hops, _, u, _, _ = min(calls, key=lambda c: (c[0], c[1]))
                    later[caller] = (hops + 1, u)
            for sid, (total, helper) in walk(found_all).items():
                if sid != helper and is_test(sid) and sid not in entries and sid not in later:
                    later[sid] = (total, min(found_all[helper], key=lambda c: (c[0], c[1]))[2])
        if later:
            first_test = min(later, key=lambda s: (later[s][0], s))
            first_call = later[first_test][1]
            first_at = f"{first_call.file}:{first_call.line}"
            without_id_later = sum(1 for sid in later if sid not in graph.test_ids)
        if len(entries) > CAP:
            first = min(entries.values(), key=lambda e: (e["distance"], e["symbol"]))
            names = sorted({_CALLED_RUST.split(c[4])[-1] for calls in found.values() for c in calls})
            written = ", ".join(f"`{n}`" for n in names[:3]) + (f" and {len(names) - 3} more names" if len(names) > 3 else "")
            without_id = sum(1 for sid in entries if sid not in graph.test_ids) + (without_id_later if later else 0)
            total_count = len(entries) + len(later)
            reason = TOO_MANY.format(count=total_count, names=written, first=f"{first['file']}:{first['line']}")
            if later:
                reason += TOO_MANY_LATER.format(count=len(later), test=first_test, call=first_call.text, at=first_at)
            entries = {
                "": {
                    "symbol": f"({total_count} tests and functions of test binaries)", "line": first["line"],
                    "distance": first["distance"], "file": first["file"],
                    "reason": reason + (NO_ID_OF_THEM.format(count=without_id) if without_id else ""),
                }
            }
        elif later:
            entries["more"] = {
                "symbol": f"({len(later)} more test{'' if len(later) == 1 else 's'})", "line": first_call.line, "distance": later[first_test][0], "file": first_call.file,
                "reason": MORE_TESTS.format(count=len(later), tests="test" if len(later) == 1 else "tests", test=first_test, call=first_call.text, at=first_at) + (NO_ID_OF_THEM.format(count=without_id_later) if without_id_later else ""),
            }
        covered = set(listed) | {sid for caller in named_callers for _, _, _, cands, _ in found[caller] for sid, _ in cands}
        stack = list(covered)
        while stack:  # a function a covered symbol calls is run by it, and so is what a call of it that ripple could not resolve may be
            sid = stack.pop()
            reached = [edge.callee for edge in graph.callees_index.get(sid, ()) if edge.callee in distance]
            for name, text in held.get(sid, ()):
                reached += [c for c, _ in by_name[name] if could_be(call_form(text), graph.symbols[c].kind)]
            for callee in reached:
                if callee not in covered:
                    covered.add(callee)
                    stack.append(callee)
        for sid in sorted(rust, key=lambda s: (distance[s], s)):
            symbol = graph.symbols[sid]
            found_in = None if sid in covered else self.in_binary(sid)
            if found_in is not None:
                what = "a module's initializers" if symbol.kind == "module" else f"`{symbol.name}`"
                entries[sid] = {
                    "symbol": sid, "line": symbol.line, "distance": distance[sid], "file": symbol.file,
                    "reason": UNCALLED.format(what=what, where=found_in[0], how=found_in[1]),
                }
        return list(entries.values())
