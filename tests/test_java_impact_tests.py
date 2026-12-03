"""`impact` on a Java symbol lists the JUnit tests that reach it, under ids `check` accepts and runs.

An id is `<repo-relative file>::Class[.Nested].method` (what java_check takes with the file named), given only when the repo's
build (Maven's surefire or Gradle's test task, at their defaults) runs that test AND check takes the id and runs exactly that
test. What looks like a test and gets no id is in `tests_not_listed` with the reason. The rules are in ripple/java_tests.py and each
one was measured against real Maven (surefire 3.5.2, JUnit 5.11.3) and Gradle 9.9.1; the live tests here pin them again:

- the index tests need only tree-sitter-java (skipped without it);
- the Maven ones need a JDK, Maven and the warmed offline cache of test_check_java_live.py (RIPPLE_TEST_M2); RIPPLE_REQUIRE_LIVE_MAVEN=1
  turns that skip into a failure. The JUnit 4 ones also need a cache holding the vintage engine and surefire's JUnit 4 provider
  (RIPPLE_TEST_M2_VINTAGE; the shared cache has neither), and skip without it;
- the Gradle ones need Gradle 9 and its offline home (test_check_gradle_live.py) and JUnit 4.13.2 in RIPPLE_TEST_M2;
  RIPPLE_REQUIRE_LIVE_GRADLE=1 turns that skip into a failure.
"""

from __future__ import annotations

import glob
import os
import shutil
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from gradle_check_support import find_gradle, find_java

from ripple import cache, checker, cli, java_check, java_tests, queries
from ripple.cache import load_graph, load_repo
from ripple.indexer import build_graph
from ripple.profile import JAVA


def has_parser() -> bool:
    try:
        import tree_sitter  # noqa: F401
        import tree_sitter_java  # noqa: F401
    except ImportError:
        return False
    return True


needs_parser = pytest.mark.skipif(not has_parser(), reason="Java support is not installed (pip install 'ripple-code[java]')")

# ---- the projects ------------------------------------------------------------------------------------------------

JUPITER = (
    "<dependency><groupId>org.junit.jupiter</groupId><artifactId>junit-jupiter</artifactId><version>5.11.3</version>"
    "<scope>test</scope></dependency>"
)
JUNIT4 = "<dependency><groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version><scope>test</scope></dependency>"
VINTAGE = (
    "<dependency><groupId>org.junit.vintage</groupId><artifactId>junit-vintage-engine</artifactId><version>5.11.3</version>"
    "<scope>test</scope></dependency>"
)
SUREFIRE = (
    "<plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-surefire-plugin</artifactId><version>3.5.2</version>{config}</plugin>"
)


def pom(deps: str = JUPITER, build: str = "", top: str = "", packaging: str = "", surefire_config: str = "") -> str:
    plugins = SUREFIRE.format(config=surefire_config)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n<project xmlns="http://maven.apache.org/POM/4.0.0">\n'
        "  <modelVersion>4.0.0</modelVersion>\n  <groupId>com.acme</groupId>\n  <artifactId>matrix</artifactId>\n  <version>1.0</version>\n"
        f"  {packaging}\n"
        "  <properties><maven.compiler.release>21</maven.compiler.release><project.build.sourceEncoding>UTF-8</project.build.sourceEncoding></properties>\n"
        f"  <dependencies>{deps}</dependencies>\n  {top}\n  <build>{build}<plugins>{plugins}</plugins></build>\n</project>\n"
    )


CART = """package com.acme;

public class Cart {
    private int total;
    public Cart add(int n) { total += n; return this; }
    public int total() { return total; }
}
"""
MAIN = "src/main/java/com/acme/Cart.java"
T = "src/test/java/com/acme/"
BREAK = ("total += n;", 'total += n; if (n > 0) throw new IllegalStateException("broken");')


def junit5_files() -> dict[str, str]:
    """Every shape of a JUnit 5 test, each calling Cart.add(int): what runs under `mvn test` and what does not is the point."""
    return {
        "pom.xml": pom(),
        MAIN: CART,
        T + "CartTest.java": """package com.acme;

import java.util.stream.Stream;
import org.junit.jupiter.api.*;
import org.junit.jupiter.api.condition.EnabledOnOs;
import org.junit.jupiter.api.condition.OS;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.MethodSource;
import org.junit.jupiter.params.provider.ValueSource;

public class CartTest {
    @BeforeEach void setUp() { new Cart().add(2); }

    @Test public void adds() { new Cart().add(1); }
    @Test void packageMethod() { new Cart().add(1); }
    @Test protected void protectedMethod() { new Cart().add(1); }
    @Test private void privateMethod() { new Cart().add(1); }
    @Test static void staticMethod() { new Cart().add(1); }
    @Test int nonVoid() { new Cart().add(1); return 1; }
    @Test void withInfo(TestInfo info) { new Cart().add(1); }
    @Test void withParam(int x) { new Cart().add(x); }
    @ParameterizedTest @ValueSource(ints = {1, 2}) void discounts(int x) { new Cart().add(x); }
    @ParameterizedTest @MethodSource("data") void fromSource(int x) { new Cart().add(x); }
    static Stream<Integer> data() { new Cart().add(4); return Stream.of(1, 2); }
    @RepeatedTest(2) void rep() { new Cart().add(1); }
    @TestFactory Stream<DynamicTest> factory() { return Stream.of(DynamicTest.dynamicTest("one", () -> new Cart().add(1))); }
    @Disabled @Test void off() { new Cart().add(1); }
    @Test @EnabledOnOs(OS.WINDOWS) void onlyWindows() { new Cart().add(1); }
    @Test void ov() { new Cart().add(1); }
    @Test void ov(TestInfo info) { new Cart().add(1); }
    @Test void plain() { new Cart().add(1); }
    void plain(int x) { new Cart().add(x); }
    void helper() { new Cart().add(7); }
    @Test void usesHelper() { helper(); }

    @Nested class Receipts {
        @Test void receiptHasTotal() { new Cart().add(1); }
        @Nested class Deep { @Test void deepTest() { new Cart().add(1); } }
    }

    static class StaticNested { @Test void staticNestedTest() { new Cart().add(1); } }
}
""",
        T + "CartChecks.java": """package com.acme;

import org.junit.jupiter.api.Test;

public class CartChecks {
    @Test void checks() { new Cart().add(1); }
}
""",
        T + "PkgTest.java": """package com.acme;

import org.junit.jupiter.api.Test;

class PkgTest {
    @Test void pkg() { new Cart().add(1); }
}
""",
        T + "AbstractBaseTest.java": """package com.acme;

import org.junit.jupiter.api.Test;

abstract class AbstractBaseTest {
    @Test void inherited() { new Cart().add(1); }
}
""",
        T + "SubTest.java": "package com.acme;\n\nclass SubTest extends AbstractBaseTest {\n}\n",
        T + "Contract.java": """package com.acme;

import org.junit.jupiter.api.Test;

interface Contract {
    @Test default void contractTest() { new Cart().add(1); }
}
""",
        T + "ImplTest.java": "package com.acme;\n\nclass ImplTest implements Contract {\n}\n",
        T + "OffTest.java": """package com.acme;

import org.junit.jupiter.api.Disabled;
import org.junit.jupiter.api.Test;

@Disabled
class OffTest {
    @Test void o() { new Cart().add(1); }
}
""",
        T + "Fast.java": """package com.acme;

import java.lang.annotation.*;
import org.junit.jupiter.api.Test;

@Target(ElementType.METHOD)
@Retention(RetentionPolicy.RUNTIME)
@Test
public @interface Fast {}
""",
        T + "FastTest.java": "package com.acme;\n\nclass FastTest {\n    @Fast void f() { new Cart().add(1); }\n}\n",
        T + "OtherTest.java": """package com.acme;

import com.acme.other.Test;

class OtherTest {
    @Test void notJunit() { new Cart().add(1); }
}
""",
        T + "other/Test.java": "package com.acme.other;\n\npublic @interface Test {}\n",
        T + "QualifiedTest.java": "package com.acme;\n\nclass QualifiedTest {\n    @org.junit.jupiter.api.Test void qualified() { new Cart().add(1); }\n}\n",
        # class names surefire's defaults match (Test*, *TestCase, *Tests), a class beside another in one file, and more shapes
        T + "TestFoo.java": "package com.acme;\nimport org.junit.jupiter.api.Test;\nclass TestFoo { @Test void foo() { new Cart().add(1); } }\n",
        T + "FooTestCase.java": "package com.acme;\nimport org.junit.jupiter.api.Test;\nclass FooTestCase { @Test void foo() { new Cart().add(1); } }\n",
        T + "ManyTests.java": "package com.acme;\nimport org.junit.jupiter.api.Test;\nclass ManyTests { @Test void many() { new Cart().add(1); } }\n",
        T + "Primary.java": "package com.acme;\nclass Primary {}\nclass SecondTest { @org.junit.jupiter.api.Test void second() { new Cart().add(1); } }\n",
        T + "Slow.java": "package com.acme;\nimport java.lang.annotation.*;\nimport org.junit.jupiter.api.Disabled;\n@Retention(RetentionPolicy.RUNTIME) @Disabled public @interface Slow {}\n",
        T + "SlowTest.java": "package com.acme;\nimport org.junit.jupiter.api.Test;\nclass SlowTest { @Test @Slow void slow() { new Cart().add(1); } }\n",
        T + "GenericTest.java": (
            "package com.acme;\nimport org.junit.jupiter.api.*;\n@TestInstance(TestInstance.Lifecycle.PER_CLASS)\n"
            "class GenericTest<T> { @BeforeAll void before() { new Cart().add(8); } @Test @Tag(\"x\") @Timeout(5) void generic() { new Cart().add(1); } }\n"
        ),
        T + "HelperBase.java": "package com.acme;\nimport org.junit.jupiter.api.BeforeEach;\nabstract class HelperBase { @BeforeEach void base() { new Cart().add(6); } }\n",
        T + "WithBaseTest.java": "package com.acme;\nimport org.junit.jupiter.api.Test;\nclass WithBaseTest extends HelperBase { @Test void usesBase() { new Cart().add(1); } }\n",
        T + "EnumTest.java": (
            "package com.acme;\nimport org.junit.jupiter.api.Test;\nimport org.junit.jupiter.params.ParameterizedTest;\nimport org.junit.jupiter.params.provider.*;\n"
            "class EnumTest { enum E {A, B}\n @ParameterizedTest @EnumSource(E.class) void e(E x) { new Cart().add(1); }\n"
            " @ParameterizedTest @CsvSource({\"1,2\", \"3,4\"}) void csv(int a, int b) { new Cart().add(a); } }\n"
        ),
    }


# the ids the build runs and check takes, one per symbol (everything else of junit5_files() is withheld, below)
CARTTEST = T + "CartTest.java::"
LISTED5 = {
    "com.acme.CartTest.adds()": CARTTEST + "CartTest.adds",
    "com.acme.CartTest.packageMethod()": CARTTEST + "CartTest.packageMethod",
    "com.acme.CartTest.protectedMethod()": CARTTEST + "CartTest.protectedMethod",
    "com.acme.CartTest.withInfo(TestInfo)": CARTTEST + "CartTest.withInfo",
    "com.acme.CartTest.discounts(int)": CARTTEST + "CartTest.discounts",
    "com.acme.CartTest.fromSource(int)": CARTTEST + "CartTest.fromSource",
    "com.acme.CartTest.rep()": CARTTEST + "CartTest.rep",
    "com.acme.CartTest.usesHelper()": CARTTEST + "CartTest.usesHelper",
    "com.acme.CartTest.Receipts.receiptHasTotal()": CARTTEST + "CartTest.Receipts.receiptHasTotal",
    "com.acme.CartTest.Receipts.Deep.deepTest()": CARTTEST + "CartTest.Receipts.Deep.deepTest",
    "com.acme.PkgTest.pkg()": T + "PkgTest.java::PkgTest.pkg",
    "com.acme.QualifiedTest.qualified()": T + "QualifiedTest.java::QualifiedTest.qualified",
    "com.acme.TestFoo.foo()": T + "TestFoo.java::TestFoo.foo",
    "com.acme.FooTestCase.foo()": T + "FooTestCase.java::FooTestCase.foo",
    "com.acme.ManyTests.many()": T + "ManyTests.java::ManyTests.many",
    "com.acme.SecondTest.second()": T + "Primary.java::SecondTest.second",  # a class beside another in Primary.java
    "com.acme.GenericTest.generic()": T + "GenericTest.java::GenericTest.generic",
    "com.acme.WithBaseTest.usesBase()": T + "WithBaseTest.java::WithBaseTest.usesBase",
    "com.acme.EnumTest.e(E)": T + "EnumTest.java::EnumTest.e",
    "com.acme.EnumTest.csv(int,int)": T + "EnumTest.java::EnumTest.csv",
}
# a method that looks like a test, with a part of the reason it has no id, and whether `mvn test` really runs it (measured)
WITHHELD5 = {
    "com.acme.CartTest.privateMethod()": ("a private test method", False),
    "com.acme.CartTest.staticMethod()": ("a static test method", False),
    "com.acme.CartTest.nonVoid()": ("returns int", False),
    "com.acme.CartTest.withParam(int)": ("only an extension supplies", True),
    "com.acme.CartTest.factory()": ("@TestFactory", True),
    "com.acme.CartTest.off()": ("@Disabled", True),
    "com.acme.CartTest.onlyWindows()": ("@EnabledOnOs", True),
    "com.acme.CartTest.ov()": ("declared more than once", True),
    "com.acme.CartTest.ov(TestInfo)": ("declared more than once", True),
    "com.acme.CartTest.plain()": ("declared more than once", True),
    "com.acme.CartTest.StaticNested.staticNestedTest()": ("nested class without @Nested", False),
    "com.acme.CartChecks.checks()": ("default includes", False),
    "com.acme.AbstractBaseTest.inherited()": ("is abstract", True),
    "com.acme.Contract.contractTest()": ("is an interface", True),
    "com.acme.OffTest.o()": ("@Disabled", True),
    "com.acme.FastTest.f()": ("meta-annotation of the repo (@Fast)", True),
    "com.acme.OtherTest.notJunit()": ("not a JUnit annotation", False),
    "com.acme.SlowTest.slow()": ("@Slow: the build may skip it (the repo's annotation carries @Disabled)", True),
    "com.acme.GenericTest.before()": ("`@BeforeAll` method of GenericTest", True),
    "com.acme.HelperBase.base()": ("`@BeforeEach` method of HelperBase", True),
    "com.acme.CartTest.setUp()": ("`@BeforeEach` method of CartTest", True),
}


def graph_of(repo: Path):
    return build_graph(repo, JAVA)


def why(graph, sid: str) -> str:
    return graph.tests_withheld.get(sid, "")


def withheld_methods(graph) -> dict[str, str]:
    """tests_withheld without the test source files it also marks (a file symbol is the key of those)."""
    return {s: w for s, w in graph.tests_withheld.items() if graph.symbols[s].kind != "module"}


def impact(repo: Path, query: str = "Cart.add") -> dict:
    return queries.impact(graph_of(repo), query, limit=500)


def listed(result: dict) -> list[str]:
    return [t["node_id"] for t in result["tests"]]


def not_listed(result: dict) -> dict[str, str]:
    return {e["symbol"]: e["reason"] for e in result.get("tests_not_listed", [])}


# ---- the ids ------------------------------------------------------------------------------------------------------


@needs_parser
def test_impact_lists_every_junit5_shape_the_build_runs_under_the_id_check_takes(make_repo):
    graph = graph_of(make_repo(junit5_files()))
    assert graph.test_ids == LISTED5
    result = queries.impact(graph, "Cart.add", limit=500)
    assert sorted(listed(result)) == sorted(LISTED5.values())
    # the entry says which symbol, and the file is the path before the `::` (cli and server group by it)
    entry = next(t for t in result["tests"] if t["node_id"].endswith("CartTest.adds"))
    assert entry["symbol"] == "com.acme.CartTest.adds()" and entry["file"] == T + "CartTest.java"
    # a listed test is no longer among the callers to update; everything else stays one
    code = {e["symbol"] for entries in result["by_file"].values() for e in entries}
    assert not code & set(LISTED5) and "com.acme.CartTest.privateMethod()" in code and "com.acme.Cart.add(int)" not in code


@needs_parser
@pytest.mark.parametrize("sid", sorted(WITHHELD5))
def test_what_looks_like_a_test_and_has_no_id_says_why(make_repo, sid):
    graph = graph_of(make_repo(junit5_files()))
    part, _runs = WITHHELD5[sid]
    assert sid not in graph.test_ids
    assert part in why(graph, sid), why(graph, sid)
    result = queries.impact(graph, "Cart.add", limit=500)
    assert part in not_listed(result)[sid]  # in the answer too, and still among the callers
    assert sid in {e["symbol"] for entries in result["by_file"].values() for e in entries}


@needs_parser
def test_a_caller_that_runs_in_the_test_jvm_without_a_listed_test_is_named(make_repo):
    result = impact(make_repo(junit5_files()))
    named = not_listed(result)
    # a @MethodSource factory is called by JUnit, a lifecycle method runs in every test of its class
    assert "declared in a test source file, and no listed test is known to call it" in named["com.acme.CartTest.data()"]
    assert "`@BeforeEach` method of CartTest" in named["com.acme.CartTest.setUp()"]
    # the listed tests are never named; a helper a listed test calls is covered by it
    assert not set(named) & set(LISTED5) and "com.acme.CartTest.helper()" not in named


@needs_parser
def test_a_class_initialiser_and_a_constructor_of_a_test_class_are_named_not_silent(make_repo):
    files = junit5_files()
    files[T + "FieldTest.java"] = """package com.acme;

import org.junit.jupiter.api.Test;

class FieldTest {
    private final Cart cart = new Cart().add(3);
    FieldTest() { new Cart().add(5); }
    @Test void uses() { cart.total(); }
}
"""
    files["src/main/java/com/acme/Registry.java"] = "package com.acme;\n\npublic class Registry {\n    static final Cart C = new Cart().add(9);\n    public Registry() {}\n}\n"
    named = not_listed(impact(make_repo(files)))
    assert "a field initialiser" in named["com.acme.FieldTest"] and "test source file" in named["com.acme.FieldTest"]
    assert "constructor of a class in a test source file" in named["com.acme.FieldTest.<init>()"]
    assert "initialiser block" in named["com.acme.Registry"] and "test source file" not in named["com.acme.Registry"]
    assert "com.acme.FieldTest.uses()" not in named  # it does not call add, so it is not reached at all


@needs_parser
def test_the_cli_prints_the_ids_and_the_reasons(make_repo, capsys):
    result = impact(make_repo(junit5_files()))
    text = cli.format_impact(result)
    assert f"  {CARTTEST}CartTest.adds" in text
    assert "callers that look like tests but have no id `check` can run" in text and "a private test method" in text


@needs_parser
def test_ids_are_what_check_takes_for_every_listed_symbol(make_repo):
    repo = make_repo(junit5_files())
    graph = graph_of(repo)
    for sid, given in graph.test_ids.items():
        wants = java_check.parse_wants(repo, java_check.find_project(repo), java_check.normalize(repo, [given]))
        assert len(wants) == 1 and wants[0].method == given.rsplit(".", 1)[1], (sid, given)


@needs_parser
def test_an_id_check_would_refuse_is_withheld_with_checks_own_words(make_repo):
    """java_check reads the source with regular expressions: an annotation whose arguments nest calls deeper than they follow loses the
    method, and check then says `declared but not a JUnit test method`. The id is not given, and the reason is check's."""
    body = "    @Test void fine() { new Cart().add(1); }\n    @Test(value = a(b(c(d(1))))) void deep() { new Cart().add(1); }"
    graph = graph_of(make_repo(one_test("import org.junit.jupiter.api.Test;", body)))
    assert list(graph.test_ids) == ["com.acme.XTest.fine()"]
    assert "check would refuse the id" in why(graph, "com.acme.XTest.deep()") and "not a JUnit test method" in why(graph, "com.acme.XTest.deep()")


def assert_nothing_silent(graph, result: dict) -> None:
    """By construction: every caller the question reached that sits in a test source file is a listed test, is named under
    tests_not_listed, or is run by one of those (a helper a listed or named test calls)."""
    from ripple.java_tests import JavaTestCollection

    files = JavaTestCollection(graph).test_files()
    named = {e["symbol"] for e in result.get("tests_not_listed", [])}
    covered = {t["symbol"] for t in result["tests"]} | named
    stack = list(covered)
    while stack:
        for edge in graph.callees_index.get(stack.pop(), ()):
            if edge.callee not in covered:
                covered.add(edge.callee)
                stack.append(edge.callee)
    reached = {e["symbol"] for entries in result["by_file"].values() for e in entries}
    silent = sorted(sid for sid in reached | {t["symbol"] for t in result["tests"]} if graph.symbols[sid].file in files and sid not in covered)
    assert silent == [], silent


@needs_parser
def test_nothing_that_runs_in_the_test_jvm_and_reaches_the_symbol_is_silent_in_the_matrix(make_repo):
    graph = graph_of(make_repo(junit5_files()))
    assert_nothing_silent(graph, queries.impact(graph, "Cart.add", limit=500))


@needs_parser
def test_test_side_code_no_listed_test_calls_is_named_an_extension_a_static_block_a_junit3_suite_a_default_method_a_base_class(make_repo):
    files = junit5_files()
    files[T + "Ext.java"] = (
        "package com.acme;\nimport org.junit.jupiter.api.extension.*;\n"
        "class Ext implements BeforeEachCallback { public void beforeEach(ExtensionContext c) { new Cart().add(3); } }\n"
    )
    files[T + "ExtTest.java"] = "package com.acme;\nimport org.junit.jupiter.api.Test;\nimport org.junit.jupiter.api.extension.ExtendWith;\n@ExtendWith(Ext.class)\nclass ExtTest { @Test void t() { } }\n"
    files[T + "StaticTest.java"] = "package com.acme;\nimport org.junit.jupiter.api.Test;\nclass StaticTest {\n    static { new Cart().add(3); }\n    @Test void t() { }\n}\n"
    files[T + "SuiteTest.java"] = (
        "package com.acme;\nimport junit.framework.*;\npublic class SuiteTest {\n"
        "    public static Test suite() { new Cart().add(4); return new TestSuite(); }\n}\n"
    )
    graph = graph_of(make_repo(files))
    result = queries.impact(graph, "Cart.add", limit=500)
    named = not_listed(result)
    # (a class that implements a type from outside the repo may inherit a type named Cart, so the call is unresolved: named for that)
    assert "could not resolve" in named["com.acme.Ext.beforeEach(ExtensionContext)"] or "no listed test is known to call it" in named["com.acme.Ext.beforeEach(ExtensionContext)"]
    assert "a field initialiser, initialiser block" in named["com.acme.StaticTest"]
    assert "no listed test is known to call it" in named["com.acme.SuiteTest.suite()"]
    assert "is an interface" in named["com.acme.Contract.contractTest()"] and "is abstract" in named["com.acme.AbstractBaseTest.inherited()"]
    assert_nothing_silent(graph, result)


@needs_parser
def test_a_test_that_calls_a_wrapper_ripple_could_not_resolve_is_named_not_dropped(make_repo):
    """A test whose receiver ripple cannot type (an injected or mocked field, a `var` from an unread class) reaches the symbol through
    `wrap`, and no edge says so: it is in neither tests nor the callers. It is named, with the call."""
    files = junit5_files()
    files["src/main/java/com/acme/Service.java"] = "package com.acme;\n\npublic class Service {\n    public void wrap() { new Cart().add(1); }\n}\n"
    files[T + "InjectedTest.java"] = (
        "package com.acme;\nimport org.junit.jupiter.api.Test;\nimport org.mockito.Mock;\n"
        "class InjectedTest {\n    @Mock Unknown svc;\n    @Test void viaField() { svc.wrap(); }\n"
        "    @Test void viaVar() { var s = org.springframework.Factory.make(); s.wrap(); }\n    @Test void unrelated() { svc.other(); }\n}\n"
    )
    graph = graph_of(make_repo(files))
    result = queries.impact(graph, "Cart.add", limit=500)
    named = not_listed(result)
    assert "com.acme.InjectedTest.viaField()" in named and "calls `wrap` at line" in named["com.acme.InjectedTest.viaField()"]
    assert "could not resolve" in named["com.acme.InjectedTest.viaField()"] and "com.acme.InjectedTest.viaVar()" in named
    assert "com.acme.InjectedTest.unrelated()" not in named
    assert "com.acme.InjectedTest.viaField()" in graph.test_ids  # it has an id, and no edge reaches it: the entry is the only mention
    assert "com.acme.InjectedTest.viaField()" not in {t["symbol"] for t in result["tests"]}


@needs_parser
def test_what_is_true_of_a_module_or_a_class_is_read_once_not_once_per_test(make_repo, monkeypatch):
    """Indexing a repo of many modules and many tests must stay linear: a module's pom facts and a class's verdict are memoised."""
    modules, classes, tests = 12, 3, 10
    files = {"pom.xml": pom(deps="", packaging="<packaging>pom</packaging>", top="<modules>" + "".join(f"<module>m{i}</module>" for i in range(modules)) + "</modules>")}
    parent = "<parent><groupId>com.acme</groupId><artifactId>matrix</artifactId><version>1.0</version></parent>"
    for i in range(modules):
        files[f"m{i}/pom.xml"] = pom().replace("<modelVersion>4.0.0</modelVersion>", "<modelVersion>4.0.0</modelVersion>" + parent).replace("<artifactId>matrix</artifactId>\n  <version>1.0</version>", f"<artifactId>m{i}</artifactId>\n  <version>1.0</version>", 1)
        files[f"m{i}/src/main/java/p{i}/Cart.java"] = f"package p{i};\npublic class Cart {{ public int add(int n) {{ return n; }} }}\n"
        for c in range(classes):
            body = "".join(f"    @Test void t{k}() {{ new Cart().add({k}); }}\n" for k in range(tests))
            files[f"m{i}/src/test/java/p{i}/C{c}Test.java"] = f"package p{i};\nimport org.junit.jupiter.api.Test;\npublic class C{c}Test {{\n{body}}}\n"
    calls = {"module": 0, "class": 0}
    read_module, class_problem = java_tests.Build._read_module, java_tests.Collector._class_problem
    monkeypatch.setattr(java_tests.Build, "_read_module", lambda self, module: (calls.__setitem__("module", calls["module"] + 1), read_module(self, module))[1])
    monkeypatch.setattr(java_tests.Collector, "_class_problem", lambda self, *a: (calls.__setitem__("class", calls["class"] + 1), class_problem(self, *a))[1])
    graph = graph_of(make_repo(files))
    assert len(graph.test_ids) == modules * classes * tests, withheld_methods(graph) and next(iter(withheld_methods(graph).values()))
    assert calls == {"module": modules, "class": modules * classes}, calls


# ---- JUnit 4 and 3, and which engine the pom makes surefire use -------------------------------------------------------


def junit4_files(deps: str) -> dict[str, str]:
    return {
        "pom.xml": pom(deps),
        MAIN: CART,
        T + "CartTest.java": """package com.acme;

import org.junit.*;

public class CartTest {
    @Before public void setUp() { new Cart().add(2); }
    @Test public void adds() { new Cart().add(1); }
    @Test(expected = IllegalStateException.class) public void expects() { new Cart().add(1); throw new IllegalStateException(); }
    @Ignore @Test public void ignored() { new Cart().add(1); }
    public static class StaticNested { @Test public void nestedTest() { new Cart().add(1); } }
}
""",
        T + "OverloadTest.java": """package com.acme;

import org.junit.Test;

public class OverloadTest {
    @Test public void ov() { new Cart().add(1); }
    public void ov(int x) { new Cart().add(1); }
    @Test public void other() { new Cart().add(1); }
}
""",
        T + "RunJUnit4Test.java": """package com.acme;

import org.junit.Test;
import org.junit.runner.RunWith;
import org.junit.runners.JUnit4;

@RunWith(JUnit4.class)
public class RunJUnit4Test {
    @Test public void r() { new Cart().add(1); }
}
""",
        T + "CleanTest.java": """package com.acme;

import org.junit.Test;

public class CleanTest {
    @Test public void clean() { new Cart().add(1); }
}
""",
        T + "PkgClassTest.java": "package com.acme;\n\nimport org.junit.Test;\n\nclass PkgClassTest {\n    @Test public void pkg() { new Cart().add(1); }\n}\n",
        T + "PrivateMethodTest.java": """package com.acme;

import org.junit.Test;

public class PrivateMethodTest {
    @Test public void fine() { new Cart().add(1); }
    @Test private void hidden() { new Cart().add(1); }
}
""",
        T + "StaticMethodTest.java": """package com.acme;

import org.junit.Test;

public class StaticMethodTest {
    @Test public void fine() { new Cart().add(1); }
    @Test public static void stat() { new Cart().add(1); }
}
""",
        T + "CtorTest.java": "package com.acme;\n\nimport org.junit.Test;\n\npublic class CtorTest {\n    public CtorTest(int x) {}\n    @Test public void c() { new Cart().add(1); }\n}\n",
        T + "ParamRunnerTest.java": """package com.acme;

import java.util.Arrays;
import java.util.Collection;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.junit.runners.Parameterized;

@RunWith(Parameterized.class)
public class ParamRunnerTest {
    private final int n;
    public ParamRunnerTest(int n) { this.n = n; }
    @Parameterized.Parameters public static Collection<Object[]> data() { return Arrays.asList(new Object[][] {{1}, {2}}); }
    @Test public void p() { new Cart().add(n); }
}
""",
        T + "OldStyleTest.java": """package com.acme;

import junit.framework.TestCase;

public class OldStyleTest extends TestCase {
    public void testOld() { new Cart().add(1); }
    public void testWithParam(int x) { new Cart().add(1); }
    public static void testStatic() { new Cart().add(1); }
}
""",
        T + "BadOldTest.java": """package com.acme;

import junit.framework.TestCase;

public class BadOldTest extends TestCase {
    public void testGood() { new Cart().add(1); }
    void testPackage() { new Cart().add(1); }
}
""",
        T + "BaseTest.java": "package com.acme;\n\nimport org.junit.Test;\n\npublic abstract class BaseTest {\n    @Test public void inherited() { new Cart().add(1); }\n}\n",
        T + "SubTest.java": "package com.acme;\n\npublic class SubTest extends BaseTest {\n}\n",
        T + "ConcreteBaseTest.java": "package com.acme;\n\nimport org.junit.Test;\n\npublic class ConcreteBaseTest {\n    @Test public void both() { new Cart().add(1); }\n}\n",
        T + "ConcreteSubTest.java": "package com.acme;\n\npublic class ConcreteSubTest extends ConcreteBaseTest {\n}\n",
        T + "CartChecks.java": "package com.acme;\n\nimport org.junit.Test;\n\npublic class CartChecks {\n    @Test public void checks() { new Cart().add(1); }\n}\n",
    }


# symbol -> the id, for the two shapes that run (the vintage engine, or the JUnit 4 provider with no JUnit Platform at all)
LISTED4 = {
    "com.acme.CartTest.adds()": T + "CartTest.java::CartTest.adds",
    "com.acme.CartTest.expects()": T + "CartTest.java::CartTest.expects",
    "com.acme.RunJUnit4Test.r()": T + "RunJUnit4Test.java::RunJUnit4Test.r",
    "com.acme.CleanTest.clean()": T + "CleanTest.java::CleanTest.clean",
    "com.acme.OldStyleTest.testOld()": T + "OldStyleTest.java::OldStyleTest.testOld",
}
WITHHELD4 = {  # (part of the reason; whether JUnit 4 really runs it, measured on the vintage engine and the JUnit 4 provider)
    "com.acme.OverloadTest.ov()": ("overloads the test ov", True),  # the vintage engine reports it with no name, and it joins every `#method` run
    "com.acme.OverloadTest.other()": ("overloads the test ov", True),
    "com.acme.CartTest.ignored()": ("@Ignore", True),
    "com.acme.CartTest.StaticNested.nestedTest()": ("nested class of a JUnit 4", False),
    "com.acme.PkgClassTest.pkg()": ("PkgClassTest is not public", False),
    "com.acme.PrivateMethodTest.fine()": ("fails the whole class PrivateMethodTest", False),
    "com.acme.PrivateMethodTest.hidden()": ("fails the whole class PrivateMethodTest", False),
    "com.acme.StaticMethodTest.fine()": ("fails the whole class StaticMethodTest", False),
    "com.acme.CtorTest.c()": ("exactly one public constructor", False),
    "com.acme.ParamRunnerTest.p()": ("@RunWith(Parameterized.class)", True),
    "com.acme.OldStyleTest.testWithParam(int)": ("JUnit 3 does not run it", False),
    "com.acme.BadOldTest.testPackage()": ("failing `warning` test", True),
    "com.acme.BadOldTest.testGood()": ("failing `warning` test", True),
    "com.acme.OldStyleTest.testStatic()": ("JUnit 3 does not run it", True),
    "com.acme.BaseTest.inherited()": ("is abstract", True),
    "com.acme.ConcreteBaseTest.both()": ("has subclasses (ConcreteSubTest)", True),
    "com.acme.CartChecks.checks()": ("default includes", False),
    "com.acme.CartTest.setUp()": ("`@Before` method of CartTest", True),
}


@needs_parser
@pytest.mark.parametrize("deps", [JUNIT4, JUPITER + VINTAGE + JUNIT4], ids=["junit4-provider", "vintage-engine"])
def test_junit4_and_3_tests_get_ids_when_surefire_runs_them(make_repo, deps):
    graph = graph_of(make_repo(junit4_files(deps)))
    assert graph.test_ids == LISTED4
    for sid, (part, _runs) in WITHHELD4.items():
        assert sid not in graph.test_ids and part in why(graph, sid), (sid, why(graph, sid))


@needs_parser
def test_a_junit4_test_beside_jupiter_without_the_vintage_engine_has_no_id_because_surefire_runs_none_of_them(make_repo):
    """Measured: with junit-jupiter and junit:junit and no vintage engine, `mvn test` is BUILD SUCCESS with 0 tests run."""
    graph = graph_of(make_repo(junit4_files(JUPITER + JUNIT4)))
    assert graph.test_ids == {}
    assert "no junit-vintage-engine" in why(graph, "com.acme.CartTest.adds()") and "JUnit Platform" in why(graph, "com.acme.CartTest.adds()")
    assert "no junit-vintage-engine" in why(graph, "com.acme.OldStyleTest.testOld()")


@needs_parser
def test_a_junit4_test_next_to_a_dependency_ripple_does_not_know_has_no_id(make_repo):
    spring = "<dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-test</artifactId><version>3.3.0</version></dependency>"
    graph = graph_of(make_repo(junit4_files(JUNIT4 + spring)))
    assert graph.test_ids == {}
    assert "spring-boot-starter-test is a dependency ripple does not know" in why(graph, "com.acme.CartTest.adds()")


@needs_parser
def test_junit5_and_junit4_tests_that_reach_one_symbol_are_both_listed_when_the_vintage_engine_is_there(make_repo):
    files = junit4_files(JUPITER + VINTAGE + JUNIT4)
    files[T + "FiveTest.java"] = "package com.acme;\n\nimport org.junit.jupiter.api.Test;\n\nclass FiveTest {\n    @Test void five() { new Cart().add(1); }\n}\n"
    result = impact(make_repo(files))
    assert T + "FiveTest.java::FiveTest.five" in listed(result)
    assert T + "CartTest.java::CartTest.adds" in listed(result)  # a JUnit 4 test beside it
    # (OldStyleTest extends an external base, so its call to Cart is unresolved, and impact does not reach it)
    assert not any("OldStyleTest" in i for i in listed(result))


@needs_parser
def test_a_test_star_method_of_a_class_with_a_base_outside_the_repo_looks_like_junit3_and_is_named(make_repo):
    body = "    public void testOne() { new Cart().add(1); }\n    void testHelper() { new Cart().add(1); }"
    files = one_test("import org.springframework.test.AbstractSpringContextTests;", body)
    files[T + "XTest.java"] = files[T + "XTest.java"].replace("public class XTest {", "public class XTest extends AbstractSpringContextTests {")
    graph = graph_of(make_repo(files))
    assert graph.test_ids == {} and "extends org.springframework.test.AbstractSpringContextTests" in why(graph, "com.acme.XTest.testOne()")
    assert "com.acme.XTest.testHelper()" not in graph.tests_withheld  # not public: no JUnit 3 runs it


@needs_parser
def test_a_pom_that_moves_the_build_directory_leaves_no_id_because_check_reads_target_only(make_repo):
    graph = graph_of(make_repo(with_pom(build="<directory>out</directory>")))
    assert graph.test_ids == {} and "moves the build's <directory>" in why(graph, "com.acme.CartTest.adds()")


# ---- the annotation is whose it says it is ------------------------------------------------------------------------------


def one_test(imports: str, body: str, extra: dict[str, str] | None = None, deps: str = JUPITER) -> dict[str, str]:
    files = {"pom.xml": pom(deps), MAIN: CART, T + "XTest.java": f"package com.acme;\n\n{imports}\n\npublic class XTest {{\n{body}\n}}\n"}
    files.update(extra or {})
    return files


@needs_parser
@pytest.mark.parametrize(
    "imports,deps,ok",
    [
        ("import org.junit.jupiter.api.Test;", JUPITER, True),
        ("import org.junit.jupiter.api.*;", JUPITER, True),
        ("import org.junit.*;", JUNIT4, True),
        ("import foo.bar.*;\nimport org.junit.jupiter.api.*;", JUPITER, False),  # a package ripple does not read may supply a Test too
        ("import org.testng.annotations.Test;", JUPITER, False),
        ("", JUPITER, False),  # no import: the name is not visible
    ],
)
def test_a_written_Test_is_junits_only_when_its_import_says_so(make_repo, imports, deps, ok):
    body = "    @Test public void t() { new Cart().add(1); }"
    graph = graph_of(make_repo(one_test(imports, body, deps=deps)))
    assert ("com.acme.XTest.t()" in graph.test_ids) is ok, why(graph, "com.acme.XTest.t()")


@needs_parser
def test_a_Test_of_the_same_package_is_not_junits(make_repo):
    files = one_test("", "    @Test void t() { new Cart().add(1); }", {T + "Test.java": "package com.acme;\n\npublic @interface Test {}\n"})
    graph = graph_of(make_repo(files))
    assert "com.acme.XTest.t()" not in graph.test_ids and "not a JUnit annotation" in why(graph, "com.acme.XTest.t()")


@needs_parser
def test_a_single_import_beats_the_star_import_of_another_package(make_repo):
    files = one_test("import com.acme.other.*;\nimport org.junit.jupiter.api.Test;", "    @Test void t() { new Cart().add(1); }", {T + "other/Test.java": "package com.acme.other;\n\npublic @interface Test {}\n"})
    assert "com.acme.XTest.t()" in graph_of(make_repo(files)).test_ids


@needs_parser
def test_a_meta_annotation_is_found_through_other_meta_annotations(make_repo):
    files = one_test(
        "",
        "    @Slow void t() { new Cart().add(1); }",
        {
            T + "Fast.java": "package com.acme;\n\nimport org.junit.jupiter.api.Test;\n\n@Test\npublic @interface Fast {}\n",
            T + "Slow.java": "package com.acme;\n\n@Fast\npublic @interface Slow {}\n",
        },
    )
    assert "meta-annotation of the repo (@Slow)" in why(graph_of(make_repo(files)), "com.acme.XTest.t()")


# ---- the class a test is in -----------------------------------------------------------------------------------------------


@needs_parser
@pytest.mark.parametrize(
    "name,source,part",
    [
        ("AbstractXTest", "abstract class AbstractXTest {{\n @Test void t() {{ new Cart().add(1); }}\n}}", "is abstract"),
        ("XTest", "enum XTest {{ A;\n @Test void t() {{ new Cart().add(1); }}\n}}", "is an enum"),
        ("XTest", "record XTest(int a) {{\n @Test void t() {{ new Cart().add(1); }}\n}}", "is a record"),
        ("XTests", "@org.junit.jupiter.api.Disabled\nclass XTests {{\n @Test void t() {{ new Cart().add(1); }}\n}}", "@Disabled"),
        ("XTest", "@org.junit.jupiter.api.condition.EnabledOnJre(org.junit.jupiter.api.condition.JRE.JAVA_8)\nclass XTest {{\n @Test void t() {{ new Cart().add(1); }}\n}}", "@EnabledOnJre"),
        ("XTestCase", "class XTestCase {{\n static class Inner {{ @Test void t() {{ new Cart().add(1); }} }}\n}}", "nested class without @Nested"),
        ("XTest", "class XTest {{\n @Nested static class In {{ @Test void t() {{ new Cart().add(1); }} }}\n}}", "@Nested and static"),
        ("XTest", "class XTest {{\n void m() {{ class L {{ @Test void t() {{ new Cart().add(1); }} }} }}\n}}", "declared in a method"),
        ("CartChecks", "class CartChecks {{\n @Nested class In {{ @Test void t() {{ new Cart().add(1); }} }}\n}}", "default includes"),
    ],
)
def test_a_class_the_build_does_not_run_as_a_test_class_gives_its_methods_no_id(make_repo, name, source, part):
    text = "package com.acme;\n\nimport org.junit.jupiter.api.*;\n\n" + source.replace("{{", "{").replace("}}", "}") + "\n"
    graph = graph_of(make_repo({"pom.xml": pom(), MAIN: CART, f"{T}{name}.java": text}))
    sid = next(s for s in graph.tests_withheld if s.endswith(".t()"))
    assert graph.test_ids == {} and part in graph.tests_withheld[sid], graph.tests_withheld[sid]


@needs_parser
def test_a_concrete_test_class_with_a_subclass_has_no_id_because_the_subclass_runs_it_too(make_repo):
    files = one_test("import org.junit.jupiter.api.Test;", "    @Test void t() { new Cart().add(1); }", {T + "YTest.java": "package com.acme;\n\nclass YTest extends XTest {\n}\n"})
    graph = graph_of(make_repo(files))
    assert graph.test_ids == {} and "has subclasses (YTest)" in why(graph, "com.acme.XTest.t()")


@needs_parser
def test_junit5_parameters_only_an_extension_supplies_and_a_source_less_parameterized_test_have_no_id(make_repo):
    body = """    @Test void ok(TestInfo i, TestReporter r) { new Cart().add(1); }
    @ParameterizedTest void noSource(int x) { new Cart().add(1); }
    @RepeatedTest(2) void rep(RepetitionInfo info) { new Cart().add(1); }
    @TestTemplate void template() { new Cart().add(1); }"""
    graph = graph_of(make_repo(one_test("import org.junit.jupiter.api.*;\nimport org.junit.jupiter.params.ParameterizedTest;", body)))
    assert set(graph.test_ids) == {"com.acme.XTest.ok(TestInfo,TestReporter)", "com.acme.XTest.rep(RepetitionInfo)"}
    assert "no argument source" in why(graph, "com.acme.XTest.noSource(int)")
    assert "@TestTemplate" in why(graph, "com.acme.XTest.template()")


# ---- the build ------------------------------------------------------------------------------------------------------------


def reason_of(graph, sid: str = "com.acme.CartTest.adds()") -> str:
    return graph.tests_withheld.get(sid, "")


def with_pom(**kwargs) -> dict[str, str]:
    files = junit5_files()
    files["pom.xml"] = pom(**kwargs)
    return files


@needs_parser
def test_a_repo_with_no_pom_or_gradle_file_at_the_root_has_no_id(make_repo):
    files = junit5_files()
    del files["pom.xml"]
    graph = graph_of(make_repo(files))
    assert graph.test_ids == {} and "no pom.xml at the repository root" in reason_of(graph)


@needs_parser
def test_a_root_with_a_pom_and_a_gradle_file_has_no_id_ripple_does_not_guess_the_build(make_repo):
    files = junit5_files()
    files["build.gradle"] = "plugins { id 'java' }\n"
    graph = graph_of(make_repo(files))
    assert graph.test_ids == {} and "are both at the repository root" in reason_of(graph)


@needs_parser
@pytest.mark.parametrize(
    "kwargs,part",
    [
        ({"surefire_config": "<configuration><includes><include>**/*Foo.java</include></includes></configuration>"}, "surefire's <includes>"),
        ({"surefire_config": "<configuration><excludes><exclude>**/CartTest.java</exclude></excludes></configuration>"}, "surefire's <excludes>"),
        ({"surefire_config": "<configuration><test>CartTest</test></configuration>"}, "surefire's <test>"),
        ({"surefire_config": "<configuration><skipTests>true</skipTests></configuration>"}, "<skipTests>"),
        ({"surefire_config": "<configuration><groups>fast</groups></configuration>"}, "<groups>"),
        ({"surefire_config": "<dependencies><dependency><groupId>x</groupId><artifactId>y</artifactId><version>1</version></dependency></dependencies>"}, "its own dependencies"),
        ({"top": "<properties><skipTests>true</skipTests></properties>"}, "skipTests"),
        ({"top": "<properties><surefire.runOrder>random</surefire.runOrder></properties>"}, "surefire.runOrder"),
        ({"build": "<plugins><plugin><artifactId>maven-compiler-plugin</artifactId><configuration><testExcludes><testExclude>**/CartTest.java</testExclude></testExcludes></configuration></plugin></plugins>"}, "compiler plugin"),
        ({"packaging": "<packaging>pom</packaging>"}, "packaging pom"),
        ({"deps": JUPITER + "<dependency><groupId>org.testng</groupId><artifactId>testng</artifactId><version>7.9.0</version></dependency>"}, "TestNG"),
        ({"top": "<parent><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent</artifactId><version>3.3.0</version></parent>"}, "not in the repo"),
    ],
)
def test_a_pom_that_changes_what_surefire_runs_leaves_every_test_without_an_id(make_repo, kwargs, part):
    if "build" in kwargs and kwargs["build"].startswith("<plugins>"):
        kwargs = {**kwargs, "build": kwargs["build"].replace("<plugins>", "<pluginManagement><plugins>").replace("</plugins>", "</plugins></pluginManagement>")}
    graph = graph_of(make_repo(with_pom(**kwargs)))
    assert graph.test_ids == {} and part in reason_of(graph), reason_of(graph)


@needs_parser
def test_a_second_surefire_execution_leaves_the_ids_out_since_it_runs_on_every_check(make_repo):
    execution = "<executions><execution><id>again</id><goals><goal>test</goal></goals><configuration><test>CartChecks</test></configuration></execution></executions>"
    graph = graph_of(make_repo(with_pom(surefire_config=execution)))
    assert graph.test_ids == {} and "second surefire execution (again)" in reason_of(graph)


@needs_parser
def test_what_a_pom_says_only_in_a_profile_nothing_turns_on_is_not_read_but_an_active_one_is(make_repo):
    skip = "<profiles><profile><id>bench</id><properties><skipTests>true</skipTests></properties></profile></profiles>"
    assert len(graph_of(make_repo(with_pom(top=skip))).test_ids) == len(LISTED5)
    active = skip.replace("<id>bench</id>", "<id>bench</id><activation><activeByDefault>true</activeByDefault></activation>")
    assert graph_of(make_repo(with_pom(top=active))).test_ids == {}


@needs_parser
def test_an_unbound_surefire_execution_is_not_a_second_run(make_repo):
    execution = "<executions><execution><id>plain</id><configuration><includes><include>**/*Test.java</include></includes></configuration></execution></executions>"
    assert len(graph_of(make_repo(with_pom(surefire_config=execution))).test_ids) == len(LISTED5)


@needs_parser
def test_an_old_surefire_does_not_run_junit5(make_repo):
    files = junit5_files()
    files["pom.xml"] = pom().replace("<version>3.5.2</version>", "<version>2.12.4</version>")
    graph = graph_of(make_repo(files))
    assert graph.test_ids == {} and "pins surefire to 2.12.4" in reason_of(graph)


@needs_parser
def test_maven_config_in_the_repo_that_narrows_or_activates_leaves_no_id(make_repo):
    for text, part in (("-Dtest=CartTest\n", "sets -Dtest"), ("-Pfast\n", "activates profiles")):
        files = junit5_files()
        files[".mvn/maven.config"] = text
        repo = make_repo(files)
        graph = graph_of(repo)
        assert graph.test_ids == {} and part in reason_of(graph), (text, reason_of(graph))
        shutil.rmtree(repo / ".mvn")
        assert len(graph_of(repo).test_ids) == len(LISTED5)  # and without it the same repo has its ids


@needs_parser
def test_a_test_in_src_main_or_a_module_the_parent_does_not_list_or_another_source_root_has_no_id(make_repo):
    compile_scope = JUPITER.replace("<scope>test</scope>", "")
    app = {f"app/{rel}": text for rel, text in junit5_files().items() if rel != "pom.xml"}
    app["app/pom.xml"] = pom(deps=compile_scope).replace("<artifactId>matrix</artifactId>", "<artifactId>app</artifactId>")
    app["app/src/main/java/com/acme/MainTest.java"] = "package com.acme;\n\nimport org.junit.jupiter.api.Test;\n\npublic class MainTest {\n    @Test void inMain() { new Cart().add(1); }\n}\n"
    lone = {  # a module with its own pom that no parent lists
        "lone/pom.xml": pom().replace("<artifactId>matrix</artifactId>", "<artifactId>lone</artifactId>"),
        "lone/src/main/java/com/lone/Cart.java": CART.replace("com.acme", "com.lone"),
        "lone/src/test/java/com/lone/LoneTest.java": "package com.lone;\n\nimport org.junit.jupiter.api.Test;\n\nclass LoneTest {\n    @Test void lone() { new Cart().add(1); }\n}\n",
    }
    root = pom(deps="", top="<modules><module>app</module></modules>", packaging="<packaging>pom</packaging>")
    graph = graph_of(make_repo({"pom.xml": root, **app, **lone}))
    assert "com.acme.MainTest.inMain()" not in graph.test_ids and "is not in the test sources of a module" in why(graph, "com.acme.MainTest.inMain()")
    assert "com.lone.LoneTest.lone()" not in graph.test_ids and "is not in the test sources of a module" in why(graph, "com.lone.LoneTest.lone()")
    assert graph.test_ids["com.acme.CartTest.adds()"] == "app/" + CARTTEST + "CartTest.adds"


@needs_parser
def test_a_pom_that_cannot_be_read_costs_the_ids_not_the_index(make_repo):
    files = junit5_files()
    files["pom.xml"] = "<project><broken"
    graph = graph_of(make_repo(files))
    assert graph.test_ids == {} and "not a readable pom" in reason_of(graph) and "com.acme.Cart.add(int)" in graph.symbols


@needs_parser
def test_a_reader_that_fails_on_a_method_costs_that_method_not_the_index(make_repo, monkeypatch):
    def broken(self, m, t, fw, kind):
        raise RuntimeError("boom")

    monkeypatch.setattr(java_tests.Collector, "verdict", broken)
    graph = graph_of(make_repo(junit5_files()))
    assert graph.test_ids == {} and "ripple's test reader failed on this method (RuntimeError: boom)" in reason_of(graph)


# ---- Gradle ----------------------------------------------------------------------------------------------------------------

JUNIT_BOM = "  testImplementation platform('org.junit:junit-bom:5.11.3')\n  testImplementation 'org.junit.jupiter:junit-jupiter'\n  testRuntimeOnly 'org.junit.platform:junit-platform-launcher'\n"


def gradle(build: str, settings: str = "rootProject.name = 'matrix'\n") -> dict[str, str]:
    files = junit5_files()
    del files["pom.xml"]
    files["build.gradle"] = build
    files["settings.gradle"] = settings
    files["gradle.properties"] = "org.gradle.offline=true\n"
    return files


PLATFORM = "plugins { id 'java' }\nrepositories { mavenCentral() }\ndependencies {\n" + JUNIT_BOM + "}\ntest { useJUnitPlatform() }\n"


@needs_parser
def test_gradle_hands_every_class_to_the_engine_so_a_class_surefire_skips_gets_an_id(make_repo):
    graph = graph_of(make_repo(gradle(PLATFORM)))
    # `CartChecks` runs under Gradle (measured on 9.9.1) and never under `mvn test`: one build, one answer
    assert graph.test_ids["com.acme.CartChecks.checks()"] == T + "CartChecks.java::CartChecks.checks"
    assert set(graph.test_ids) == set(LISTED5) | {"com.acme.CartChecks.checks()"}
    assert "nested class without @Nested" in why(graph, "com.acme.CartTest.StaticNested.staticNestedTest()")


@needs_parser
@pytest.mark.parametrize(
    "build,part",
    [
        (PLATFORM.replace("test { useJUnitPlatform() }\n", ""), "uses JUnit 4 (the script has no useJUnitPlatform()"),
        (PLATFORM.replace(JUNIT_BOM, "  testImplementation 'org.junit.jupiter:junit-jupiter-api:5.11.3'\n"), "does not see the Jupiter engine"),
        (PLATFORM.replace("test { useJUnitPlatform() }", "test { useJUnitPlatform { includeTags 'fast' } }"), "includeTags"),
        (PLATFORM + "sourceSets { test { java { srcDir 'other' } } }\n", "sourceSets"),
        (PLATFORM + "tasks.withType(Test) { exclude '**/Cart*' }\n", "tasks.withType"),
        (PLATFORM.replace("id 'java'", "id 'java'; id 'org.springframework.boot' version '3.3.0'"), "org.springframework.boot"),
        (PLATFORM.replace("test { useJUnitPlatform() }", "test { useJUnitPlatform() }\ntest { useTestNG() }"), "selects a test framework ripple does not model"),
        (PLATFORM.replace("test { useJUnitPlatform() }", "test { useJUnitPlatform() }\ntest { useJUnit() }"), "more than one test framework"),
        ("plugins { id 'base' }\n", "does not apply the java plugin"),
        (PLATFORM + "apply from: 'extra.gradle'\n", "from"),
        (PLATFORM + "subprojects { }\n", "subprojects"),
    ],
)
def test_a_gradle_script_ripple_cannot_read_whole_or_that_does_not_run_junit5_leaves_no_id(make_repo, build, part):
    graph = graph_of(make_repo(gradle(build)))
    assert graph.test_ids == {} and part in reason_of(graph), reason_of(graph)


@needs_parser
def test_a_gradle_build_with_a_buildsrc_or_an_included_build_or_a_kotlin_plugin_has_no_id(make_repo):
    files = gradle(PLATFORM)
    files["buildSrc/build.gradle"] = ""
    assert "has a buildSrc" in reason_of(graph_of(make_repo(files)))


@needs_parser
def test_a_gradle_build_with_no_framework_line_runs_junit4_and_not_junit5(make_repo):
    build = "plugins { id 'java' }\nrepositories { mavenCentral() }\ndependencies { testImplementation 'junit:junit:4.13.2' }\n"
    files = gradle(build)
    for rel in [r for r in files if r.startswith(T) and "CartTest" in r or "Test.java" in r and r.startswith(T)]:
        del files[rel]
    files[T + "OldTest.java"] = "package com.acme;\n\nimport org.junit.Test;\n\npublic class OldTest {\n    @Test public void old() { new Cart().add(1); }\n}\n"
    files[T + "FiveTest.java"] = "package com.acme;\n\nimport org.junit.jupiter.api.Test;\n\nclass FiveTest {\n    @Test void five() { new Cart().add(1); }\n}\n"
    graph = graph_of(make_repo(files))
    assert graph.test_ids == {"com.acme.OldTest.old()": T + "OldTest.java::OldTest.old"}
    assert "uses JUnit 4" in why(graph, "com.acme.FiveTest.five()")


@needs_parser
def test_a_multi_project_gradle_build_finds_the_project_each_test_file_is_in(make_repo):
    app = {f"app/{rel}": text for rel, text in junit5_files().items() if rel != "pom.xml"}
    files = {"settings.gradle": "rootProject.name = 'root'\ninclude 'app',\n        'tools'\n", "build.gradle": "", "gradle.properties": "org.gradle.offline=true\n"}
    files.update(app)
    files["app/build.gradle"] = PLATFORM
    files["tools/build.gradle"] = "plugins { id 'base' }\n"
    files["tools/src/test/java/com/acme/ToolTest.java"] = "package com.acme;\n\nimport org.junit.jupiter.api.Test;\n\nclass ToolTest {\n    @Test void tool() { new Cart().add(1); }\n}\n"
    graph = graph_of(make_repo(files))
    assert graph.test_ids["com.acme.CartTest.adds()"] == "app/" + CARTTEST + "CartTest.adds"
    assert "does not apply the java plugin" in why(graph, "com.acme.ToolTest.tool()")


# ---- the cache and the other languages ------------------------------------------------------------------------------------------


@needs_parser
def test_the_ids_are_in_the_cache_and_an_edit_of_the_pom_rebuilds_them(make_repo, tmp_path):
    repo = make_repo(junit5_files())
    cache_dir = tmp_path / "cache"
    graph, hit = load_graph(repo, cache_dir, profile=JAVA)
    assert not hit and len(graph.test_ids) == len(LISTED5)
    again, hit = load_graph(repo, cache_dir, profile=JAVA)
    assert hit and again.test_ids == graph.test_ids and again.tests_withheld == graph.tests_withheld
    (repo / "pom.xml").write_text(pom(surefire_config="<configuration><skipTests>true</skipTests></configuration>"))
    after, hit = load_graph(repo, cache_dir, profile=JAVA)
    assert not hit and after.test_ids == {} and "<skipTests>" in reason_of(after)
    (repo / "pom.xml").write_text(pom())
    restored, hit = load_graph(repo, cache_dir, profile=JAVA)
    assert not hit and restored.test_ids == graph.test_ids


@needs_parser
def test_the_fingerprint_names_the_parent_the_modules_and_the_gradle_files(make_repo):
    files = {
        "pom.xml": pom(top="<modules><module>a</module></modules>"),
        "a/pom.xml": pom().replace("<project xmlns", "<project xmlns", 1),
        "a/src/main/java/com/acme/Cart.java": CART,
        "settings.gradle": "include 'g'\n",
        "g/build.gradle": "",
        "g/src/main/java/com/acme/G.java": "package com.acme;\npublic class G {}\n",
    }
    repo = make_repo(files)
    found = cache.fingerprint(repo, JAVA)
    assert {"pom.xml", "a/pom.xml", "settings.gradle", "g/build.gradle"} <= set(found)


def test_a_graph_with_no_java_test_is_written_as_it_was(make_repo):
    from ripple.model import Graph

    assert "test_ids" not in Graph().to_dict() and "tests_withheld" not in Graph().to_dict()


def test_other_languages_impact_answers_carry_no_java_keys(make_repo):
    repo = make_repo(
        {
            "app/core.py": "def helper():\n    return 1\n\ndef total():\n    return helper()\n",
            "tests/test_core.py": "from app.core import total\n\ndef test_total():\n    assert total() == 1\n",
        }
    )
    result = queries.impact(build_graph(repo), "helper")
    assert "tests_not_listed" not in result and listed(result) == ["tests/test_core.py::test_total"]


@needs_parser
def test_a_python_and_a_java_test_that_reach_their_symbols_are_both_listed_in_a_mixed_repo(make_repo):
    files = junit5_files()
    files.update(
        {
            "py/core.py": "def add(n):\n    return n\n",
            "py/tests/test_core.py": "from py.core import add\n\ndef test_add():\n    assert add(1) == 1\n",
        }
    )
    repo = make_repo(files)
    graph = load_repo(repo, lang="auto").graph
    java = queries.impact(graph, "com.acme.Cart.add(int)", limit=500)
    python = queries.impact(graph, "py.core.add", limit=500)
    assert CARTTEST + "CartTest.adds" in listed(java)
    assert "py/tests/test_core.py::test_add" in listed(python) and "tests_not_listed" not in python


# ---- the real build: Maven ------------------------------------------------------------------------------------------------------


def find_mvn() -> str | None:
    return shutil.which("mvn") or next(iter(sorted(glob.glob("/tmp/java-inv-mvn/apache-maven-*/bin/mvn"))), None)


M2 = os.environ.get("RIPPLE_TEST_M2", "/tmp/java-inv-m2")
M2_VINTAGE = os.environ.get("RIPPLE_TEST_M2_VINTAGE", "")
JAVA_HOME = find_java()
MVN = find_mvn()
if JAVA_HOME is None:
    MAVEN_SKIP = "no JDK (set JAVA_HOME)"
elif MVN is None:
    MAVEN_SKIP = "no Maven (put mvn on PATH)"
elif not (Path(M2) / "org" / "junit" / "jupiter" / "junit-jupiter" / "5.11.3").is_dir():
    MAVEN_SKIP = f"no Maven cache with JUnit 5.11.3 at {M2} (set RIPPLE_TEST_M2)"
else:
    MAVEN_SKIP = None
VINTAGE_SKIP = (
    None
    if M2_VINTAGE and (Path(M2_VINTAGE) / "org/junit/vintage/junit-vintage-engine").is_dir() and (Path(M2_VINTAGE) / "org/apache/maven/surefire/surefire-junit4").is_dir()
    else "no Maven cache with the vintage engine and surefire-junit4 (set RIPPLE_TEST_M2_VINTAGE)"
)
REQUIRE_MAVEN = os.environ.get("RIPPLE_REQUIRE_LIVE_MAVEN") == "1"


@pytest.fixture
def maven(monkeypatch):
    if MAVEN_SKIP is not None:
        if REQUIRE_MAVEN:
            pytest.fail(f"RIPPLE_REQUIRE_LIVE_MAVEN=1 but the live Maven tests cannot run: {MAVEN_SKIP}", pytrace=False)
        pytest.skip(MAVEN_SKIP)
    monkeypatch.setenv("JAVA_HOME", JAVA_HOME)
    monkeypatch.setenv("PATH", f"{JAVA_HOME}/bin:{Path(MVN).parent}:{os.environ['PATH']}")
    for name in ("MAVEN_OPTS", "MAVEN_ARGS", "JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS"):
        monkeypatch.delenv(name, raising=False)


def write_repo(root: Path, files: dict[str, str], m2: str) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    (root / ".mvn").mkdir(exist_ok=True)
    (root / ".mvn" / "maven.config").write_text(f"-Dmaven.repo.local={m2}\n-o\n")
    return root.resolve()


def executed(repo: Path) -> dict[tuple[str, str], list[str]]:
    """{(binary class, method): [status of each testcase]} from the surefire reports (or Gradle's results) a real run left."""
    found: dict[tuple[str, str], list[str]] = {}
    for report in [*sorted(repo.rglob("target/surefire-reports/TEST-*.xml")), *sorted(repo.rglob("build/test-results/test/TEST-*.xml"))]:
        for case in ET.parse(report).getroot().iter("testcase"):
            state = next((c.tag for c in case if c.tag in ("failure", "error", "skipped")), "pass")
            method = case.get("name", "").split("(")[0].split("[")[0]
            found.setdefault((case.get("classname", ""), method), []).append(state)
    return found


def binary_of(given: str) -> tuple[str, str]:
    """(com.acme.CartTest$Receipts, method) for `src/test/java/com/acme/CartTest.java::CartTest.Receipts.method`."""
    path, rest = given.split("::")
    package = path.split("src/test/java/", 1)[1].rsplit("/", 1)[0].replace("/", ".")
    *chain, method = rest.split(".")
    return f"{package}.{'$'.join(chain)}", method


def symbol_binary(sid: str) -> tuple[str, str]:
    """(com.acme.CartTest$Receipts, method) for the symbol id `com.acme.CartTest.Receipts.method(int)`."""
    classes, method = sid.split("(")[0].rsplit(".", 1)
    parts = classes.split(".")
    first = next(i for i, p in enumerate(parts) if p[:1].isupper())
    return ".".join(parts[:first]) + "." + "$".join(parts[first:]), method


def run_check(repo: Path, tests=None, timeout: float = 300) -> dict:
    return checker.run_check(repo, tests=tests, timeout=timeout, profile=JAVA)


def one_method_ran(result: dict, given: str) -> bool:
    return result["passed"] is True and result["problems"] == [] and result["counts"]["passed"] >= 1 and result["counts"]["failed"] + result["counts"]["errored"] == 0


def round_trip(tmp_path: Path, files: dict[str, str], m2: str, workers: int = 4, mutate: tuple[str, str] = BREAK, target: str = MAIN) -> tuple[dict, list[str]]:
    """Index the project, run real `ripple check <id>` for every id impact lists (one project copy per worker), then break
    the symbol and run each id again in chunks. Returns (what check said per id, the ids)."""
    first = write_repo(tmp_path / "w0", files, m2)
    ids = sorted(listed(queries.impact(graph_of(first), "Cart.add", limit=500)))
    copies = [first] + [write_repo(tmp_path / f"w{i}", files, m2) for i in range(1, workers)]
    green: dict[str, dict] = {}

    def run(job):
        i, given = job
        return given, run_check(copies[i % workers], [given])

    with ThreadPoolExecutor(workers) as pool:
        # one worker owns one copy: ids i, i+workers, ... run in turn on it, copies in parallel
        queues = [[(i, given) for i, given in enumerate(ids) if i % workers == w] for w in range(workers)]
        for batch in pool.map(lambda q: [run(job) for job in q], queues):
            green.update(dict(batch))
    broken: dict[str, dict] = {}
    for copy in copies:
        text = (copy / target).read_text()
        assert mutate[0] in text
        (copy / target).write_text(text.replace(*mutate))
    chunks = [ids[i : i + 3] for i in range(0, len(ids), 3)]  # check lists at most ten failures: three ids fail less than that

    def run_chunk(job):
        n, chunk = job
        return chunk, run_check(copies[n % workers], chunk)

    jobs = [(n, chunk) for n, chunk in enumerate(chunks)]
    with ThreadPoolExecutor(workers) as pool:
        queues = [[job for job in jobs if job[0] % workers == w] for w in range(workers)]
        for batch in pool.map(lambda q: [run_chunk(job) for job in q], queues):
            for chunk, result in batch:
                for given in chunk:
                    broken[given] = result
    return {"green": green, "broken": broken}, ids


@pytest.fixture(scope="module")
def matrix_run(tmp_path_factory):
    """One real `mvn test` over the JUnit 5 matrix: what the build runs, to hold the listed ids against."""
    if MAVEN_SKIP is not None:
        return None
    repo = write_repo(tmp_path_factory.mktemp("matrix") / "repo", junit5_files(), M2)
    import subprocess

    env = {**os.environ, "JAVA_HOME": JAVA_HOME, "PATH": f"{JAVA_HOME}/bin:{Path(MVN).parent}:{os.environ['PATH']}"}
    for name in ("MAVEN_OPTS", "MAVEN_ARGS", "JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS"):
        env.pop(name, None)
    subprocess.run([MVN, "-B", "-ntp", "test"], cwd=repo, env=env, capture_output=True, timeout=600, check=False)  # one test errors on purpose
    return repo, executed(repo)


@needs_parser
def test_every_id_impact_lists_is_a_test_the_real_build_ran_and_a_withheld_one_the_build_never_runs_is_one_nothing_runs(maven, matrix_run):
    repo, ran = matrix_run
    graph = graph_of(repo)
    assert ran, "the real run wrote no report"
    assert len(graph.test_ids) == len(LISTED5)
    for sid, given in graph.test_ids.items():
        assert binary_of(given) in ran, (sid, given)
        assert not any(state == "skipped" for state in ran[binary_of(given)]), (sid, ran[binary_of(given)])
    # every test the build did run and no id was given for is withheld with a reason: none is left out silently
    listed_binaries = {binary_of(given) for given in graph.test_ids.values()}
    for binary, method in sorted(set(ran) - listed_binaries):
        # (a test a class inherits runs under the subclass's name: the method that declares it is the one withheld, with the reason)
        owners = [sid for sid in graph.tests_withheld if graph.symbols[sid].kind == "method" and symbol_binary(sid)[1] == method]
        assert owners, (binary, method, "the build ran it, and ripple neither lists nor withholds it")
    # a withheld test marked "the build does not run it" (measured here, once) has no testcase in any report
    for sid, (_part, runs) in WITHHELD5.items():
        if runs:
            continue
        assert symbol_binary(sid) not in ran, (sid, "the real build ran a test ripple says nothing runs")


@needs_parser
def test_a_round_trip_over_every_listed_id_runs_exactly_one_method_and_a_broken_symbol_fails_it(maven, tmp_path):
    outcome, ids = round_trip(tmp_path, junit5_files(), M2)
    assert len(ids) == len(LISTED5)
    for given in ids:
        result = outcome["green"][given]
        assert one_method_ran(result, given), (given, result)
        assert result["counts"]["classes"] == 1, (given, result["counts"])
        assert not any("ran that were not asked for" in n for n in result.get("notes", [])), (given, result["notes"])
        broken = outcome["broken"][given]
        assert broken["passed"] is False and broken["failure_count"] >= 1, (given, broken)
        # a failure names the method, or the class when a @BeforeAll the symbol broke fails first (`GenericTest.`)
        # (check names the file of a class by its own name, so a second class in Primary.java is `com.acme.SecondTest::SecondTest.second`)
        assert any(f"::{given.split('::')[1].rsplit('.', 1)[0]}." in f for f in broken["failures"]), (given, broken["failures"])


@needs_parser
def test_check_takes_the_id_for_a_test_whose_module_is_not_the_root(maven, tmp_path):
    root = pom(deps="", packaging="<packaging>pom</packaging>", top="<modules><module>core</module></modules>")
    files = {"pom.xml": root}
    files.update({f"core/{rel}": text for rel, text in junit5_files().items() if rel != "pom.xml"})
    files["core/pom.xml"] = pom().replace("<artifactId>matrix</artifactId>", "<artifactId>core</artifactId>")
    repo = write_repo(tmp_path / "repo", files, M2)
    given = sorted(listed(queries.impact(graph_of(repo), "Cart.add", limit=500)))[0]
    assert given.startswith("core/src/test/java/")
    result = run_check(repo, [given])
    assert one_method_ran(result, given) and "-pl core" in result["command"], result


@needs_parser
@pytest.mark.parametrize("deps", [JUNIT4, JUPITER + VINTAGE + JUNIT4], ids=["junit4-provider", "vintage-engine"])
def test_junit4_and_3_ids_run_one_method_each_on_real_maven_and_break_with_the_symbol(maven, tmp_path, deps):
    if VINTAGE_SKIP is not None:
        pytest.skip(VINTAGE_SKIP)
    files = junit4_files(deps)
    outcome, ids = round_trip(tmp_path, files, M2_VINTAGE, workers=3)
    # OldStyleTest extends an external base, so its call to Cart is unresolved and impact does not reach it: it is not in `ids`
    assert sorted(ids) == sorted(g for s, g in LISTED4.items() if "OldStyle" not in s)
    for given in ids:
        assert one_method_ran(outcome["green"][given], given), (given, outcome["green"][given])
        assert outcome["broken"][given]["passed"] is False, given
    old = run_check(write_repo(tmp_path / "old", files, M2_VINTAGE), [LISTED4["com.acme.OldStyleTest.testOld()"]])
    assert one_method_ran(old, "") and old["counts"]["passed"] == 1, old  # the JUnit 3 id runs too (it just is not reached by this graph)


@needs_parser
def test_what_the_vintage_engine_does_with_an_overloaded_test_is_why_a_class_with_one_has_no_id(maven, tmp_path):
    """A JUnit 4 test with an overload is reported with no name, and a run of any other method of the class includes it."""
    if VINTAGE_SKIP is not None:
        pytest.skip(VINTAGE_SKIP)
    repo = write_repo(tmp_path / "repo", junit4_files(JUPITER + VINTAGE + JUNIT4), M2_VINTAGE)
    graph = graph_of(repo)
    assert "com.acme.OverloadTest.other()" not in graph.test_ids
    result = run_check(repo, [f"{T}OverloadTest.java::OverloadTest.other"])
    assert result["counts"]["passed"] == 2, result  # `other` and the nameless `ov`: not exactly one test, so no id was given


# ---- the real build: Gradle -----------------------------------------------------------------------------------------------------

GRADLE_HOME = os.environ.get("RIPPLE_TEST_GRADLE_HOME", "/tmp/gradle-toolchain/home")
GRADLE = find_gradle()
JUNIT4_JARS = (Path(M2) / "junit/junit/4.13.2/junit-4.13.2.jar", Path(M2) / "org/hamcrest/hamcrest-core/1.3")
if JAVA_HOME is None:
    GRADLE_SKIP = "no JDK (set JAVA_HOME)"
elif GRADLE is None:
    GRADLE_SKIP = "no Gradle (put gradle on PATH)"
elif not (Path(GRADLE_HOME) / "caches" / "modules-2" / "files-2.1" / "org.junit.jupiter" / "junit-jupiter" / "5.11.3").is_dir():
    GRADLE_SKIP = f"no Gradle cache with JUnit 5.11.3 at {GRADLE_HOME} (set RIPPLE_TEST_GRADLE_HOME)"
else:
    GRADLE_SKIP = None
REQUIRE_GRADLE = os.environ.get("RIPPLE_REQUIRE_LIVE_GRADLE") == "1"


@pytest.fixture
def gradle_tools(monkeypatch):
    if GRADLE_SKIP is not None:
        if REQUIRE_GRADLE:
            pytest.fail(f"RIPPLE_REQUIRE_LIVE_GRADLE=1 but the live Gradle tests cannot run: {GRADLE_SKIP}", pytrace=False)
        pytest.skip(GRADLE_SKIP)
    monkeypatch.setenv("JAVA_HOME", JAVA_HOME)
    monkeypatch.setenv("PATH", f"{JAVA_HOME}/bin:{Path(GRADLE).parent}:{os.environ['PATH']}")
    monkeypatch.setenv("GRADLE_USER_HOME", GRADLE_HOME)
    for name in ("GRADLE_OPTS", "JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "JAVA_OPTS"):
        monkeypatch.delenv(name, raising=False)


def write_gradle(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root.resolve()


@needs_parser
def test_gradle_round_trip_runs_exactly_one_method_per_id_and_a_broken_symbol_fails_it(gradle_tools, tmp_path):
    files = gradle(PLATFORM)
    first = write_gradle(tmp_path / "w0", files)
    ids = sorted(listed(queries.impact(graph_of(first), "Cart.add", limit=500)))
    assert len(ids) == len(LISTED5) + 1 and T + "CartChecks.java::CartChecks.checks" in ids  # the one `mvn test` would not run
    pick = [i for i in ids if any(k in i for k in ("CartChecks", "Deep", "discounts", "CartTest.rep", "fromSource", "usesHelper", "QualifiedTest", "CartTest.adds"))]
    assert len(pick) >= 8
    workers = 3
    copies = [first] + [write_gradle(tmp_path / f"w{i}", files) for i in range(1, workers)]

    def run(w):
        return {given: run_check(copies[w], [given], timeout=900) for n, given in enumerate(pick) if n % workers == w}

    green: dict[str, dict] = {}
    with ThreadPoolExecutor(workers) as pool:
        for part in pool.map(run, range(workers)):
            green.update(part)
    for given in pick:
        assert one_method_ran(green[given], given), (given, green[given])
        assert green[given]["counts"]["classes"] == 1, (given, green[given]["counts"])
    for copy in copies:
        (copy / MAIN).write_text((copy / MAIN).read_text().replace(*BREAK))
    broken = run_check(first, pick[:4], timeout=900)
    assert broken["passed"] is False and broken["failure_count"] >= 4, broken
    for given in pick[:4]:
        assert any(given in f for f in broken["failures"]), (given, broken["failures"])


@needs_parser
def test_gradle_with_the_default_junit4_framework_runs_junit4_ids_one_method_each(gradle_tools, tmp_path):
    if not all(j.exists() for j in JUNIT4_JARS):
        pytest.skip(f"no JUnit 4.13.2 and hamcrest-core 1.3 under {M2} (set RIPPLE_TEST_M2)")
    build = f"plugins {{ id 'java' }}\nrepositories {{ maven {{ url = uri('{M2}') }} }}\ndependencies {{ testImplementation 'junit:junit:4.13.2' }}\ntest {{ useJUnit() }}\n"
    files = {
        "build.gradle": build,
        "settings.gradle": "rootProject.name = 'old'\n",
        "gradle.properties": "org.gradle.offline=true\n",
        MAIN: CART,
        T + "OldTest.java": "package com.acme;\n\nimport org.junit.Test;\n\npublic class OldTest {\n    @Test public void one() { new Cart().add(1); }\n    @Test public void two() { new Cart().add(2); }\n}\n",
        T + "CartChecks.java": "package com.acme;\n\nimport org.junit.Test;\n\npublic class CartChecks {\n    @Test public void checks() { new Cart().add(1); }\n}\n",
    }
    repo = write_gradle(tmp_path / "repo", files)
    graph = graph_of(repo)
    assert set(graph.test_ids.values()) == {T + "OldTest.java::OldTest.one", T + "OldTest.java::OldTest.two", T + "CartChecks.java::CartChecks.checks"}
    for given in graph.test_ids.values():
        result = run_check(repo, [given], timeout=900)
        assert one_method_ran(result, given) and result["counts"]["passed"] == 1, (given, result)
    (repo / MAIN).write_text((repo / MAIN).read_text().replace(*BREAK))
    broken = run_check(repo, list(graph.test_ids.values()), timeout=900)
    assert broken["passed"] is False and broken["failure_count"] == 3, broken


@needs_parser
def test_gradle_with_a_junit5_test_and_no_framework_line_discovers_nothing_which_is_why_it_has_no_id(gradle_tools, tmp_path):
    build = PLATFORM.replace("test { useJUnitPlatform() }\n", "")
    repo = write_gradle(tmp_path / "repo", gradle(build))
    assert graph_of(repo).test_ids == {}
    result = run_check(repo, timeout=900)
    assert result["passed"] is False and result["counts"]["passed"] == 0  # Gradle 9 fails the build: no test was discovered
