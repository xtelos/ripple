"""Which Java methods the build runs as tests, and under which ids: the Java profile's answer to "which tests run this symbol".

The graph holds the answer, decided when the files are read (annotations, modifiers and the build files are read off
the source, which a graph does not keep): `Graph.test_ids` maps the symbol id of each test method to the id `check`
takes for it (`<repo-relative file>::<Class[.Nested].method>`, see java_check.parse_wants), and `Graph.tests_withheld`
maps a method that looks like a test, or runs in every test of its class, to why it has no id. JavaTestCollection reads
the first. Nothing here runs a build: every rule below was measured against real Maven (surefire 3.5.2, JUnit 5.11.3,
the vintage engine and the JUnit 4 provider) and Gradle 9.9.1 and is pinned by tests/test_java_impact_tests.py.

An id is given only when BOTH hold: the repo's build would run that test at its defaults (below), and `check` takes the
id and runs exactly that test. The second is asked of check's own reader (java_check._member_want), never copied.

The build. `check` runs Maven when the repo root has a pom.xml and no Gradle file, and Gradle when it has only Gradle
files (java_check.build_tool); a root with both, or neither, has no id. Maven: the file must be under a test source root
of a module the root pom lists (java_check.find_project), the poms must not skip or narrow tests (skipTests, groups,
testFailureIgnore, a surefire configuration key outside a short list such as includes, excludes or test, a custom
provider, a surefire older than 2.22, a compiler testExcludes), and `<packaging>` must not be pom. Gradle: only a build
whose settings and scripts ripple can read whole (plain java plugins, no sourceSets, filters, tags, applied scripts,
subprojects blocks, convention plugins or buildSrc) and whose test framework the script says (`useJUnitPlatform()`, or
nothing, which is JUnit 4 in Gradle 8 and 9: a JUnit 5 test is then discovered by nobody).

JUnit 5 (`org.junit.jupiter.api.Test`, `ParameterizedTest`, `RepeatedTest`): a method that is not private or static and
returns void (or, with `@Test`, takes only a TestInfo or TestReporter, which Jupiter supplies), in a class that is not
abstract. Surefire runs top-level classes whose names match Test*, *Test, *Tests, *TestCase, and a `@Nested` class
through its outer class; `CartChecks` and a static nested class are never run by `mvn test` (they are by Gradle, which
hands every class to the engine, so ripple lists neither: one build says yes and the other no). A repo class whose
tests another class inherits (an abstract base, an interface default method, a concrete class with a subclass) has no
id: they run once in each subclass and `check` cannot name an inherited test. `@TestFactory` and `@TestTemplate` have none
either (their tests are made at run time, and one that makes none runs nothing and passes).

JUnit 4 and 3: surefire needs the vintage engine in the module's own dependencies when Jupiter is on the class path
(without it the build is green with the JUnit 4 tests never run, measured), or no Jupiter anywhere: ripple proves that only
for a module whose every direct dependency is a plain library it knows, else the test has no id. JUnit 4 fails the whole
class (initializationError, nothing runs) for a class that is not public, a constructor with parameters, or a `@Test`,
`@Before` or `@After` method that is not public void with no parameters: no test of such a class has an id. A JUnit 3 test is
a public void non-static `test*()` of a class that extends junit.framework.TestCase directly.

Never given: `@Disabled`, `@Ignore`, `@Enabled*`/`@Disabled*` conditions (the run may skip it), `@RunWith` with a runner
other than JUnit4, a meta-annotation of the repo (`check` finds a test by its `@Test` written in the source), a `@Test` that
is not JUnit's, a method that is overloaded (Maven and Gradle select a test by its name, so an id runs every method of that
name, and a JUnit 4 overload reports no name at all), a file ripple could not read completely.

What is not a test and runs in one: `@BeforeEach`/`@Before` and friends, constructors, field initialisers and initialiser
blocks of a test class have no id (they run for every test of the class: pass the class to `check`); JavaTestCollection.unlisted names
every reached caller that runs in a test JVM without being called by a listed test, so no such caller is silent.
"""

from __future__ import annotations

import os
import re
import shlex
from pathlib import Path

from .model import Graph

# ---- the names ---------------------------------------------------------------------------------------------------

JUPITER_TESTS = {
    "org.junit.jupiter.api.Test": "test",
    "org.junit.jupiter.api.RepeatedTest": "repeated",
    "org.junit.jupiter.params.ParameterizedTest": "parameterized",
    "org.junit.jupiter.api.TestFactory": "factory",
    "org.junit.jupiter.api.TestTemplate": "template",
}
JUNIT4_TEST = "org.junit.Test"
LIFECYCLE5 = {"org.junit.jupiter.api." + n: n for n in ("BeforeEach", "AfterEach", "BeforeAll", "AfterAll")}
LIFECYCLE4 = {"org.junit." + n: n for n in ("Before", "After", "BeforeClass", "AfterClass")}
NESTED = "org.junit.jupiter.api.Nested"
DISABLED = ("org.junit.jupiter.api.Disabled", "org.junit.Ignore")
RUN_WITH = "org.junit.runner.RunWith"
JUNIT3_BASE = "junit.framework.TestCase"
# the simple names an annotation must have to be looked at at all (anything else is not a test; a meta-annotation of the repo is found by name)
LOOKS = {"Test", "ParameterizedTest", "RepeatedTest", "TestFactory", "TestTemplate", "Theory", "Property", "CartesianTest"}
KNOWN_PACKAGES: dict[str, set[str] | None] = {  # the names a star import of the package supplies (None: any name)
    "org.junit": {"Test", "Before", "After", "BeforeClass", "AfterClass", "Ignore", "Rule", "ClassRule", "FixMethodOrder", "Assert", "Assume"},
    "org.junit.runner": {"RunWith"},
    "org.junit.runners": {"JUnit4", "Parameterized", "Suite", "BlockJUnit4ClassRunner"},
    "org.junit.jupiter.api": {
        "Test", "BeforeEach", "AfterEach", "BeforeAll", "AfterAll", "Disabled", "Nested", "RepeatedTest", "TestFactory", "TestTemplate",
        "DisplayName", "Tag", "Timeout", "Order", "TestMethodOrder", "TestInstance", "TestInfo", "TestReporter", "RepetitionInfo",
        "Assertions", "Assumptions", "DynamicTest", "DynamicContainer", "MethodOrderer", "DisplayNameGeneration", "DisplayNameGenerator",
    },
    "org.junit.jupiter.params": {"ParameterizedTest"},
    "org.junit.jupiter.params.provider": {
        "ValueSource", "CsvSource", "CsvFileSource", "MethodSource", "EnumSource", "NullSource", "EmptySource", "NullAndEmptySource",
        "ArgumentsSource", "Arguments", "ArgumentsProvider",
    },
    "org.junit.jupiter.api.condition": None,
}  # fmt: skip
PROVIDER_PACKAGE = "org.junit.jupiter.params.provider."
CONDITION_PACKAGE = "org.junit.jupiter.api.condition."
SUPPLIED = {"TestInfo", "TestReporter"}  # what Jupiter itself passes to a @Test method
HAZARD_TAGS = {"skipTests", "maven.test.skip", "groups", "excludedGroups", "testFailureIgnore"}  # java_check.POM_HAZARD
SUREFIRE_KEYS = {  # a surefire <configuration> key that does not change which tests run
    "argLine", "forkCount", "reuseForks", "trimStackTrace", "redirectTestOutputToFile", "systemPropertyVariables", "environmentVariables",
    "useModulePath", "enableAssertions", "workingDirectory", "runOrder", "printSummary", "useFile", "systemProperties",
}  # fmt: skip
COMPILER_KEYS = {  # a maven-compiler-plugin <configuration> key that changes how the sources are compiled and nothing about which are
    "source", "target", "release", "encoding", "showWarnings", "showDeprecation", "compilerArgs", "compilerArgument", "parameters", "debug",
    "debuglevel", "optimize", "fork", "meminitial", "maxmem", "verbose", "proc", "annotationProcessors", "annotationProcessorPaths",
    "compilerVersion", "failOnWarning", "useIncrementalCompilation", "forceJavacCompilerUse", "enablePreview", "testSource", "testTarget",
    "testRelease", "createMissingPackageInfoClass", "skipMultiThreadWarning", "lastModGranularityMs", "forceLegacyJavacApi", "showCompilationChanges",
}  # fmt: skip
# a plugin that cannot skip, narrow or add tests of `mvn test`: it binds to a later phase, or only reports or builds an artifact
INERT_PLUGINS = {
    ("org.apache.maven.plugins", name)
    for name in (
        "maven-jar-plugin", "maven-war-plugin", "maven-source-plugin", "maven-javadoc-plugin", "maven-install-plugin", "maven-deploy-plugin",
        "maven-release-plugin", "maven-site-plugin", "maven-project-info-reports-plugin", "maven-clean-plugin", "maven-resources-plugin",
        "maven-enforcer-plugin", "maven-checkstyle-plugin", "maven-pmd-plugin", "maven-assembly-plugin", "maven-shade-plugin", "maven-gpg-plugin",
        "maven-failsafe-plugin", "maven-jxr-plugin", "maven-surefire-report-plugin",
    )
} | {("org.jacoco", "jacoco-maven-plugin")}  # fmt: skip
LIFECYCLE_PLUGINS = {("org.apache.maven.plugins", name) for name in ("maven-resources-plugin", "maven-compiler-plugin", "maven-surefire-plugin")}  # (what `mvn test` binds for a jar)
PACKAGINGS = {"", "jar", "war", "ejb", "maven-plugin", "bundle"}  # (the packagings whose lifecycle ends in the default `test` phase of surefire)
POM_ELEMENTS = {
    "modelVersion", "groupId", "artifactId", "version", "packaging", "name", "description", "url", "inceptionYear", "organization", "licenses",
    "developers", "contributors", "scm", "issueManagement", "ciManagement", "mailingLists", "distributionManagement", "repositories",
    "pluginRepositories", "reporting", "prerequisites", "parent", "properties", "modules", "dependencies", "dependencyManagement", "build", "profiles",
}  # fmt: skip
PROFILE_ELEMENTS = {
    "id", "activation", "properties", "modules", "dependencies", "dependencyManagement", "repositories", "pluginRepositories", "build", "reporting",
    "distributionManagement",
}  # fmt: skip
BUILD_ELEMENTS = {
    "finalName", "directory", "outputDirectory", "testOutputDirectory", "sourceDirectory", "testSourceDirectory", "scriptSourceDirectory",
    "resources", "testResources", "plugins", "pluginManagement", "defaultGoal", "filters",
}  # fmt: skip
# Every property the plugins of the default `mvn test` read (the compiler, resources and surefire goals the lifecycle binds), as the plugin
# descriptors of surefire 3.5.2, maven-compiler-plugin 3.13.0 and maven-resources-plugin 3.3.1 list them (META-INF/maven/plugin.xml): a pom
# property, or a -D of .mvn/, with one of these names reaches the plugin. tests/test_java_impact_tests.py derives the set from those jars again
# and compares. A property with another name is read by none of them (`surefire.version` is only a name a pom may use in a <version>).
READ_BY_THE_TEST_RUN = frozenset(
    """argLine basedir childDelegation dependenciesToScan disableXmlReport enableAssertions enableOutErrElements enablePropertiesElement encoding
    excludedGroups failIfNoTests forkCount groups junitArtifactName jvm lastModGranularityMs maven.compiler.compilerId
    maven.compiler.compilerReuseStrategy maven.compiler.compilerVersion maven.compiler.createMissingPackageInfoClass maven.compiler.debug
    maven.compiler.debuglevel maven.compiler.enablePreview maven.compiler.executable maven.compiler.failOnError maven.compiler.failOnWarning
    maven.compiler.forceJavacCompilerUse maven.compiler.forceLegacyJavacApi maven.compiler.fork maven.compiler.implicit maven.compiler.maxmem
    maven.compiler.meminitial maven.compiler.optimize maven.compiler.outputDirectory maven.compiler.parameters maven.compiler.proc
    maven.compiler.release maven.compiler.showCompilationChanges maven.compiler.showDeprecation maven.compiler.showWarnings
    maven.compiler.skipMultiThreadWarning maven.compiler.source maven.compiler.target maven.compiler.testRelease maven.compiler.testSource
    maven.compiler.testTarget maven.compiler.useIncrementalCompilation maven.compiler.verbose maven.main.skip maven.resources.skip
    maven.surefire.debug maven.test.additionalClasspath maven.test.additionalClasspathDependencies maven.test.dependency.excludes
    maven.test.failure.ignore maven.test.redirectTestOutputToFile maven.test.skip maven.test.skip.exec objectFactory parallel parallelOptimized
    perCoreThreadCount project.build.directory project.build.filters project.build.outputDirectory project.build.outputTimestamp
    project.build.sourceEncoding project.build.testOutputDirectory project.build.testSourceDirectory project.reporting.outputEncoding reuseCreated
    reuseForks skipTests surefire.enableProcessChecker surefire.encoding surefire.excludeJUnit5Engines surefire.excludedEnvironmentVariables
    surefire.excludes surefire.excludesFile surefire.exitTimeout surefire.failIfNoSpecifiedTests surefire.failOnFlakeCount surefire.forkNode
    surefire.includeJUnit5Engines surefire.includes surefire.includesFile surefire.parallel.forcedTimeout surefire.parallel.timeout
    surefire.printSummary surefire.reportFormat surefire.reportNameSuffix surefire.rerunFailingTestsCount surefire.runOrder
    surefire.runOrder.random.seed surefire.shutdown surefire.skipAfterFailureCount surefire.suiteXmlFiles surefire.systemPropertiesFile
    surefire.timeout surefire.useFile surefire.useManifestOnlyJar surefire.useModulePath surefire.useSystemClassLoader tempDir test
    testNGArtifactName threadCount threadCountClasses threadCountMethods threadCountSuites trimStackTrace useUnlimitedThreads""".split()
)  # fmt: skip
# the ones of them that change how the run is made and neither which tests exist nor whether they run
INERT_PROPERTIES = frozenset(
    """argLine basedir childDelegation enableAssertions enableOutErrElements enablePropertiesElement encoding failIfNoTests forkCount jvm
    lastModGranularityMs maven.compiler.compilerReuseStrategy maven.compiler.compilerVersion maven.compiler.createMissingPackageInfoClass
    maven.compiler.debug maven.compiler.debuglevel maven.compiler.enablePreview maven.compiler.failOnWarning maven.compiler.forceJavacCompilerUse
    maven.compiler.forceLegacyJavacApi maven.compiler.fork maven.compiler.implicit maven.compiler.maxmem maven.compiler.meminitial
    maven.compiler.optimize maven.compiler.parameters maven.compiler.proc maven.compiler.release maven.compiler.showCompilationChanges
    maven.compiler.showDeprecation maven.compiler.showWarnings maven.compiler.skipMultiThreadWarning maven.compiler.source maven.compiler.target
    maven.compiler.testRelease maven.compiler.testSource maven.compiler.testTarget maven.compiler.useIncrementalCompilation
    maven.compiler.verbose maven.resources.skip maven.surefire.debug maven.test.redirectTestOutputToFile parallel parallelOptimized
    perCoreThreadCount project.build.outputTimestamp project.build.sourceEncoding project.reporting.outputEncoding reuseCreated reuseForks
    surefire.enableProcessChecker surefire.encoding surefire.excludedEnvironmentVariables surefire.exitTimeout surefire.failIfNoSpecifiedTests
    surefire.failOnFlakeCount surefire.forkNode surefire.parallel.forcedTimeout surefire.parallel.timeout surefire.printSummary
    surefire.reportFormat surefire.reportNameSuffix surefire.rerunFailingTestsCount surefire.runOrder surefire.runOrder.random.seed
    surefire.shutdown surefire.systemPropertiesFile surefire.timeout surefire.useFile surefire.useManifestOnlyJar surefire.useModulePath
    surefire.useSystemClassLoader tempDir threadCount threadCountClasses threadCountMethods threadCountSuites trimStackTrace useUnlimitedThreads""".split()
)  # fmt: skip
MVN_FLAGS = {  # what .mvn/maven.config may say besides -D: how Maven talks, never which modules, profiles, files or tests it builds
    "-o", "--offline", "-B", "--batch-mode", "-ntp", "--no-transfer-progress", "-q", "--quiet", "-e", "--errors", "-fae", "--fail-at-end", "-U",
    "--update-snapshots", "-nsu", "--no-snapshot-updates", "-V", "--show-version", "-ff", "--fail-fast",
}  # fmt: skip
# a dependency that carries no JUnit Platform (and so cannot turn a build with only JUnit 4 into one that needs the vintage engine)
PLAIN_GROUPS = (
    "junit", "org.hamcrest", "org.assertj", "org.mockito", "org.slf4j", "ch.qos.logback", "log4j", "commons-", "org.apache.commons",
    "com.google.guava", "com.google.code.gson", "com.fasterxml.jackson.core", "org.apache.logging.log4j",
)  # fmt: skip

# ---- the reasons -------------------------------------------------------------------------------------------------

NO_BUILD = "{why}, so which tests the build runs, and how check would run one, is not known"
OUTSIDE = "{rel} is not in the test sources of a module of the build (under {roots}): the build never runs it, and check refuses it"
UNREAD = "ripple could not read all of {rel}, so what its classes declare is not known"
NOT_JUNIT = "`@{name}` here is {fqn}, not a JUnit annotation: nothing runs this as a test"
UNKNOWN_NAME = "ripple cannot tell which annotation `@{name}` names ({why}), so it cannot tell that anything runs this as a test"
TESTNG = "a TestNG test: surefire and Gradle run it with their TestNG provider, which ripple does not model"
COMPOSED = "marked by a meta-annotation of the repo (@{name}): the build runs it, but check finds a test by a written `@Test`, and refuses this one"
OVERLOADED = "{name} is declared more than once in {cls}: Maven and Gradle select a test by its name, so an id would run every one of them{more}"
TWO_FRAMEWORKS = "annotated for both JUnit 4 and JUnit 5"
LIFECYCLE = (
    "`@{what}` method of {cls}: it runs {when} every test of the class (and of its subclasses), so every test in it runs this code and ripple "
    "lists none by id: {how}"
)
WHEN = {"BeforeEach": "before", "Before": "before", "BeforeAll": "once before", "BeforeClass": "once before", "AfterEach": "after", "After": "after", "AfterAll": "once after", "AfterClass": "once after"}


# ---- the collection (what impact reads) --------------------------------------------------------------------------

TEST_FILE = "a test source file (a source root of the build's tests)"
CLASS_INITIALISER_IN_TEST = (
    "a field initialiser, initialiser block, enum constant or implicit constructor of {name}, in a test source file: it runs when a test creates "
    "the class (JUnit creates it for every test method) and no listed test is known to, so ripple lists none by id: {how}"
)
CLASS_INITIALISER = (
    "a field initialiser, static or instance initialiser block, enum constant or implicit constructor of the class {name}: it runs when the class "
    "is loaded or created, by any test that does that (a call or `new` of it is an edge and names the test; reading one of its static fields is not), "
    "and ripple does not list those"
)
CONSTRUCTOR_IN_TEST = (
    "a constructor of a class in a test source file: JUnit creates the class for every test method of it (its own and its subclasses'), "
    "and no listed test is known to call it, so ripple lists none by id: {how}"
)
UNRESOLVED_CALL = (
    "calls `{called}` at line {line}, which ripple could not resolve ({why}), and a symbol this question reaches has that name: if that is "
    "{what}, this reaches the symbol through that call{more}. {tail}"
)
UNCALLED_HELPER = (
    "declared in a test source file, and no listed test is known to call it (within the depth asked): JUnit may call it by reflection "
    "(a @MethodSource factory, an extension, a lifecycle method), so which test runs it is not known. {how}"
)
VIA_HELPER = (
    "{steps} call{s} of the repo lead from it to `{helper}`, which calls `{called}` at {where}, which ripple could not resolve ({why}), and a "
    "symbol this question reaches has that name: if that is {what}, this reaches the symbol. {tail}"
)
OWN_ID = "It has the id `{ident}`, which check runs."
NO_ID = "It has no id: {why}"
TO_RUN = "To run it, {how}."
TOO_MANY = (
    "{count} tests and helpers of test sources may reach the symbol through calls named {names} that ripple could not resolve (the first is "
    "`{symbol}` at {first}), so a list would name a good part of the suite and ripple cannot narrow it: run every test (`check` with no arguments)"
)
GAVE_UP = (
    "ripple stopped following callers after {work} steps ({count} tests and helpers so far) of the calls named {names} that it could not resolve: "
    "run every test (`check` with no arguments)"
)
MORE_ROUNDS = (
    "a second search by name finds {count} more tests and helpers of test sources that may reach the symbol (the first is `{first}` at {where}), "
    "through calls of the names {names}, which are the names of functions above: ripple does not list them one by one (each round names more of "
    "the suite): run every test (`check` with no arguments)"
)
HOW_FILE = "pass the file (`{rel}`) to check: it runs the tests of that file"
HOW_CLASS = "pass the class (`{given}`) to check: it runs the tests of that class"
HOW_SUBCLASS = "{cls} is {what}, so no one runs it: pass a class that extends it ({names}) to check"
HOW_MODULE = "pass the module (`{directory}`) to check: it runs every test of the module"
HOW_EVERY = "run every test (`check` with no arguments): the file holds no test of its own that check takes"
HOW_NONE = "ripple gives no command for it: {why}"
CAP = 40  # more entries than this from calls ripple could not resolve: one counted line, not the suite
WALK_DEPTH = 5  # calls of the repo from a function with such a call up to a test, at most
MAX_ROUNDS = 8  # rounds of the search by name (a round looks for calls of the names of the functions the last round found)
WORK_LIMIT = 200_000  # callers looked at by every walk together, before ripple says it gave up and names the whole suite
# What `impact` cannot name for Java, said once: README (Java tests in `impact`), the server's instructions and `impact` tool text and the CLI
# print THIS list, and tests/test_java_impact_tests.py pins each item against all four. A test that reaches the symbol through one of these is in no list.
LIMITS = (
    "implicit calls (toString, equals, hashCode, compareTo, close, iterator and finalize, run by string concatenation, String.format, assertEquals, "
    "collections, try-with-resources and for-each)",
    "methods the JDK or a library calls back (the run of a Runnable or Callable given to a Thread or an executor, a Comparator, an override of a "
    "method of a library class such as AbstractList.get, a listener, a servlet)",
    "method references (`F::f` names a method, it does not call it)",
    "reflection, proxies, service loaders and frameworks that call by annotation",
    "Lombok and annotation-processor output, and `outer.new Inner()`",
    "a symbol that no resolved call reaches (impact then lists only the unresolved calls of its own name, under possible_missed_callers)",
    "a test more than five calls of the repo away from a call ripple could not resolve",
)
JAVA_LIMITS = "A Java test can reach the symbol and be in no list when it does so through " + "; ".join(LIMITS) + ", and everything is within the depth asked."


# The reasons the resolver gives an unresolved call that name what the call's receiver is or how many arguments it has (java_resolver.select, call)
OVERLOADS_ON = re.compile(r"(\d+) overloads of (\S+) on (\S+) take (\d+) arguments$")
OBJECT_ALSO = re.compile(r"java\.lang\.Object also declares \S+ taking (\d+) arguments")
EXTERNAL_SUPERTYPE = re.compile(r"an external supertype \(.*?\) of (\S+) may declare another \S+ taking (\d+) arguments$")
NOT_DECLARED_ON = re.compile(r"'\S+' is not declared on (\S+?)(?: or its supertypes in the repo| and a supertype could not be resolved|,)")
EXTERNAL_RECEIVER = re.compile(r"'\S+' on (\S+): a repo class that may be one declares ")


def _called(text: str) -> str:
    return text.rsplit(".", 1)[-1].strip()


class JavaTestCollection:
    """The Java profile's test collection: the ids the indexer decided on (Graph.test_ids), read per symbol, and what a question
    about a symbol reaches or may reach that runs in a test JVM and has no id (`unlisted`)."""

    def __init__(self, graph: Graph):
        self.graph = graph
        self._facts: dict[str, tuple[str, list[str]]] = {}  # method symbol -> (its class, the parameter types its id shows)

    def node_ids(self, symbol_id: str) -> list[str]:
        found = self.graph.test_ids.get(symbol_id)
        return [found] if found else []

    def test_files(self) -> set[str]:
        """The files the indexer marked as test sources: a module symbol (a file's own id) in tests_withheld."""
        return {sid for sid in self.graph.tests_withheld if sid in self.graph.symbols and self.graph.symbols[sid].kind == "module"}

    # -- what a symbol is --

    def _name(self, sid: str) -> str:
        """The name an unresolved call of the symbol ends with: the simple name, and a constructor's is its class's (`new X()`)."""
        symbol = self.graph.symbols[sid]
        if symbol.name == "<init>":
            return sid.rsplit(".<init>", 1)[0].rsplit(".", 1)[-1]
        return symbol.name

    def _is_test(self, sid: str) -> bool:
        graph = self.graph
        return sid in graph.test_ids or (sid in graph.tests_withheld and graph.symbols[sid].kind != "module")

    def _runs_in_every_test(self, sid: str, test_files: set[str]) -> bool:
        """A test (with an id or withheld), or what a test JVM runs for every test of a test class: its constructor, field initialisers."""
        symbol = self.graph.symbols[sid]
        return self._is_test(sid) or (symbol.file in test_files and (symbol.kind == "class" or symbol.name == "<init>"))

    def _tail(self, sid: str) -> str:
        graph = self.graph
        if sid in graph.test_ids:
            return OWN_ID.format(ident=graph.test_ids[sid])
        if self._is_test(sid):
            return NO_ID.format(why=graph.tests_withheld[sid])
        how = graph.tests_withheld.get(graph.symbols[sid].file)
        return TO_RUN.format(how=how) if how and how != TEST_FILE else ""

    def _how(self, rel: str) -> str:
        how = self.graph.tests_withheld.get(rel)
        return how if how and how != TEST_FILE else HOW_NONE.format(why="no test of its module is known to run")

    # -- what an unresolved call proves about its callee --

    def _up(self, fqn: str) -> set[str]:
        """The repo classes and interfaces above a class, any depth (Graph.bases)."""
        memo = self.__dict__.setdefault("_up_memo", {})
        if fqn not in memo:
            seen, stack = set(), [fqn]
            while stack:
                for base in self.graph.bases.get(stack.pop(), ()):
                    if base not in seen:
                        seen.add(base)
                        stack.append(base)
            memo[fqn] = seen
        return memo[fqn]

    def _down(self, fqn: str) -> set[str]:
        """The repo classes and interfaces below a class, any depth: every type that has it among its bases (Graph.bases, turned round)."""
        memo = self.__dict__.setdefault("_down_memo", {})
        if fqn not in memo:
            subs = self.__dict__.get("_subs")
            if subs is None:
                subs = self.__dict__["_subs"] = {}
                for sub, bases in self.graph.bases.items():
                    for base in bases:
                        subs.setdefault(base, []).append(sub)
            seen, stack = set(), [fqn]
            while stack:
                for sub in subs.get(stack.pop(), ()):
                    if sub not in seen:
                        seen.add(sub)
                        stack.append(sub)
            memo[fqn] = seen
        return memo[fqn]

    def _may_run_on(self, receiver: str, owner: str) -> bool:
        """Whether a call on a receiver of the repo type `receiver` may run a method that `owner` declares: the object is a `receiver` or a type
        below it, and the method it runs is its own, or one it inherits from a type above it, which can be a class that has nothing to do with
        `receiver` (`Impl extends Base implements Sink`: a `Sink`'s `put` runs `Base.put`)."""
        memo = self.__dict__.setdefault("_run_memo", {})
        reach = memo.get(receiver)
        if reach is None:
            reach = memo[receiver] = set()
            for sub in (receiver, *self._down(receiver)):
                reach.add(sub)
                reach |= self._up(sub)
        return owner in reach

    def _may_be_external(self, fqn: str, ext: str) -> bool:
        """Whether an instance of the repo class `fqn` may also be of the external type `ext`: one of the external supertypes of the class or of a
        repo class above it is `ext`, or is below it in the JDK table (java_jdk lists every supertype of a table type), or is not a type the table
        knows (a library, or a supertype that did not resolve), or `ext` is a name the table does not hold (`?.Entry`): then it may."""
        from . import java_jdk

        bases = self.graph.external_bases
        for x in (fqn, *self._up(fqn)):
            for base in bases.get(x, ()):
                if base == ext:
                    return True
                row = java_jdk.jdk_type(base)
                if row is None or ext.startswith("?.") or java_jdk.jdk_type(ext) is None or row.may_be_instance_of(ext):
                    return True
        return False

    @staticmethod
    def _proof(reason: str) -> tuple[str | None, str | None, int | None]:
        """(the repo class the receiver is, the external type it is, the number of arguments) as far as the reason of an unresolved call says."""
        receiver = external = arguments = None
        found = OVERLOADS_ON.match(reason)
        if found:
            receiver, arguments = found.group(3), int(found.group(4))
        elif found := OBJECT_ALSO.match(reason):
            arguments = int(found.group(1))
        elif found := EXTERNAL_SUPERTYPE.match(reason):
            receiver, arguments = found.group(1), int(found.group(2))
        elif found := NOT_DECLARED_ON.match(reason):
            receiver = found.group(1)
        elif found := EXTERNAL_RECEIVER.match(reason):
            external = found.group(1)
        return receiver, external, arguments

    def _compatible(self, proof: tuple, sid: str) -> bool:
        """Whether an unresolved call may run the method `sid` that has the call's name, as far as the call's own reason proves it: the reasons the
        resolver writes name the receiver's type (`N overloads of m on C take n arguments`, `m is not declared on C ..`, `an external supertype of C
        may declare another m taking n arguments`, `m on E: a repo class that may be one declares m`) or the number of arguments. The object is of
        that type or a type below it, so the call can run a method of that type, one it inherits, one a subtype declares, and one a subtype inherits
        from a class unrelated to the type (`Impl extends Base implements Sink`); or, for an E, a method of a repo class that may be an E or of a
        class above one; taking that many arguments. A candidate is dropped only when no type the object may be has it.
        Any other reason (a receiver that is an untyped lambda parameter, the result of a call outside the repo, a type variable) proves nothing and
        the name decides, as does a constructor or a class (an unresolved `new`)."""
        receiver, external, arguments = proof
        if receiver is None and external is None and arguments is None:
            return True
        facts = self._facts.get(sid)
        if facts is None:
            symbol = self.graph.symbols[sid]
            if symbol.kind != "method" or symbol.name == "<init>":
                facts = ("", [])
            else:
                params = sid[sid.rindex("(") + 1 : -1] if "(" in sid else ""
                marker = "." + symbol.name + "("
                facts = (sid[: sid.rindex(marker)] if marker in sid else "", [x for x in params.split(",") if x])
            self._facts[sid] = facts
        owner, names = facts
        if not owner:
            return True  # a constructor, a class, or a method whose owner the id does not show
        if arguments is not None and not (arguments == len(names) or (names and names[-1].endswith("...") and arguments >= len(names) - 1)):
            return False
        if receiver is not None and owner in self.graph.bases:
            if receiver in self.graph.bases and not self._may_run_on(receiver, owner):
                return False
        if external is not None and external != "java.lang.Object" and owner in self.graph.bases:
            if not any(self._may_be_external(x, external) for x in (owner, *self._down(owner))):  # (a class below the owner inherits the method)
                return False
        return True

    # -- the question --

    def unlisted(self, distance: dict[str, int], targets: set[str]) -> list[dict]:
        """The `tests_not_listed` entries for the callers an impact answer reached (symbol id -> hops), beyond the methods the
        indexer withheld (Graph.tests_withheld, which the query lists itself).

        The invariant: a test that reaches the symbol is in a list, or the README and the tool text say why not (LIMITS). Where ripple has no
        edge to prove it, it names the test. A reached caller runs in a test JVM without being called by a listed test, and is named, when it
          - is a class symbol (the field initialisers, initialiser blocks, enum constants and implicit constructor of the class run as it): in a
            test source file it runs in every test of the file, in any other file whenever a test loads or creates the class;
          - is a constructor of a class in a test source file (JUnit calls it, once per test method);
          - is any other symbol of a test source file that no listed test, and nothing a listed test runs, is known to call: a factory a
            @MethodSource names, an extension, a helper nothing collected calls.
        A call ripple could not resolve may be the symbol's, or a reached caller's, when it ends in the name of one. Every function of any Java
        file with such a call (a test, a helper of a test, a main method, whatever its receiver) is a function that may reach the symbol, and
          - a test of it, or a class initialiser or constructor of a test class, is named with the call;
          - a test that reaches it by edges, WALK_DEPTH calls at most, is named with the function and its call. So a custom assertion, a
            fixture or a main-code service whose own call ripple could not resolve does not hide the tests that call it.
        More than CAP such entries are one counted line that says to run every test. The search by name is repeated (a function found
        that way is itself looked for by name) up to MAX_ROUNDS times, and what only the repeats find is one counted line too, never silence.
        """
        graph = self.graph
        test_files = self.test_files()
        listed = {sid for sid in distance if sid in graph.test_ids or sid in graph.tests_withheld}
        entries: dict[str, dict] = {}

        def add(sid: str, reason: str) -> None:
            symbol = graph.symbols[sid]
            entries[sid] = {"symbol": sid, "line": symbol.line, "distance": distance[sid], "file": symbol.file, "reason": reason}

        for sid in distance:
            if sid in listed:
                continue
            symbol = graph.symbols[sid]
            if symbol.kind == "class":
                if symbol.file in test_files:
                    add(sid, CLASS_INITIALISER_IN_TEST.format(name=symbol.name, how=self._how(symbol.file)))
                else:
                    add(sid, CLASS_INITIALISER.format(name=symbol.name))
            elif symbol.kind == "method" and symbol.name == "<init>" and symbol.file in test_files:
                add(sid, CONSTRUCTOR_IN_TEST.format(how=self._how(symbol.file)))
        seeded = self._seeded(distance, targets, test_files)
        entries.update({sid: e for sid, e in seeded.items() if sid not in entries})
        covered = set(listed) | set(entries)  # what a helper below may be reached from: a test, or code that runs in the JVM
        stack = list(covered)
        while stack:  # a helper a covered symbol calls is run by that symbol
            for edge in graph.callees_index.get(stack.pop(), ()):
                if edge.callee in distance and edge.callee not in covered:
                    covered.add(edge.callee)
                    stack.append(edge.callee)
        for sid in distance:
            symbol = graph.symbols[sid]
            if sid in covered or symbol.file not in test_files:
                continue
            add(sid, UNCALLED_HELPER.format(how=self._how(symbol.file)))
        return list(entries.values())

    def _seeded(self, distance: dict[str, int], targets: set[str], test_files: set[str]) -> dict[str, dict]:
        """The entries that come from calls ripple could not resolve (see `unlisted`)."""
        graph = self.graph
        by_called: dict[str, list] = {}
        for call in graph.unresolved:
            if call.file.endswith(".java") and call.caller in graph.symbols:
                by_called.setdefault(_called(call.text), []).append(call)
        by_name: dict[str, list[tuple[str, int]]] = {}  # the names a question looks for -> (symbol, hops) of each that has the name
        for sid, hops in [*distance.items(), *((t, 0) for t in targets)]:
            if sid in graph.symbols:
                by_name.setdefault(self._name(sid), []).append((sid, hops))
        found: dict[str, list[tuple[int, int, object, list[tuple[str, int]]]]] = {}  # function -> (round, hops, call, candidates) of each call
        searched: set[str] = set()
        proofs: dict[str, tuple] = {}
        fresh = sorted(by_name)
        for rnd in range(1, MAX_ROUNDS + 1):
            added: set[str] = set()
            for name in fresh:
                searched.add(name)
                for call in by_called.get(name, ()):
                    caller = call.caller
                    if caller in distance or caller in targets:
                        continue  # reached by edges already: its tests are in the lists
                    calls = found.setdefault(caller, [])
                    if any(c[2] is call for c in calls):
                        continue
                    proof = proofs.get(call.reason)
                    if proof is None:
                        proof = proofs[call.reason] = self._proof(call.reason)
                    candidates = [c for c in by_name[name] if self._compatible(proof, c[0])]  # the ones the call's own reason does not rule out
                    if not candidates:
                        if not calls:
                            del found[caller]
                        continue
                    hops = min(h for _, h in candidates)
                    calls.append((rnd, hops, call, candidates))
                    if len(calls) == 1 and not self._is_test(caller):  # a test is called by nothing, so its name is no name to look for
                        own = self._name(caller)
                        by_name.setdefault(own, []).append((caller, hops + 1))
                        added.add(own)  # (a name looked for already is looked for again: this caller may be what an earlier call could not be)
            fresh = sorted(added)
            if not fresh:
                break

        def first_call(caller: str):
            return min(found[caller], key=lambda c: (c[0], c[1], c[2].line))

        def what_of(candidates: list[tuple[str, int]]) -> str:
            ranked = sorted(candidates, key=lambda c: (c[1], c[0]))
            what = ", or ".join(f"`{sid}`" for sid, _ in ranked[:2])
            return what + (f", or one of {len(candidates) - 2} more" if len(candidates) > 2 else "")

        work = [0]
        gave_up = False

        def walk(helper: str) -> dict[str, int]:
            """The functions that call `helper` by edges, WALK_DEPTH calls at most, and are tests or run in a test JVM for every test, or sit in
            a test source file and nothing calls: sid -> calls from the helper."""
            nonlocal gave_up
            seen, level, reached = {helper}, [helper], {}
            for steps in range(1, WALK_DEPTH + 1):
                following: list[str] = []
                for sid in level:
                    for edge in graph.callers_index.get(sid, ()):
                        caller = edge.caller
                        if caller in seen or caller not in graph.symbols or caller in distance or caller in targets:
                            continue
                        seen.add(caller)
                        work[0] += 1
                        if work[0] > WORK_LIMIT:
                            gave_up = True
                            return reached
                        if self._runs_in_every_test(caller, test_files):
                            reached[caller] = steps
                            continue
                        if graph.symbols[caller].file in test_files and not graph.callers_index.get(caller):
                            reached[caller] = steps  # nothing calls it: JUnit may, by reflection, and which test does is not known
                        following.append(caller)
                level = following
            return reached

        direct: dict[str, dict] = {}  # what the first round of the search names
        beyond: dict[str, dict] = {}  # what only the repeated rounds find
        for caller in sorted(found):
            rnd, hops, call, candidates = first_call(caller)
            target = direct if rnd == 1 else beyond
            own = self._runs_in_every_test(caller, test_files)
            leads = {} if own else walk(caller)
            if own or (graph.symbols[caller].file in test_files and not leads):  # (the second: a helper of a test source file no test is known to call)
                more = f" ({len(found[caller]) - 1} more such call{'s' if len(found[caller]) > 2 else ''} in it)" if own and len(found[caller]) > 1 else ""
                target[caller] = {
                    "symbol": caller, "line": call.line, "distance": hops + 1, "file": call.file,
                    "reason": UNRESOLVED_CALL.format(
                        called=_called(call.text), line=call.line, why=call.reason[:90], what=what_of(candidates), more=more, tail=self._tail(caller)
                    ),
                }  # fmt: skip
            for sid, steps in sorted(leads.items(), key=lambda kv: (kv[1], kv[0])):
                total = hops + 1 + steps
                if sid in target and target[sid]["distance"] <= total:
                    continue
                target[sid] = {
                    "symbol": sid, "line": call.line, "distance": total, "file": call.file,
                    "reason": VIA_HELPER.format(
                        steps=steps, s="" if steps == 1 else "s", helper=caller, called=_called(call.text), where=f"{call.file}:{call.line}",
                        why=call.reason[:90], what=what_of(candidates), tail=self._tail(sid),
                    ),
                }  # fmt: skip
        beyond = {sid: e for sid, e in beyond.items() if sid not in direct}
        out = dict(direct)
        if len(direct) > CAP or gave_up:
            names = sorted({_called(c[2].text) for calls in found.values() for c in calls if c[0] == 1})
            written = ", ".join(f"`{n}`" for n in names[:3]) + (f" and {len(names) - 3} more names" if len(names) > 3 else "")
            count = len(direct) + len(beyond)
            first = min([*direct.values(), *beyond.values()], key=lambda e: (e["distance"], e["symbol"]))
            reason = GAVE_UP.format(work=work[0], count=count, names=written) if gave_up else TOO_MANY.format(count=count, names=written, symbol=first["symbol"], first=f"{first['file']}:{first['line']}")
            return {"": {"symbol": f"({count} tests and helpers of test sources)", "line": first["line"], "distance": first["distance"], "file": first["file"], "reason": reason}}
        if beyond:
            first = min(beyond.values(), key=lambda e: (e["distance"], e["symbol"]))
            names = sorted({_called(c[2].text) for calls in found.values() for c in calls if c[0] > 1})
            written = ", ".join(f"`{n}`" for n in names[:3]) + (f" and {len(names) - 3} more names" if len(names) > 3 else "")
            out["\0more"] = {
                "symbol": f"({len(beyond)} more tests and helpers of test sources)", "line": first["line"], "distance": first["distance"], "file": first["file"],
                "reason": MORE_ROUNDS.format(count=len(beyond), first=first["symbol"], where=f"{first['file']}:{first['line']}", names=written),
            }  # fmt: skip
        return out



# ---- the cache fingerprint ----------------------------------------------------------------------------------------

BUILD_FILES = ("pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts", "gradle.properties")


def build_files(repo: Path, sources: list[Path]) -> list[str]:
    """Every build file the test ids depend on, repo-relative: the poms and Gradle files in and above each source directory, the poms
    their <parent> and <modules> lead to, and the files that narrow a Maven run. The cache fingerprints them: an edit to one changes
    which tests the build runs."""
    found: set[str] = set()
    seen: set[Path] = set()

    def look(directory: Path) -> None:
        for path in [directory / name for name in BUILD_FILES] + [directory / ".mvn" / name for name in ("maven.config", "jvm.config", "extensions.xml")]:
            try:
                if path.is_file():
                    found.add(path.relative_to(repo).as_posix())
            except (OSError, ValueError):
                continue

    directories = {path.parent for path in sources}
    for directory in directories:
        current = directory
        while current not in seen:
            seen.add(current)
            look(current)
            if current == repo or repo not in current.parents:
                break
            current = current.parent
    look(repo)
    for rel in ("gradlew", "gradle/wrapper/gradle-wrapper.properties"):  # which Gradle check runs decides whether the build needs the JUnit launcher
        if (repo / rel).is_file():
            found.add(rel)
    for rel in _build_source_files(repo):  # a buildSrc (its existence refuses the Gradle build, whatever it holds) changes the ids
        found.add(rel)
    for rel in sorted(found):  # poms the files above reach by <relativePath>, <module> or a Gradle include
        if rel.endswith("pom.xml"):
            _follow_pom(repo, repo / rel, found, 0)
        elif rel.startswith("settings.gradle") or rel.endswith("/settings.gradle") or rel.endswith("/settings.gradle.kts"):
            base = (repo / rel).parent
            try:
                text = (repo / rel).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for name in _gradle_includes(text) or ():
                look(base / name)
    return sorted(found)


def _build_source_files(repo: Path, limit: int = 400) -> list[str]:
    """The files of the repo's buildSrc (any: a plugin written there configures the build), repo-relative, up to `limit`."""
    found: list[str] = []
    root = repo / "buildSrc"
    try:
        if not root.is_dir():
            return found
        for current, dirs, files in os.walk(root):
            dirs[:] = sorted(d for d in dirs if d not in (".gradle", "build", ".git"))
            for name in sorted(files):
                found.append((Path(current) / name).relative_to(repo).as_posix())
                if len(found) >= limit:
                    return found
    except (OSError, ValueError):
        pass
    return found


def _follow_pom(repo: Path, path: Path, found: set[str], depth: int) -> None:
    if depth > 12:
        return
    try:
        import xml.etree.ElementTree as ET

        root = ET.parse(path).getroot()
    except (OSError, ValueError, Exception):  # noqa: BLE001 (an unreadable pom is found by name; the reader says why)
        return
    base = path.parent

    def local(tag):
        return tag.rsplit("}", 1)[-1]

    targets = []
    for child in root:
        if local(child.tag) == "parent":
            for item in child:
                if local(item.tag) == "relativePath":
                    targets.append(base / ((item.text or "").strip() or "../pom.xml"))
                    break
            else:
                targets.append(base / "../pom.xml")
        if local(child.tag) == "modules":
            targets += [base / (m.text or "").strip() for m in child if (m.text or "").strip()]
    for target in targets:
        pom = target / "pom.xml" if target.is_dir() else target
        try:
            resolved = pom.resolve()
            rel = resolved.relative_to(repo).as_posix()
        except (OSError, ValueError):
            continue
        if resolved.is_file() and rel not in found:
            found.add(rel)
            _follow_pom(repo, resolved, found, depth + 1)


# ---- reading a Gradle script: a grammar of the shapes ripple knows, never a list of what to refuse ---------------------------------
#
# A build script is code, and what it says about the test task can be written a hundred ways (`enabled = false`, `isEnabled = false`,
# `setEnabled(false)`, `tasks.getByName('test').enabled = false`, a hook in settings, a plugin that does it). A list of the spellings that
# narrow the run has failed a review, so this is the other way round: the script is split into statements (comments and strings read the way
# Groovy and Kotlin read them), and an id is given only when EVERY statement is one of the shapes below, each read and known to leave which
# tests the `test` task runs alone. A statement that is not on the list, or that holds a method call, a name or a plugin ripple does not know,
# is the reason the build has no ids. The shapes: plugins from GRADLE_PLUGINS; repositories; dependencies on the usual configurations with
# literal arguments; the test task with a framework line and the settings that do not choose tests (GRADLE_TEST_STATEMENTS); the compile
# tasks' encoding and release; the java extension; extension blocks of literals; `def` of a literal.

GRADLE_PLUGINS = {"base", "java", "java-library", "application", "idea", "eclipse", "jacoco", "checkstyle", "pmd", "maven-publish", "signing"}
GRADLE_CONFIGURATIONS = {
    "implementation", "api", "compileOnly", "compileOnlyApi", "runtimeOnly", "testImplementation", "testCompileOnly", "testRuntimeOnly",
    "annotationProcessor", "testAnnotationProcessor",
}  # fmt: skip
GRADLE_PROJECT_VALUES = {"group", "version", "description", "sourceCompatibility", "targetCompatibility", "archivesBaseName", "mainClassName", "status"}
GRADLE_BUILD_DIRECTORY = {"buildDir", "layout.buildDirectory", "layout.buildDirectory.set"}  # (check reads the manifest Gradle itself writes)
# extensions and tasks configured by a block of literals: none of them chooses which tests the test task runs
GRADLE_LITERAL_BLOCKS = {"jacoco", "checkstyle", "pmd", "application", "idea", "eclipse", "wrapper", "jar", "javadoc", "processResources", "ext"}
GRADLE_TEST_STATEMENTS = {  # inside the test task: the statements that do not choose, skip or filter tests, and what each one is
    "useJUnitPlatform": "platform", "useJUnitJupiter": "platform", "useJUnit": "junit4",
    "useTestNG": "other", "useSpock": "other", "useKotlinTest": "other",
    "testLogging": "block", "reports": "block",
    "maxParallelForks": "value", "forkEvery": "value", "failFast": "value", "minHeapSize": "value", "maxHeapSize": "value",
    "jvmArgs": "value", "systemProperty": "value", "systemProperties": "value", "environment": "value", "workingDir": "value",
}  # fmt: skip
GRADLE_TOOLCHAIN_VALUES = {"languageVersion", "vendor", "implementation"}  # (`languageVersion = JavaLanguageVersion.of(21)`, Kotlin's `languageVersion.set(..)`)
GRADLE_COMPILE_OPTIONS = {"encoding", "release", "compilerArgs", "deprecation", "debug", "fork", "incremental", "warnings", "verbose"}
GRADLE_CALLS = {
    "file", "uri", "project", "platform", "enforcedPlatform", "gradleApi", "localGroovy", "listOf", "setOf", "arrayOf", "mutableListOf",
    "JavaLanguageVersion.of",
}  # fmt: skip
GRADLE_DOTTED_VALUES = ("JavaVersion.", "libs.", "TestLogEvent.", "TestExceptionFormat.", "JavaLanguageVersion.", "org.gradle.api.JavaVersion.")
TEST_TASK = re.compile(r"tasks\.test|test|tasks\.(?:named(?:<Test>)?|getByName)\('test'\)|tasks\.withType(?:<Test>|\(Test(?:\.class)?\))(?:\(\))?(?:\.configureEach)?")
COMPILE_TASK = re.compile(r"tasks\.withType(?:<JavaCompile>|\(JavaCompile(?:\.class)?\))(?:\(\))?(?:\.configureEach)?|compileJava|compileTestJava|tasks\.compileJava|tasks\.compileTestJava")
GRADLE_WORD = re.compile(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*")
GRADLE_DYNAMIC = re.compile(r"\$(?:\{\s*[\w.]+\s*\}|[A-Za-z_]\w*)")
GRADLE_PLUGIN_TAILS = {"", "versionS", "version(S)", "applyfalse", "versionSapplyfalse", "version(S)applyfalse"}


def _gradle_tokens(text: str) -> list[tuple]:
    """(kind, value, dynamic, start, end): `str` (its content; dynamic when a double-quoted one holds `$`), `word` (an identifier path, or a
    backtick name), `num`, `op` (one character), `nl`. Comments are dropped the way Groovy and Kotlin drop them, and a `//` inside a string is
    part of the string."""
    out: list[tuple] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in " \t\r":
            i += 1
        elif c == "\n":
            out.append(("nl", "", False, i, i + 1))
            i += 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
        elif c in "'\"":
            quote = c * 3 if text.startswith(c * 3, i) else c
            j, body = i + len(quote), []
            while j < n:
                if text[j] == "\\":
                    body.append(text[j : j + 2])
                    j += 2
                elif text.startswith(quote, j):
                    break
                elif text[j] == "\n" and len(quote) == 1:
                    break
                else:
                    body.append(text[j])
                    j += 1
            content = "".join(body)
            end = j + len(quote) if text.startswith(quote, j) else j
            out.append(("str", content, c == '"' and "$" in content, i, end))
            i = end
        elif c == "`":
            j = text.find("`", i + 1)
            j = n if j < 0 else j
            out.append(("word", text[i + 1 : j], False, i, j + 1))
            i = j + 1
        elif c.isalpha() or c in "_$":
            found = GRADLE_WORD.match(text, i)
            out.append(("word", found.group(0), False, i, found.end()))
            i = found.end()
        elif c.isdigit():
            j = i
            while j < n and (text[j].isalnum() or text[j] in "._"):
                j += 1
            out.append(("num", text[i:j], False, i, j))
            i = j
        else:
            out.append(("op", c, False, i, i + 1))
            i += 1
    return out


def _strip_comments(text: str) -> str:
    """The text with each comment a space, the way Groovy and Kotlin read it: a `//` inside a string is part of the string."""
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if text.startswith("//", i):
            j = text.find("\n", i)
            out.append(" ")
            i = n if j < 0 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            out.append(" ")
            i = n if j < 0 else j + 2
        elif c in "'\"":
            quote = c * 3 if text.startswith(c * 3, i) else c
            j = i + len(quote)
            while j < n and not text.startswith(quote, j) and not (text[j] == "\n" and len(quote) == 1):
                j += 2 if text[j] == "\\" else 1
            out.append(text[i : j + len(quote)])
            i = j + len(quote)
        else:
            out.append(c)
            i += 1
    return "".join(out)


class GStmt:
    """One statement: its items (tokens, and a `block` item holding the statements of a `{ ... }`), and where it is in the text."""

    __slots__ = ("items", "start", "end", "text")

    def __init__(self, items: list[tuple], source: str):
        self.items = items
        self.start, self.end = items[0][3], items[-1][4]
        self.text = " ".join(source[self.start : self.end].split())[:70]

    @property
    def head(self) -> str | None:
        return self.items[0][1] if self.items[0][0] == "word" else None

    @property
    def block(self) -> list["GStmt"] | None:
        return self.items[-1][1] if self.items[-1][0] == "block" else None

    def before_block(self) -> list[tuple]:
        return self.items[:-1] if self.block is not None else self.items

    def shape(self, strings: bool = False) -> str:
        """The items before the block written without blanks: `tasks.withType(Test)`, `include'a','b'`. A string is `S`, or with `strings` its
        text in single quotes; a number is `N`."""
        out = []
        for kind, value, _dynamic, _start, _end in self.before_block():
            if kind == "str":
                out.append("'" + value + "'" if strings else "S")
            elif kind == "num":
                out.append("N")
            else:
                out.append(value if kind in ("word", "op") else "{}")
        return "".join(out)


def _gradle_statements(text: str) -> list[GStmt]:
    tokens = _gradle_tokens(text)
    continues = set(",=+-*/&|?:.([<")  # a line that ends with one of these goes on

    def parse(i: int, top: bool) -> tuple[list[GStmt], int]:
        stmts: list[GStmt] = []
        items: list[tuple] = []
        depth = 0

        def flush() -> None:
            nonlocal items
            if items:
                stmts.append(GStmt(items, text))
            items = []

        while i < len(tokens):
            kind, value, _dynamic, start, end = tokens[i]
            if kind == "op" and value in "([":
                depth += 1
                items.append(tokens[i])
            elif kind == "op" and value in ")]":
                depth = max(0, depth - 1)
                items.append(tokens[i])
            elif kind == "op" and value == "{":
                inner, i = parse(i + 1, False)
                items.append(("block", inner, False, start, tokens[i - 1][4] if i > 0 else end))
                continue
            elif kind == "op" and value == "}":
                if not top:
                    flush()
                    return stmts, i + 1
                items.append(tokens[i])
            elif kind == "op" and value == ";" and depth == 0:
                flush()
            elif kind == "nl":
                if depth == 0 and not (items and items[-1][0] == "op" and items[-1][1] in continues):
                    flush()
            else:
                items.append(tokens[i])
            i += 1
        flush()
        return stmts, i

    return parse(0, True)[0]


class GradleScript:
    """A build script read against the shapes ripple knows (see above): the plugins it applies, the test frameworks it names, the dependencies
    it declares, and the first statement that is not on the list (`unknown`: the statement and the one it sits in)."""

    def __init__(self, text: str):
        self.text = text
        self.plugins: list[str] = []
        self.frameworks: list[str] = []
        self.coordinates: list[str] = []
        self.jupiter_line = False
        self.unknown: tuple[str, str] | None = None
        try:
            self.root(_gradle_statements(text))
        except RecursionError:  # a script nested deeper than any build is
            self.refuse("a script nested too deeply to read", "", None)

    def refuse(self, text: str, where: str, head: str | None) -> None:  # (the first statement ripple does not read; `head` is no longer looked at)
        if self.unknown is None:
            self.unknown = (text, where)

    # -- values: the atoms a statement may hold --

    def values_ok(self, items: list[tuple], at: int = 0) -> int | None:
        """The index after a comma-separated list of value atoms from `at` (strings, numbers, booleans, the dotted names of GRADLE_DOTTED_VALUES, the
        calls of GRADLE_CALLS on values, lists, named arguments `key: value`), or None when anything else is there."""
        i = at
        while True:
            i = self.atom(items, i)
            if i is None:
                return None
            if i < len(items) and items[i][0] == "op" and items[i][1] == ",":
                i += 1
                continue
            return i

    def atom(self, items: list[tuple], i: int) -> int | None:
        if i >= len(items):
            return None
        kind, value, dynamic = items[i][0], items[i][1], items[i][2]
        following = items[i + 1] if i + 1 < len(items) else None
        if kind == "str":
            if dynamic and "$" in GRADLE_DYNAMIC.sub("", value):
                return None  # a `$` that is not a plain reference: it is code
            self.coordinates.append(value)
            return i + 1
        if kind == "num":
            return i + 1
        if kind == "word":
            if value in ("true", "false", "null"):
                return i + 1
            if following is not None and following[0] == "op" and following[1] == ":" and not (i + 2 < len(items) and items[i + 2][1] == ":"):
                return self.atom(items, i + 2)  # a named argument (Groovy): `group: 'a'`
            if following is not None and following[0] == "op" and following[1] == "(":
                if value not in GRADLE_CALLS:
                    return None
                depth, j = 1, i + 2
                while j < len(items) and depth:
                    depth += (items[j][0] == "op" and items[j][1] == "(") - (items[j][0] == "op" and items[j][1] == ")")
                    j += 1
                inner = items[i + 2 : j - 1]
                return None if depth or (inner and self.values_ok(inner) != len(inner)) else j
            if value.startswith(GRADLE_DOTTED_VALUES):
                if value.startswith("libs."):
                    self.coordinates.append("(a version catalogue entry)")
                return i + 1
            return None
        if kind == "op" and value == "[":
            depth, k = 1, i + 1
            while k < len(items) and depth:
                depth += (items[k][0] == "op" and items[k][1] == "[") - (items[k][0] == "op" and items[k][1] == "]")
                k += 1
            inner = items[i + 1 : k - 1]
            return None if depth or (inner and self.values_ok(inner) != len(inner)) else k
        return None

    def assignment_ok(self, stmt: GStmt) -> bool:
        """`name = value`, `name += value`, `name << value`, `name value, value`, `name(value, value)`: values only, and no block."""
        if stmt.block is not None:
            return False
        rest = stmt.items[1:]
        if not rest:
            return True
        if rest[0][0] == "op" and rest[0][1] in "=<+":
            end = 1
            while end < len(rest) and rest[end][0] == "op" and rest[end][1] in "=<+":
                end += 1
            return "".join(r[1] for r in rest[:end]) in ("=", "+=", "<<") and self.values_ok(rest, end) == len(rest)
        if rest[0][0] == "op" and rest[0][1] == "(":
            return rest[-1][0] == "op" and rest[-1][1] == ")" and (len(rest) == 2 or self.values_ok(rest[1:-1]) == len(rest) - 2)
        return rest[0][0] != "op" and self.values_ok(rest) == len(rest)

    # -- the script --

    def root(self, stmts: list[GStmt]) -> None:
        for stmt in stmts:
            head = stmt.head
            shape = stmt.shape(strings=True).replace('"', "'")
            if head in ("import", "package"):
                continue
            if head == "plugins" and stmt.block is not None:
                self.plugins_block(stmt)
            elif head == "apply":
                self.apply(stmt)
            elif head == "repositories" and stmt.block is not None:
                self.literal_block(stmt, stmt, self.repository)
            elif head == "dependencies" and stmt.block is not None:
                self.dependencies_block(stmt)
            elif head in ("def", "val", "var"):
                self.definition(stmt)
            elif (head in GRADLE_PROJECT_VALUES or head in GRADLE_BUILD_DIRECTORY) and self.assignment_ok(stmt):
                continue
            elif head == "testing" and stmt.block is not None and shape == "testing":
                self.testing_block(stmt)
            elif head == "java" and stmt.block is not None and shape == "java":
                self.java_block(stmt)
            elif head in GRADLE_LITERAL_BLOCKS and stmt.block is not None and shape == head:
                self.literal_block(stmt, stmt)
            elif head is not None and re.fullmatch(r"ext\.\w+", head) and self.assignment_ok(stmt):
                continue
            elif stmt.block is not None and TEST_TASK.fullmatch(shape):
                self.test_block(stmt)
            elif stmt.block is not None and COMPILE_TASK.fullmatch(shape):
                self.compile_block(stmt)
            else:
                self.refuse(stmt.text, "", head)

    def definition(self, stmt: GStmt) -> None:
        """`def x = 'literal'`, `val x = "literal"`, `val x: String = ..`."""
        for k, item in enumerate(stmt.items):
            if item[0] == "op" and item[1] == "=":
                if self.values_ok(stmt.items, k + 1) == len(stmt.items):
                    return
                break
        self.refuse(stmt.text, "", stmt.head)

    def literal_block(self, stmt: GStmt, outer: GStmt, special=None) -> None:
        """A block of names with literal values, or blocks of the same: an extension, or a task that configures itself."""
        for child in stmt.block or ():
            if special is not None and special(child, outer):
                continue
            if child.head is None:
                self.refuse(child.text, outer.text, None)
            elif child.block is not None:
                if len(child.before_block()) > 1 and not self.assignment_ok(GStmt(child.before_block(), self.text)):
                    self.refuse(child.text, outer.text, child.head)
                else:
                    self.literal_block(child, outer, special)
            elif not self.assignment_ok(child):
                self.refuse(child.text, outer.text, child.head)

    def java_block(self, stmt: GStmt) -> None:
        """`java { toolchain { languageVersion = JavaLanguageVersion.of(21) }; sourceCompatibility = ..; withSourcesJar() }`: the shapes of the Java
        extension that say which JDK compiles and what jars are built. The extension also holds `sourceSets`, where `test { java { exclude .. } }`
        (and `srcDirs`, `include`, `setSrcDirs`) chooses the classes the test task finds, so nothing else is read as harmless."""
        for child in stmt.block or ():
            if child.head == "toolchain" and child.block is not None and child.shape() == "toolchain":
                for line in child.block:
                    if (line.head or "").split(".")[0] not in GRADLE_TOOLCHAIN_VALUES or not self.assignment_ok(line):
                        self.refuse(line.text, child.text, line.head)
            elif child.head in ("sourceCompatibility", "targetCompatibility") and self.assignment_ok(child):
                continue
            elif child.head in ("withSourcesJar", "withJavadocJar") and child.block is None and self.assignment_ok(child):
                continue
            else:
                self.refuse(child.text, stmt.text, child.head)

    def repository(self, child: GStmt, outer: GStmt) -> bool:
        return child.head in ("mavenCentral", "mavenLocal", "google", "gradlePluginPortal", "jcenter") and child.block is None

    def plugins_block(self, stmt: GStmt) -> None:
        for child in stmt.block or ():
            items = child.items
            if child.block is not None:
                self.refuse(child.text, stmt.text, child.head)
            elif child.head == "id":
                k = 1
                if k < len(items) and items[k][0] == "op" and items[k][1] == "(":
                    k += 1
                if k < len(items) and items[k][0] == "str" and not items[k][2]:
                    name, k = items[k][1], k + 1
                    if k < len(items) and items[k][0] == "op" and items[k][1] == ")":
                        k += 1
                    tail = "".join("S" if i[0] == "str" else i[1] for i in items[k:])
                    if tail in GRADLE_PLUGIN_TAILS:
                        self.plugins.append(name)
                        continue
                self.refuse(child.text, stmt.text, "id")
            elif len(items) == 1 and child.head is not None and "." not in child.head:
                self.plugins.append(child.head)  # Kotlin: `java`, `application`, `java-library`
            else:
                self.refuse(child.text, stmt.text, child.head)

    def apply(self, stmt: GStmt) -> None:
        shape = stmt.shape()
        strings = [i[1] for i in stmt.items if i[0] == "str" and not i[2]]
        if stmt.block is None and re.fullmatch(r"applyplugin:S|apply\(plugin=S\)|apply\(plugin:S\)", shape) and len(strings) == 1:
            self.plugins.append(strings[0])
        else:
            self.refuse(stmt.text, "", "apply")

    def dependencies_block(self, stmt: GStmt) -> None:
        for child in stmt.block or ():
            if child.head not in GRADLE_CONFIGURATIONS or child.block is not None:
                self.refuse(child.text, stmt.text, child.head)
                continue
            rest = child.items[1:]
            if rest and rest[0][0] == "op" and rest[0][1] == "(" and rest[-1][0] == "op" and rest[-1][1] == ")":
                rest = rest[1:-1]
            if not rest or self.values_ok(rest) != len(rest):
                self.refuse(child.text, stmt.text, child.head)

    def test_block(self, stmt: GStmt) -> None:
        for child in stmt.block or ():
            kind = GRADLE_TEST_STATEMENTS.get(child.head or "")
            if kind is None:
                self.refuse(child.text, stmt.text, child.head)
            elif kind in ("platform", "junit4", "other"):
                self.framework_line(child, stmt)
            elif kind == "block":
                if child.block is None:
                    self.refuse(child.text, stmt.text, child.head)
                else:
                    self.literal_block(child, stmt)
            elif not self.assignment_ok(child):
                self.refuse(child.text, stmt.text, child.head)

    def testing_block(self, stmt: GStmt) -> None:
        """`testing { suites { test { useJUnitJupiter('5.11.3'); dependencies { .. } } } }`, what `gradle init` writes: the default suite only."""
        for child in stmt.block or ():
            if child.head != "suites" or child.block is None or child.shape() != "suites":
                self.refuse(child.text, stmt.text, child.head)
                continue
            for suite in child.block:
                if suite.head != "test" or suite.block is None or suite.shape() != "test":
                    self.refuse(suite.text, child.text, suite.head)
                    continue
                for line in suite.block:
                    if line.head == "dependencies" and line.block is not None and line.shape() == "dependencies":
                        self.dependencies_block(line)
                    elif GRADLE_TEST_STATEMENTS.get(line.head or "") in ("platform", "junit4", "other"):
                        self.framework_line(line, suite)
                    else:
                        self.refuse(line.text, suite.text, line.head)

    def framework_line(self, child: GStmt, outer: GStmt) -> None:
        rest = child.before_block()[1:]
        arguments = [r for r in rest if r[0] not in ("op",)]
        if child.block:  # `useJUnitPlatform { includeTags 'fast' }`: what is inside chooses tests
            self.refuse(child.block[0].text, child.text, child.head)
        elif len(arguments) > 1 or any(r[0] not in ("op", "str") for r in rest):
            self.refuse(child.text, outer.text, child.head)
        else:
            self.frameworks.append(GRADLE_TEST_STATEMENTS[child.head])
            self.jupiter_line = self.jupiter_line or child.head == "useJUnitJupiter"

    def compile_block(self, stmt: GStmt) -> None:
        for child in stmt.block or ():
            parts = (child.head or "").split(".")
            allowed = (parts[0] == "options" and len(parts) > 1 and parts[1] in GRADLE_COMPILE_OPTIONS) or child.head in ("sourceCompatibility", "targetCompatibility")
            if not allowed or not self.assignment_ok(child):
                self.refuse(child.text, stmt.text, child.head)


class GradleSettings:
    """A settings script: `rootProject.name = 'x'` and `include 'a', ':b:c'` (or `include("a")`) are what it may say, and nothing else."""

    def __init__(self, text: str):
        self.includes: list[str] = []
        self.unknown: str | None = None
        for stmt in _gradle_statements(text):
            shape = stmt.shape()
            strings = [i[1] for i in stmt.items if i[0] == "str" and not i[2]]
            if stmt.head in ("import", "package"):
                continue
            if stmt.block is None and shape == "rootProject.name=S":
                continue
            if stmt.block is None and stmt.head == "include" and re.fullmatch(r"include(?:\(S(?:,S)*\)|S(?:,S)*)", shape) and len(strings) == shape.count("S"):
                self.includes += strings
                continue
            if self.unknown is None:
                self.unknown = stmt.text


def _gradle_includes(text: str) -> list[str] | None:
    """The project directories a settings script includes (`include 'a', ':b:c'`, over several lines too), or None when a statement of it is not
    one ripple knows."""
    settings = GradleSettings(text)
    if settings.unknown is not None:
        return None
    return [q.strip(":").replace(":", "/") for q in settings.includes]


# ---- the build: what runs the tests, and how check is going to ask -----------------------------------------------------


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _version(text: str) -> tuple[int, int] | None:
    found = re.match(r"^(\d+)\.(\d+)", text.strip())
    return (int(found.group(1)), int(found.group(2))) if found else None


class Located:
    """What the build says of one test file: its module (as java_check.parse_wants will see it), why a JUnit 5 or a JUnit 4 or 3
    test of it has no id (None: it may have one), and how the build picks the classes it runs."""

    def __init__(self, module, tool: str, jupiter: str | None, junit4: str | None):
        self.module, self.tool, self.jupiter, self.junit4 = module, tool, jupiter, junit4

    def selects(self, name: str) -> str | None:
        """Why the build does not run a top-level class of this simple name (None: it does)."""
        from . import java_check as jc

        if self.tool == "maven" and "$" in name:
            return (
                f"surefire's default excludes (`**/*$*`) drop a class whose name has a `$` ({name}), so `mvn test` never runs it "
                "(check would run it by name, and a green check would prove nothing about the build)"
            )
        if self.tool == "maven" and not jc.default_pattern(name):
            return (
                f"surefire's default includes (Test*, *Test, *Tests, *TestCase) do not match {name}, so `mvn test` never runs it "
                "(check would run it by name, and a green check would prove nothing about the build)"
            )
        return None


class Build:
    """The build of a repo as `check` will run it: Maven (java_check.find_project) or Gradle (a script ripple can read whole).
    `refusal` is why no test has an id at all; `locate(rel)` answers per file."""

    def __init__(self, repo: Path):
        from . import java_check as jc

        self.repo, self.jc = repo, jc
        self.tool: str | None = None
        self.refusal: str | None = None
        self.project = None
        self.gradle: dict[str, tuple[str | None, str | None, str | None]] = {}
        self.scripts: dict[str, GradleScript] = {}
        self._memo: dict[str, object] = {}
        self._poms: dict = {}
        try:
            self.tool = jc.build_tool(repo)
            if self.tool == "maven":
                self.project = jc.find_project(repo)
                mvn = self._mvn_why()  # (not jc.hazards: it names a -Dsurefire.<anything>, `surefire.version` too, and no -P or flag)
                if mvn:
                    self.refusal = mvn + ": that can narrow or skip tests"
            else:
                self._read_gradle()
        except ValueError as error:
            self.refusal = str(error)
        except Exception as error:  # noqa: BLE001 (a build ripple cannot read costs the ids, never the index)
            self.refusal = f"reading the build failed ({type(error).__name__}: {error})"

    # -- Gradle --

    def _read_gradle(self) -> None:
        repo = self.repo
        if (repo / "buildSrc").exists():
            self.refusal = "the build has a buildSrc, whose plugins may configure the test task"
            return
        settings = next((repo / n for n in ("settings.gradle", "settings.gradle.kts") if (repo / n).is_file()), None)
        text = ""
        if settings is not None:
            try:
                text = settings.read_text(encoding="utf-8", errors="replace")
            except OSError as error:
                self.refusal = f"{settings.name} could not be read ({error.strerror})"
                return
        parsed = GradleSettings(text)
        if parsed.unknown is not None:
            self.refusal = (
                f"{settings.name if settings else 'settings'} says `{parsed.unknown}`, which ripple does not know to leave the projects, their plugins "
                "and their tests alone (a statement of settings can include another build, change a project or hook into every task)"
            )
            return
        included = _gradle_includes(text) or []
        directories = ["", *dict.fromkeys(included)]
        for directory in directories:
            self.gradle[directory] = self._gradle_project(directory, multi=len(directories) > 1)
        for directory, script in self.scripts.items():
            if script.unknown is not None and len(directories) > 1:  # (any statement ripple does not read may reach another project: `configure(..)`, a task path, a hook)
                statement, outer = script.unknown
                self.refusal = (
                    f"the build script of {directory or 'the root project'} of a multi-project build says `{statement}`"
                    + (f" (in `{outer}`)" if outer else "")
                    + ", which may configure other projects or their tasks (`project(..)`, `configure(..)`, `allprojects`, a task path), and ripple does not read that"
                )
                return

    def _wrapper_before_9(self) -> bool:
        """Whether `check` will run a Gradle older than 9: the repo has a `gradlew` (the one check prefers, gradle_check.choose_tool) and the
        wrapper properties pin a distribution `gradle-<major>.<minor>-bin|all.zip` of major 8 or below. Without a wrapper check takes the `gradle`
        on PATH, whose version ripple does not know; a distribution it cannot read is not known either."""
        memo = self._memo.get("wrapper<9")
        if memo is None:
            memo = False
            try:
                if (self.repo / "gradlew").is_file():
                    text = (self.repo / "gradle" / "wrapper" / "gradle-wrapper.properties").read_text(encoding="utf-8", errors="replace")
                    found = re.search(r"^distributionUrl\s*=\s*\S*?/gradle-(\d+)(?:\.\d+)*(?:-[\w.]+)*-(?:bin|all)\.zip\s*$", text, re.M)
                    memo = found is not None and int(found.group(1)) < 9
            except (OSError, ValueError):
                memo = False
            self._memo["wrapper<9"] = memo
        return bool(memo)

    def _script(self, directory: str) -> GradleScript | str:
        """The script of a project read against the shapes ripple knows, or why there is none."""
        base = self.repo / directory if directory else self.repo
        where = directory or "the root project"
        names = [n for n in ("build.gradle", "build.gradle.kts") if (base / n).is_file()]
        if len(names) != 1:
            return f"{where} has no single build script ripple can read (build.gradle or build.gradle.kts)"
        try:
            script = GradleScript((base / names[0]).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return f"the build script of {where} could not be read"
        self.scripts[directory] = script
        return script

    def _gradle_project(self, directory: str, multi: bool) -> tuple[str | None, str | None, str | None]:
        """(why none of the project's tests has an id, why a JUnit 5 one has none, why a JUnit 4 or 3 one has none)."""
        where = directory or "the root project"
        script = self._script(directory)
        if isinstance(script, str):
            return (script, None, None)
        if script.unknown is not None and not (multi and not directory):
            statement, outer = script.unknown
            return (
                f"the build script of {where} says `{statement}`" + (f" (in `{outer}`)" if outer else "")
                + ", which ripple does not know to leave the test task alone: it may change which tests the task runs",
                None, None,
            )  # fmt: skip
        plugins = set(script.plugins)
        unknown = sorted(plugins - GRADLE_PLUGINS)
        if unknown:
            return (f"the build script of {where} applies the plugin {unknown[0]}, which may configure the test task", None, None)
        if not plugins & {"java", "java-library", "application"}:
            return (f"the build script of {where} does not apply the java plugin in a form ripple reads (`id 'java'`), so it is not known to have a test task", None, None)
        kinds = set(script.frameworks)
        if "other" in kinds:
            return (f"the build script of {where} selects a test framework ripple does not model", None, None)
        if len(kinds) > 1:
            return (f"the build script of {where} selects more than one test framework", None, None)
        framework = next(iter(kinds)) if kinds else "junit4"
        dependencies = " ".join(script.coordinates)
        engine = bool(re.search(r"junit-jupiter(?![\w\-])|junit-jupiter-engine", dependencies)) or script.jupiter_line
        vintage = "junit-vintage-engine" in dependencies
        launcher = "junit-platform-launcher" in dependencies or script.jupiter_line or self._wrapper_before_9()  # (Gradle 9 cannot start the test task without it: `useJUnitJupiter` adds it; Gradle 8 loads its own)
        if framework == "platform" and engine and not launcher:
            why = f"the build script of {where} uses the JUnit Platform and ripple does not see junit-platform-launcher in its dependencies, without which Gradle 9 cannot start the test task"
            return (None, why, why)
        if framework == "platform":
            jupiter = None if engine else f"the build script of {where} uses the JUnit Platform and ripple does not see the Jupiter engine in its dependencies (junit-jupiter), so a JUnit 5 test may never be discovered"
            junit4 = None if vintage else f"the test task of {where} uses the JUnit Platform without junit-vintage-engine, so a JUnit 4 test is never run"
        else:
            jupiter = f"the test task of {where} uses JUnit 4 (the script has no useJUnitPlatform(), which is Gradle's default), so a JUnit 5 test is never discovered"
            junit4 = None
        return (None, jupiter, junit4)

    # -- Maven --

    def locate(self, rel: str):
        """A Located for the file, or the reason no test of it has an id."""
        if self.refusal is not None:
            return NO_BUILD.format(why=self.refusal)
        if rel not in self._memo:
            self._memo[rel] = self._locate(rel)
        return self._memo[rel]

    def _locate(self, rel: str):
        jc = self.jc
        if self.tool == "gradle":
            holders = [d for d in self.gradle if jc._within(rel, d)]
            if not holders:
                return NO_BUILD.format(why=f"{rel} is not in any project of the Gradle build")
            directory = max(holders, key=len)
            why, jupiter, junit4 = self.gradle[directory]
            root = f"{directory}/src/test/java".strip("/")
            if why is not None:
                return NO_BUILD.format(why=why)
            if not jc._within(rel, root):
                return OUTSIDE.format(rel=rel, roots=root)
            return Located(jc.Module(directory, "", (root,)), "gradle", jupiter, junit4)
        module = self.project.module_of(rel)
        if module is None or not any(jc._within(rel, root) for root in module.test_roots):
            return OUTSIDE.format(rel=rel, roots=", ".join(module.test_roots) if module else "src/test/java")
        why, jupiter, junit4 = self._maven_module(module)
        if why is not None:
            return NO_BUILD.format(why=why)
        return Located(module, "maven", jupiter, junit4)

    def _maven_module(self, module) -> tuple[str | None, str | None, str | None]:
        key = "module:" + module.dir
        if key in self._memo:
            return self._memo[key]
        found = self._memo[key] = self._read_module(module)
        return found

    # What may be in a pom and leave `mvn test` alone is a list of shapes (the POM_*, BUILD_*, INERT_PLUGINS, COMPILER_KEYS and SUREFIRE_KEYS above,
    # and the properties the plugins read, READ_BY_THE_TEST_RUN): an element, a plugin, a configuration key or a property that is on none of them is
    # the reason a module has no ids, never something that is looked for and left out.

    def _live_profiles(self, pom):
        """The profiles of a pom that may be on: every one with an <activation> (a property, a JDK, an OS or a file may turn it on). One with none is
        on only for a `-P`, which .mvn/ is read for."""
        profiles = self.jc._child(pom, "profiles")
        return [p for p in (profiles if profiles is not None else ()) if _local(p.tag) == "profile" and self.jc._child(p, "activation") is not None]

    def _plugins_of(self, pom):
        """(plugin, whether it is only managed) for every <plugin> the build of a pom (and of a profile that may be on) names, in <plugins> or in
        <pluginManagement>."""
        jc = self.jc
        for holder in (pom, *self._live_profiles(pom)):
            build = jc._child(holder, "build")
            if build is None:
                continue
            for parent, managed in ((build, False), (jc._child(build, "pluginManagement"), True)):
                plugins = jc._child(parent, "plugins") if parent is not None else None
                yield from ((p, managed) for p in (plugins if plugins is not None else ()) if _local(p.tag) == "plugin")

    def _properties_of(self, pom) -> dict[str, str]:
        found: dict[str, str] = {}
        for holder in (pom, *self._live_profiles(pom)):
            for block in holder:
                if _local(block.tag) == "properties":
                    for item in block:
                        found[_local(item.tag)] = (item.text or "").strip()
        return found

    def _shapes_why(self, pom, where: str, own: bool) -> str | None:
        """Why a pom has an element ripple does not know to leave the tests alone (None: every element is a shape on the lists). `own`: it is the
        pom of the module itself, not a parent's (whose packaging is `pom` and says nothing of the module's)."""
        jc = self.jc
        for child in pom:
            tag = _local(child.tag)
            if tag not in POM_ELEMENTS:
                return f"a pom of {where} has <{tag}>, which ripple does not know to leave the tests alone"
            if tag == "build":
                for item in child:
                    if _local(item.tag) not in BUILD_ELEMENTS:
                        return f"a pom of {where} has <build><{_local(item.tag)}>, which ripple does not know to leave the tests alone (an extension changes the lifecycle itself)"
            if tag == "profiles":
                for profile in child:
                    for item in profile:
                        if _local(item.tag) not in PROFILE_ELEMENTS:
                            return f"a pom of {where} has <profile><{_local(item.tag)}>, which ripple does not know to leave the tests alone"
                        if _local(item.tag) == "build":
                            for sub in item:
                                if _local(sub.tag) not in BUILD_ELEMENTS:
                                    return f"a pom of {where} has <profile><build><{_local(sub.tag)}>, which ripple does not know to leave the tests alone"
        packaging = jc._text(pom, "packaging") if own else ""
        if packaging == "pom":
            return f"{where} has packaging pom, which has no test phase"
        if packaging not in PACKAGINGS:
            return f"{where} has packaging {packaging}, whose lifecycle ripple does not know to run the tests the way a jar's does"
        return None

    def _property_why(self, name: str, where: str, source: str) -> str | None:
        if name in READ_BY_THE_TEST_RUN and name not in INERT_PROPERTIES:
            return f"{source} of {where} sets the property {name}, which the test run reads, and which can narrow, skip or redirect it"
        return None

    def _configuration_why(self, configuration, allowed: set[str], who: str, where: str) -> str | None:
        for key_element in configuration if configuration is not None else ():
            if _local(key_element.tag) not in allowed:
                return f"a pom of {where} configures {who}'s <{_local(key_element.tag)}>, which may change which tests run"
        return None

    def _surefire_why(self, plugin, where: str, resolve) -> str | None:
        jc = self.jc
        for item in plugin:
            if _local(item.tag) not in ("groupId", "artifactId", "version", "configuration", "executions", "dependencies", "inherited"):
                return f"a pom of {where} gives surefire a <{_local(item.tag)}>, which ripple does not know to leave the tests alone"
        version = resolve(jc._text(plugin, "version"))
        if jc._child(plugin, "version") is not None and (_version(version) is None or _version(version) < (2, 22)):
            return f"a pom of {where} pins surefire to {version or 'a version ripple cannot read'}: before 2.22 it does not run JUnit 5"
        if jc._child(plugin, "dependencies") is not None:
            return f"a pom of {where} gives surefire its own dependencies (a provider), which ripple does not model"
        why = self._configuration_why(jc._child(plugin, "configuration"), SUREFIRE_KEYS, "surefire", where)
        if why:
            return why
        executions = jc._child(plugin, "executions")
        for execution in executions if executions is not None else ():
            if _local(execution.tag) != "execution":
                continue
            name = jc._text(execution, "id")
            for item in execution:
                if _local(item.tag) not in ("id", "goals", "configuration", "inherited"):
                    what = "moves it to another phase (`none` skips it, a later phase runs it after `mvn test` is over)" if _local(item.tag) == "phase" else "sets something ripple does not read"
                    return f"a pom of {where} gives the surefire execution {name or 'unnamed'} a <{_local(item.tag)}>, which {what}"
            goals = [(g.text or "").strip() for g in (jc._child(execution, "goals") if jc._child(execution, "goals") is not None else ())]
            if name != "default-test" and "test" in goals:
                return f"a pom of {where} binds a second surefire execution ({name or 'unnamed'}), which also runs on every `mvn test`: a run of one id also runs what it runs"
            if name == "default-test" or "test" in goals:
                why = self._configuration_why(jc._child(execution, "configuration"), SUREFIRE_KEYS, "surefire", where)
                if why:
                    return why
        return None

    def _compiler_why(self, plugin, where: str) -> str | None:
        jc = self.jc
        for item in plugin:
            if _local(item.tag) not in ("groupId", "artifactId", "version", "configuration", "executions", "inherited"):
                return f"a pom of {where} gives the compiler plugin a <{_local(item.tag)}>, which ripple does not know to leave the tests alone"
        why = self._configuration_why(jc._child(plugin, "configuration"), COMPILER_KEYS, "the compiler plugin", where)
        if why:
            return why
        executions = jc._child(plugin, "executions")
        for execution in executions if executions is not None else ():
            for item in execution:
                if _local(item.tag) not in ("id", "goals", "configuration", "inherited"):
                    return f"a pom of {where} gives a compiler execution a <{_local(item.tag)}>, which can leave the test sources out of the build"
            why = self._configuration_why(jc._child(execution, "configuration"), COMPILER_KEYS, "the compiler plugin", where)
            if why:
                return why
        return None

    def _mvn_why(self) -> str | None:
        """Why the files of .mvn/ leave no id: an option or property that chooses modules, profiles, files or tests (None: they say nothing of the
        kind). maven.config may hold the flags of MVN_FLAGS and -D of a property the test run does not read; jvm.config the JVM's own options."""
        found = []
        extensions = self.repo / ".mvn" / "extensions.xml"
        if extensions.exists():
            found.append(".mvn/extensions.xml loads a Maven extension, which can change any part of the build")
        for name in ("maven.config", "jvm.config"):
            try:
                text = (self.repo / ".mvn" / name).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            try:
                tokens = shlex.split(text)
            except ValueError:
                found.append(f".mvn/{name} could not be read as arguments")
                continue
            i = 0
            while i < len(tokens):
                token = tokens[i]
                i += 1
                if token == "-D" and i < len(tokens):
                    token, i = "-D" + tokens[i], i + 1
                if token.startswith("-D"):
                    why = self._property_why(token[2:].split("=", 1)[0], "the build", f".mvn/{name}")
                    if why:
                        found.append(why)
                elif re.match(r"-P|--activate-profiles", token):
                    found.append(f".mvn/{name} activates profiles")
                elif name == "maven.config" and (token in MVN_FLAGS or (token.startswith("-T") and (token == "-T" or token[2:].replace("C", "").isdigit()))):
                    i += token == "-T"
                elif name == "jvm.config" and token.startswith(("-X", "--add-")):
                    i += token in ("--add-opens", "--add-exports", "--add-modules", "--add-reads")
                else:
                    if token.startswith("-") and i < len(tokens) and not tokens[i].startswith("-"):
                        token, i = f"{token} {tokens[i]}", i + 1  # (`-pl b`, `-f other/pom.xml`)
                    found.append(f".mvn/{name} has `{token}`, which ripple does not know to leave the tests alone")
        return "; ".join(found) if found else None

    def _read_module(self, module) -> tuple[str | None, str | None, str | None]:
        jc = self.jc
        where = module.dir or "the root module"
        chain = jc._pom_chain(self.repo, module.dir, self._poms)
        if not chain:
            return (f"the pom of {where} could not be read", None, None)
        parent = jc._child(chain[-1][1], "parent")
        if parent is not None:
            name = ":".join(jc._text(parent, tag) for tag in ("groupId", "artifactId", "version"))
            return (f"the poms of {where} lead to a parent ({name}) that is not in the repo, and it may configure surefire (includes, excludes, skip) or the compiler", None, None)
        for _path, pom in chain:
            build = jc._child(pom, "build")
            for name in ("directory", "outputDirectory", "testOutputDirectory"):
                if build is not None and jc._child(build, name) is not None:
                    return (f"a pom of {where} moves the build's <{name}>, and check reads surefire's reports from target/ only", None, None)
        for number, (_path, pom) in enumerate(chain):
            why = self._shapes_why(pom, where, own=number == 0)
            if why:
                return (why, None, None)
        properties: dict[str, str] = {}
        for _path, pom in reversed(chain):
            properties.update(self._properties_of(pom))
        for name in properties:
            why = self._property_why(name, where, "a pom")
            if why:
                return (why, None, None)

        def resolve(text: str) -> str:
            found = re.fullmatch(r"\$\{([\w.\-]+)\}", text.strip())
            return properties.get(found.group(1), "") if found else text.strip()

        def key_of(plugin) -> tuple[str, str]:
            return jc._text(plugin, "groupId") or "org.apache.maven.plugins", jc._text(plugin, "artifactId")

        # <pluginManagement> only fixes the version and settings of a plugin some <plugins> (or the lifecycle) applies: one that no pom of the chain
        # lists in <plugins> and a jar module's `mvn test` does not bind (resources, compiler, surefire) never runs. Another packaging binds others.
        applied = {key_of(p) for _path, pom in chain for p, only_managed in self._plugins_of(pom) if not only_managed} | LIFECYCLE_PLUGINS
        jar_lifecycle = jc._text(chain[0][1], "packaging") in ("", "jar")
        for _path, pom in chain:
            for plugin, only_managed in self._plugins_of(pom):
                if only_managed and jar_lifecycle and key_of(plugin) not in applied and jc._text(plugin, "extensions") != "true":
                    continue
                group, artifact = key_of(plugin)
                if jc._text(plugin, "extensions") == "true":
                    return (f"a pom of {where} loads {group}:{artifact} as an extension, which can change the lifecycle itself", None, None)
                if (group, artifact) == ("org.apache.maven.plugins", "maven-surefire-plugin"):
                    why = self._surefire_why(plugin, where, resolve)
                elif (group, artifact) == ("org.apache.maven.plugins", "maven-compiler-plugin"):
                    why = self._compiler_why(plugin, where)
                elif (group, artifact) in INERT_PLUGINS:
                    why = None
                else:
                    why = (
                        f"a pom of {where} applies the plugin {group}:{artifact}, which ripple does not know to leave the tests alone "
                        "(a plugin can skip tests, add test sources, set a property surefire reads or run them twice)"
                    )
                if why:
                    return (why, None, None)
        deps = []
        managed: dict[tuple[str, str], str] = {}
        for _path, pom in chain:
            for d in jc._dependencies(pom):
                deps.append((jc._text(d, "groupId"), jc._text(d, "artifactId"), resolve(jc._text(d, "version"))))
            for block in pom.iter():
                if _local(block.tag) == "dependencyManagement":
                    for d in block.iter():
                        if _local(d.tag) == "dependency":
                            managed.setdefault((jc._text(d, "groupId"), jc._text(d, "artifactId")), resolve(jc._text(d, "version")))
        artifacts = {(g, a) for g, a, _ in deps}
        if any(a == "testng" or g == "org.testng" for g, a in artifacts):
            return (None, TESTNG, TESTNG)
        jupiter = None  # the test compiles against Jupiter, so it is on the class path, and surefire 2.22+ then picks the JUnit Platform
        if any(g == "org.junit.vintage" and a == "junit-vintage-engine" for g, a in artifacts):
            junit4 = None
        else:
            junit4 = self._plain_junit4(module, chain, deps, managed, where)
        return (None, jupiter, junit4)

    def _repo_dependencies(self, module, seen: set[str]) -> list[tuple[str, str, str]]:
        """What the modules of this build that `module` depends on put on its class path: their own dependencies that are not test or provided
        scope (those are not inherited), and theirs in turn."""
        jc = self.jc
        found: list[tuple[str, str, str]] = []
        for directory, _test_jar in module.depends:
            if directory in seen:
                continue
            seen.add(directory)
            other = next((m for m in self.project.modules if m.dir == directory), None)
            chain = jc._pom_chain(self.repo, directory, self._poms) if other is not None else []
            for _path, pom in chain:
                for d in jc._dependencies(pom):
                    if jc._text(d, "scope") not in ("test", "provided"):
                        found.append((jc._text(d, "groupId"), jc._text(d, "artifactId"), jc._text(d, "version")))
            if other is not None:
                found += self._repo_dependencies(other, seen)
        return found

    def _plain_junit4(self, module, chain, deps, managed, where: str) -> str | None:
        """Why a JUnit 4 or 3 test of the module is not known to run: surefire runs it with its JUnit 4 provider only when the JUnit
        Platform is not on the class path, and a dependency ripple does not know may bring it (spring-boot-starter-test does), and so does one a
        module of this build brings (what it depends on is on this module's class path too)."""
        base = f"{where} has no junit-vintage-engine, and "
        if not any(g == "junit" and a == "junit" for g, a, _ in deps):
            return base + "no direct dependency on junit:junit, so which provider surefire uses for a JUnit 4 or 3 test is not known"
        version = next((v for g, a, v in deps if g == "junit" and a == "junit" and v), "") or managed.get(("junit", "junit"), "")
        if _version(version) is None or _version(version) < (4, 0):
            return base + f"junit:junit {version or '(version not readable)'} is not provably 4.0 or later"
        known = {m.artifact for m in self.project.modules if m.artifact}
        for g, a, _v in [*deps, *self._repo_dependencies(module, {module.dir})]:
            if "jupiter" in a or "junit-platform" in a or g.startswith("org.junit"):
                return base + f"{g}:{a} puts the JUnit Platform on the class path, where surefire runs no JUnit 4 test without the vintage engine"
            if a in known or any(g == p or g.startswith(p) for p in PLAIN_GROUPS):
                continue
            return base + f"{g}:{a} is a dependency ripple does not know to leave the JUnit Platform out of the class path (it may bring it, and then surefire runs no JUnit 4 test)"
        return None


# ---- the methods ---------------------------------------------------------------------------------------------------

INTEREST = LOOKS | {"BeforeEach", "AfterEach", "BeforeAll", "AfterAll", "Before", "After", "BeforeClass", "AfterClass"}
PRIVATE = "a private test method: JUnit 5 does not discover it, so nothing runs it"
STATIC = "a static test method: JUnit 5 does not discover it, so nothing runs it"
NON_VOID = "a test method that returns {ret}: JUnit 5 does not discover it, so nothing runs it"
SUPPLIED_ONLY = "a test method with the parameter {kind}, which only an extension supplies (a @Test method may take only a TestInfo or a TestReporter): the test fails with a ParameterResolutionException, and ripple cannot tell which extension supplies it"
NO_SOURCE = "a @ParameterizedTest with no argument source ripple can see (an annotation of org.junit.jupiter.params.provider): it runs no invocation"
FACTORY = "a @TestFactory: its tests are made at run time, and a factory that makes none runs nothing and passes, so ripple cannot prove that check runs a test"
TEMPLATE = "a @TestTemplate: its invocations come from an extension at run time, and none being made runs nothing and passes, so ripple cannot prove that check runs a test"
SKIPPED = "@{name}: the build may skip it ({what}), and check treats a skipped test as not run"
RUNNER = "@RunWith{args}: a runner other than JUnit4 decides which tests run and under which names, and ripple does not model one"
INHERITED = (
    "{cls} has subclasses ({names}) that inherit its tests: each test runs once in {cls} and once in each subclass, and check cannot name "
    "an inherited test, so an id would leave those runs out"
)
NOT_CLASS = "{cls} is {what}: its tests run in the classes that extend or implement it, and check cannot name an inherited test"
RECORD_WITH_COMPONENTS = (
    "{cls} is a record with components: JUnit builds a test class with its constructor, and no extension supplies the parameters, so its tests fail "
    "with a ParameterResolutionException"
)
LOCAL = "declared in a method, an initialiser or an enum constant: no build discovers a class like that"
NESTED_MAVEN = "{cls} is a nested class without @Nested: surefire's default excludes (`**/*$*`) never run it (Gradle would), so no one answer is true of the build"
NESTED_GRADLE = "{cls} is a nested class without @Nested: ripple lists none (surefire skips it, Gradle runs it as a class of its own, and check names it by its binary name)"
NESTED_BAD = "{cls} is @Nested and {why}: JUnit 5 does not run it"
OVERLOAD_LEAK = (
    "{cls} overloads the test {name}: JUnit 4 reports an overloaded test with no method name, and then a run of any one method of the "
    "class also runs it (measured on the vintage engine), so no id of this class runs exactly one test"
)
STATIC_SUITE = (
    "{cls} declares a static suite(): JUnit 3 and the vintage engine run what it returns and no other test of the class (only "
    "`return new JUnit4TestAdapter({cls}.class)` is known to return the class's own tests), so an id may run nothing"
)
JUNIT4_NESTED = "a nested class of a JUnit 4 or 3 test: it runs through a runner (Enclosed) or by the build's scan, which differ, and ripple lists none"
JUNIT4_INVALID = "JUnit 4 fails the whole class {cls} before running a test of it ({why}): its tests have no id"
JUNIT3_WARNING = (
    "{cls}.{name} is a test method that is not public: JUnit 3 adds a failing `warning` test for it, and (measured on the vintage engine) it joins "
    "every `#method` run of the class, so no id of this class runs exactly one test"
)
LOOKS_LIKE_JUNIT3 = (
    "a public void {name}() of a class that extends {base}, which is not a class of the repo: if it is (or extends) junit.framework.TestCase the "
    "build runs this as a JUnit 3 test, and ripple cannot read the base"
)
JUNIT3_ONLY = "a method of a JUnit 3 class that is not a public void test*() with no parameters and not static: JUnit 3 does not run it as a test"
TWICE = "annotated for both JUnit 4 and JUnit 5"
MORE_ANNOTATIONS = "more than one test annotation"
ODD_PATH = "the path {rel} has `::` or a control character in it, which no id can carry"
CHECK_REFUSES = "check would refuse the id {given} ({why})"


class Ann:
    """One annotation as written: its name, what it resolves to (fqn, or None with `why`), and its arguments' text."""

    __slots__ = ("written", "fqn", "why", "args")

    def __init__(self, written: str, fqn: str | None, why: str, args: str):
        self.written, self.fqn, self.why, self.args = written, fqn, why, args

    @property
    def simple(self) -> str:
        return self.written.rsplit(".", 1)[-1]


def collect(declarations, resolved, repo: Path) -> tuple[dict[str, str], dict[str, str]]:
    """({symbol id: the id check takes}, {symbol id: why a method that looks like a test, or runs in every test, has none}) for the
    files the Java front end read (java_indexer.Declarations, JavaResolver). Also marks every test source file (a file symbol in
    the second map), which `JavaTestCollection.unlisted` needs."""
    return Collector(declarations, resolved, repo).run()


class Collector:
    def __init__(self, declarations, resolved, repo: Path):
        from . import java_check, java_indexer

        self.d, self.r, self.repo, self.jc, self.ji = declarations, resolved, repo, java_check, java_indexer
        self.build = Build(repo)
        self.ids: dict[str, str] = {}
        self.withheld: dict[str, str] = {}
        self.test_files: set[str] = set()
        self._files: dict[str, object] = {}
        self._composed: dict[str, str | None] = {}
        self._skip_seen: set[str] = set()
        self._class_memo: dict[tuple, str | None] = {}
        self._junit3: dict[int, bool] = {}
        self.composed_names = {t.simple for t in declarations.every_type if t.node.type == "annotation_type_declaration"}
        self.id_classes: set[tuple[str, str]] = set()  # (file, class chain) of every class, and outer class, that holds a test with an id
        self.module_ids: set[str] = set()  # the directory of every module that holds a test with an id
        self.lifecycle: list[tuple[str, str, object]] = []  # (symbol id, @what, class) of the lifecycle methods, worded when every id is known
        self._by_file: dict[str, list] | None = None

    # -- reading annotations --

    def fqn(self, written: str, t, m=None) -> tuple[str | None, str]:
        found = self.r.resolve_type(written, t, m)
        kind = found[0]
        if kind == "repo":
            return found[1].fqn, ""
        if kind == "ext":
            name = found[1]
            if not name.startswith("?."):
                return name, ""
            name = name[2:]
            if "." in name and name[:1].islower():
                return name, ""  # written with its package
            return self.star(name, t)
        return None, found[1] if len(found) > 1 else "not resolved"

    def star(self, name: str, t) -> tuple[str | None, str]:
        """What a simple name that only a star import can supply is: one candidate among the repo's own and JUnit's packages."""
        candidates, unknown = [], []
        for package in t.finfo.ondemand:
            if f"{package}.{name}" in self.d.types:
                candidates.append(f"{package}.{name}")
            elif package in KNOWN_PACKAGES:
                names = KNOWN_PACKAGES[package]
                if names is None or name in names:
                    candidates.append(f"{package}.{name}")
            elif package.startswith(("java.", "javax.")) or package in self.d.by_pkg and name not in self.d.unseen_names.get(package, ()):
                continue
            else:
                unknown.append(package)
        if len(candidates) == 1 and not unknown:
            return candidates[0], ""
        return None, "it is imported with a star import that could supply it from more than one package, or one ripple does not read: " + ", ".join(candidates + unknown)

    def annotations(self, node, t, m=None) -> list[Ann]:
        modifiers = next((c for c in node.children if c.type == "modifiers"), None)
        found = []
        for child in modifiers.children if modifiers is not None else ():
            if child.type not in ("marker_annotation", "annotation"):
                continue
            written = "".join(self.ji.text(child.child_by_field_name("name")).split())
            args = self.ji.text(child.child_by_field_name("arguments")) if child.type == "annotation" else ""
            fqn, why = self.fqn(written, t, m)
            found.append(Ann(written, fqn, why, args))
        return found

    def composed(self, fqn: str | None, depth: int = 0) -> str | None:
        """"test" or "lifecycle" when the repo's annotation type `fqn` is meta-annotated with a JUnit test or lifecycle annotation (any depth)."""
        if fqn is None or depth > 6:
            return None
        if fqn in self._composed:
            return self._composed[fqn]
        self._composed[fqn] = None
        atype = self.d.types.get(fqn)
        result = None
        if atype is not None and atype.node.type == "annotation_type_declaration":
            for a in self.annotations(atype.node, atype):
                if a.fqn in JUPITER_TESTS or a.fqn == JUNIT4_TEST:
                    result = "test"
                elif a.fqn in LIFECYCLE5 or a.fqn in LIFECYCLE4:
                    result = "lifecycle"
                else:
                    result = self.composed(a.fqn, depth + 1)
                if result:
                    break
        self._composed[fqn] = result
        return result

    # -- classes --

    def chain_of(self, t) -> list:
        chain, current = [], t
        while current is not None:
            chain.append(current)
            current = current.outer
        return chain[::-1]

    def superclass(self, t):
        for (_written, is_class), sup in zip(t.supers, self.r.supers_of(t)):
            if is_class:
                return ("repo", sup) if hasattr(sup, "fqn") else (sup[0], sup[1])
        return None

    def junit3(self, t, depth: int = 0) -> bool:
        if depth == 0 and id(t) in self._junit3:
            return self._junit3[id(t)]
        found = self._junit3_chain(t, depth)
        if depth == 0:
            self._junit3[id(t)] = found
        return found

    def _junit3_chain(self, t, depth: int) -> bool:
        sup = self.superclass(t)
        if sup is None or depth > 20:
            return False
        if sup[0] == "repo":
            return self.junit3(sup[1], depth + 1)
        return sup[0] == "ext" and sup[1] == JUNIT3_BASE

    def skipped(self, node, t, m=None, depth: int = 0) -> str | None:
        """Why a class or method that carries @Disabled, @Ignore or a condition annotation (itself or through a meta-annotation of the repo)
        may not run (None: it has none)."""
        for a in self.annotations(node, t, m):
            conditional = a.fqn is not None and a.fqn.startswith(CONDITION_PACKAGE)
            unknown = a.fqn is None and a.simple.startswith(("Enabled", "Disabled"))
            if a.fqn in DISABLED:
                return SKIPPED.format(name=a.simple, what="it is switched off, and check reports a skipped test as not run")
            if conditional or unknown:
                return SKIPPED.format(name=a.simple, what="it runs only when a condition holds")
            atype = self.d.types.get(a.fqn or "")
            if atype is not None and atype.node.type == "annotation_type_declaration" and depth < 6 and atype.fqn not in self._skip_seen:
                self._skip_seen.add(atype.fqn)
                try:
                    inner = self.skipped(atype.node, atype, None, depth + 1)
                finally:
                    self._skip_seen.discard(atype.fqn)
                if inner:
                    return SKIPPED.format(name=a.simple, what="the repo's annotation carries " + inner.split(":")[0].split(" ")[0])
        return None

    def runner(self, c) -> str | None:
        for a in self.annotations(c.node, c):
            if a.fqn == RUN_WITH or (a.fqn is None and a.simple == "RunWith"):
                if not re.fullmatch(r"\(\s*(value\s*=\s*)?(org\.junit\.runners\.)?(JUnit4|BlockJUnit4ClassRunner)\.class\s*\)", a.args or ""):
                    return RUNNER.format(args=a.args)
        return None

    def junit4_invalid(self, t) -> str | None:
        """Why JUnit 4 fails the whole class t (or None): not public, a constructor with parameters, a @Test, @Before or @After method that
        is not public void with no parameters, a @BeforeClass or @AfterClass that is not also static, a @Rule field that is not public
        non-static (@ClassRule: public static), anywhere along the class's superclasses in the repo; and a superclass outside it."""
        current, seen, first = t, set(), True
        while current is not None and current not in seen:
            seen.add(current)
            why = self.runner(current)
            if why:
                return why
            if first:
                if "public" not in current.mods:
                    return f"{current.simple} is not public"
                constructors = current.ctors
                if constructors and not (len(constructors) == 1 and "public" in constructors[0].mods and not constructors[0].params):
                    return f"{current.simple} needs exactly one public constructor with no parameters"
            for methods in current.methods.values():
                for m in methods:
                    for a in self.annotations(m.node, current, m):
                        base = JUNIT4_TEST if a.fqn == JUNIT4_TEST else a.fqn
                        if base == JUNIT4_TEST or a.fqn in LIFECYCLE4:
                            name = a.simple
                            static = a.fqn in ("org.junit.BeforeClass", "org.junit.AfterClass")
                            if "public" not in m.mods or ("static" in m.mods) != static or m.ret != "void" or m.params:
                                shape = "public static void" if static else "public void"
                                return f"{current.simple}.{m.name} carries @{name} and is not {shape} with no parameters"
            body = current.node.child_by_field_name("body")
            for item in self.ji.named(body) if body is not None else ():
                if item.type != "field_declaration":
                    continue
                words, _ = self.ji.modifiers_of(item)
                for a in self.annotations(item, current):
                    if a.fqn == "org.junit.Rule" and ("public" not in words or "static" in words):
                        return f"a @Rule field of {current.simple} is not public and non-static"
                    if a.fqn == "org.junit.ClassRule" and ("public" not in words or "static" not in words):
                        return f"a @ClassRule field of {current.simple} is not public and static"
            sup = self.superclass(current)
            if sup is None or (sup[0] == "ext" and sup[1] in ("java.lang.Object", JUNIT3_BASE)):
                return None
            if sup[0] != "repo":
                return f"{t.simple} extends {sup[1] if sup[0] == 'ext' else sup[1]}, which is not a class of the repo, and ripple cannot read its tests or its invalid methods"
            current, first = sup[1], False
        return None

    def class_problem(self, t, fw: str, located) -> str | None:
        key = (t.fqn, id(t), fw, located.tool)  # the same for every method of the class: a class with thousands of tests is read once
        if key not in self._class_memo:
            self._class_memo[key] = self._class_problem(t, fw, located)
        return self._class_memo[key]

    def _class_problem(self, t, fw: str, located) -> str | None:
        if t.is_local or t.kind in ("anon", "enumconst"):
            return LOCAL
        chain = self.chain_of(t)
        for c in chain:
            # (a record with no components is a class JUnit 5 runs and nothing can extend, so it has no subclass to run its tests; one with
            # components has a constructor with parameters no extension supplies)
            if c.kind == "record" and c.components:
                return RECORD_WITH_COMPONENTS.format(cls=c.simple)
            if c.is_local or c.kind not in ("class", "record"):
                what = {"interface": "an interface", "enum": "an enum"}.get(c.kind, c.kind)
                return NOT_CLASS.format(cls=c.simple, what=what)
            if "abstract" in c.mods:
                return NOT_CLASS.format(cls=c.simple, what="abstract")
            subs = sorted({s.simple for s in c.subs if not s.dup})
            if subs:
                return INHERITED.format(cls=c.simple, names=", ".join(subs[:3]) + (" and more" if len(subs) > 3 else ""))
            why = self.skipped(c.node, c)
            if why:
                return why
        top = chain[0]
        if fw == "5":
            for c in chain[1:]:
                nested = any(a.fqn == NESTED for a in self.annotations(c.node, c))
                if not nested:
                    return (NESTED_MAVEN if located.tool == "maven" else NESTED_GRADLE).format(cls=c.simple)
                if "static" in c.mods or "private" in c.mods:
                    return NESTED_BAD.format(cls=c.simple, why="static" if "static" in c.mods else "private")
            return located.selects(top.simple)
        if len(chain) > 1:
            return JUNIT4_NESTED
        why = located.selects(top.simple)
        if why:
            return why
        for name in dict.fromkeys([*t.methods, *(n for above in self.ancestors(t) for n in above.methods)]):
            family = self.family(t, name)
            if self.overloaded(t, name) and any((found := self.role(m, owner)) is not None and found[0] == "test" for owner, m in family):
                return OVERLOAD_LEAK.format(cls=t.simple, name=name)
        for m in t.methods.get("suite", ()):
            if "static" in m.mods and not m.params:
                body = m.node.child_by_field_name("body")
                written = "".join(self.ji.text(body).split()) if body is not None else ""
                if written != "{returnnew" + "JUnit4TestAdapter(" + t.simple + ".class);}" and written != "{returnnewjunit.framework.JUnit4TestAdapter(" + t.simple + ".class);}":
                    return STATIC_SUITE.format(cls=t.simple)
        if fw == "4":
            invalid = self.junit4_invalid(t)
            return JUNIT4_INVALID.format(cls=t.simple, why=invalid) if invalid and not invalid.startswith("@RunWith") else invalid
        if "public" not in t.mods:
            return f"{t.simple} is not public: JUnit 3 does not run it"
        for methods in t.methods.values():
            for m in methods:
                if m.name.startswith("test") and m.ret == "void" and not m.params and "public" not in m.mods:
                    return JUNIT3_WARNING.format(cls=t.simple, name=m.name)
        return None

    # -- the methods of one name a class has: its own, and those its repo superclasses and interfaces declare and it inherits --

    def ancestors(self, t) -> list:
        """The repo classes and interfaces above t (superclasses and interfaces, any depth), nearest first."""
        found, queue, seen = [], [t], {id(t)}
        while queue:
            current = queue.pop(0)
            for sup in self.r.supers_of(current):
                if hasattr(sup, "fqn") and id(sup) not in seen:
                    seen.add(id(sup))
                    found.append(sup)
                    queue.append(sup)
        return found

    def family(self, t, name: str) -> list[tuple[object, object]]:
        """(the type that declares it, the method) of every declaration of `name` that t has: its own (private ones too, as the build selects by
        name), and the non-private ones of the repo types above it."""
        found = [(t, m) for m in t.methods.get(name, ())]
        for above in self.ancestors(t):
            found += [(above, m) for m in above.methods.get(name, ()) if "private" not in m.mods]
        return found

    def signature(self, m) -> tuple[str, ...]:
        return tuple(self.ji.strip_type(written)[0].rsplit(".", 1)[-1] + "[]" * self.ji.strip_type(written)[1] for written, _name in m.params)

    def overloaded(self, t, name: str) -> bool:
        """Whether the name is declared with more than one parameter list in t and the repo types it inherits from: an id that selects by the name
        then runs every one of them. (An override has the parameter list of the method it overrides, so it is one method.)"""
        own = t.methods.get(name, ())
        if len(own) > 1:
            return True
        return len({self.signature(m) for _owner, m in self.family(t, name)}) > 1

    # -- methods --

    def role(self, m, t):
        """None (not a test, not a lifecycle method), ("lifecycle", name), ("blocked", why) or ("test", framework "5"|"4"|"3", kind)."""
        names = {a.rsplit(".", 1)[-1] for a in self._written(m.node)}
        if not (names & INTEREST or names & self.composed_names):
            if m.name.startswith("test") and self.junit3(t):
                return ("test", "3", "test")
            return self.look_alike(m, t)
        found = self.annotations(m.node, t, m)
        five = [JUPITER_TESTS[a.fqn] for a in found if a.fqn in JUPITER_TESTS]
        four = [a for a in found if a.fqn == JUNIT4_TEST]
        life = [a for a in found if a.fqn in LIFECYCLE5 or a.fqn in LIFECYCLE4]
        testng = [a for a in found if a.fqn is not None and a.fqn.startswith("org.testng.")]
        composed = [a for a in found if self.composed(a.fqn) == "test"]
        looks = [a for a in found if a.simple in LOOKS and a.fqn not in JUPITER_TESTS and a.fqn != JUNIT4_TEST]
        if testng:
            return ("blocked", TESTNG)
        if five or four:
            if len(five) + len(four) > 1:
                return ("blocked", TWICE if five and four else MORE_ANNOTATIONS)
            return ("test", "5", five[0]) if five else ("test", "4", "test")
        if composed:
            return ("blocked", COMPOSED.format(name=composed[0].simple))
        if life:
            fqn = life[0].fqn
            return ("lifecycle", (LIFECYCLE5.get(fqn) or LIFECYCLE4.get(fqn)))
        if looks:
            a = looks[0]
            if a.fqn is None:
                return ("blocked", UNKNOWN_NAME.format(name=a.simple, why=a.why))
            return ("blocked", NOT_JUNIT.format(name=a.simple, fqn=a.fqn))
        if m.name.startswith("test") and self.junit3(t):
            return ("test", "3", "test")
        return self.look_alike(m, t)

    def look_alike(self, m, t):
        """("blocked", why) for a public void `test*()` of a class in a test source file whose superclass is outside the repo: if that is
        junit.framework.TestCase (or a class of a library that extends it) the build runs it as a JUnit 3 test, and ripple cannot tell."""
        if not (m.name.startswith("test") and m.ret == "void" and not m.params and "public" in m.mods and "static" not in m.mods):
            return None
        sup = self.superclass(t)
        if sup is None or sup[0] == "repo" or (sup[0] == "ext" and sup[1] == "java.lang.Object") or not self.in_test_sources(t.file):
            return None
        return ("blocked", LOOKS_LIKE_JUNIT3.format(name=m.name, base=sup[1]))

    def _written(self, node) -> list[str]:
        modifiers = next((c for c in node.children if c.type == "modifiers"), None)
        return [
            "".join(self.ji.text(c.child_by_field_name("name")).split())
            for c in (modifiers.children if modifiers is not None else ())
            if c.type in ("marker_annotation", "annotation")
        ]

    def method_problem(self, m, t, fw: str, kind: str) -> str | None:
        why = self.skipped(m.node, t, m)
        if why:
            return why
        if fw == "3":
            if "public" not in m.mods or "static" in m.mods or m.ret != "void" or m.params:
                return JUNIT3_ONLY
            return None
        if fw == "4":
            return None  # (public, void, no parameters, non-static: the class check, junit4_invalid)
        if "private" in m.mods:
            return PRIVATE
        if "static" in m.mods:
            return STATIC
        if kind == "factory":
            return FACTORY
        if kind == "template":
            return TEMPLATE
        if m.ret != "void":
            return NON_VOID.format(ret=m.ret)
        types = [self.ji.strip_type(w)[0].rsplit(".", 1)[-1] + "[]" * self.ji.strip_type(w)[1] for w, _ in m.params]  # (`TestInfo...` is an array: nothing supplies it)
        if kind in ("test", "repeated"):
            allowed = SUPPLIED | ({"RepetitionInfo"} if kind == "repeated" else set())
            odd = [x for x in types if x not in allowed]
            if odd:
                return SUPPLIED_ONLY.format(kind=odd[0])
        if kind == "parameterized":
            found = self.annotations(m.node, t, m)
            if not any((a.fqn or "").startswith(PROVIDER_PACKAGE) or self.composed_source(a) for a in found):
                return NO_SOURCE
        return None

    def composed_source(self, a: Ann) -> bool:
        atype = self.d.types.get(a.fqn or "")
        return atype is not None and atype.node.type == "annotation_type_declaration" and any(
            (b.fqn or "").startswith(PROVIDER_PACKAGE) for b in self.annotations(atype.node, atype)
        )

    def java_file(self, rel: str):
        if rel not in self._files:
            self._files[rel] = self.jc.read_java_file(self.repo / rel, self.repo)
        return self._files[rel]

    def takes(self, m, t, located) -> tuple[str | None, str | None]:
        """(the id, None) when java_check's own reader takes `file::Chain.method` and names that one class and method, else (None, why)."""
        rel = t.file
        if "::" in rel or self.jc._control(rel):
            return None, ODD_PATH.format(rel=rel)
        java = self.java_file(rel)
        if java is None:
            return None, UNREAD.format(rel=rel)
        names = [c.simple for c in self.chain_of(t)]
        rest = ".".join(names) + "." + m.name
        given = f"{rel}::{rest}"
        try:
            want = self.jc._member_want(java, located.module, rest, given)
        except ValueError as error:
            return None, CHECK_REFUSES.format(given=given, why=str(error)[:200])
        binary = (t.pkg + "." if t.pkg else "") + "$".join(names)
        if want.cls != binary or want.method != m.name:
            return None, CHECK_REFUSES.format(given=given, why=f"it reads the class as {want.cls}, ripple as {binary}")
        return given, None

    def verdict(self, m, t, fw: str, kind: str) -> tuple[str | None, str | None]:
        rel = t.file
        if rel in self.d.partial_files:
            return None, UNREAD.format(rel=rel)
        located = self.build.locate(rel)
        if isinstance(located, str):
            return None, located
        engine = located.jupiter if fw == "5" else located.junit4
        if engine:
            return None, engine
        why = self.class_problem(t, fw, located) or self.method_problem(m, t, fw, kind)
        if why:
            return None, why
        if self.overloaded(t, m.name):
            return None, OVERLOADED.format(name=m.name, cls=t.simple, more="")
        return self.takes(m, t, located)

    # -- the walk --

    def in_test_sources(self, rel: str) -> bool:
        if re.search(r"(^|/)src/(?!main/)[^/]+/java/", rel):
            return True
        if self.build.project is not None:
            module = self.build.project.module_of(rel)
            return module is not None and any(self.jc._within(rel, root) for root in module.test_roots)
        return False

    def method(self, m, t) -> None:
        found = self.role(m, t)
        if found is None:
            return
        self.test_files.add(t.file)
        if found[0] == "lifecycle":
            self.lifecycle.append((m.id, found[1], t))
        elif found[0] == "blocked":
            self.withheld[m.id] = found[1]
        else:
            given, why = self.verdict(m, t, found[1], found[2])
            if given is not None:
                self.ids[m.id] = given
                names = [c.simple for c in self.chain_of(t)]
                self.id_classes.update((t.file, ".".join(names[: i + 1])) for i in range(len(names)))
                located = self.build.locate(t.file)
                if not isinstance(located, str):
                    self.module_ids.add(located.module.dir)
            else:
                self.withheld[m.id] = why or "no reason recorded"

    # -- what to give `check` to run what a test source file holds (the advice an entry prints is asked of check's own reader) --

    def types_in(self, rel: str) -> list:
        if self._by_file is None:
            self._by_file = {}
            for t in self.d.every_type:
                if not t.dup:
                    self._by_file.setdefault(t.file, []).append(t)
        return self._by_file.get(rel, [])

    def takes_class(self, t, located) -> str | None:
        """`file::Class[.Nested]` when it holds a test with an id and check's reader takes it (it is not abstract and declares a test), else None."""
        names = ".".join(c.simple for c in self.chain_of(t))
        if (t.file, names) not in self.id_classes:
            return None
        java = self.java_file(t.file)
        if java is None:
            return None
        given = f"{t.file}::{names}"
        try:
            self.jc._member_want(java, located.module, names, given)
        except ValueError:
            return None
        return given

    def subclasses_check_takes(self, t, located, limit: int = 3) -> list[str]:
        found, seen, queue = [], {id(t)}, list(t.subs)
        while queue and len(found) < limit:
            sub = queue.pop(0)
            if id(sub) in seen or sub.dup:
                continue
            seen.add(id(sub))
            queue.extend(sub.subs)
            given = self.takes_class(sub, located) if sub.kind == "class" else None
            if given is not None:
                found.append(given)
        return found

    def how_class(self, t) -> str:
        """How to run the tests of class t with check: the class when check takes it, else a class that extends it, else its file's way."""
        located = self.build.locate(t.file)
        if isinstance(located, str):
            return HOW_NONE.format(why=located)
        given = self.takes_class(t, located)
        if given is not None:
            return HOW_CLASS.format(given=given)
        subs = self.subclasses_check_takes(t, located)
        if subs:
            what = "abstract" if "abstract" in t.mods else "an interface" if t.kind == "interface" else "a class with no test check takes"
            return HOW_SUBCLASS.format(cls=t.simple, what=what, names=", ".join(f"`{x}`" for x in subs))
        return self.how_file(t.file)

    def how_file(self, rel: str) -> str:
        """How to run what a test source file holds with check, in words that name what check takes: the file when it holds a test with an id,
        else a class that extends one of its classes, else the module that holds an id, else nothing (never advice check refuses)."""
        located = self.build.locate(rel)
        if isinstance(located, str):
            return HOW_NONE.format(why=located)
        if any(r == rel for r, _ in self.id_classes):
            java = self.java_file(rel)
            if java is not None and any((c.tests or c.nested_tests) and not c.abstract and len(c.chain) == 1 for c in java.classes):
                return HOW_FILE.format(rel=rel)
        taken: list[str] = []
        for t in self.types_in(rel):
            for given in self.subclasses_check_takes(t, located):
                if given not in taken and len(taken) < 3:
                    taken.append(given)
        if taken:
            return f"{rel} holds no test check takes: pass a class that extends one of its classes (" + ", ".join(f"`{x}`" for x in taken) + ") to check"
        directory = located.module.dir
        if directory in self.module_ids:
            return HOW_MODULE.format(directory=directory) if directory else HOW_EVERY
        return HOW_NONE.format(why=f"no test of {directory or 'the root module'} has an id, so a run of it is not known to run a test")

    def run(self) -> tuple[dict[str, str], dict[str, str]]:
        for t in self.d.every_type:
            if t.dup:
                continue
            for methods in list(t.methods.values()):
                for m in methods:
                    try:
                        self.method(m, t)
                    except Exception as error:  # noqa: BLE001 (a method ripple cannot read costs its id, never the index)
                        self.ids.pop(m.id, None)
                        self.withheld[m.id] = f"ripple's test reader failed on this method ({type(error).__name__}: {error}), so it is not known whether the build runs it"
                        self.test_files.add(t.file)
        for mid, what, t in self.lifecycle:
            self.withheld[mid] = LIFECYCLE.format(what=what, when=WHEN[what], cls=t.simple, how=self.how_class(t))
        for info in self.d.files:
            if not info.clash and (info.rel in self.test_files or self.in_test_sources(info.rel)):
                self.withheld[info.rel] = self.how_file(info.rel)
        return self.ids, self.withheld
