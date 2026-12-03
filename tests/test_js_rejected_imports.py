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
    assert "'m' is not declared as a method of main:C" in reasons and "the constructor at main.js:3" in reasons and "is not a method or" not in reasons, reasons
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

