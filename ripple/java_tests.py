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

import re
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
# a dependency that carries no JUnit Platform (and so cannot turn a build with only JUnit 4 into one that needs the vintage engine)
PLAIN_GROUPS = (
    "junit", "org.hamcrest", "org.assertj", "org.mockito", "org.slf4j", "ch.qos.logback", "log4j", "commons-", "org.apache.commons",
    "com.google.guava", "com.google.code.gson", "com.fasterxml.jackson.core", "org.apache.logging.log4j",
)  # fmt: skip
GRADLE_PLUGINS = {"base", "java", "java-library", "application", "idea", "eclipse", "jacoco", "checkstyle", "pmd", "maven-publish", "signing"}
GRADLE_STOPS = re.compile(
    r"sourceSets?\b|srcDirs?\b|testClassesDirs|\bexcludes?\b|\bincludes?\b|\bfilter\b|excludeTags|includeTags|includeEngines|excludeEngines|"
    r"scanForTestClasses|onlyIf|\benabled\b|ignoreFailures|\bfrom\b\s*[:(]|afterEvaluate|\btasks\s*\.\s*(withType|named|register|create|matching|configureEach)|"
    r"\btask\b|subprojects|allprojects|\bconfigure\s*\(|dependsOn|finalizedBy|JvmTestSuite|\bregister\b|buildSrc"
)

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
    "lists none by id: pass the class ({file}::{chain}) to check to run them"
)
WHEN = {"BeforeEach": "before", "Before": "before", "BeforeAll": "once before", "BeforeClass": "once before", "AfterEach": "after", "After": "after", "AfterAll": "once after", "AfterClass": "once after"}


# ---- the collection (what impact reads) --------------------------------------------------------------------------

TEST_FILE = "a test source file (a source root of the build's tests)"
CLASS_INITIALISER_IN_TEST = (
    "a field initialiser, initialiser block or enum constant of {name}, in a test source file: it runs when a test creates the class "
    "(JUnit creates it for every test method) and no listed test is known to, so ripple lists none by id: pass the file ({file}) to check"
)
CLASS_INITIALISER = (
    "a field initialiser, static or instance initialiser block or enum constant of the class {name}: it runs when the class is loaded or "
    "created, by any test that does that, and no listed test is known to. ripple does not list them"
)
CONSTRUCTOR_IN_TEST = (
    "a constructor of a class in a test source file: JUnit creates the class for every test method of it (its own and its subclasses'), "
    "and no listed test is known to call it, so ripple lists none by id: pass the file ({file}) to check to run its tests"
)
UNRESOLVED_CALL = (
    "calls `{called}` at line {line}, which ripple could not resolve ({why}), and a symbol this question reaches has that name: it may reach "
    "the symbol through that call, and its test may be one that runs. Pass the file ({file}) to check"
)
UNCALLED_HELPER = (
    "declared in a test source file, and no listed test is known to call it (within the depth asked): JUnit may call it by reflection "
    "(a @MethodSource factory, an extension, a lifecycle method), so which test runs it is not known. Pass the file ({file}) to check"
)


class JavaTestCollection:
    """The Java profile's test collection: the ids the indexer decided on (Graph.test_ids), read per symbol, and what a question
    about a symbol reaches that runs in a test JVM and has no id (`unlisted`)."""

    def __init__(self, graph: Graph):
        self.graph = graph

    def node_ids(self, symbol_id: str) -> list[str]:
        found = self.graph.test_ids.get(symbol_id)
        return [found] if found else []

    def test_files(self) -> set[str]:
        """The files the indexer marked as test sources: a module symbol (a file's own id) in tests_withheld."""
        return {sid for sid in self.graph.tests_withheld if sid in self.graph.symbols and self.graph.symbols[sid].kind == "module"}

    def unlisted(self, distance: dict[str, int], targets: set[str]) -> list[dict]:
        """The `tests_not_listed` entries for the callers an impact answer reached (symbol id -> hops), beyond the methods the
        indexer withheld (Graph.tests_withheld, which the query lists itself).

        The invariant: every reached caller that runs in a test JVM without being called by a listed test is named. A caller is
        one of these when it
          - is a class symbol (the field initialisers, initialiser blocks and enum constants of the class run as it): in a test source
            file it runs in every test of the file, in any other file whenever a test loads or creates the class;
          - is a constructor of a class in a test source file (JUnit calls it, once per test method);
          - is any other symbol of a test source file that no listed test, and nothing a listed test runs, is known to call: a factory a
            @MethodSource names, an extension, a helper nothing collected calls.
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
                    add(sid, CLASS_INITIALISER_IN_TEST.format(name=symbol.name, file=symbol.file))
                else:
                    add(sid, CLASS_INITIALISER.format(name=symbol.name))
            elif symbol.kind == "method" and symbol.name == "<init>" and symbol.file in test_files:
                add(sid, CONSTRUCTOR_IN_TEST.format(file=symbol.file))
        names: dict[str, int] = {}  # the name of every symbol the question reaches (and of its targets) -> the fewest hops
        for sid, hops in [*distance.items(), *((t, 0) for t in targets)]:
            symbol = graph.symbols.get(sid)
            if symbol is None:
                continue
            name = symbol.name
            if name == "<init>":
                name = sid.rsplit(".<init>", 1)[0].rsplit(".", 1)[-1]
            names[name] = min(hops, names.get(name, hops))
        for call in graph.unresolved:  # a test whose call to a wrapper (or to the symbol) ripple could not resolve is reached by no edge
            if call.caller in distance or call.caller in entries:
                continue
            symbol = graph.symbols.get(call.caller)
            called = call.text.rsplit(".", 1)[-1].strip()
            if symbol is None or symbol.file not in test_files or called not in names:
                continue
            entries[call.caller] = {
                "symbol": call.caller, "line": call.line, "distance": names[called] + 1, "file": symbol.file,
                "reason": UNRESOLVED_CALL.format(called=called, line=call.line, why=call.reason[:90], file=symbol.file),
            }  # fmt: skip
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
            add(sid, UNCALLED_HELPER.format(file=symbol.file))
        return list(entries.values())


# ---- the cache fingerprint ----------------------------------------------------------------------------------------

BUILD_FILES = ("pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts", "gradle.properties")


def build_files(repo: Path, sources: list[Path]) -> list[str]:
    """Every build file the test ids depend on, repo-relative: the poms and Gradle files in and above each source directory, the poms
    their <parent> and <modules> lead to, and the files that narrow a Maven run. The cache fingerprints them: an edit to one changes
    which tests the build runs."""
    found: set[str] = set()
    seen: set[Path] = set()

    def look(directory: Path) -> None:
        for path in [directory / name for name in BUILD_FILES] + [directory / ".mvn" / name for name in ("maven.config", "jvm.config")]:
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


def _strip_comments(text: str) -> str:
    return re.sub(r"//[^\n]*|/\*.*?\*/", " ", text, flags=re.S)


def _gradle_includes(text: str) -> list[str] | None:
    """The project directories a settings script includes (`include 'a', ':b:c'`, over several lines too), or None when an include is
    not a list of quoted names."""
    text = _strip_comments(text)
    names: list[str] = []
    for found in re.finditer(r"\binclude\b\s*\(?\s*((?:[\"'][^\"'\n]*[\"']\s*,?\s*)*)", text):
        quoted = re.findall(r"""["']([^"']+)["']""", found.group(1))
        if not quoted:
            return None
        names += [q.strip(":").replace(":", "/") for q in quoted]
    return names


# ---- the build: what runs the tests, and how check is going to ask -----------------------------------------------------


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _live(element):
    """Every element below `element`, except those of a profile with no <activation> (only a `-P` turns one on, and .mvn/maven.config is
    checked for it) and those of a plugin execution that has no goals and is not default-test (nothing is bound to it)."""
    for child in element:
        if _local(child.tag) == "profile" and not any(_local(c.tag) == "activation" for c in child):
            continue
        if _local(child.tag) == "execution" and not any(_local(c.tag) == "goals" for c in child) and not any(
            _local(c.tag) == "id" and (c.text or "").strip() == "default-test" for c in child
        ):
            continue
        yield child
        yield from _live(child)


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
        self._memo: dict[str, object] = {}
        self._poms: dict = {}
        try:
            self.tool = jc.build_tool(repo)
            if self.tool == "maven":
                self.project = jc.find_project(repo)
                found = jc.hazards(repo, environ={})
                for name in ("maven.config", "jvm.config"):
                    try:
                        text = (repo / ".mvn" / name).read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        continue
                    if re.search(r"(^|\s)(-P|--activate-profiles)", text):
                        found.append(f".mvn/{name} activates profiles")
                if found:
                    self.refusal = "; ".join(found) + " (in .mvn/): that can narrow or skip tests"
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
                text = _strip_comments(settings.read_text(encoding="utf-8", errors="replace"))
            except OSError as error:
                self.refusal = f"{settings.name} could not be read ({error.strerror})"
                return
        if re.search(r"includeBuild|includeFlat|projectDir|pluginManagement|enableFeaturePreview|dependencyResolutionManagement", text):
            self.refusal = f"{settings.name if settings else 'settings'} configures more than the projects (an included build, a plugin or a catalogue), which ripple does not read"
            return
        included = _gradle_includes(text) if text else []
        if included is None:
            self.refusal = "an include in the settings script is not a list of project names ripple can read"
            return
        directories = ["", *dict.fromkeys(included)]
        for directory in directories:
            self.gradle[directory] = self._gradle_project(directory, multi=len(directories) > 1)
        root_text = self._script("") if len(directories) > 1 else None
        if root_text is not None and GRADLE_STOPS.search(root_text):
            self.refusal = "the root build script of a multi-project build configures other projects or tasks, which ripple does not read"

    def _script(self, directory: str) -> str | None:
        base = self.repo / directory if directory else self.repo
        names = [n for n in ("build.gradle", "build.gradle.kts") if (base / n).is_file()]
        if len(names) != 1:
            return None
        try:
            return _strip_comments((base / names[0]).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return None

    def _gradle_project(self, directory: str, multi: bool) -> tuple[str | None, str | None, str | None]:
        """(why none of the project's tests has an id, why a JUnit 5 one has none, why a JUnit 4 or 3 one has none)."""
        where = directory or "the root project"
        text = self._script(directory)
        if text is None:
            return (f"{where} has no single build script ripple can read (build.gradle or build.gradle.kts)", None, None)
        stop = GRADLE_STOPS.search(text)
        if stop and not (multi and not directory):
            return (f"the build script of {where} says `{stop.group(0).strip()}`, which may change which tests the test task runs, and ripple does not read that", None, None)
        plugins = set(re.findall(r"""\bid\s*\(?\s*["']([\w.\-]+)["']""", text)) | set(re.findall(r"""apply\s+plugin\s*:\s*["']([\w.\-]+)["']""", text))
        if re.search(r"\bkotlin\s*\(|\bjava-gradle-plugin\b", text):
            plugins.add("kotlin")
        unknown = sorted(plugins - GRADLE_PLUGINS)
        if unknown:
            return (f"the build script of {where} applies the plugin {unknown[0]}, which may configure the test task", None, None)
        if not plugins & {"java", "java-library", "application"}:
            return (f"the build script of {where} does not apply the java plugin in a form ripple reads (`id 'java'`), so it is not known to have a test task", None, None)
        frameworks = []
        if re.search(r"\buseJUnitPlatform\b|\buseJUnitJupiter\b", text):
            frameworks.append("platform")
        if re.search(r"\buseJUnit\s*[({]", text):
            frameworks.append("junit4")
        if re.search(r"\buseTestNG\b|\buseSpock\b|\buseKotlinTest\b", text):
            return (f"the build script of {where} selects a test framework ripple does not model", None, None)
        if len(frameworks) > 1:
            return (f"the build script of {where} selects more than one test framework", None, None)
        framework = frameworks[0] if frameworks else "junit4"
        engine = bool(re.search(r"junit-jupiter(?![\w\-])|junit-jupiter-engine|\buseJUnitJupiter\b", text))
        vintage = "junit-vintage-engine" in text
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
        for _path, pom in chain:  # a second surefire execution runs on every `mvn test` too, whatever is asked for
            for execution in _live(pom):
                if _local(execution.tag) != "execution":
                    continue
                goals = [(g.text or "").strip() for g in (jc._child(execution, "goals") if jc._child(execution, "goals") is not None else ())]
                name = jc._text(execution, "id")
                if name != "default-test" and "test" in goals:
                    return (f"a pom of {where} binds a second surefire execution ({name or 'unnamed'}), which also runs on every `mvn test`: a run of one id also runs what it runs", None, None)
        for _path, pom in chain:  # what narrows or skips tests, in any part of the pom a default `mvn test` reads (a profile with no <activation> is not)
            for element in _live(pom):
                if _local(element.tag) in HAZARD_TAGS:
                    return (f"a pom of {where} sets <{_local(element.tag)}>, which can narrow or skip tests", None, None)
        properties: dict[str, str] = {}
        for _path, pom in reversed(chain):
            for block in pom:
                if _local(block.tag) == "properties":
                    for item in block:
                        properties[_local(item.tag)] = (item.text or "").strip()
        for name in properties:
            if name == "test" or name.startswith("surefire.") or name in ("skipTests", "skipITs", "maven.test.skip", "maven.test.skip.exec", "maven.test.failure.ignore", "failIfNoTests"):
                return (f"the pom of {where} sets the property {name}, which narrows or skips tests", None, None)

        def resolve(text: str) -> str:
            found = re.fullmatch(r"\$\{([\w.\-]+)\}", text.strip())
            return properties.get(found.group(1), "") if found else text.strip()

        if jc._text(chain[0][1], "packaging") == "pom":
            return (f"{where} has packaging pom, which has no test phase", None, None)
        for _path, pom in chain:
            for plugin in _live(pom):
                if _local(plugin.tag) != "plugin":
                    continue
                artifact = jc._text(plugin, "artifactId")
                if artifact == "maven-compiler-plugin" and any(_local(e.tag) in ("testExcludes", "testIncludes", "excludes", "includes") for e in plugin.iter()):
                    return (f"a pom of {where} sets includes or excludes on the compiler plugin, which may leave a test source out of the build", None, None)
                if artifact != "maven-surefire-plugin":
                    continue
                version = resolve(jc._text(plugin, "version"))
                if jc._child(plugin, "version") is not None and (_version(version) is None or _version(version) < (2, 22)):
                    return (f"a pom of {where} pins surefire to {version or 'a version ripple cannot read'}: before 2.22 it does not run JUnit 5", None, None)
                if jc._child(plugin, "dependencies") is not None:
                    return (f"a pom of {where} gives surefire its own dependencies (a provider), which ripple does not model", None, None)
                configurations = [jc._child(plugin, "configuration")]
                for execution in plugin.iter():
                    if _local(execution.tag) == "execution" and jc._text(execution, "id") == "default-test":
                        configurations.append(jc._child(execution, "configuration"))
                for configuration in configurations:
                    for key_element in configuration if configuration is not None else ():
                        if _local(key_element.tag) not in SUREFIRE_KEYS:
                            return (f"a pom of {where} configures surefire's <{_local(key_element.tag)}>, which may change which tests run", None, None)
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
        junit4 = None
        if any(g == "org.junit.vintage" and a == "junit-vintage-engine" for g, a in artifacts):
            junit4 = None
        else:
            junit4 = self._plain_junit4(module, chain, deps, managed, where)
        return (None, jupiter, junit4)

    def _plain_junit4(self, module, chain, deps, managed, where: str) -> str | None:
        """Why a JUnit 4 or 3 test of the module is not known to run: surefire runs it with its JUnit 4 provider only when the JUnit
        Platform is not on the class path, and a dependency ripple does not know may bring it (spring-boot-starter-test does)."""
        base = f"{where} has no junit-vintage-engine, and "
        if not any(g == "junit" and a == "junit" for g, a, _ in deps):
            return base + "no direct dependency on junit:junit, so which provider surefire uses for a JUnit 4 or 3 test is not known"
        version = next((v for g, a, v in deps if g == "junit" and a == "junit" and v), "") or managed.get(("junit", "junit"), "")
        if _version(version) is None or _version(version) < (4, 0):
            return base + f"junit:junit {version or '(version not readable)'} is not provably 4.0 or later"
        known = {m.artifact for m in self.project.modules if m.artifact}
        for g, a, _v in deps:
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
LOCAL = "declared in a method, an initialiser or an enum constant: no build discovers a class like that"
NESTED_MAVEN = "{cls} is a nested class without @Nested: surefire's default excludes (`**/*$*`) never run it (Gradle would), so no one answer is true of the build"
NESTED_GRADLE = "{cls} is a nested class without @Nested: ripple lists none (surefire skips it, Gradle runs it as a class of its own, and check names it by its binary name)"
NESTED_BAD = "{cls} is @Nested and {why}: JUnit 5 does not run it"
OVERLOAD_LEAK = (
    "{cls} overloads the test {name}: JUnit 4 reports an overloaded test with no method name, and then a run of any one method of the "
    "class also runs it (measured on the vintage engine), so no id of this class runs exactly one test"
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
            if c.kind != "class" or c.is_local:
                what = {"interface": "an interface", "enum": "an enum", "record": "a record"}.get(c.kind, c.kind)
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
        for name, methods in t.methods.items():
            if len(methods) > 1 and any((found := self.role(m, t)) is not None and found[0] == "test" for m in methods):
                return OVERLOAD_LEAK.format(cls=t.simple, name=name)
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
        types = [self.ji.strip_type(w)[0].rsplit(".", 1)[-1] for w, _ in m.params]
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
        same = t.methods[m.name]
        if len(same) > 1:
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
            chain = ".".join(c.simple for c in self.chain_of(t))
            self.withheld[m.id] = LIFECYCLE.format(what=found[1], when=WHEN[found[1]], cls=t.simple, file=t.file, chain=chain)
        elif found[0] == "blocked":
            self.withheld[m.id] = found[1]
        else:
            given, why = self.verdict(m, t, found[1], found[2])
            if given is not None:
                self.ids[m.id] = given
            else:
                self.withheld[m.id] = why or "no reason recorded"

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
        for info in self.d.files:
            if not info.clash and (info.rel in self.test_files or self.in_test_sources(info.rel)):
                self.withheld[info.rel] = TEST_FILE
        return self.ids, self.withheld
