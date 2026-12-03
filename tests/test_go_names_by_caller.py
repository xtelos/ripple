"""What a package-level name of another directory is, asked of the caller's build (ripple/go_indexer.py, Resolver.kinds, type_view,
package_name).

Go compiles a package into a build with its _test.go files only for its own test binary (and its external test package's), and
into a test binary that links a package d's tests import, built against d WITH its test files. So the name of a function, a
variable or a type of d that a library file of another directory writes is read against the library files of d alone, unless
d's tests may link that directory. PRs #49 and #51 taught the front end that for the names a test file of d declares ALONE. These
tests are the names a library file of d and a test file of d BOTH declare: a function beside a variable of one name, a type
declared in a library file and again in a test file.

    d/f_linux.go          func F() string          (the one every other directory sees)
    d/f_windows_test.go   var F = "..."            (in d's own test binary on windows, and in no other build)

A caller that cannot see the test file (a library file or a test of another directory) gets the library declaration. A caller that
may see it (d's external test package, a library file d's tests link) keeps the answer for a name with two meanings: unresolved,
as before. Every answer was first settled by `go build`, `go vet` and `go run` on the same sources; the tests repeat the runs
whenever a Go toolchain is on PATH.

Also here: a generic call or a conversion written through a package whose directory has a file ripple cannot read, or a name that
means two things, is recorded (it used to leave no record), and canonical() (the type text interface satisfaction compares) reads
a type through the test files the file that writes it has.

These need tree-sitter-go (pip install 'ripple-code[go]') and are skipped without it.
"""

import importlib.util
import os
import shutil
import subprocess
import textwrap

import pytest
from test_go_test_funcs import GOMOD, NOT_BUILT, answers, write

from ripple.indexer import build_graph
from ripple.profile import GO

HAS_GO = importlib.util.find_spec("tree_sitter_go") is not None and importlib.util.find_spec("tree_sitter") is not None
pytestmark = pytest.mark.skipif(not HAS_GO, reason="Go support is not installed (pip install 'ripple-code[go]')")

_CACHE = {}


@pytest.fixture(scope="module", autouse=True)
def shared_build_cache(tmp_path_factory):
    """One GOCACHE and GOPATH for the file: a fresh cache for every `go` run compiles the standard library again each time."""
    _CACHE["dir"] = tmp_path_factory.mktemp("gocache")


def go(*args: str, root, goos: str | None = None, cwd=None, tags: str = "", workspace=None):
    exe = shutil.which("go")
    if exe is None:
        pytest.skip("the go toolchain is not on PATH")
    env = {"PATH": os.environ["PATH"], "HOME": str(_CACHE["dir"]), "GOCACHE": str(_CACHE["dir"] / "cache"), "GOPATH": str(_CACHE["dir"] / "path"), "GOPROXY": "off", "GOENV": "off", "GOFLAGS": "", "GOWORK": "off", "CGO_ENABLED": "0"}
    if goos:
        env["GOOS"] = goos
    if workspace is not None:
        env["GOWORK"] = str(workspace)
    if tags:
        args = (args[0], "-tags", tags, *args[1:])
    return subprocess.run([exe, *args], cwd=cwd or root, env=env, capture_output=True, text=True)


def printed(root, *args: str, cwd=None, tags: str = "") -> str:
    ran = go("test", "-count=1", "-v", *args, root=root, cwd=cwd, tags=tags)
    return ran.stdout + ran.stderr


CONFLICT = "more than once with different meanings"
UNREAD = "could not read all of"

D_LIB = """
    package d

    type Base struct{}

    func (Base) M() string { return "Base.M" }

    type R struct{}

    func (R) N() string { return "R.N" }

    type V struct{ R }
    """

#        name: d's files, the statement every caller writes, whether the import is a dot import, the edges a caller that cannot see d's test file has
CASES = {
    "function beside a variable": {
        "d": {"d/f_linux.go": 'package d\n\nfunc F() string { return "F linux" }\n', "d/f_windows_test.go": 'package d\n\nvar F = "F windows test"\n'},
        "body": "_ = d.F()",
        "edges": ["F"],
    },
    "function beside a type": {
        "d": {"d/f_linux.go": 'package d\n\nfunc F() string { return "F linux" }\n', "d/f_windows_test.go": "package d\n\ntype F struct{}\n"},
        "body": "_ = d.F()",
        "edges": ["F"],
    },
    "function beside a variable, a method of its result": {
        "d": {"d/f_linux.go": "package d\n\nfunc F() R { return R{} }\n", "d/f_windows_test.go": "package d\n\nvar F = 1\n"},
        "body": "_ = d.F().N()",
        "edges": ["F", "R.N"],
    },
    "generic function beside a variable, one argument": {
        "d": {"d/g_linux.go": 'package d\n\nfunc G[A any](a A) string { return "G linux" }\n', "d/g_windows_test.go": "package d\n\nvar G = 1\n"},
        "body": "_ = d.G[int](1)",
        "edges": ["G"],
    },
    "generic function beside a type, two type arguments": {
        "d": {"d/g_linux.go": 'package d\n\nfunc G[A, B any](a A) string { return "G linux" }\n', "d/g_windows_test.go": "package d\n\ntype G[A, B any] struct{}\n"},
        "body": "_ = d.G[int, string](1)",
        "edges": ["G"],
    },
    "generic function beside a variable, two arguments": {
        "d": {"d/g_linux.go": 'package d\n\nfunc G[A any](a A, b int) string { return "G linux" }\n', "d/g_windows_test.go": "package d\n\nvar G = 1\n"},
        "body": "_ = d.G[int](1, 2)",
        "edges": ["G"],
    },
    "dot import, function beside a variable": {
        "d": {"d/f_linux.go": 'package d\n\nfunc F() string { return "F linux" }\n', "d/f_windows_test.go": 'package d\n\nvar F = "F windows test"\n'},
        "body": "_ = F()",
        "dot": True,
        "edges": ["F"],
    },
    "dot import, generic function beside a variable": {
        "d": {"d/g_linux.go": 'package d\n\nfunc G[A any](a A) string { return "G linux" }\n', "d/g_windows_test.go": "package d\n\nvar G = 1\n"},
        "body": "_ = G[int](1)",
        "dot": True,
        "edges": ["G"],
    },
    "type beside a type": {
        "d": {"d/t_linux.go": "package d\n\ntype T struct{ R }\n", "d/t_windows_test.go": "package d\n\ntype T struct{ Base }\n"},
        "body": "_ = d.T{}.N()",
        "edges": ["R.N"],
    },
    "type beside a type, a variable of it": {
        "d": {"d/t_linux.go": "package d\n\ntype T struct{ R }\n", "d/t_windows_test.go": "package d\n\ntype T struct{ Base }\n"},
        "body": "var x d.T\n\t_ = x.N()",
        "edges": ["R.N"],
    },
    "type beside a type, a conversion": {
        "d": {"d/t_linux.go": "package d\n\ntype T struct{ R }\n", "d/t_windows_test.go": "package d\n\ntype T struct{ Base }\n"},
        "body": "_ = d.T(d.V{}).N()",
        "edges": ["R.N"],
    },
    "type beside a type, a method declared on it": {
        "d": {"d/t_linux.go": "package d\n\ntype T struct{ R }\n", "d/t_windows_test.go": "package d\n\ntype T struct{ R }\n", "d/m.go": 'package d\n\nfunc (T) N() string { return "T.N" }\n'},
        "body": "_ = d.T{}.N()",
        "edges": ["T.N"],
        "twins": False,  # the method is declared in every build, whichever T it is: the twins have it too
    },
    "variable beside a function, a method of its type": {
        "d": {
            "d/v_linux.go": 'package d\n\ntype W struct{}\n\nfunc (W) K() string { return "W.K" }\n\nvar Vw W\n',
            "d/v_windows_test.go": "package d\n\nfunc Vw() {}\n",
        },
        "body": "_ = d.Vw.K()",
        "edges": ["W.K"],
    },
    "dot import, type beside a type, a conversion": {
        "d": {"d/t_linux.go": "package d\n\ntype T struct{ R }\n", "d/t_windows_test.go": "package d\n\ntype T struct{ Base }\n"},
        "body": "_ = T(V{}).N()",
        "dot": True,
        "edges": ["R.N"],
    },
    "dot import, type beside a type": {
        "d": {"d/t_linux.go": "package d\n\ntype T struct{ R }\n", "d/t_windows_test.go": "package d\n\ntype T struct{ Base }\n"},
        "body": "_ = T{}.N()",
        "dot": True,
        "edges": ["R.N"],
    },
}
IDS = list(CASES)
TWINNED = [c for c in IDS if CASES[c].get("twins", True)]

LIB_AND_TEST = {"Lib": "lib", "TestE": "test"}


def layout(root, case: str, first: str = "Lib", library: bool = True, test: bool = True, ext: bool = False, linked: bool = False, linked_e: bool = False):
    """d (D_LIB and the case's files), e with a library file and a test file that both write the case's statement (`first`: which of
    the two files sorts first, so which caller is resolved first), and the callers that MAY see d's test file: `ext` d's external
    test package, `linked` a library file of x that d's external test imports, `linked_e` the library file of e itself (the
    external test of d imports e, so e's library file is built against d with its test file and e's test file is not)."""
    spec = CASES[case]
    dot = spec.get("dot", False)
    imp, quoted = ('import . "m/d"', '. "m/d"') if dot else ('import "m/d"', '"m/d"')
    files = {"go.mod": GOMOD, "d/d.go": textwrap.dedent(D_LIB), **spec["d"]}
    lib_name, test_name = ("a_lib.go", "z_t_test.go") if first == "Lib" else ("z_lib.go", "a_t_test.go")
    if library:
        files[f"e/{lib_name}"] = f"package e\n\n{imp}\n\nfunc Lib() {{\n\t{spec['body']}\n}}\n"
    if test:
        files[f"e/{test_name}"] = f'package e\n\nimport (\n\t"testing"\n\n\t{quoted}\n)\n\nfunc TestE(t *testing.T) {{\n\t{spec["body"]}\n}}\n'
    if ext:
        files["d/ext_test.go"] = f'package d_test\n\nimport (\n\t"testing"\n\n\t{quoted}\n)\n\nfunc TestExt(t *testing.T) {{\n\t{spec["body"]}\n}}\n'
    if linked:
        files["x/x.go"] = f"package x\n\n{imp}\n\nfunc Linked() {{\n\t{spec['body']}\n}}\n"
        files["d/use_x_test.go"] = 'package d_test\n\nimport (\n\t"testing"\n\n\t"m/x"\n)\n\nfunc TestUseX(t *testing.T) { x.Linked() }\n'
    if linked_e:
        files["d/use_e_test.go"] = 'package d_test\n\nimport (\n\t"testing"\n\n\t"m/e"\n)\n\nfunc TestUseE(t *testing.T) { e.Lib() }\n'
    return write(root, files)


def edges_of(graph, caller: str) -> list[str]:
    return answers(graph, caller)[caller][0]


def records(graph, caller: str) -> list[str]:
    return [u.reason for u in graph.unresolved if u.caller.rpartition(":")[2] == caller]


# ---- a caller that cannot see d's test file has the library declaration ----------------------------------------------------------


@pytest.mark.parametrize("first", ["Lib", "TestE"], ids=["library caller first", "test caller first"])
@pytest.mark.parametrize("case", IDS, ids=IDS)
def test_a_library_file_and_a_test_of_another_directory_get_the_library_declaration_of_a_name_d_s_test_file_declares_too(tmp_path, case, first):
    graph = build_graph(layout(tmp_path, case, first), GO)
    for caller in ("Lib", "TestE"):
        assert answers(graph, caller)[caller] == (CASES[case]["edges"], []), (caller, records(graph, caller))
        assert not records(graph, caller), caller


@pytest.mark.parametrize("case", IDS, ids=IDS)
def test_the_two_orders_of_asking_the_callers_give_one_answer(tmp_path, case):
    first = build_graph(layout(tmp_path / "lib", case, "Lib"), GO)
    last = build_graph(layout(tmp_path / "test", case, "TestE"), GO)
    for caller in ("Lib", "TestE"):
        assert answers(first, caller) == answers(last, caller), caller
        assert records(first, caller) == records(last, caller), caller


@pytest.mark.parametrize("case", IDS, ids=IDS)
def test_go_builds_the_library_declaration_for_a_library_file_and_a_test_of_another_directory(tmp_path, case):
    built = go("build", "./e", root=layout(tmp_path / "lib", case, test=False))
    assert built.returncode == 0, built.stderr
    vetted = go("vet", "./e", root=layout(tmp_path / "test", case, library=False))
    assert vetted.returncode == 0, vetted.stderr
    # d itself is a program: its test file is its own and nobody else's
    assert go("vet", "./d", root=layout(tmp_path / "d", case, library=False, test=False)).returncode == 0


# ---- the negative twin: a caller that may see the test file keeps the answer for a name with two meanings -----------------------


@pytest.mark.parametrize("twin", ["ext", "linked"], ids=["d's external test package", "a library file d's tests link"])
@pytest.mark.parametrize("case", TWINNED, ids=TWINNED)
def test_a_caller_that_may_see_d_s_test_file_gets_no_edge_through_a_name_with_two_meanings(tmp_path, case, twin):
    graph = build_graph(layout(tmp_path, case, library=False, test=False, **{twin: True}), GO)
    caller = "TestExt" if twin == "ext" else "Linked"
    assert edges_of(graph, caller) == [], answers(graph, caller)
    said = records(graph, caller)
    assert said and not any(NOT_BUILT in reason for reason in said), said


@pytest.mark.parametrize("case", TWINNED, ids=TWINNED)
def test_every_caller_in_one_graph_keeps_its_own_answer_whichever_package_is_resolved_first(tmp_path, case):
    # m/d_test sorts before m/e before m/x: the external test of d is resolved first, the library caller of x last
    graph = build_graph(layout(tmp_path, case, ext=True, linked=True), GO)
    for caller in ("Lib", "TestE"):
        assert answers(graph, caller)[caller] == (CASES[case]["edges"], []), caller
    for caller in ("TestExt", "Linked"):
        assert edges_of(graph, caller) == [] and records(graph, caller), caller


@pytest.mark.parametrize("first", ["Lib", "TestE"], ids=["library file first", "test file first"])
@pytest.mark.parametrize("case", ["function beside a variable, a method of its result", "type beside a type", "generic function beside a variable, one argument"])
def test_a_library_file_d_s_tests_link_and_a_test_of_the_same_package_do_not_share_an_answer(tmp_path, case, first):
    # e's library file is in d's test binary (d's external test imports e) and e's test file is not: two files of ONE package, two views of d
    graph = build_graph(layout(tmp_path, case, first, linked_e=True), GO)
    assert edges_of(graph, "Lib") == [] and records(graph, "Lib"), answers(graph, "Lib")
    assert answers(graph, "TestE")["TestE"] == (CASES[case]["edges"], []), answers(graph, "TestE")


@pytest.mark.parametrize("case", IDS, ids=IDS)
def test_go_builds_the_callers_that_may_see_d_s_test_file_on_the_platform_that_has_it(tmp_path, case):
    # the external test of d and a library file d's tests link are in d's test binary: `go vet ./d` compiles them on linux
    root = layout(tmp_path, case, library=False, test=False, ext=True, linked=True)
    assert go("vet", "./d", root=root).returncode == 0


# ---- silence: a generic call or a conversion through a name ripple cannot place has a record ---------------------------------------

BAD = "package d\n\nfunc ( {\n"

#           route: (what a caller writes, what Go calls it)
ROUTES = {
    "generic function, one argument": "_ = d.X[int](1)",
    "generic function, two type arguments": "_ = d.X[int, string](1)",
    "generic function, two arguments": "_ = d.X[int](1, 2)",
    "generic type conversion": "_ = d.X[int](d.X[int]{})",
    "pointer conversion": "_ = (*d.X)(nil)",
    "plain call": "_ = d.X(1)",
}
DECLARATIONS = {
    "a function only d's test file declares": {"d/x_test.go": "package d\n\nfunc X[A any](a A, b ...int) string { return \"X\" }\n"},
    "a function in a platform file": {"d/x_linux.go": "package d\n\nfunc X[A any](a A, b ...int) string { return \"X\" }\n"},
}


def silent_layout(root, declaration: str, route: str, caller: str, bad: str = BAD):
    files = {"go.mod": GOMOD, "d/d.go": "package d\n", "d/bad.go": bad, **DECLARATIONS[declaration]}
    body = ROUTES[route]
    files["e/e.go" if caller == "lib" else "e/e_test.go"] = (
        f'package e\n\nimport "m/d"\n\nfunc Caller() {{\n\t{body}\n}}\n'
        if caller == "lib"
        else f'package e\n\nimport (\n\t"testing"\n\n\t"m/d"\n)\n\nfunc Caller(t *testing.T) {{\n\t{body}\n}}\n'
    )
    return write(root, files)


@pytest.mark.parametrize("caller", ["lib", "test"])
@pytest.mark.parametrize("route", [r for r in ROUTES if r != "plain call"], ids=[r for r in ROUTES if r != "plain call"])
@pytest.mark.parametrize("declaration", DECLARATIONS, ids=list(DECLARATIONS))
def test_a_generic_call_or_conversion_through_a_package_with_an_unreadable_file_is_recorded_for_that_reason(tmp_path, declaration, route, caller):
    graph = build_graph(silent_layout(tmp_path, declaration, route, caller), GO)
    said = records(graph, "Caller")
    assert said, "the call has no record"
    assert all(UNREAD in reason and NOT_BUILT not in reason for reason in said), said
    assert edges_of(graph, "Caller") == []


@pytest.mark.parametrize("declaration", DECLARATIONS, ids=list(DECLARATIONS))
def test_the_file_ripple_cannot_read_may_declare_the_name_and_go_then_builds_the_library_caller(tmp_path, declaration):
    # the reason is true: with the damaged file replaced by one that declares X, `go build ./e` compiles the call
    root = silent_layout(tmp_path, declaration, "generic function, one argument", "lib", bad="package d\n\nfunc X[A any](a A) string { return \"X in the file ripple cannot read\" }\n")
    for path in list(root.glob("d/x_*.go")):
        path.unlink()
    assert go("build", "./e", root=root).returncode == 0


@pytest.mark.parametrize("caller", ["TestExt", "Linked"])
@pytest.mark.parametrize("route", ["generic function, one argument", "generic function, two type arguments", "generic type conversion", "pointer conversion"])
@pytest.mark.parametrize("state", ["function beside a variable", "function beside a type"])
def test_a_generic_or_pointer_route_through_a_name_with_two_meanings_is_recorded_for_that_reason(tmp_path, state, route, caller):
    name = "N"
    two = {
        "function beside a variable": {"d/n_linux.go": 'package d\n\nfunc N[A any](a A) string { return "N linux" }\n', "d/n_windows_test.go": "package d\n\nvar N = 1\n"},
        "function beside a type": {"d/n_linux.go": 'package d\n\nfunc N[A any](a A) string { return "N linux" }\n', "d/n_windows_test.go": "package d\n\ntype N[A any] struct{}\n"},
    }[state]
    body = ROUTES[route].replace("d.X", f"d.{name}")
    files = {"go.mod": GOMOD, "d/d.go": "package d\n", **two}
    if caller == "TestExt":
        files["d/ext_test.go"] = f'package d_test\n\nimport (\n\t"testing"\n\n\t"m/d"\n)\n\nfunc TestExt(t *testing.T) {{\n\t{body}\n}}\n'
    else:
        files["x/x.go"] = f'package x\n\nimport "m/d"\n\nfunc Linked() {{\n\t{body}\n}}\n'
        files["d/use_x_test.go"] = 'package d_test\n\nimport (\n\t"testing"\n\n\t"m/x"\n)\n\nfunc TestUseX(t *testing.T) { x.Linked() }\n'
    graph = build_graph(write(tmp_path, files), GO)
    said = records(graph, caller)
    assert said and all(CONFLICT in reason for reason in said), (state, route, said)
    assert edges_of(graph, caller) == []


def test_a_dot_import_of_a_name_with_two_meanings_says_so_and_not_that_it_is_indexed(tmp_path):
    # `G[int](1)` and `G[int](1, 2)`: a generic call, which the grammar reads as a conversion or as an index expression
    files = {
        "go.mod": GOMOD,
        "d/d.go": "package d\n",
        "d/g_linux.go": "package d\n\nfunc G[A any](a A, b ...int) string { return \"\" }\n",
        "d/g_windows_test.go": "package d\n\nvar G = 1\n",
        "d/ext_test.go": 'package d_test\n\nimport (\n\t"testing"\n\n\t. "m/d"\n)\n\nfunc TestExt(t *testing.T) {\n\t_ = G[int](1)\n\t_ = G[int](1, 2)\n}\n',
    }
    graph = build_graph(write(tmp_path, files), GO)
    said = records(graph, "TestExt")
    assert len(said) == 2 and all(CONFLICT in reason for reason in said), said


# ---- canonical(): a type text the signatures of an interface and of its implementer are compared by ------------------------------
#
# canonical() read `d.T` without asking whether the file that writes it has d's test files. A type only d's test file declares is
# in the build of a file d's test binary links and in no other, and two files that write it are compared as one type. f declares
# an interface method taking d.T and calls it; g declares a method taking d.T. The external test of d imports f (and g or not).
# Where g is not in a test binary of d, g builds in no program at all (`undefined: d.T`), and the edge to g.X.M was drawn anyway.

CANONICAL_BASE = {
    "go.mod": GOMOD,
    "d/d.go": "package d\n",
    "d/t_test.go": "package d\n\ntype T struct{}\n",
    "f/f.go": 'package f\n\nimport "m/d"\n\ntype I interface{ M(d.T) }\n\nfunc Call(i I) {\n\tif i != nil {\n\t\ti.M(d.T{})\n\t}\n}\n',
    "g/g.go": 'package g\n\nimport "m/d"\n\ntype X struct{}\n\nfunc (X) M(d.T) { println("X.M ran") }\n',
}
D_TESTS_LINK_G = {"d/ext_test.go": 'package d_test\n\nimport (\n\t"testing"\n\n\t"m/f"\n\t"m/g"\n)\n\nfunc TestExt(t *testing.T) { f.Call(g.X{}) }\n'}
D_TESTS_LINK_F_ONLY = {
    "d/ext_test.go": 'package d_test\n\nimport (\n\t"testing"\n\n\t"m/f"\n)\n\nfunc TestExt(t *testing.T) { f.Call(nil) }\n',
    "cmd/main.go": 'package main\n\nimport (\n\t"m/f"\n\t"m/g"\n)\n\nfunc main() { f.Call(g.X{}) }\n',
}


def implements(graph) -> list[tuple[str, str]]:
    return sorted((e.caller.removeprefix("m/"), e.callee.removeprefix("m/")) for e in graph.edges if e.kind == "implements")


def test_a_signature_naming_a_type_only_d_s_tests_declare_is_no_edge_to_a_package_no_test_binary_of_d_links(tmp_path):
    root = write(tmp_path, {**CANONICAL_BASE, **D_TESTS_LINK_F_ONLY})
    assert implements(build_graph(root, GO)) == []
    assert go("vet", "./d", root=root).returncode == 0, "d's test binary builds f"
    built = go("build", "-o", "/dev/null", "./cmd", root=root)
    assert built.returncode != 0 and "undefined: d.T" in built.stderr, "no program has g and the call together: " + built.stderr


def test_a_signature_naming_a_type_only_d_s_tests_declare_keeps_the_edge_to_a_package_d_s_tests_link(tmp_path):
    root = write(tmp_path, {**CANONICAL_BASE, **D_TESTS_LINK_G})
    assert implements(build_graph(root, GO)) == [("f:Call", "g:X.M")]
    assert "X.M ran" in printed(root, "./d")


TWICE = {
    "d/t.go": "package d\n\ntype T struct{}\n",
    "d/t_windows_test.go": "package d\n\ntype T struct{ x int }\n",
}


def twice_layout(root, tests_link: str, iface: str = "f", impl: str = "g", library: str = "t.go"):
    """The interface's package and the implementer's, both writing `d.T`, which d declares in a library file and in a test file; a
    program `cmd` that links both; d's external test importing none, either or both (`tests_link`: "", "iface", "impl", "both")."""
    files = {
        "go.mod": GOMOD,
        "d/d.go": "package d\n",
        **{(f"d/{library}" if rel == "d/t.go" else rel): source for rel, source in TWICE.items()},
        f"{iface}/{iface}.go": f'package {iface}\n\nimport "m/d"\n\ntype I interface{{ M(d.T) }}\n\nfunc Call(i I) {{\n\tif i != nil {{\n\t\ti.M(d.T{{}})\n\t}}\n}}\n',
        f"{impl}/{impl}.go": f'package {impl}\n\nimport "m/d"\n\ntype X struct{{}}\n\nfunc (X) M(d.T) {{ println("X.M ran") }}\n',
        "cmd/main.go": f'package main\n\nimport (\n\t"m/{iface}"\n\t"m/{impl}"\n)\n\nfunc main() {{ {iface}.Call({impl}.X{{}}) }}\n',
    }
    linked = {"iface": [iface], "impl": [impl], "both": [iface, impl]}.get(tests_link, [])
    if linked:
        imports = "".join(f'\t_ "m/{name}"\n' for name in linked)
        files["d/ext_test.go"] = f'package d_test\n\nimport (\n\t"testing"\n{imports})\n\nfunc TestExt(t *testing.T) {{ _ = 0 }}\n'
    return write(root, files)


def test_a_type_declared_in_a_library_file_and_a_test_file_is_the_library_type_for_a_signature_no_test_binary_of_d_links(tmp_path):
    # `go run ./cmd` builds f, g and d without d's test file: the call dispatches to g.X.M
    root = twice_layout(tmp_path, "")
    assert implements(build_graph(root, GO)) == [("f:Call", "g:X.M")]
    ran = go("run", "./cmd", root=root)
    assert ran.returncode == 0 and "X.M ran" in ran.stderr, ran.stderr


@pytest.mark.parametrize("tests_link", ["iface", "impl", "both"])
def test_the_same_signatures_stay_unmatched_when_a_test_binary_of_d_links_either_package(tmp_path, tests_link):
    # d's test binary builds the package it links against d WITH t_windows_test.go (`go vet ./d` is fine, on linux the library T is
    # the only one, on windows the test file's is): ripple does not pick, and draws no edge
    root = twice_layout(tmp_path, tests_link)
    assert implements(build_graph(root, GO)) == []
    assert go("vet", "./d", root=root).returncode == 0


@pytest.mark.parametrize("names", [("f", "g"), ("g", "f")], ids=["interface's package first", "interface's package last"])
def test_the_signature_comparison_does_not_depend_on_which_package_is_resolved_first(tmp_path, names):
    iface, impl = names
    graph = build_graph(twice_layout(tmp_path, "", iface, impl), GO)
    assert implements(graph) == [(f"{iface}:Call", f"{impl}:X.M")]


# ---- KNOWN-WRONG: a type of d's own package that a result names --------------------------------------------------------------------
#
# The type a function of d writes as its result (`func Mk() T` in d/d.go) is read for d/d.go, whose directory has both declarations
# of T, so it is one ambiguous type for a caller in another directory that Go builds against the library T alone. The call stays
# unresolved (never wrong); the edge Go proves is lost.


@pytest.mark.xfail(strict=True, reason="KNOWN-WRONG: the type a result of d names is read from d's own file, which has both declarations of it, whoever asks")
def test_the_result_type_a_function_of_d_names_is_the_library_type_for_another_directory(tmp_path):
    root = write(
        tmp_path,
        {
            "go.mod": GOMOD,
            "d/d.go": "package d\n\ntype R struct{}\n\nfunc (R) N() string { return \"R.N\" }\n\ntype Base struct{}\n\nfunc Mk() T { return T{} }\n",
            "d/t_linux.go": "package d\n\ntype T struct{ R }\n",
            "d/t_windows_test.go": "package d\n\ntype T struct{ Base }\n",
            "e/e.go": 'package e\n\nimport "m/d"\n\nfunc Lib() string { return d.Mk().N() }\n',
        },
    )
    assert go("build", "./e", root=root).returncode == 0
    assert answers(build_graph(root, GO), "Lib")["Lib"] == (["Mk", "R.N"], [])


# ---- the test binary of d is run from another module of the repo (review round 1, finding 1) ---------------------------------------
#
# `go test n/d` can run in n, or in another module whose go.mod replaces n with this checkout: that build reads the imports of d's
# tests under ITS replaces. n's go.mod has no replace for k, so run from n the test of d links no package of k; run from m (which
# replaces both) it links k/x, which is then built against d WITH its test files. Whether a caller's binary can link d's test files
# is the union over every module that builds the directory, and the name stays open when any one of them says it may.

ROUTES_OF_N = {
    "m/go.mod": "module m\n\ngo 1.22\n\nrequire n v0.0.0\nrequire k v0.0.0\n\nreplace n => ../n\nreplace k => ../k\n",
    "m/m.go": 'package m\n\nimport _ "n/d"\nimport _ "k/x"\n',
    "n/go.mod": "module n\n\ngo 1.22\n\nrequire k v0.0.0\n",
    "n/d/r.go": 'package d\n\ntype R struct{}\n\nfunc (R) N() string { return "R.N lib" }\n\ntype Base struct{}\n\nfunc (Base) N() string { return "Base.N test" }\n',
    "n/d/t.go": "//go:build !foo\n\npackage d\n\ntype T struct{ R }\n",
    "n/d/ext_test.go": 'package d_test\n\nimport (\n\t"testing"\n\n\t"k/x"\n)\n\nfunc TestX(t *testing.T) { t.Log(x.Lib()) }\n',
    "k/go.mod": "module k\n\ngo 1.22\n\nrequire n v0.0.0\n\nreplace n => ../n\n",
}


def modules_layout(root, only: bool = False, work: bool = False):
    files = dict(ROUTES_OF_N)
    files["n/d/t_test.go"] = "//go:build foo\n\npackage d\n\ntype T struct{ Base }\n" + ('\nfunc Only() string { return " Only" }\n' if only else "")
    files["k/x/x.go"] = 'package x\n\nimport "n/d"\n\nfunc Lib() string { return d.T{}.N()' + (" + d.Only()" if only else "") + " }\n"
    if work:
        files["go.work"] = "go 1.22\n\nuse (\n\t./m\n\t./n\n\t./k\n)\n"
    return write(root, files)


def test_a_test_binary_of_d_run_from_another_module_may_link_the_package_so_the_type_stays_open(tmp_path):
    root = modules_layout(tmp_path)
    graph = build_graph(root, GO)
    assert answers(graph, "Lib")["Lib"][0] == [] and records(graph, "Lib"), answers(graph, "Lib")
    # go test n/d, run in m: x is linked, built against d with the tag's test file (Base.N); without the tag R.N. Both are builds of Lib
    assert "R.N lib" in printed(root, "n/d", cwd=root / "m")
    assert "Base.N test" in printed(root, "n/d", cwd=root / "m", tags="foo")


def test_a_name_only_d_s_test_file_declares_is_open_for_that_reason_when_another_module_may_link_the_package(tmp_path):
    root = modules_layout(tmp_path, only=True)
    graph = build_graph(root, GO)
    edges, _ = answers(graph, "Lib")["Lib"]
    assert "R.N" not in edges, "no build runs R.N: the tag that gives d.Only has Base's T"
    assert "d.T{}.N" in answers(graph, "Lib")["Lib"][1]
    assert not any(NOT_BUILT in reason for reason in records(graph, "Lib")), records(graph, "Lib")
    untagged = go("test", "-count=1", "n/d", root=root, cwd=root / "m")
    assert untagged.returncode != 0 and "undefined: d.Only" in untagged.stdout + untagged.stderr
    assert "Base.N test Only" in printed(root, "n/d", cwd=root / "m", tags="foo")


def test_the_same_modules_in_a_workspace_keep_the_type_open(tmp_path):
    root = modules_layout(tmp_path, work=True)
    graph = build_graph(root, GO)
    assert answers(graph, "Lib")["Lib"][0] == [] and records(graph, "Lib")
    env_root = root
    for tags, wanted in (("", "R.N lib"), ("foo", "Base.N test")):
        ran = go("test", "-count=1", "-v", "n/d", root=env_root, tags=tags, workspace=root / "go.work")
        assert wanted in ran.stdout + ran.stderr, (tags, ran.stdout, ran.stderr)


# ---- a local that shadows the import (finding 2, finding 5) ------------------------------------------------------------------------

INDEXED = "looked up by index"
SHADOW_E = """
    package e

    import "m/d"

    type B struct {
        Fns map[string]func(int) string
        G   map[string]func(int) string
        T   map[string]func(int) string
        V   map[string]func(int) string
        Z   map[string]func(int) string
    }

    func Use() string                    { return d.G(1) }
    func ShadowZ(d B, k string) string   { return d.Z[k](1) }
    func ShadowG(d B, k string) string   { return d.G[k](1) }
    func ShadowT(d B, k string) string   { return d.T[k](1) }
    func ShadowV(d B, k string) string   { return d.V[k](1) }
    func NoImport(b B, k string) string  { return b.Z[k](1) }
    func Imported(k string) string       { return d.Fns[k](1) }
    func Ptr() string                    { return (*d.P)(1) }
    func Imported2() string              { return d.Fns["a"](1) }
    """
SHADOW_FILES = {
    "go.mod": GOMOD,
    "d/d.go": 'package d\n\ntype T struct{}\n\nvar V = 1\n\nfunc G[A any](a A) string { return "d.G" }\n\nvar Fns = map[string]func(int) string{"a": func(i int) string { return "fns" }}\n\nvar f0 = func(i int) string { return "ptr" }\nvar P = &f0\n',
    "e/e.go": textwrap.dedent(SHADOW_E),
    "e/e_test.go": 'package e\n\nimport "testing"\n\nfunc TestE(t *testing.T) {\n\tm := map[string]func(int) string{"k": func(int) string { return "local map" }}\n\tb := B{m, m, m, m, m}\n\tt.Log(ShadowZ(b, "k"), ShadowG(b, "k"), ShadowT(b, "k"), ShadowV(b, "k"), NoImport(b, "k"), Imported("a"), Ptr(), Imported2())\n}\n',
}


@pytest.fixture(scope="module")
def shadow_root(tmp_path_factory):
    return write(tmp_path_factory.mktemp("shadow"), SHADOW_FILES)


@pytest.fixture(scope="module")
def shadow_graph(shadow_root):
    return build_graph(shadow_root, GO)


@pytest.mark.parametrize("caller", ["ShadowZ", "ShadowG", "ShadowT", "ShadowV", "NoImport"])
def test_a_generic_looking_call_through_a_local_that_shadows_the_import_is_an_element_of_it_called(shadow_graph, caller):
    # d.Z[k](1) with d a parameter: no import is involved, so the record is the one of an indexed call and never an edge or "not declared"
    assert edges_of(shadow_graph, caller) == []
    said = records(shadow_graph, caller)
    assert said and all(INDEXED in reason for reason in said), said


def test_an_import_of_the_same_name_still_gives_the_edge(shadow_graph):
    assert edges_of(shadow_graph, "Use") == ["G"]


def test_go_calls_the_element_of_the_local_and_the_function_value_of_the_variable(shadow_root):
    ran = go("test", "-count=1", "-v", "./e", root=shadow_root)
    assert ran.returncode == 0, ran.stderr
    assert "local map local map local map local map local map fns ptr fns" in ran.stdout


# ---- what a call through a package variable, a pointer or an index of one says (finding 4) ------------------------------------------


def test_an_index_of_a_package_variable_is_said_to_be_an_indexed_call_and_not_a_function_value(shadow_graph):
    (reason,) = records(shadow_graph, "Imported")
    assert INDEXED in reason
    (reason,) = records(shadow_graph, "Imported2")  # a call of the element of a literal key: unchanged
    assert "package-level variable" in reason


def test_a_pointer_conversion_through_a_package_variable_is_not_said_to_hold_a_function_value(shadow_graph):
    (reason,) = records(shadow_graph, "Ptr")
    assert "computed" in reason and "function value" not in reason, reason


# ---- a type that is an interface in the library file and a struct in d's test file (finding 3) ---------------------------------------


def test_the_library_interface_a_test_file_type_of_the_same_name_hides_is_an_interface_call_with_no_embedded_type(tmp_path):
    # linux build: T is the interface of d/t_linux.go and d/m_windows.go is out; go vet ./e passes. On windows e does not build (undefined: T)
    root = write(
        tmp_path,
        {
            "go.mod": GOMOD,
            "d/d.go": 'package d\n\ntype Q struct{}\n\nfunc (Q) N() string { return "Q" }\n',
            "d/t_linux.go": "package d\n\ntype T interface{ N() string }\n",
            "d/t_windows_test.go": "package d\n\ntype T struct{ Q }\n",
            "d/m_windows.go": 'package d\n\nfunc (T) N() string { return "T windows" }\n',
            "e/e.go": 'package e\n\nimport "m/d"\n\nfunc Lib(x d.T) string { return x.N() }\n',
        },
    )
    graph = build_graph(root, GO)
    (reason,) = records(graph, "Lib")
    assert "a method call on the interface m/d:T" in reason and "embedded" not in reason, reason
    assert go("vet", "./e", root=root).returncode == 0
    built = go("build", "./e", root=root, goos="windows")
    assert built.returncode != 0 and "undefined: T" in built.stderr


# ---- implements: the six sites the review found (finding 6) ------------------------------------------------------------------------
#
# d declares a type or an interface under a build line (`foo` in one file, `!foo` in another) and again in a test file. For a library
# caller the test file is gone and the other declaration is the only one, so it read as one type; but a type under `foo` and an
# interface under `!foo` are in no build together, and the package that names both builds nowhere. Go builds g in none of linux and
# windows with and without the tag, so no build has the call and the implementer. A view whose declaration is in a file built on
# some builds only says nothing about the other files, and gives no text and no interface shape.

D_FUZZ = 'package d\n\ntype R struct{}\n\ntype Q struct{}\n\nfunc (R) N() string { return "" }\n\nfunc (Q) N() string { return "" }\n\ntype E interface{ N() string }\n'
SITES = {
    "a type under foo, an interface embedded under !foo": {
        "d/ai2_windows_test.go": "package d\n\ntype I interface{ T }\n",
        "d/at2_test.go": "//go:build !foo\n\npackage d\n\ntype T interface{ M(R) }\n",
        "d/d.go": D_FUZZ,
        "d/i1.go": "//go:build linux && !foo\n\npackage d\n\ntype I interface{ N() string }\n",
        "d/t1.go": "//go:build foo\n\npackage d\n\ntype T struct{ x int }\n",
        "e/e.go": 'package e\n\nimport "m/f"\n\nimport "m/d"\n\nvar _ d.R\n\nfunc Lib(i f.I) {\n\ti.M(*new(d.T))\n}\n',
        "f/f.go": 'package f\n\nimport "m/d"\n\nvar _ d.R\n\ntype I interface{ M(d.T); d.E }\n\nfunc Call(i I) {\n\ti.M(*new(d.T))\n}\n',
        "g/g.go": 'package g\n\nimport "m/d"\n\nvar _ d.R\n\ntype X struct{ d.I }\n\nfunc (X) M(d.T) {}\n',
    },
    "an interface under !foo beside a struct in a test file under foo": {
        "d/ai2_test.go": "//go:build foo\n\npackage d\n\ntype I struct{}\n",
        "d/at2_test.go": "package d\n\ntype T struct{ x int }\n",
        "d/d.go": D_FUZZ,
        "d/i1.go": "//go:build !foo\n\npackage d\n\ntype I interface{ N() string }\n",
        "f/f.go": 'package f\n\nimport "m/d"\n\nvar _ d.R\n\ntype I = d.I\n\nfunc Call(i I) {\n\ti.M(*new(d.T))\n}\n',
        "g/g.go": 'package g\n\nimport "m/d"\n\nvar _ d.R\n\ntype X struct{}\n\nfunc (X) N() string { return "" }\n\nfunc (X) M(*d.T) {}\n',
        "h/h.go": 'package h\n\nimport "m/d"\n\nfunc Lib(i d.I) {\n\ti.N()\n}\n',
    },
}


@pytest.mark.parametrize("site", SITES, ids=list(SITES))
def test_a_declaration_under_a_build_line_that_a_test_file_twin_hides_draws_no_implements_edge_to_a_package_that_builds_nowhere(tmp_path, site):
    root = write(tmp_path, {"go.mod": GOMOD, **SITES[site]})
    drawn = [pair for pair in implements(build_graph(root, GO)) if pair[1].startswith("g:")]
    assert drawn == [], drawn
    for goos in ("linux", "windows"):
        for tags in ("", "foo"):
            assert go("build", "-o", os.devnull, "./g", root=root, goos=goos, tags=tags).returncode != 0, (goos, tags)


# ---- KNOWN-WRONG: a type of a platform file beside a test file twin ----------------------------------------------------------------


@pytest.mark.xfail(strict=True, reason="KNOWN-WRONG: a signature naming a type of a platform file that a test file twin hides gives no edge (a lost edge; the type may be absent from a build of the other file)")
def test_a_type_of_a_platform_file_beside_a_test_file_twin_is_the_library_type_for_a_signature(tmp_path):
    root = twice_layout(tmp_path, "", library="t_linux.go")
    ran = go("run", "./cmd", root=root)
    assert ran.returncode == 0 and "X.M ran" in ran.stderr
    assert implements(build_graph(root, GO)) == [("f:Call", "g:X.M")]
