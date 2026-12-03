"""An ESM `import` where the language rejects it binds nothing, and two reasons that said something untrue now say what is true.

Ripple draws an edge only where the source proves which function runs, and says "outside the repo" only where that is proven; unresolved is always
allowed. This file holds:

  1. The table (CELLS, below): import form x place x file kind. Each cell is a small repo whose entry file imports `x` and calls `go` through the
     import. The table says what each tool did with it, and the tests run the tool again on every cell and fail when it does something else, so it
     is what the tools do and not a guess: Node 24.0.1 (a file run as it is), esbuild 0.28.0 (`--bundle`, then the bundle in Node) and tsc 6.0.3
     (`--allowJs --module nodenext`, then the emit in Node). "ran" means the body of `go` (or, for a side-effect import, the module `x`) ran.
  2. Ripple's answer on every cell. The rule it follows, from the runs:
       - Anywhere but the top level of the file (a function or arrow body, a block, an `if`, a class static block) every tool refuses an `import`,
         whatever the file kind. No edge, and nothing is counted outside the repo.
       - `import type` and `import { type T }`: no tool runs a call through the name (a ReferenceError in Node, in esbuild's bundle and in tsc's
         emit; in a JavaScript file the statement is a SyntaxError). A call, `new`, tag or base class written with the name is unresolved. The name
         still finds its class in a type position.
       - At the top level the tools disagree for a file Node's CommonJS loader reads (`.cjs`, `.js` under `"type": "commonjs"`, `.cts`, a `.ts`
         under that type): Node rejects `import`, and esbuild, tsc and rollup accept it. A `.cts` and a `.ts` are compiled by tsc by design, so they
         keep the edge. A `.js` under `"type": "commonjs"` keeps it too: a bundler or tsc compiles it (a React app with `import` and `type:
         commonjs` is such a file) and ripple cannot tell it from one only Node runs. A `.cjs` file is the one that gives it up: the extension
         names the loader that rejects it, so it is unresolved (a choice, not a proof: esbuild and tsc ran it).
  3. The two reasons: `import process = N.M` / `import module = N.M` (a variable of the file: tsc emits `var process = N.M`), and a class that declares
     `m()` and writes `C.prototype.m = f` in its own body.

Needs tree-sitter (the `typescript` extra) and Node; the esbuild and tsc columns need those two as well, and are skipped without them.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

pytest.importorskip("tree_sitter", reason="TypeScript support is not installed (pip install 'ripple-code[typescript]')")
pytest.importorskip("tree_sitter_typescript", reason="TypeScript support is not installed (pip install 'ripple-code[typescript]')")

from test_js_module_names import (  # noqa: E402
    DECLARED,
    OWN,
    SET,
    call_site,
    graph_of,
    node_or_skip,
    run_node,
)

NODE = shutil.which("node")
TOOLS = Path.home() / ".cache" / "ripple-toolchains" / "node" / "node_modules" / ".bin"
ESBUILD = shutil.which("esbuild") or (str(TOOLS / "esbuild") if (TOOLS / "esbuild").exists() else None)
TSC = shutil.which("tsc") or (str(TOOLS / "tsc") if (TOOLS / "tsc").exists() else None)

X = "export function go() { console.log('RAN'); }\nexport default go;\nconsole.log('EVAL');\n"  # what the tools run
X_QUIET = "export function go() {}\nexport default go;\n"  # what ripple reads: no call of a builtin to count
KINDS = {  # label: (the entry file, its package.json, the profile ripple reads it with)
    ".cjs": ("main.cjs", None, "js"),
    ".js, no type": ("main.js", None, "js"),
    ".js, type commonjs": ("main.js", {"type": "commonjs"}, "js"),
    ".js, type module": ("main.js", {"type": "module"}, "js"),
    ".mjs": ("main.mjs", None, "js"),
    ".cts": ("main.cts", None, "ts"),
    ".ts, no type": ("main.ts", None, "ts"),
    ".ts, type commonjs": ("main.ts", {"type": "commonjs"}, "ts"),
    ".ts, type module": ("main.ts", {"type": "module"}, "ts"),
    ".mts": ("main.mts", None, "ts"),
}
FORMS = {  # label: (the import, the use, whether `go` is called: a side-effect import has no name)
    "default": ("import x from './x.mjs';", "x(); // CALL", True),
    "named": ("import { go } from './x.mjs';", "go(); // CALL", True),
    "namespace": ("import * as x from './x.mjs';", "x.go(); // CALL", True),
    "side-effect": ("import './x.mjs';", "", False),
    "import type": ("import type { go } from './x.mjs';", "go(); // CALL", True),
    "inline type": ("import { type go } from './x.mjs';", "go(); // CALL", True),
}
PLACES = {
    "top": "{imp}\n{use}\n",
    "function": "function g() {\n{imp}\n{use}\n}\ng();\n",
    "block": "{\n{imp}\n{use}\n}\n",
    "if": "if (true) {\n{imp}\n{use}\n}\n",
    "static block": "class C { static {\n{imp}\n{use}\n} }\n",
}
EVERY_PLACE = ("namespace",)  # the other forms are run at the top and in a function only: the place decides, not the form

CELLS = [
    (form, place, kind)
    for form in FORMS
    for place in PLACES
    for kind in KINDS
    if form in EVERY_PLACE or place in ("top", "function")
]
F, T = False, True

# What each tool did: did `go` (the module, for a side-effect import) run? (node, esbuild, tsc), from runs of every cell.
TOP_VALUE = {
    ".cjs": (F, T, T),  # Node: SyntaxError (Cannot use import statement outside a module); esbuild and tsc compile it
    ".js, no type": (T, T, T),  # Node detects the syntax, as it does when a package.json has no `type`
    ".js, type commonjs": (F, T, T),  # no detection when the package.json says `type`: SyntaxError
    ".js, type module": (T, T, T),
    ".mjs": (T, T, T),
    ".cts": (F, T, T),  # Node cannot run an `import` in a `.cts`: tsc compiles it to a `require`, which is why the file exists
    ".ts, no type": (T, T, T),
    ".ts, type commonjs": (F, T, T),
    ".ts, type module": (T, T, T),
    ".mts": (T, T, T),
}
NOWHERE = {kind: (F, F, F) for kind in KINDS}  # every tool refuses it: in a function, block, `if` or static block; and `import type` anywhere


def tools_say(form, place, kind):
    if place != "top" or form in ("import type", "inline type"):
        return NOWHERE[kind]
    return TOP_VALUE[kind]


def entry_source(form, place):
    imp, use, _ = FORMS[form]
    return PLACES[place].replace("{imp}", imp).replace("{use}", use)


def write_cell(root: Path, form, place, kind) -> Path:
    name, package, _ = KINDS[kind]
    root.mkdir(parents=True, exist_ok=True)
    (root / "x.mjs").write_text(X)
    (root / name).write_text(entry_source(form, place))
    if package is not None:
        (root / "package.json").write_text(json.dumps(package))
    return root


def ran(stdout: str, form) -> bool:
    return ("RAN" if FORMS[form][2] else "EVAL") in stdout


def cell_id(cell):
    return "|".join(cell)


def cell_dir(tmp_path, cell) -> Path:
    return write_cell(tmp_path.with_name(tmp_path.name + "-cell") / "".join(c if c.isalnum() else "_" for c in cell_id(cell)), *cell)


# ---- 1. what the tools do


@pytest.mark.parametrize("cell", CELLS, ids=cell_id)
def test_node_does_what_the_table_says(tmp_path, cell):
    node_or_skip(tmp_path)
    form, place, kind = cell
    root = cell_dir(tmp_path, cell)
    run = subprocess.run([NODE, "--no-warnings", KINDS[kind][0]], cwd=root, capture_output=True, text=True, timeout=60)
    assert ran(run.stdout, form) == tools_say(*cell)[0], (run.stdout, run.stderr[-200:])


@pytest.mark.skipif(ESBUILD is None, reason="esbuild is not installed")
@pytest.mark.parametrize("cell", CELLS, ids=cell_id)
def test_esbuild_does_what_the_table_says(tmp_path, cell):
    form, place, kind = cell
    root = cell_dir(tmp_path, cell)
    build = subprocess.run(
        [ESBUILD, KINDS[kind][0], "--bundle", "--platform=node", "--format=cjs", "--outfile=out/bundle.cjs", "--log-level=error"],
        cwd=root, capture_output=True, text=True, timeout=60,
    )
    if build.returncode != 0:  # the build stops on a syntax error: nothing runs
        assert tools_say(*cell)[1] is False, build.stderr[-200:]
        return
    run = subprocess.run([NODE, "--no-warnings", "out/bundle.cjs"], cwd=root, capture_output=True, text=True, timeout=60)
    assert ran(run.stdout, form) == tools_say(*cell)[1], (run.stdout, run.stderr[-200:])


@pytest.fixture(scope="module")
def tsc_emits(tmp_path_factory):
    """{cell: the stdout of Node running what tsc emitted for it}, one tsc run for every cell."""
    if TSC is None or NODE is None:
        pytest.skip("tsc or node is not installed")
    root = tmp_path_factory.mktemp("tsc-cells")
    dirs = {cell: write_cell(root / f"c{n}", *cell) for n, cell in enumerate(CELLS)}
    sources = [str(Path(d.name) / KINDS[cell[2]][0]) for cell, d in dirs.items()]
    subprocess.run(
        [TSC, *sources, "--allowJs", "--outDir", "out", "--rootDir", ".", "--module", "nodenext", "--target", "es2022", "--skipLibCheck"],
        cwd=root, capture_output=True, text=True, timeout=600,
    )
    found = {}
    for cell, d in dirs.items():
        out = root / "out" / d.name
        emitted = sorted(out.glob("main.*")) if out.exists() else []
        if not emitted:
            found[cell] = None
            continue
        shutil.copy(d / "x.mjs", out / "x.mjs")
        if (d / "package.json").exists():
            shutil.copy(d / "package.json", out / "package.json")
        run = subprocess.run([NODE, "--no-warnings", emitted[0].name], cwd=out, capture_output=True, text=True, timeout=60)
        found[cell] = run.stdout
    return found


@pytest.mark.parametrize("cell", CELLS, ids=cell_id)
def test_tsc_does_what_the_table_says(tsc_emits, cell):
    stdout = tsc_emits[cell]
    assert (stdout is not None and ran(stdout, cell[0])) == tools_say(*cell)[2], stdout


# ---- 2. ripple's answer on every cell


def ripple_files(form, place, kind):
    name, package, profile = KINDS[kind]
    source = entry_source(form, place)
    if profile == "ts":
        source = source.replace("'./x.mjs'", "'./x'")  # the TypeScript profile reads x.ts, not x.mjs
    files = {name: source, "x.ts" if profile == "ts" else "x.mjs": X_QUIET}
    if package is not None:
        files["package.json"] = json.dumps(package)
    return files, profile


def edge_expected(form, place, kind):
    """The edge is drawn where some tool ran it and nothing says it is only a choice: not in a place every tool rejects, not for an erased name,
    and not for the one file kind whose extension names the loader that rejects it."""
    return place == "top" and form in ("default", "named", "namespace") and kind != ".cjs"


@pytest.mark.parametrize("cell", [c for c in CELLS if FORMS[c[0]][2]], ids=cell_id)
def test_ripple_draws_the_edge_where_the_rule_says_and_never_counts_the_call_outside_the_repo(make_repo, cell):
    files, profile = ripple_files(*cell)
    graph = graph_of(make_repo(files), profile)
    name = KINDS[cell[2]][0]
    edges = [e for e in graph.edges if (e.file, e.line) == call_site({name: files[name]})]
    assert graph.external_calls == 0, graph.external_reasons
    if edge_expected(*cell):
        assert [e.callee for e in edges] == ["x:go"], (edges, graph.unresolved)
    else:
        assert not edges, edges


def test_the_table_has_a_row_for_every_form_place_and_kind_it_claims_to_cover():
    assert {f for f, _, _ in CELLS} == set(FORMS) and {p for _, p, _ in CELLS} == set(PLACES) and {k for _, _, k in CELLS} == set(KINDS)
    assert len(CELLS) == 5 * 10 + 5 * 2 * 10


# ---- the names a rejected import leaves alone


def test_a_rejected_import_does_not_hide_a_legal_binding_of_another_name(make_repo):
    files = {"main.mjs": "import { go } from './x.mjs';\nfunction g() {\n  import { other } from './y.mjs';\n}\ngo(); // CALL\n", "x.mjs": X_QUIET, "y.mjs": "export function other() {}\n"}
    graph = graph_of(make_repo(files), "js")
    assert [e.callee for e in graph.edges if (e.file, e.line) == ("main.mjs", 5)] == ["x:go"]


def test_a_javascript_import_that_marks_one_name_as_a_type_keeps_the_names_beside_it(make_repo):
    """Flow and TypeScript write `{ type T, go }`: tsc (TS8006) and Babel elide `T` and keep `go`, so the edge through `go` stays."""
    files = {"main.js": "import { type T, go } from './x.mjs';\ngo(); // CALL\n", "x.mjs": X_QUIET}
    graph = graph_of(make_repo(files), "js")
    assert [e.callee for e in graph.edges if (e.file, e.line) == ("main.js", 2)] == ["x:go"]


def test_a_type_only_import_still_finds_its_class_in_a_type_position(make_repo):
    files = {
        "c.ts": "export class C { m() {} }\n",
        "main.ts": "import type { C } from './c';\nimport { type C as D } from './c';\nexport function f(a: C, b: D) {\n  a.m();\n  b.m();\n}\n",
    }
    graph = graph_of(make_repo(files), "ts")
    assert {(e.line, e.callee) for e in graph.edges if e.file == "main.ts"} == {(4, "c:C.m"), (5, "c:C.m")}


def test_a_value_beside_a_type_only_import_keeps_its_edge(make_repo):
    files = {"x.ts": "export function go() {}\nexport type T = 1;\n", "main.ts": "import { type T, go } from './x';\nconst v: T = 1;\ngo(); // CALL\n"}
    graph = graph_of(make_repo(files), "ts")
    assert [e.callee for e in graph.edges if (e.file, e.line) == ("main.ts", 3)] == ["x:go"]


def test_a_type_only_import_of_a_name_the_file_declares_keeps_the_old_answer(make_repo):
    """TypeScript reports the conflict (TS2440). The name is bound by an import and by a function, which ripple has always left unresolved."""
    files = {"x.ts": "export function go() {}\n", "main.ts": "import type { go } from './x';\nfunction go() {}\ngo(); // CALL\n"}
    graph = graph_of(make_repo(files), "ts")
    reasons = " ".join(u.reason for u in graph.unresolved if (u.file, u.line) == ("main.ts", 3))
    assert not [e for e in graph.edges if (e.file, e.line) == ("main.ts", 3)] and "bound more than one way" in reasons, (graph.edges, reasons)


def test_a_type_only_name_that_a_function_hides_is_the_functions(make_repo):
    files = {"x.ts": "export function go() {}\n", "main.ts": "import type { go } from './x';\nfunction h(go: () => void) {\n  go(); // CALL\n}\nfunction local() {}\n"}
    graph = graph_of(make_repo(files), "ts")
    assert not [e for e in graph.edges if (e.file, e.line) == ("main.ts", 3)]
    assert graph.external_calls == 0


def test_a_re_export_of_a_type_only_import_exports_no_value(make_repo):
    files = {
        "x.ts": "export function go() {}\n",
        "a.ts": "import type { go } from './x';\nexport { go };\n",
        "main.ts": "import { go } from './a';\ngo(); // CALL\n",
    }
    graph = graph_of(make_repo(files), "ts")
    assert not [e for e in graph.edges if (e.file, e.line) == ("main.ts", 2)], graph.edges


# ---- 3. a reason that said something untrue

ALIAS_NS = (
    "namespace N { export namespace M {\n"
    "  export const exports = { f() { Math.HIT = 'LOCAL'; } };\n"
    "  export const mainModule = { exports: { f() { Math.HIT = 'LOCAL'; } } };\n"
    "  export const main = { exports: { f() { Math.HIT = 'LOCAL'; } } };\n"
    "} }\n"
)
ALIASED = {  # label: (the alias and the call through it, tsc: what the emitted JavaScript prints)
    "process": ("import process = N.M;\nprocess.mainModule.exports.f(); // CALL\n", "RESULT LOCAL"),
    "module": ("import module = N.M;\nmodule.exports.f(); // CALL\n", "RESULT LOCAL"),
    "require": ("import require = N.M;\nrequire.main.exports.f(); // CALL\n", "RESULT LOCAL"),
}


@pytest.mark.parametrize("label", sorted(ALIASED))
def test_a_module_name_that_an_import_alias_declares_is_unresolved_for_the_reason_that_it_is_declared_there(tmp_path, make_repo, label):
    """tsc emits `var process = N.M;` (and `var module`, `var require`), so after the statement the name is N.M, and before it `process` is
    `undefined` and the other two are the module's own objects: a variable of the file, whatever the call reaches. The reason said it was a member
    of the module's own objects, which is not what it holds. No edge: Node's own TypeScript transform throws a SyntaxError for `module` and
    `require`, so the tools do not agree on what runs."""
    body, emitted = ALIASED[label]
    files = {"main.cts": SET + ALIAS_NS + body}
    if TSC is not None and NODE is not None:
        work = tmp_path.with_name(tmp_path.name + "-alias") / label
        work.mkdir(parents=True)
        (work / "main.cts").write_text(files["main.cts"])
        subprocess.run([TSC, "main.cts", "--outDir", "out", "--module", "commonjs", "--target", "es2022", "--skipLibCheck"], cwd=work, capture_output=True, timeout=120)
        node, hook = node_or_skip(tmp_path)
        assert f"var {label} = N.M;" in (work / "out" / "main.cjs").read_text()
        assert run_node(node, hook, work / "out", "main.cjs", []) == emitted
    graph = graph_of(make_repo(files), "ts")
    file, line = call_site(files)
    reasons = [u.reason for u in graph.unresolved if (u.file, u.line) == (file, line)]
    assert not [e for e in graph.edges if (e.file, e.line) == (file, line)] and graph.external_calls == 0, graph.external_reasons
    assert reasons and DECLARED in " ".join(reasons) and OWN not in " ".join(reasons), reasons


@pytest.mark.parametrize("label", ["process", "module", "require"])
def test_the_same_name_hidden_by_no_alias_keeps_the_reason_about_the_module_objects(make_repo, label):
    body = {"process": "process.mainModule.exports.f(); // CALL\n", "module": "module.exports.f(); // CALL\n", "require": "require.main.exports.f(); // CALL\n"}[label]
    files = {"main.cts": SET + body}
    graph = graph_of(make_repo(files), "ts")
    reasons = [u.reason for u in graph.unresolved if (u.file, u.line) == call_site(files)]
    assert reasons and OWN in " ".join(reasons), reasons


PROTO_WHERE = {  # label: (the class, what the reason names): the file is `function f` on line 1 and the class from line 2
    "the constructor": ("class C {\n  constructor() { C.prototype.m = f; }\n  m() {}\n}\n", "the constructor at main.js:3"),
    "the constructor, written before the method": ("class C {\n  m() {}\n  constructor() { C.prototype.m = f; }\n}\n", "the constructor at main.js:4"),
    "a static block, through the class": ("class C {\n  static { C.prototype.m = f; }\n  m() {}\n}\n", "a static block at main.js:3"),
    "a static block, through this": ("class C {\n  static { this.prototype.m = f; }\n  m() {}\n}\n", "a static block at main.js:3"),
    "a method": ("class C {\n  m() {}\n  install() { C.prototype.m = f; }\n}\n", "the method install() at main.js:4"),
}


@pytest.mark.parametrize("label", sorted(PROTO_WHERE))
def test_a_class_that_declares_a_method_and_writes_it_on_its_own_prototype_says_so(tmp_path, make_repo, label):
    """The reason said `m` is not a method. It is declared, and the body writes it on the class's own prototype, which replaces it when it runs
    (Node: the constructor and the static block run `f` for `new C().m()`; a method that is never called leaves the declared one)."""
    cls, where = PROTO_WHERE[label]
    files = {"main.js": "function f() { Math.HIT = 'main:f'; }\n" + cls + ("new C().install();\n" if "install" in cls else "") + "new C().m(); // CALL\n"}
    node, hook = node_or_skip(tmp_path)
    work = tmp_path.with_name(tmp_path.name + "-proto") / label.replace(" ", "_").replace(",", "")
    work.mkdir(parents=True)
    (work / "main.js").write_text(files["main.js"])
    assert run_node(node, hook, work, "main.js", []) == "RESULT main:f"
    graph = graph_of(make_repo(files), "js")
    file, line = call_site(files)
    reasons = " ".join(u.reason for u in graph.unresolved if (u.file, u.line) == (file, line))
    assert not [e for e in graph.edges if (e.file, e.line) == (file, line) and e.callee.endswith(".m")], graph.edges
    assert graph.external_calls == 0, graph.external_reasons
    assert "is not a method" not in reasons, reasons
    assert "'m' is declared as a method of main:C" in reasons and f"({where})" in reasons and "replaces the declared method when it runs" in reasons, reasons


def test_the_reason_reaches_a_call_through_a_subclass_and_through_this(make_repo):
    files = {
        "main.js": "function f() {}\nclass C {\n  constructor() { C.prototype.m = f; }\n  m() {}\n  n() { this.m(); }\n}\nclass D extends C {}\nnew D().m();\n",
    }
    graph = graph_of(make_repo(files), "js")
    for line in (5, 8):
        reasons = " ".join(u.reason for u in graph.unresolved if (u.file, u.line) == ("main.js", line))
        assert "'m' is declared as a method of main:C" in reasons and "the constructor at main.js:3" in reasons, (line, reasons)


def test_a_prototype_write_to_a_name_the_class_does_not_declare_says_it_is_not_declared(make_repo):
    files = {"main.js": "function f() {}\nclass C {\n  constructor() { C.prototype.m = f; }\n}\nnew C().m(); // CALL\n"}
    graph = graph_of(make_repo(files), "js")
    reasons = " ".join(u.reason for u in graph.unresolved if (u.file, u.line) == ("main.js", 5))
    assert "'m' is not declared by main:C as an instance method" in reasons and "the constructor at main.js:3" in reasons and "is not a method or" not in reasons, reasons
    assert not [e for e in graph.edges if (e.file, e.line) == ("main.js", 5) and e.callee.endswith(".m")]


@pytest.mark.parametrize(
    "body",
    [
        "class C {\n  constructor() { this.m = f; }\n  m() {}\n}\n",  # an own property: a different fact, a different reason, as before
        "class C {\n  m = f;\n  m() {}\n}\n",
    ],
)
def test_an_own_property_write_keeps_its_old_reason(make_repo, body):
    files = {"main.js": "function f() {}\n" + body + "new C().m(); // CALL\n"}
    graph = graph_of(make_repo(files), "js")
    reasons = " ".join(u.reason for u in graph.unresolved if (u.file, u.line) == call_site(files))
    assert "'m' is not a method or typed attribute of main:C" in reasons, reasons


def test_replacement_from_outside_the_class_body_is_still_an_accepted_limit_with_its_edge(make_repo):
    """ACCEPTED-LIMIT (owner's decision, see tests/test_js_class_body.py): `C.prototype.m = f` written outside the class is not read."""
    files = {"main.js": "function f() {}\nclass C {\n  m() {}\n}\nC.prototype.m = f;\nnew C().m(); // CALL\n"}
    graph = graph_of(make_repo(files), "js")
    assert [e.callee for e in graph.edges if (e.file, e.line) == ("main.js", 6) and e.callee.endswith(".m")] == ["main:C.m"]



# ---- review round 1: the holes a rejected or type-only import must not leave, and the types that must still be read
#
# Every row is a program the tools run (esbuild, tsc) where the row says so. A type-only name is a type everywhere it was one before (an
# annotation, a re-export, `export default T`, a Flow file) and never a value; an import the language rejects binds its name to nothing known,
# in the scope it is written in, so no outer or global name of the same spelling answers for it.


def tool_root(tmp_path, tag, files) -> Path:
    root = tmp_path.with_name(tmp_path.name + "-" + tag)
    for rel, source in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(source)
    return root


def bundle_prints(tmp_path, files, entry, *flags):
    """What `entry` prints when esbuild bundles it (types erased) and Node runs the bundle: the words, or "REFUSED" when the build stops."""
    if ESBUILD is None or NODE is None:
        pytest.skip("esbuild or node is not installed")
    root = tool_root(tmp_path, "bundle", files)
    build = subprocess.run([ESBUILD, entry, "--bundle", "--platform=node", "--format=cjs", "--outfile=out/b.cjs", "--log-level=error", *flags], cwd=root, capture_output=True, text=True)
    if build.returncode != 0:
        return "REFUSED"
    return subprocess.run([NODE, "--no-warnings", "out/b.cjs"], cwd=root, capture_output=True, text=True).stdout.split()


def tsc_status(tmp_path, files, *entries):
    """The exit status of tsc --strict --noEmit over the files (0: it accepts the program), or a skip without tsc."""
    if TSC is None:
        pytest.skip("tsc is not installed")
    root = tool_root(tmp_path, "tsc", files)
    args = ["--noEmit", "--strict", "--skipLibCheck", "--target", "es2022", "--module", "esnext", "--moduleResolution", "bundler", "--jsx", "preserve"]
    return subprocess.run([TSC, *args, *entries], cwd=root, capture_output=True, text=True).returncode


def answer_at(graph, file, line):
    return {e.callee for e in graph.edges if (e.file, e.line) == (file, line)}, " ".join(u.reason for u in graph.unresolved if (u.file, u.line) == (file, line))


T_RUN = "export class T { m() { console.log('t:T.m'); } }\nexport class B { b() { console.log('t:B.b'); } }\nexport function f() {}\n"
T_QUIET = "export class T { m() {} }\nexport class B { b() {} }\nexport function f() {}\n"
G = "export function g(a: T) { a.m(); } // CALL\n"
O_T = "export class T { m() {} }\n"
EXPORTED_TYPES = {  # label: (main.ts, the other files): `g(new T())` of t's class prints `t:T.m`, and tsc --strict accepts the program
    "export { T } of an import type": ("import { T } from './barrel';\n" + G, {"barrel.ts": "import type { T } from './t';\nexport { T };\n"}),
    "export { T } of an inline type": ("import { T } from './barrel';\n" + G, {"barrel.ts": "import { type T, f } from './t';\nexport { T, f };\n"}),
    "export default T": ("import T from './barrel';\n" + G, {"barrel.ts": "import type { T } from './t';\nexport default T;\n"}),
    "export { T as U }": ("import { U as T } from './barrel';\n" + G, {"barrel.ts": "import type { T } from './t';\nexport { T as U };\n"}),
    "beside an export * that has a class T": ("import { T } from './barrel';\n" + G, {"barrel.ts": "import type { T } from './t';\nexport { T };\nexport * from './o';\n", "o.ts": O_T}),
    "inline type, beside an export *": ("import { T } from './barrel';\n" + G, {"barrel.ts": "import { type T } from './t';\nexport { T };\nexport * from './o';\n", "o.ts": O_T}),
    "export type { T } from, beside an export *": ("import { T } from './barrel';\n" + G, {"barrel.ts": "export type { T } from './t';\nexport * from './o';\n", "o.ts": O_T}),
    "export type { T }, beside an export *": ("import { T } from './barrel';\n" + G, {"barrel.ts": "import { T } from './t';\nexport type { T };\nexport * from './o';\n", "o.ts": O_T}),
    "export { type T } from, beside an export *": ("import { T } from './barrel';\n" + G, {"barrel.ts": "export { type T } from './t';\nexport * from './o';\n", "o.ts": O_T}),
    "through a second export * barrel": ("import { T } from './idx';\n" + G, {"idx.ts": "export * from './barrel';\n", "barrel.ts": "import type { T } from './t';\nexport { T };\n"}),
    "imported again with import type": ("import type { T } from './barrel';\n" + G, {"barrel.ts": "import type { T } from './t';\nexport type { T };\n"}),
}


@pytest.mark.parametrize("label", sorted(EXPORTED_TYPES))
def test_a_type_that_a_barrel_exports_as_a_type_is_read_in_a_type_position(tmp_path, make_repo, label):
    main, others = EXPORTED_TYPES[label]
    files = {"t.ts": T_RUN, "main.ts": main, **others, "run.ts": "import { g } from './main';\nimport { T } from './t';\ng(new T());\n"}
    assert bundle_prints(tmp_path, files, "run.ts") == ["t:T.m"]  # the class that runs is t's, never o's
    assert tsc_status(tmp_path, files, "run.ts") == 0
    graph = graph_of(make_repo({**files, "t.ts": T_QUIET}), "ts")
    edges, reasons = answer_at(graph, "main.ts", 2)
    assert edges == {"t:T.m"}, (edges, reasons)


VALUE_USE = {  # label: (the barrel, the value use): a type is no value, so tsc refuses the program and no edge is drawn
    "export { T } of an import type": ("import type { T } from './t';\nexport { T };\n", "import { T } from './barrel';\nnew T().m(); // CALL\n"),
    "export type { T } from, beside an export *": ("export type { T } from './t';\nexport * from './o';\n", "import { T } from './barrel';\nnew T().m(); // CALL\n"),
    "export default T": ("import type { T } from './t';\nexport default T;\n", "import T from './barrel';\nnew T().m(); // CALL\n"),
    "export { type T } from": ("export { type T } from './t';\n", "import { T } from './barrel';\nnew T().m(); // CALL\n"),
    "export { type T }": ("import { T } from './t';\nexport { type T };\n", "import { T } from './barrel';\nnew T().m(); // CALL\n"),
}


@pytest.mark.parametrize("label", sorted(VALUE_USE))
def test_a_type_that_a_barrel_exports_as_a_type_is_no_value(tmp_path, make_repo, label):
    barrel, main = VALUE_USE[label]
    files = {"t.ts": T_QUIET, "o.ts": O_T, "barrel.ts": barrel, "main.ts": main}
    assert tsc_status(tmp_path, files, "main.ts") != 0
    graph = graph_of(make_repo(files), "ts")
    edges, reasons = answer_at(graph, "main.ts", 2)
    assert not {e for e in edges if e.endswith(".m")} and "type only" in reasons, (edges, reasons)


def test_a_type_only_namespace_is_read_through_a_barrel_for_a_type_and_is_no_value(tmp_path, make_repo):
    files = {
        "w.ts": "export class T { m() { console.log('t:T.m'); } }\nexport function f() {}\n",
        "b.ts": "import type * as N from './w';\nexport { N };\n",
        "main.ts": "import { N } from './b';\nexport function g(q: N.T) { q.m(); } // CALL\nexport function h() { N.f(); } // CALL\n",
    }
    graph = graph_of(make_repo({**files, "w.ts": "export class T { m() {} }\nexport function f() {}\n"}), "ts")
    assert answer_at(graph, "main.ts", 2)[0] == {"w:T.m"}
    edges, reasons = answer_at(graph, "main.ts", 3)
    assert not edges and "type only" in reasons, (edges, reasons)
    assert tsc_status(tmp_path, files, "main.ts") != 0  # `N.f()` is TS1361: an import type is no value


def test_a_constructor_injected_type_through_a_type_only_barrel_keeps_its_edge(tmp_path, make_repo):
    files = {
        "t.ts": T_RUN, "b.ts": "import type { T } from './t';\nexport { T };\n",
        "main.ts": "import type { T } from './b';\nexport class S { constructor(private t: T) {}\n  go() { this.t.m(); } } // CALL\n",
        "run.ts": "import { S } from './main';\nimport { T } from './t';\nnew S(new T()).go();\n",
    }
    assert bundle_prints(tmp_path, files, "run.ts") == ["t:T.m"] and tsc_status(tmp_path, files, "run.ts") == 0
    graph = graph_of(make_repo({**files, "t.ts": T_QUIET}), "ts")
    assert answer_at(graph, "main.ts", 3)[0] == {"t:T.m"}


# a tree whose root is ERROR (the grammar cannot recover) holds a valid file, and its imports are read as they were

MIN_TS = (
    "vi.mock('../api', async (orig) => {\n  const real = await orig<typeof import('../api')>()\n  return { ...real, getEarlier: vi.fn() }\n})\n"
    "import { getEarlier } from '../api'\nimport { NAME } from './NAME'\n"
    "describe('x', () => {\n  it('y', async () => {\n    const { rerender } = renderHook(({ live }) => NAME(true, live), { initialProps: { live: ['a'] as string[] | null } })\n  })\n})\n"
)


@pytest.mark.parametrize("name", ["useEarlierPage", "fetch"])
def test_an_import_in_a_file_whose_tree_is_an_error_root_binds_as_before(tmp_path, make_repo, name):
    source = MIN_TS.replace("NAME", name)
    files = {"api.ts": "export const getEarlier = 1;\n", f"lib/{name}.ts": f"export function {name}() {{}}\n", "lib/a.test.ts": source}
    if ESBUILD is not None:
        root = tool_root(tmp_path, "err", {"lib/a.test.ts": source})
        assert subprocess.run([ESBUILD, "lib/a.test.ts", "--log-level=silent", "--outfile=out/o.js"], cwd=root).returncode == 0  # valid TypeScript
    graph = graph_of(make_repo(files), "ts")
    assert any(f.endswith("a.test.ts") for f in graph.parse_errors), graph.parse_errors  # the grammar did lose the structure
    line = next(n for n, text in enumerate(source.splitlines(), 1) if f"{name}(true" in text)
    edges, reasons = answer_at(graph, "lib/a.test.ts", line)
    assert edges == {f"lib/{name}:{name}"}, (edges, reasons)
    assert not [u for u in graph.unresolved if u.file == "lib/a.test.ts" and "not defined anywhere" in u.reason and u.text == name], graph.unresolved


def test_an_import_under_an_error_node_is_not_called_misplaced(make_repo):
    files = {"x.ts": "export function go() {}\n", "main.ts": "function g() {\n  foo( ;\n  import { go } from './x';\n  go(); // CALL\n}\n"}
    edges, reasons = answer_at(graph_of(make_repo(files), "ts"), "main.ts", 4)
    assert "rejects it" not in reasons, (edges, reasons)


# a name whose import the language rejects is bound to nothing known where it is written

CJS_T = (
    "export function fetch() { console.log('REPO fetch'); }\nexport function setTimeout() { console.log('REPO setTimeout'); }\n"
    "export function go() { console.log('REPO go'); }\nexport function cwd() { console.log('REPO cwd'); }\n"
    "function dflt() { console.log('REPO default'); }\ndflt.cwd = cwd;\nexport default dflt;\nexport class B { b() { console.log('REPO B.b'); } }\n"
)
BUILTIN_NAMED = {  # label: (a .cjs file, what the tools print): a name a global also has is not the global once an import binds it
    "fetch": ("import { fetch } from './t.mjs';\nfetch(); // CALL\n", ["REPO", "fetch"]),
    "URL as a default": ("import URL from './t.mjs';\nURL(); // CALL\n", ["REPO", "default"]),
    "console as a namespace": ("import * as console from './t.mjs';\nconsole.go(); // CALL\n", ["REPO", "go"]),
    "process": ("import process from './t.mjs';\nprocess.cwd(); // CALL\n", ["REPO", "cwd"]),
    "setTimeout": ("import { setTimeout } from './t.mjs';\nsetTimeout(); // CALL\n", ["REPO", "setTimeout"]),
}


@pytest.mark.parametrize("label", sorted(BUILTIN_NAMED))
def test_a_cjs_import_of_a_name_that_a_global_has_is_unresolved_never_outside_the_repo(tmp_path, make_repo, label):
    """esbuild runs the repo's function (and Node rejects the file): the decided answer for a `.cjs` file is unresolved, so the global that the
    name spells never answers for it."""
    main, prints = BUILTIN_NAMED[label]
    files = {"main.cjs": main, "t.mjs": CJS_T}
    assert bundle_prints(tmp_path, files, "main.cjs") == prints
    graph = graph_of(make_repo({**files, "t.mjs": re.sub(r"console\.log\([^)]*\);", "", CJS_T)}), "js")  # no call of a builtin to count
    edges, reasons = answer_at(graph, "main.cjs", 2)
    assert not edges and "rejects it" in reasons, (edges, reasons)
    assert graph.external_calls == 0, graph.external_reasons


NESTED = {  # label: (the file's source, the call line): every tool refuses the file
    "a global's name": ("function g() {\n  import { fetch } from './t.mjs';\n  fetch(); // CALL\n}\n", 3),
    "a function outside": ("function go() {}\nfunction g() {\n  import { go } from './t.mjs';\n  go(); // CALL\n}\n", 4),
    "an import outside": ("import { go } from './u.mjs';\nfunction g() {\n  import { go } from './t.mjs';\n  go(); // CALL\n}\n", 4),
}


@pytest.mark.parametrize("ext", ["mjs", "cjs", "js"])
@pytest.mark.parametrize("label", sorted(NESTED))
def test_a_nested_import_is_bound_to_nothing_known_in_its_own_scope(tmp_path, make_repo, label, ext):
    source, line = NESTED[label]
    files = {f"main.{ext}": source, "t.mjs": "export function go() {}\nexport function fetch() {}\n", "u.mjs": "export function go() {}\n"}
    assert bundle_prints(tmp_path, files, f"main.{ext}") == "REFUSED"
    edges, reasons = answer_at(graph_of(make_repo(files), "js"), f"main.{ext}", line)
    assert not edges and "rejects it" in reasons, (edges, reasons)
    assert graph_of(make_repo(files), "js").external_calls == 0


def test_a_nested_import_leaves_the_outer_binding_of_its_name_to_the_code_outside(make_repo):
    files = {"main.mjs": "function go() {}\nfunction g() {\n  import { go } from './t.mjs';\n}\nfunction h() {\n  go(); // CALL\n}\n", "t.mjs": "export function go() {}\n"}
    assert answer_at(graph_of(make_repo(files), "js"), "main.mjs", 6)[0] == {"main:go"}


# JavaScript files that write a type-only import (Flow, or TypeScript through a loader) still find the class in an annotation

FLOW_T = "export class T { m() { console.log('t:T.m'); } }\nexport class B { b() { console.log('t:B.b'); } }\nexport function go() { console.log('REPO go'); }\n"
FLOW_MAIN = "// @flow\nimport type { T } from './t.mjs';\nimport { type B, go } from './t.mjs';\nexport function g(a: T, b: B) {\n a.m(); // CALL\n b.b(); // CALL\n go(); // CALL\n}\n"


def test_a_javascript_file_reads_the_class_of_a_type_only_import_in_an_annotation(tmp_path, make_repo):
    files = {"t.mjs": FLOW_T, "main.js": FLOW_MAIN, "run.js": "import { g } from './main.js';\nimport { T, B } from './t.mjs';\ng(new T(), new B());\n"}
    assert bundle_prints(tmp_path, files, "run.js", "--loader:.js=tsx") == ["t:T.m", "t:B.b", "REPO", "go"]
    graph = graph_of(make_repo({**files, "t.mjs": "export class T { m() {} }\nexport class B { b() {} }\nexport function go() {}\n"}), "js")
    assert [answer_at(graph, "main.js", n)[0] for n in (5, 6, 7)] == [{"t:T.m"}, {"t:B.b"}, {"t:go"}]


def test_a_javascript_type_only_name_is_no_value_and_a_value_of_the_same_name_is(tmp_path, make_repo):
    both = {"t.mjs": FLOW_T, "main.js": "import { type go, go } from './t.mjs';\ngo(); // CALL\n"}
    assert bundle_prints(tmp_path, both, "main.js", "--loader:.js=tsx") == ["REPO", "go"]
    assert answer_at(graph_of(make_repo({**both, "t.mjs": "export function go() {}\n"}), "js"), "main.js", 2)[0] == {"t:go"}


def test_a_javascript_type_only_name_alone_is_unresolved(make_repo):
    files = {"t.mjs": "export function go() {}\n", "main.js": "import { type go } from './t.mjs';\ngo(); // CALL\n"}
    edges, reasons = answer_at(graph_of(make_repo(files), "js"), "main.js", 2)
    assert not edges and "import type" in reasons


def test_a_type_only_import_beside_a_value_import_of_the_same_name_keeps_the_value(make_repo):
    """`import type { T }` and `import { T }` (TypeScript reports the duplicate): the name is also a value, so the old answer stands. The edge
    to the class is drawn only because no `type_only` mark is made for a name that some statement imports as a value."""
    files = {"t.ts": T_QUIET, "main.ts": "import type { T } from './t';\nimport { T } from './t';\nnew T().m(); // CALL\n"}
    assert "t:T.m" in answer_at(graph_of(make_repo(files), "ts"), "main.ts", 3)[0]


def test_a_type_only_import_of_a_name_the_file_declares_as_a_function_is_not_marked(make_repo):
    """The conflict of a type-only import and a function of the same name (TS2440): the function the file declares is what a call runs, and the
    old answer (a name bound two ways) stands, not the type-only reason."""
    files = {"x.ts": "export function go() {}\n", "main.ts": "import type { go } from './x';\nfunction go() {}\ngo(); // CALL\n"}
    edges, reasons = answer_at(graph_of(make_repo(files), "ts"), "main.ts", 3)
    assert "holds no value" not in reasons and "bound more than one way" in reasons, (edges, reasons)


# the reason of a prototype write names what the class declares

ACCESSOR_ROWS = {  # label: (the class, the wording that is true, whether Node runs f)
    "a getter": ("class C { constructor() { C.prototype.m = f; } get m() { return f; } }\n", "declared as a getter or setter of main:C", False),  # the write throws
    "a setter": ("class C { constructor() { C.prototype.m = f; } set m(v) {} }\n", "declared as a getter or setter of main:C", False),  # the setter takes it: m is no function
    "a getter and a setter": ("class C { static { C.prototype.m = f; } get m() { return f; } set m(v) {} }\n", "declared as a getter or setter of main:C", True),
    "a static method": ("class C { constructor() { C.prototype.m = f; } static m() {} }\n", "is not declared by main:C as an instance method", True),
}


@pytest.mark.parametrize("label", sorted(ACCESSOR_ROWS))
def test_a_prototype_write_beside_an_accessor_or_a_static_member_does_not_call_it_a_replaced_method(tmp_path, make_repo, label):
    cls, wording, runs = ACCESSOR_ROWS[label]
    source = "function f() { console.log('f ran'); }\n" + cls + "new C().m(); // CALL\n"
    node_or_skip(tmp_path)
    work = tool_root(tmp_path, "acc", {"main.js": source})
    run = subprocess.run([NODE, "--no-warnings", "main.js"], cwd=work, capture_output=True, text=True)
    assert ("f ran" in run.stdout) == runs, (run.stdout, run.stderr[-120:])
    reasons = answer_at(graph_of(make_repo({"main.js": source}), "js"), "main.js", 3)[1]
    assert wording in reasons and "replaces the declared method" not in reasons, reasons


def test_an_abstract_member_is_not_called_undeclared(make_repo):
    files = {"main.ts": "function f() {}\nabstract class A {\n  constructor() { A.prototype.m = f; }\n  abstract m(): void;\n}\nexport function g(a: A) { a.m(); } // CALL\n"}
    reasons = answer_at(graph_of(make_repo(files), "ts"), "main.ts", 6)[1]
    assert "is not declared by main:A as an instance method (it is static or abstract" in reasons and "is not declared as a method" not in reasons, reasons


# `import type { Request }` of an interface, then `new Request()`: TypeScript uses the global, so the answer is unresolved and the text says why

def test_a_type_only_name_that_a_global_also_has_runs_the_global_and_is_unresolved_here(tmp_path, make_repo):
    files = {"t.ts": "export interface Request { q: number }\n", "main.ts": "import type { Request } from './t';\nconsole.log(new Request('http://x/').url); // CALL\n"}
    assert bundle_prints(tmp_path, files, "main.ts") == ["http://x/"]
    graph = graph_of(make_repo(files), "ts")
    edges, reasons = answer_at(graph, "main.ts", 2)
    assert not edges and "holds no value at run time" in reasons, (edges, reasons)


def test_a_misplaced_import_equals_require_is_bound_to_nothing_known_too(make_repo):
    """`import fetch = require('./t')` in a function body is refused (TS1232): the name is not the global `fetch` either."""
    files = {"t.ts": "export function go() {}\n", "main.ts": "function g() {\n  import fetch = require('./t');\n  fetch(); // CALL\n}\n"}
    graph = graph_of(make_repo(files), "ts")
    edges, reasons = answer_at(graph, "main.ts", 3)
    assert not edges and "rejects it" in reasons and graph.external_calls == 0, (edges, reasons, graph.external_reasons)


def test_a_type_only_import_of_a_name_the_file_declares_as_a_var_is_not_marked(make_repo):
    """The same conflict with a `var` (TS2440): the name is bound two ways, as it has always been, and no type-only reason is given for it."""
    files = {"x.ts": "export function go() {}\n", "main.ts": "import type { go } from './x';\nvar go = () => {};\ngo(); // CALL\n"}
    edges, reasons = answer_at(graph_of(make_repo(files), "ts"), "main.ts", 3)
    assert "holds no value" not in reasons and "bound more than one way" in reasons, (edges, reasons)


# ---- review round 2: a name a type-only import binds in a `.cjs` file, a local type exported beside `export *`, a type mark beside a value,
# the reason of an annotation read as a type, and what the error guard does

CJS_ANN = {  # label: (the type-only import, the global's name, the method the call asks for): the tools run the repo's class (esbuild's tsx loader)
    "import type { URL }": ("import type { URL } from './t.mjs';\nimport { mk } from './t.mjs';\n", "URL", "toString"),
    "import { type URL }": ("import { type URL, mk } from './t.mjs';\n", "URL", "toString"),
    "import { type Map }": ("import { type Map, mk } from './t.mjs';\n", "Map", "get"),
}


@pytest.mark.parametrize("label", sorted(CJS_ANN))
def test_a_cjs_annotation_of_a_type_only_import_named_like_a_global_is_not_the_global(tmp_path, make_repo, label):
    """Node rejects the `import` and esbuild runs the repo's class, so the decided answer is unresolved: the annotation `a: URL` is no `URL`
    of the platform either, and nothing is counted outside the repo."""
    imp, name, method = CJS_ANN[label]
    t = f"export class {name} {{ {method}() {{ return 'REPO {method}'; }} }}\nexport const mk = () => new {name}();\n"
    body = f"function h(a: {name}) {{ return a.{method}('x'); }}"
    assert bundle_prints(tmp_path, {"main.cjs": imp + body + "\nconsole.log(h(mk()));\n", "t.mjs": t}, "main.cjs", "--loader:.cjs=tsx") == ["REPO", method]
    graph = graph_of(make_repo({"main.cjs": imp + body + " // CALL\nh(mk());\n", "t.mjs": t}), "js")
    edges, reasons = answer_at(graph, "main.cjs", imp.count("\n") + 1)
    assert not edges and "cannot resolve" in reasons, (edges, reasons)
    assert graph.external_calls == 0, graph.external_reasons


O_CLASS = "export class T { m() { console.log('o:T.m'); } x() {} }\n"


def barrel_files(barrel, main, **extra):
    return {"main.ts": main, "barrel.ts": barrel + "export * from './o';\n", "o.ts": O_CLASS, **extra}


TYPE_USE = "import { T } from './barrel';\nexport function g(a: T) { a.m(); } // CALL\ng({ m() { console.log('REPO literal'); } });\n"
NOT_O = (  # tsc checks that the barrel's T and o's T are two types: the assignment compiles only when they differ
    "import { T } from './barrel';\nimport { T as O } from './o';\n"
    "type Eq<A, B> = (<X>() => X extends A ? 1 : 2) extends (<X>() => X extends B ? 1 : 2) ? true : false;\nexport const no: Eq<T, O> = false;\n"
)
LOCAL_TYPES = {  # label: the barrel, which beside `export * from './o'` (a class T) exports a T of its own, so the star never supplies it
    "interface, export type { T }": "interface T { m(): void }\nexport type { T };\n",
    "type alias, export type { T }": "type T = { m(): void };\nexport type { T };\n",
    "interface, export { type T }": "interface T { m(): void }\nexport { type T };\n",
    "interface, export { T }": "interface T { m(): void }\nexport { T };\n",
    "export interface": "export interface T { m(): void }\n",
    "export type alias": "export type T = { m(): void };\n",
    "interface, renamed": "interface T0 { m(): void }\nexport type { T0 as T };\n",
    "declare class, export type { T }": "declare class T { m(): void }\nexport type { T };\n",
    "export declare class": "export declare class T { m(): void }\n",
}
CLASS_TYPES = {  # label: a class of the barrel's own, exported as a type or as a value: the type is the barrel's class, never o's
    "class, export { T }": "class T { m() { console.log('barrel:T.m'); } }\nexport { T };\n",
    "class, export type { T }": "class T { m() { console.log('barrel:T.m'); } }\nexport type { T };\n",
    "class, export { type T0 as T }": "class T0 { m() { console.log('barrel:T.m'); } }\nexport { type T0 as T };\n",
    "export class": "export class T { m() { console.log('barrel:T.m'); } }\n",
}


@pytest.mark.parametrize("label", sorted(LOCAL_TYPES) + sorted(CLASS_TYPES))
def test_a_type_the_module_exports_itself_stops_an_export_star_from_supplying_the_name(tmp_path, make_repo, label):
    """tsc: an explicit export beats `export *`, so `g(a: T)` is the barrel's `T`, and never o's class (the equality check compiles only so). An
    interface or an alias gives no edge (ripple does not follow them); a class of the barrel's own gives its own method."""
    local = label in LOCAL_TYPES
    files = barrel_files(LOCAL_TYPES[label] if local else CLASS_TYPES[label], TYPE_USE, **{"chk.ts": NOT_O})
    assert tsc_status(tmp_path, files, "main.ts", "chk.ts") == 0
    assert bundle_prints(tmp_path, files, "main.ts") == ["REPO", "literal"]
    edges, reasons = answer_at(graph_of(make_repo(files), "ts"), "main.ts", 2)
    assert edges == (set() if local else {"barrel:T0.m" if "T0" in CLASS_TYPES[label] else "barrel:T.m"}), (edges, reasons)


O_VALUE = "export class T { static s() { console.log('o:T.s'); } }\n"
STAR_VALUE_USE = "import { T } from './barrel';\nT.s(); // CALL\n"
NS_S = "namespace T { export function s() { console.log('barrel:T.s'); } }\n"
LOCAL_VALUES = {  # label: an enum or a namespace of the barrel's own beside `export *`: the barrel's T runs, never o's
    "export namespace": "export " + NS_S,
    "export enum merged with a namespace": "export enum T { A }\nexport " + NS_S,
    "enum and namespace, export { T }": "enum T { A }\n" + NS_S + "export { T };\n",
}


@pytest.mark.parametrize("label", sorted(LOCAL_VALUES))
def test_an_enum_or_a_namespace_the_module_exports_stops_an_export_star_from_supplying_the_name(tmp_path, make_repo, label):
    files = barrel_files(LOCAL_VALUES[label], STAR_VALUE_USE)
    files["o.ts"] = O_VALUE
    assert tsc_status(tmp_path, files, "main.ts") == 0
    assert bundle_prints(tmp_path, files, "main.ts") == ["barrel:T.s"]
    edges, reasons = answer_at(graph_of(make_repo(files), "ts"), "main.ts", 2)
    assert not any(edge.startswith("o:") for edge in edges), (edges, reasons)


TYPE_AND_VALUE = {  # label: (b.ts, the callee ripple draws): a type mark beside a value of the same name. tsc rejects each of these (TS2323, TS2300), so
    # esbuild's run is the tool: it erases the type statement and runs the value
    "function after export type from": ("export type { I } from './i';\nexport function I() { console.log('REPO I'); }\n", "b:I"),
    "function before export type from": ("export function I() { console.log('REPO I'); }\nexport type { I } from './i';\n", "b:I"),
    "export from after export type from": ("export type { I } from './i';\nexport { I } from './v';\n", "v:I"),
    "export type from after export from": ("export { I } from './v';\nexport type { I } from './i';\n", "v:I"),
    "export type of a local after export from": ("import type { I as II } from './i';\nexport { I } from './v';\nexport type { II as I };\n", "v:I"),
    "export type of a local before export from": ("import type { I as II } from './i';\nexport type { II as I };\nexport { I } from './v';\n", "v:I"),
}


@pytest.mark.parametrize("label", sorted(TYPE_AND_VALUE))
def test_a_name_exported_as_a_type_and_as_a_value_is_the_value(tmp_path, make_repo, label):
    b, callee = TYPE_AND_VALUE[label]
    files = {
        "i.ts": "export interface I { m(): void }\n",
        "v.ts": "export function I() { console.log('REPO I'); }\n",
        "b.ts": b,
        "main.ts": "import { I } from './b';\nI(); // CALL\n",
    }
    assert bundle_prints(tmp_path, files, "main.ts") == ["REPO", "I"]
    edges, reasons = answer_at(graph_of(make_repo(files), "ts"), "main.ts", 2)
    assert edges == {callee} and "type only" not in reasons, (edges, reasons)


OTHER = "function other() { console.log('REPO other'); }\nfunction type() { console.log('REPO type'); }\n"
U = "export function type() { console.log('REPO type'); }\nexport function other() { console.log('REPO other'); }\n"
TYPE_NAMED = {  # label: (extension, b, main's import, the calls main makes and what each runs): `type` is a name like another here, the program is valid
    "{ type, other }": ("js", OTHER + "export { type, other };\n", "{ type, other }", [("type", "b:type"), ("other", "b:other")]),
    "{ other, type }": ("js", OTHER + "export { other, type };\n", "{ type, other }", [("type", "b:type"), ("other", "b:other")]),
    "{ type, other } in TypeScript": ("ts", OTHER + "export { type, other };\n", "{ type, other }", [("type", "b:type"), ("other", "b:other")]),
    "{ type, other } from": ("js", "export { type, other } from './u';\n", "{ type, other }", [("type", "u:type"), ("other", "u:other")]),
    "{ type }": ("js", OTHER + "export { type };\n", "{ type }", [("type", "b:type")]),
    "{ type as go }": ("js", OTHER + "export { type as go };\n", "{ go }", [("go", "b:type")]),
    "{ type as default }": ("js", OTHER + "export { type as default };\n", "go", [("go", "b:type")]),
    "{ type, type as go }": ("js", OTHER + "export { type, type as go };\n", "{ type, go }", [("type", "b:type"), ("go", "b:type")]),
    "{ type as go, other }": ("js", OTHER + "export { type as go, other };\n", "{ go, other }", [("go", "b:type"), ("other", "b:other")]),
}


@pytest.mark.parametrize("label", sorted(TYPE_NAMED))
def test_a_variable_named_type_in_an_export_list_is_a_name_and_marks_nothing_beside_it(tmp_path, make_repo, label):
    ext, b, imp, calls = TYPE_NAMED[label]
    entry = f"main.{ext}"
    main = f"import {imp} from './b';\n" + "".join(f"{name}(); // CALL\n" for name, _ in calls)
    files = {f"b.{ext}": b, entry: main, "u.js": U}
    if ext == "ts":
        assert tsc_status(tmp_path, files, entry) == 0
    printed = bundle_prints(tmp_path, files, entry)
    assert printed == [w for _, callee in calls for w in ("REPO", callee.split(":")[1])], printed
    graph = graph_of(make_repo(files), ext)
    for line, (name, callee) in enumerate(calls, 2):
        edges, reasons = answer_at(graph, entry, line)
        assert edges == {callee} and "type only" not in reasons and "not exported" not in reasons, (name, edges, reasons)


def test_a_specifier_marked_type_in_a_clean_list_is_still_a_type(make_repo):
    """The reading above is for a damaged specifier only: `export { type T }` in a list the grammar reads well stays a type export."""
    files = {
        "t.ts": "export function T() {}\n",
        "b.ts": "import { T } from './t';\nexport { type T, T as V };\n",
        "main.ts": "import { T, V } from './b';\nT(); // CALL\nV(); // CALL\n",
    }
    graph = graph_of(make_repo(files), "ts")
    assert not answer_at(graph, "main.ts", 2)[0] and "type only" in answer_at(graph, "main.ts", 2)[1]
    assert answer_at(graph, "main.ts", 3)[0] == {"t:T"}


def test_a_type_only_export_is_the_reason_given_where_nothing_else_is_exported_under_the_name(make_repo):
    files = {
        "i.ts": "export interface I { m(): void }\n",
        "b.ts": "export type { I } from './i';\n",
        "main.ts": "import { I } from './b';\nI(); // CALL\n",
    }
    edges, reasons = answer_at(graph_of(make_repo(files), "ts"), "main.ts", 2)
    assert not edges and "exported by b as a type only" in reasons, (edges, reasons)


# the reason of an annotation is read in the position of a type, as the answer is

def test_an_annotation_of_a_type_re_exported_from_a_package_says_it_is_from_outside_the_repo(make_repo):
    files = {
        "b.ts": "import type { Stats } from 'fs';\nexport { Stats };\n",
        "main.ts": "import { Stats } from './b';\nexport function g(a: Stats) { a.isFile(); } // CALL\n",
    }
    edges, reasons = answer_at(graph_of(make_repo(files), "ts"), "main.ts", 2)
    assert not edges and "from outside the repo that ripple cannot prove is a class" in reasons, (edges, reasons)


def test_an_annotation_that_two_stars_disagree_on_is_not_called_a_non_class(make_repo):
    files = {
        "t.ts": "export class T { m() {} }\n",
        "o.ts": "export class T { m() {} }\n",
        "b1.ts": "export type { T } from './t';\n",
        "b.ts": "export * from './b1';\nexport * from './o';\n",
        "main.ts": "import { T } from './b';\nexport function g(a: T) { a.m(); } // CALL\n",
    }
    edges, reasons = answer_at(graph_of(make_repo(files), "ts"), "main.ts", 2)
    assert not edges and "not a class" not in reasons and "cannot resolve" in reasons, (edges, reasons)


# what the error guard does: the import is read as written where a node around it holds a syntax error, and an error in its own statement decides nothing

BROKEN_CJS = {  # label: the entry: no tool runs it (esbuild stops on each), and Node rejects `import` in a `.cjs` file anyway
    "import { go = }": "import { go = } from './t.mjs';\ngo(); // CALL\n",
    "import go with ;": "import go from './t.mjs' with ;\ngo(); // CALL\n",
}


@pytest.mark.parametrize("label", sorted(BROKEN_CJS))
def test_a_broken_import_statement_in_a_cjs_file_is_unresolved_like_any_import_there(tmp_path, make_repo, label):
    files = {"main.cjs": BROKEN_CJS[label], "t.mjs": "export function go() {}\nexport default go;\n"}
    assert bundle_prints(tmp_path, files, "main.cjs", "--loader:.cjs=tsx") == "REFUSED"
    graph = graph_of(make_repo(files), "js")
    assert graph.parse_errors
    edges, reasons = answer_at(graph, "main.cjs", 2)
    assert not edges and "rejects it" in reasons, (edges, reasons)


NESTED_BROKEN = {  # label: (the entry, the call line, whether the import is read as written)
    "error after the import, in the same function": ("function g() {\n  import { go } from './t';\n  go(); // CALL\n  const x = = 3;\n}\n", 3, True),
    "error before the import, in the same function": ("function g() {\n  const x = = 3;\n  import { go } from './t';\n  go(); // CALL\n}\n", 4, True),
    "error after the function": ("function g() {\n  import { go } from './t';\n  go(); // CALL\n}\nconst x = = 3;\n", 3, False),
    "error before the function": ("const x = = 3;\nfunction g() {\n  import { go } from './t';\n  go(); // CALL\n}\n", 4, False),
}


@pytest.mark.parametrize("label", sorted(NESTED_BROKEN))
def test_the_guard_reads_a_nested_import_as_written_where_the_function_around_it_holds_an_error(tmp_path, make_repo, label):
    """What the README says, exactly: any node around the import that holds a syntax error anywhere inside it, before or after the import. An error
    beside the function (after or before it) does not. No tool runs any of these files (esbuild stops on each).

    KNOWN-WRONG for the two `True` rows: the file is not run by anything and the import is where every tool refuses it, so the edge is a guess; it is
    kept on purpose, so that a valid file the grammar damages keeps its edges (the delphi tests with `orig<typeof import('./x')>()` are such files)."""
    source, line, read = NESTED_BROKEN[label]
    files = {"main.ts": source, "t.ts": "export function go() {}\n"}
    assert bundle_prints(tmp_path, files, "main.ts") == "REFUSED"
    graph = graph_of(make_repo(files), "ts")
    assert graph.parse_errors
    edges, reasons = answer_at(graph, "main.ts", line)
    if read:
        assert edges == {"t:go"}, (edges, reasons)
    else:
        assert not edges and "rejects it" in reasons, (edges, reasons)
