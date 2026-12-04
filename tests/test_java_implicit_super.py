"""The call every constructor makes first: `super()` written by nobody.

A constructor that starts with neither `this(...)` nor `super(...)` calls its superclass's constructor that takes no arguments, and a
class with no constructor has one that does only that (JLS 8.8.7, 8.8.9): `class D extends C {}` and `new D()` run C's constructor. The
graph holds the second as the class's own symbol (`new D()` is an edge to `p.D`, which also runs the field initialisers), so both draw an
edge to the constructor of the superclass. impact on that constructor then reaches the tests that only build a subclass of it.

Two layers. The first reads small repos with the parser alone. The second COMPILES and RUNS every case with the JDK (skipped without
`javac` and `java` on PATH): each constructor and class logs its own symbol id when it runs, and ripple's edges are held against what the run
printed: every edge it draws is a call the run made (the callee logged before the caller finished), and every edge a case lists as
expected is drawn, the ones it must not draw (the varargs constructor beside a no-argument one) are checked against the run too.
"""

from __future__ import annotations

import shutil
import subprocess
import textwrap

import pytest

pytest.importorskip("tree_sitter_java")

from ripple.indexer import build_graph  # noqa: E402
from ripple.profile import JAVA  # noqa: E402


def index(make_repo, files: dict):
    return build_graph(make_repo(files), JAVA)


def supers(graph, caller: str) -> set[str]:
    """The constructors `caller` runs by an edge of kind constructor (the implicit and the explicit `super`, `this` and `new`)."""
    return {e.callee for e in graph.edges if e.caller == caller and e.kind == "constructor"}


def reasons(graph, caller: str) -> list[str]:
    return [u.reason for u in graph.unresolved if u.caller == caller]


def test_a_constructor_with_no_this_or_super_runs_the_super_constructor(make_repo):
    g = index(make_repo, {"src/main/java/p/C.java": "package p; public class C { public C() {} }",
                          "src/main/java/p/D.java": "package p; public class D extends C { public D(int x) { int y = x; } }"})  # fmt: skip
    assert supers(g, "p.D.<init>(int)") == {"p.C.<init>()"}


def test_a_class_with_no_constructor_runs_the_super_constructor_as_its_own_symbol(make_repo):
    g = index(make_repo, {"src/main/java/p/C.java": "package p; public class C { public C() {} }",
                          "src/main/java/p/D.java": "package p; public class D extends C { int v = 1; }",
                          "src/main/java/p/E.java": "package p; public class E { void m() { new D(); } }"})  # fmt: skip
    assert supers(g, "p.D") == {"p.C.<init>()"}
    assert supers(g, "p.E.m()") == {"p.D"}  # the call of `new D()` is the existing edge to the class


def test_a_class_two_levels_down_reaches_the_constructor_through_the_one_between(make_repo):
    g = index(make_repo, {"src/main/java/p/C.java": "package p; public class C { public C() {} }",
                          "src/main/java/p/D.java": "package p; public class D extends C { }",
                          "src/main/java/p/E.java": "package p; public class E extends D { E() { } }"})  # fmt: skip
    assert supers(g, "p.E.<init>()") == {"p.D"}
    assert supers(g, "p.D") == {"p.C.<init>()"}


def test_this_and_an_explicit_super_make_no_second_call(make_repo):
    g = index(make_repo, {"src/main/java/p/C.java": "package p; public class C { public C() {} public C(int a) {} }",
                          "src/main/java/p/D.java": """package p;
                              public class D extends C {
                                  D() { this(1); }
                                  D(int a) { super(a); }
                                  D(String s) { /* a comment first */ super(); }
                                  D(long l) { // so is this one
                                      super(7);
                                  }
                              }"""})  # fmt: skip
    assert supers(g, "p.D.<init>()") == {"p.D.<init>(int)"}  # this(1): D(int) calls super(a), and D() calls none itself
    assert supers(g, "p.D.<init>(int)") == {"p.C.<init>(int)"}
    assert supers(g, "p.D.<init>(String)") == {"p.C.<init>()"}  # one edge, from the written super()
    assert supers(g, "p.D.<init>(long)") == {"p.C.<init>(int)"}


def test_a_comment_before_the_first_statement_does_not_hide_a_written_super(make_repo):
    g = index(make_repo, {"src/main/java/p/C.java": "package p; public class C { public C() {} public C(int a) {} }",
                          "src/main/java/p/D.java": "package p; public class D extends C { D() { /* c */ // d\n super(3); } }"})  # fmt: skip
    assert supers(g, "p.D.<init>()") == {"p.C.<init>(int)"}


def test_a_private_super_constructor_is_called_only_inside_its_top_level_class(make_repo):
    g = index(make_repo, {"src/main/java/p/Outer.java": """package p;
                              public class Outer {
                                  private Outer() {}
                                  static class In extends Outer { }
                                  static class In2 extends Outer { In2() { } }
                              }""",
                          "src/main/java/p/Q.java": "package p; class Q extends Outer { }"})  # fmt: skip
    assert supers(g, "p.Outer.In") == {"p.Outer.<init>()"}
    assert supers(g, "p.Outer.In2.<init>()") == {"p.Outer.<init>()"}
    assert supers(g, "p.Q") == set()  # javac refuses this file: the private constructor is not callable from it, so no edge
    assert reasons(g, "p.Q") and "constructors of p.Outer take 0" in reasons(g, "p.Q")[0]


def test_a_protected_super_constructor_is_called_from_another_package(make_repo):
    g = index(make_repo, {"src/main/java/a/C.java": "package a; public class C { protected C() {} }",
                          "src/main/java/b/D.java": "package b; public class D extends a.C { }",
                          "src/main/java/b/E.java": "package b; import a.C; public class E extends C { E() { } }"})  # fmt: skip
    assert supers(g, "b.D") == {"a.C.<init>()"}
    assert supers(g, "b.E.<init>()") == {"a.C.<init>()"}


def test_a_package_private_super_constructor_is_not_reached_from_another_package(make_repo):
    g = index(make_repo, {"src/main/java/a/C.java": "package a; public class C { C() {} }",
                          "src/main/java/b/D.java": "package b; public class D extends a.C { }"})  # fmt: skip
    assert supers(g, "b.D") == set() and reasons(g, "b.D")


def test_varargs_is_the_super_constructor_only_when_no_constructor_takes_nothing(make_repo):
    g = index(make_repo, {"src/main/java/p/V.java": "package p; public class V { public V(int... xs) {} }",
                          "src/main/java/p/W.java": "package p; public class W { public W() {} public W(int... xs) {} }",
                          "src/main/java/p/X.java": "package p; public class X { public X(String s, int... xs) {} }",
                          "src/main/java/p/DV.java": "package p; public class DV extends V { }",
                          "src/main/java/p/DW.java": "package p; public class DW extends W { DW() { } }",
                          "src/main/java/p/DX.java": "package p; public class DX extends X { DX() { super(\"s\"); } }"})  # fmt: skip
    assert supers(g, "p.DV") == {"p.V.<init>(int...)"}
    assert supers(g, "p.DW.<init>()") == {"p.W.<init>()"}  # the exact match, never the varargs one
    assert supers(g, "p.DX.<init>()") == {"p.X.<init>(String,int...)"}  # the written super, unchanged


def test_a_generic_superclass_and_an_inner_class_are_followed(make_repo):
    g = index(make_repo, {"src/main/java/p/G.java": "package p; public class G<T> { public G() {} }",
                          "src/main/java/p/H.java": "package p; public class H<U> extends G<U> { }",
                          "src/main/java/p/S.java": "package p; public class S extends G<String> { S() { } }",
                          "src/main/java/p/O.java": """package p;
                              public class O {
                                  class A { A() {} }
                                  class B extends A { }
                                  class C extends A { C() { } }
                                  void m() { class L extends A { } new L(); }
                              }"""})  # fmt: skip
    assert supers(g, "p.H") == {"p.G.<init>()"}
    assert supers(g, "p.S.<init>()") == {"p.G.<init>()"}
    assert supers(g, "p.O.B") == {"p.O.A.<init>()"}
    assert supers(g, "p.O.C.<init>()") == {"p.O.A.<init>()"}
    local = next(s for s in g.symbols if s.startswith("p.O.m()") and s.endswith("L"))
    assert supers(g, local) == {"p.O.A.<init>()"}


def test_an_enum_a_record_an_interface_and_an_external_base_have_no_super_edge(make_repo):
    g = index(make_repo, {"src/main/java/p/E.java": "package p; public enum E { A, B; E() { } }",
                          "src/main/java/p/R.java": "package p; public record R(int a) { R { } }",
                          "src/main/java/p/I.java": "package p; public interface I { }",
                          "src/main/java/p/T.java": "package p; public class T extends Thread { T() { } }",
                          "src/main/java/p/U.java": "package p; public class U extends java.util.ArrayList<String> { }"})  # fmt: skip
    for caller in ("p.E.<init>()", "p.R.<init>(int)", "p.I", "p.T.<init>()", "p.U"):
        assert supers(g, caller) == set(), caller
        assert reasons(g, caller) == [], caller  # nothing to say: the base is a library or Object, which runs no repo code


def test_an_anonymous_class_is_not_given_a_no_argument_super_edge(make_repo):
    g = index(make_repo, {"src/main/java/p/C.java": "package p; public class C { public C() {} public C(int a) {} }",
                          "src/main/java/p/M.java": "package p; public class M { C m() { return new C(1) { }; } }"})  # fmt: skip
    anon = next(s for s in g.symbols if s.startswith("p.M.m()") and g.symbols[s].kind != "method")
    assert supers(g, anon) == set()  # new C(1) { } calls C(int) from the creating method, and the anonymous class has no `super()` of its own
    assert supers(g, "p.M.m()") >= {"p.C.<init>(int)"} and "p.C.<init>()" not in supers(g, "p.M.m()")


def test_a_superclass_only_an_unread_file_declares_is_unresolved_and_says_so(make_repo):
    # `Maker` is no library type: the only file that could declare it is one ripple did not read (its directory is not its package's)
    g = index(make_repo, {"src/main/java/p/D.java": "package p; public class D extends Maker { }",
                          "src/main/java/p/Q.java": "package p; public class Q extends Maker { Q() { } }",
                          "src/main/java/elsewhere/Maker.java": "package p; public class Maker { }"})  # fmt: skip
    for caller in ("p.D", "p.Q.<init>()"):
        assert supers(g, caller) == set()
        assert len(reasons(g, caller)) == 1 and "could not be resolved" in reasons(g, caller)[0], caller


def test_the_edge_follows_the_line_of_the_constructor(make_repo):
    g = index(make_repo, {"src/main/java/p/C.java": "package p; public class C { public C() {} }",
                          "src/main/java/p/D.java": "package p;\npublic class D extends C {\n    D() {\n        int x = 1;\n    }\n}\n"})  # fmt: skip
    edge = next(e for e in g.edges if e.caller == "p.D.<init>()" and e.callee == "p.C.<init>()")
    assert edge.file == "src/main/java/p/D.java" and edge.line == 3


# ---- the compiler and the JVM -----------------------------------------------------------------------------------------

JAVAC, JAVA_BIN = shutil.which("javac"), shutil.which("java")
needs_jdk = pytest.mark.skipif(JAVAC is None or JAVA_BIN is None, reason="needs javac and java on PATH")

TRACE = "package p;\npublic final class T { public static final java.util.List<String> LOG = new java.util.ArrayList<>(); public static void t(String id) { LOG.add(id); } }\n"
MAIN = "package p;\npublic class Main { public static void main(String[] a) throws Exception {\n%s\n  for (String s : T.LOG) System.out.println(s);\n} }\n"

# name -> (files, what main does, the implicit edges expected as (caller, callee), edges that must not be drawn)
# Every constructor logs its own symbol id after the (implicit) super call, and a class with no constructor logs from an instance initialiser.
CASES = {
    "plain": (
        {"C": "public class C { public C() { T.t(\"p.C.<init>()\"); } }", "D": "public class D extends C { { T.t(\"p.D\"); } }",
         "E": "public class E extends C { public E(int x) { T.t(\"p.E.<init>(int)\"); } }"},
        "new D(); new E(1);",
        [("p.D", "p.C.<init>()"), ("p.E.<init>(int)", "p.C.<init>()")], [],
    ),
    "chain": (
        {"B": "public class B { public B() { T.t(\"p.B.<init>()\"); } }", "C": "public class C extends B { { T.t(\"p.C\"); } }",
         "D": "public class D extends C { public D() { T.t(\"p.D.<init>()\"); } }"},
        "new D();",
        [("p.C", "p.B.<init>()"), ("p.D.<init>()", "p.C")], [],
    ),
    "private": (
        {"Outer": "public class Outer { private Outer() { T.t(\"p.Outer.<init>()\"); } public static class In extends Outer { { T.t(\"p.Outer.In\"); } } public static class In2 extends Outer { public In2() { T.t(\"p.Outer.In2.<init>()\"); } } }"},
        "new Outer.In(); new Outer.In2();",
        [("p.Outer.In", "p.Outer.<init>()"), ("p.Outer.In2.<init>()", "p.Outer.<init>()")], [],
    ),
    "protected": (
        {"C": "public class C { protected C() { T.t(\"p.C.<init>()\"); } }", "D": "public class D extends C { { T.t(\"p.D\"); } }"},
        "new D();", [("p.D", "p.C.<init>()")], [],
    ),
    "varargs": (
        {"V": "public class V { public V(int... xs) { T.t(\"p.V.<init>(int...)\"); } }", "DV": "public class DV extends V { { T.t(\"p.DV\"); } }",
         "W": "public class W { public W() { T.t(\"p.W.<init>()\"); } public W(int... xs) { T.t(\"p.W.<init>(int...)\"); } }",
         "DW": "public class DW extends W { public DW() { T.t(\"p.DW.<init>()\"); } }"},
        "new DV(); new DW();",
        [("p.DV", "p.V.<init>(int...)"), ("p.DW.<init>()", "p.W.<init>()")], [("p.DW.<init>()", "p.W.<init>(int...)")],
    ),
    "generic": (
        {"G": "public class G<T1> { public G() { T.t(\"p.G.<init>()\"); } }", "H": "public class H<U> extends G<U> { { T.t(\"p.H\"); } }",
         "S": "public class S extends G<String> { public S() { T.t(\"p.S.<init>()\"); } }"},
        "new H<String>(); new S();",
        [("p.H", "p.G.<init>()"), ("p.S.<init>()", "p.G.<init>()")], [],
    ),
    "inner": (
        {"O": "public class O { class A { A() { T.t(\"p.O.A.<init>()\"); } } class B extends A { { T.t(\"p.O.B\"); } } class C extends A { C() { T.t(\"p.O.C.<init>()\"); } }"
              " void m() { class L extends A { { T.t(\"L\"); } } new L(); } }"},
        "O o = new O(); o.new B(); o.new C(); o.m();",
        [("p.O.B", "p.O.A.<init>()"), ("p.O.C.<init>()", "p.O.A.<init>()")], [],
    ),
    "enum_and_record": (
        {"E": "public enum E { A, B; E() { T.t(\"p.E.<init>()\"); } }", "R": "public record R(int a) { public R { T.t(\"p.R.<init>(int)\"); } }"},
        "E e = E.A; new R(1);", [], [("p.E.<init>()", "*"), ("p.R.<init>(int)", "*")],
    ),
    "anonymous": (
        {"C": "public class C { public C() { T.t(\"p.C.<init>()\"); } public C(int a) { T.t(\"p.C.<init>(int)\"); } }"},
        "new C(1) { { T.t(\"anon\"); } }; new C() { { T.t(\"anon2\"); } };", [], [],
    ),
    "external": (
        {"T2": "public class T2 extends Thread { public T2() { T.t(\"p.T2.<init>()\"); } }", "U": "public class U extends java.util.ArrayList<String> { { T.t(\"p.U\"); } }"},
        "new T2(); new U();", [], [],
    ),
}


def _logged(files: dict, body: str, directory) -> list[str]:
    sources = {"T": TRACE, "Main": MAIN % body, **{name: f"package p;\n{source}\n" for name, source in files.items()}}
    for name, source in sources.items():
        (directory / "p").mkdir(parents=True, exist_ok=True)
        (directory / "p" / f"{name}.java").write_text(source)
    compiled = subprocess.run([JAVAC, "-d", str(directory / "out"), *[str(directory / "p" / f"{n}.java") for n in sources]], capture_output=True, text=True, timeout=120, check=False)
    assert compiled.returncode == 0, compiled.stderr
    ran = subprocess.run([JAVA_BIN, "-cp", str(directory / "out"), "p.Main"], capture_output=True, text=True, timeout=120, check=False)
    assert ran.returncode == 0, ran.stderr
    return ran.stdout.split()


@needs_jdk
@pytest.mark.parametrize("name", sorted(CASES))
def test_every_edge_ripple_draws_for_an_implicit_super_is_a_call_the_jvm_made(name, tmp_path):
    files, body, expected, never = CASES[name]
    logged = _logged(files, body, tmp_path / "run")
    repo = tmp_path / "repo"
    for rel, source in {"T": TRACE, **{n: f"package p;\n{s}\n" for n, s in files.items()}}.items():
        (repo / "src/main/java/p").mkdir(parents=True, exist_ok=True)
        (repo / "src/main/java/p" / f"{rel}.java").write_text(source)
    g = build_graph(repo, JAVA)
    for caller, callee in expected:
        assert (caller, callee) in {(e.caller, e.callee) for e in g.edges if e.kind == "constructor"}, (caller, callee)
        assert callee in logged and caller in logged, (caller, callee, logged)  # the run made the call the edge says
        assert logged.index(callee) < logged.index(caller), (caller, callee, logged)  # and it did so first, before the caller's own body
    for caller, callee in never:  # "*": the constructor draws no constructor edge at all
        made = {(e.caller, e.callee) for e in g.edges if e.kind == "constructor"}
        assert not any(c == caller and callee in ("*", k) for c, k in made), (caller, callee)
        if callee != "*":
            assert callee not in logged, (callee, logged)  # the run did not call it either
    # an edge to a constructor the run never made, from a class that ran, would be a wrong edge
    for e in g.edges:
        if e.kind == "constructor" and e.caller in logged and ".<init>(" in e.callee and e.file != "src/main/java/p/Main.java":
            assert e.callee in logged and logged.index(e.callee) < logged.index(e.caller), (e.caller, e.callee, logged)


def test_javacs_own_invokes_judge_every_implicit_edge_of_the_probes():
    """The 195 probes of bench/fixtures/java/probes each hold javac's answer (its invokes with lines and holders). The oracle pairs a `super (implicit)`
    site with the head invoke of the constructor javac wrote, on the line of the `{` (the class's own line for a class with no constructor)."""
    from bench import java_oracle
    from conftest import FIXTURES

    probes = FIXTURES / "java" / "probes"
    sites, wrong, dropped = 0, [], []
    for src in sorted(p for p in probes.rglob("src") if p.is_dir()):
        oracle = java_oracle.judge(src, java_oracle.read_javac(src.parent))
        sites += sum(1 for s in oracle.ripple.sites if s.shown == "super (implicit)" and s.kind == "edge")
        wrong += [p for p in oracle.problems if "super (implicit)" in p]
        dropped += [e for e in oracle.explained if "super (implicit)" in e]
    assert sites >= 90, sites  # (95 when written)
    assert wrong == [] and dropped == [], (wrong, dropped)


# ---- round 3: JDK 25 lets statements come before `super(..)` / `this(..)` -----------------------------------------------------------


FLEX_C = "package p; public class C { public C() {} public C(int a) {} }"


@pytest.mark.parametrize(
    "body",
    [
        "if (a < 0) throw new IllegalArgumentException(); super(a);",
        "int x = a; super(x);",
        "foo(); super(a);",
        "try { foo(); } finally { } super(a);",
        "Runnable r = () -> { }; super();",
        "int x = a; this(x);",
    ],
)
def test_a_constructor_that_runs_statements_before_super_or_this_has_no_implicit_super_edge(make_repo, body):
    """cases/flexrepo of the review: the pinned grammar reads the late `super(a)` as an ERROR node and the first statement as something else, and
    the resolver drew `D(int) -> C()`, a call the source never makes (it calls `super(a)` or `this(..)`, after the statements). javac 21 refuses
    these ("call to super must be first statement in constructor"), JDK 25 (JEP 513) accepts them, and when one is there no implicit call is made."""
    source = f"package p; public class D extends C {{ D(int a) {{ {body} }} D(long l) {{ }} static void foo() {{ }} }}"
    g = index(make_repo, {"src/main/java/p/C.java": FLEX_C, "src/main/java/p/D.java": source})
    assert supers(g, "p.D.<init>(int)") == set(), supers(g, "p.D.<init>(int)")
    assert any("could not read the body" in r and "may call this(...) or super(...)" in r for r in reasons(g, "p.D.<init>(int)")), reasons(g, "p.D.<init>(int)")
    assert supers(g, "p.D.<init>(long)") == {"p.C.<init>()"}  # its neighbour is read as before


def test_a_this_or_super_call_anywhere_in_the_body_is_no_implicit_call():
    """A grammar that reads the JDK 25 shape gives an `explicit_constructor_invocation` that is not the first statement: any such call, at any
    depth of the body but not inside a class declared there, means the constructor writes its own call. (The pinned grammar cannot produce one
    here, so the nodes are stand-ins.)"""
    from ripple.java_resolver import JavaResolver

    class Node:
        def __init__(self, type_, *children, error=False):
            self.type, self.named_children, self.has_error = type_, list(children), error

    call = Node("explicit_constructor_invocation")
    assert JavaResolver.constructor_calls(Node("constructor_body", Node("expression_statement"), Node("block", call))) == "yes"
    assert JavaResolver.constructor_calls(Node("constructor_body", call)) == "yes"
    assert JavaResolver.constructor_calls(Node("constructor_body", Node("class_declaration", Node("constructor_body", call)))) == "no"
    assert JavaResolver.constructor_calls(Node("constructor_body", Node("expression_statement"))) == "no"
    assert JavaResolver.constructor_calls(Node("constructor_body", Node("ERROR", error=True), error=True)) == "unread"
    assert JavaResolver.constructor_calls(Node("constructor_body", Node("ERROR", error=True), call, error=True)) == "yes"
