"""`check` on Gradle for the frameworks and plugins the first Gradle runner never met: TestNG, Spock, Kotlin tests, test-retry.

Four kinds of test:

- records built by hand (`graph`, `listener` of tests/gradle_check_support.py, plus the `executor` and `retries` fields this
  module's cases need): the rules of the verdict for retried tests, TestNG's silent skips, and groups and suites;
- the sentence for a JDK newer than the Gradle runs on, from the text real Gradle 8.10.2 printed on JDK 25 in CI
  (tests/fixtures/gradle_frameworks/jdk25_gradle8); no JDK 25 is needed;
- runs RECORDED from real Gradle 9.9.1 and 8.10.2 (JDK 21) through the real runner, replayed where no Gradle exists
  (tests/fixtures/gradle_frameworks/captures, made by tests/fixtures/gradle_frameworks/capture.py): TestNG 7.12.0, Spock
  2.4-groovy-4.0 on Groovy 4.0.27, Kotlin 2.4.21 with JUnit 5.11.4, org.gradle.test-retry 1.6.6. Each case is a whole-suite check,
  or one id, or an id ripple refuses;
- live tests that run the projects of some captures on real Gradle and demand the verdict of the replay. They need a JDK, the
  Gradle (see test_check_gradle_live_junit4.py for the variables) and, in the Gradle user home, the jars of the framework:
  RIPPLE_TEST_GRADLE_HOME and RIPPLE_TEST_GRADLE8_HOME must name homes filled by running those projects online once (the
  projects are the `project/` of the captures). A case whose jars are absent skips, with the coordinates it looked for;
  RIPPLE_REQUIRE_LIVE_GRADLE=1 turns a skip into a failure.
"""

from __future__ import annotations

import glob
import json
import os
import re
import shutil
from pathlib import Path

import pytest
import gradle_check_support
from gradle_check_support import Fake, find_gradle, find_java, gradle8_java, graph, init_line, install, lines, listener, project, record, run_with, suite_line, task_line, write

from ripple import checker, gradle_check
from ripple.profile import JAVA

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "gradle_frameworks"


def text(result: dict) -> str:
    return " | ".join(result["problems"] + result["failures"] + result.get("notes", []))


# ---- retried tests (the test-retry plugin) -------------------------------------------------------------


def attempt(cls: str, name: str, result: str, executor: str | None, error: str | None = None, task: str = ":test") -> str:
    row = {"event": "test", "task": task, "cls": cls, "name": name, "result": result, "ms": 3, "assumed": False, "error": error}
    if executor is not None:
        row["executor"] = executor
    return json.dumps(row)


def retried(repo: Path, rounds: list[list[tuple[str, str, str | None]]], retries: int = 2, tests_total: tuple | None = None, executors: bool = True, **graph_options) -> list[str]:
    """A record of a task whose rounds are `rounds`: each round is a test JVM, and holds (name, result, error) of one class `com.acme.FlakyTest`."""
    out = [init_line(), graph(repo, retries=retries, **graph_options)]
    every: list[str] = []
    for number, round_ in enumerate(rounds, 1):
        executor = f"Gradle Test Executor {number}" if executors else None
        for name, result, error in round_:
            out.append(attempt("com.acme.FlakyTest", name, result, executor, error))
            every.append(result)
        got = [r for _, r, _ in round_]
        out.append(suite_line(":test", "com.acme.FlakyTest", 2, "FAILURE" if "FAILURE" in got else "SUCCESS", len(got), got.count("SUCCESS"), got.count("FAILURE"), got.count("SKIPPED"), "com.acme.FlakyTest"))
        out.append(suite_line(":test", f"Gradle Test Executor {number}", 1, "FAILURE" if "FAILURE" in got else "SUCCESS", len(got), got.count("SUCCESS"), got.count("FAILURE"), got.count("SKIPPED")))
    total = tests_total or (len(every), every.count("SUCCESS"), every.count("FAILURE"), every.count("SKIPPED"))
    out.append(suite_line(":test", "Gradle Test Run :test", 0, "FAILURE" if total[2] else "SUCCESS", *total))
    out.append(task_line(":test"))
    return out


def verdict(monkeypatch, tmp_path, rows, **kwargs) -> dict:
    return run_with(monkeypatch, tmp_path, rows, **kwargs)


def test_a_test_that_failed_and_passed_on_retry_is_a_pass_as_gradle_says_and_it_is_marked_flaky(monkeypatch, tmp_path):
    rounds = [[("steady()", "SUCCESS", None), ("flaky()", "FAILURE", "first attempt")], [("flaky()", "SUCCESS", None)]]
    result = verdict(monkeypatch, tmp_path, lambda repo: retried(repo, rounds))
    assert result["passed"] is True and result["exit_code"] == 0 and result["failures"] == [], result
    assert result["counts"]["passed"] == 2 and result["counts"]["failed"] == 0 and result["counts"]["flaky"] == 1, result
    assert any("failed and then passed on retry" in n and "FlakyTest.flaky()" in n and "Gradle counts each as passed" in n for n in result["notes"]), result["notes"]


def test_a_test_that_fails_in_every_attempt_is_one_failure_and_says_how_often_it_ran(monkeypatch, tmp_path):
    rounds = [[("bad()", "FAILURE", "always")], [("bad()", "FAILURE", "always")], [("bad()", "FAILURE", "always")]]
    result = verdict(monkeypatch, tmp_path, lambda repo: retried(repo, rounds), exit_code=1)
    assert result["passed"] is False and result["failure_count"] == 1 and result["counts"]["failed"] == 1 and result["counts"]["flaky"] == 0, result
    assert "FlakyTest.bad()" in result["failures"][0] and "failed in all 3 attempts of the test-retry plugin" in result["failures"][0], result["failures"]


def test_a_flaky_pass_that_the_build_fails_anyway_is_not_a_pass(monkeypatch, tmp_path):
    """`failOnPassedAfterRetry = true`: Gradle exits 1 with every test passed in the end. ripple says not-a-pass and why."""
    rounds = [[("flaky()", "FAILURE", "first")], [("flaky()", "SUCCESS", None)]]
    console = "> Task :test FAILED\n\nFAILURE: Build failed with an exception.\n\n* What went wrong:\nExecution failed for task ':test'.\n> There were flaky tests\n\nBUILD FAILED in 4s\n"
    result = verdict(monkeypatch, tmp_path, lambda repo: retried(repo, rounds), exit_code=1, console=console)
    assert result["passed"] is False and result["counts"]["flaky"] == 1, result
    assert any("exited 1 but its record shows no failing test (only 1 test that failed and passed on retry)" in p for p in result["problems"]), result["problems"]


def test_two_tests_with_one_name_in_one_jvm_are_never_folded_into_each_other(monkeypatch, tmp_path):
    """Dynamic tests can share a name: a failing one beside a passing one is two tests, and the failure stands."""
    rounds = [[("same()", "FAILURE", "the first one fails"), ("same()", "SUCCESS", None)]]
    result = verdict(monkeypatch, tmp_path, lambda repo: retried(repo, rounds), exit_code=1)
    assert result["passed"] is False and result["failure_count"] == 1 and result["counts"]["flaky"] == 0, result


@pytest.mark.parametrize(
    "why, kwargs, rounds",
    [
        ("the plugin is not applied (retries 0): two JVMs are two runs of a test the build did not retry", {"retries": 0}, [[("t()", "FAILURE", "x")], [("t()", "SUCCESS", None)]]),
        ("more attempts than maxRetries + 1 allows", {"retries": 1}, [[("t()", "FAILURE", "x")], [("t()", "FAILURE", "x")], [("t()", "SUCCESS", None)]]),
        ("the record does not name the JVM of each line", {"executors": False}, [[("t()", "FAILURE", "x")], [("t()", "SUCCESS", None)]]),
        ("the last attempt is a skip, which hides the failure before it", {}, [[("t()", "FAILURE", "x")], [("t()", "SKIPPED", None)]]),
        ("a success before a failure is not a retry", {}, [[("t()", "SUCCESS", None)], [("t()", "FAILURE", "x")]]),
    ],
)
def test_attempts_are_folded_only_when_the_record_proves_they_are_retries(monkeypatch, tmp_path, why, kwargs, rounds):
    result = verdict(monkeypatch, tmp_path, lambda repo: retried(repo, rounds, **kwargs), exit_code=1)
    assert result["counts"]["flaky"] == 0, (why, result)
    assert result["passed"] is False, (why, result)


def test_the_executor_of_a_test_is_what_the_record_says_and_a_record_without_it_still_reads(monkeypatch, tmp_path):
    result = verdict(monkeypatch, tmp_path, lambda repo: record(repo))
    assert result["passed"] is True and result["counts"]["flaky"] == 0, result


# ---- TestNG: skips Gradle cannot explain, groups and suites ----------------------------------------------


def under_testng(repo: Path, tests: dict[str, list[tuple[str, str]]], **graph_options) -> list[str]:
    return [init_line(), graph(repo, framework="TestNGOptions", **graph_options), *listener(":test", tests), task_line(":test")]


def test_a_testng_test_skipped_for_a_reason_gradle_does_not_give_is_not_a_pass(monkeypatch, tmp_path):
    """TestNG ends a test SKIPPED when its data provider throws (measured on 9.9.1 and 8.10.2: BUILD SUCCESSFUL, error null)."""
    tests = {"com.acme.DpTest": [("sum", "SKIPPED")], "com.acme.GreenTest": [("a", "SUCCESS"), ("b", "SUCCESS")]}
    result = verdict(monkeypatch, tmp_path, lambda repo: under_testng(repo, tests))
    assert result["passed"] is False and result["exit_code"] == 0, result
    assert any("TestNG skipped 1 test (DpTest.sum)" in p and "data provider throws" in p and "does not say which" in p for p in result["problems"]), result["problems"]


def named_skips(rows: list[str], **by_test: tuple[str, str]) -> list[str]:
    """`rows` with the exception Gradle 9 hands over for each skipped test (by test name): (class, message), as the init script records it."""
    out = []
    for row in rows:
        data = json.loads(row)
        if data.get("event") == "test" and data.get("result") == "SKIPPED" and data["name"] in by_test:
            data["skipClass"], data["skipMessage"] = by_test[data["name"]]
        out.append(json.dumps(data))
    return out


SKIP_EXCEPTION = ("org.testng.SkipException", "not today")
DEPENDENCY = ("java.lang.Throwable", "Method com.acme.DepTest.second() on instance com.acme.DepTest@25be7b63 depends on not successfully finished methods [first]")
PROVIDER = ("java.lang.RuntimeException", "java.lang.RuntimeException: provider broke")


def test_gradle_9_names_a_testng_skip_exception_so_a_skip_the_test_asked_for_is_a_note_and_a_pass(monkeypatch, tmp_path):
    tests = {"com.acme.SkipTest": [("bails", "SKIPPED")], "com.acme.GreenTest": [("a", "SUCCESS")]}
    rows = lambda repo: named_skips(under_testng(repo, tests), bails=SKIP_EXCEPTION)
    result = verdict(monkeypatch, tmp_path, rows)
    assert result["passed"] is True and result["problems"] == [] and "1 test skipped or disabled, so not run" in result["notes"], result


def test_a_testng_skip_whose_exception_is_not_a_skip_exception_is_not_a_pass_and_names_the_exception(monkeypatch, tmp_path):
    tests = {"com.acme.DpTest": [("sum", "SKIPPED")], "com.acme.GreenTest": [("a", "SUCCESS")]}
    result = verdict(monkeypatch, tmp_path, lambda repo: named_skips(under_testng(repo, tests), sum=PROVIDER))
    assert result["passed"] is False, result
    assert any("TestNG skipped 1 test (DpTest.sum) and the exception behind the skip is not a SkipException (RuntimeException: java.lang.RuntimeException: provider broke)" in p for p in result["problems"]), result["problems"]


def test_a_testng_method_skipped_for_its_dependency_is_judged_by_the_dependency(monkeypatch, tmp_path):
    chain = {"com.acme.DepTest": [("first", "SKIPPED"), ("second", "SKIPPED")], "com.acme.GreenTest": [("a", "SUCCESS")]}
    deliberate = verdict(monkeypatch, tmp_path / "a", lambda repo: named_skips(under_testng(repo, chain), first=SKIP_EXCEPTION, second=DEPENDENCY))
    assert deliberate["passed"] is True and deliberate["counts"]["skipped"] == 2, deliberate
    broken = verdict(monkeypatch, tmp_path / "b", lambda repo: named_skips(under_testng(repo, chain), first=PROVIDER, second=DEPENDENCY))
    assert broken["passed"] is False and any("TestNG skipped 1 test (DepTest.first)" in p for p in broken["problems"]), broken


def test_the_same_skip_under_junit_stays_a_note_and_a_pass(monkeypatch, tmp_path):
    tests = {"com.acme.DisabledTest": [("off()", "SKIPPED")], "com.acme.GreenTest": [("a()", "SUCCESS")]}
    result = verdict(monkeypatch, tmp_path, lambda repo: [init_line(), graph(repo, framework="JUnitPlatformOptions"), *listener(":test", tests), task_line(":test")])
    assert result["passed"] is True and "1 test skipped or disabled, so not run" in result["notes"], result


def test_a_testng_skip_beside_a_failure_adds_nothing_the_failure_is_the_cause(monkeypatch, tmp_path):
    tests = {"com.acme.DepTest": [("first", "FAILURE"), ("second", "SKIPPED")]}
    result = verdict(monkeypatch, tmp_path, lambda repo: under_testng(repo, tests), exit_code=1)
    assert result["passed"] is False and result["failure_count"] == 1 and not any("TestNG skipped" in p for p in result["problems"]), result


def test_testng_groups_and_suite_files_that_narrow_the_run_are_named_in_a_note(monkeypatch, tmp_path):
    tests = {"com.acme.GroupTest": [("quick", "SUCCESS")]}
    by_group = verdict(monkeypatch, tmp_path / "a", lambda repo: under_testng(repo, tests, groupsIncluded=["fast"]))
    assert by_group["passed"] is True and any("narrows its tests (includeGroups fast)" in n for n in by_group["notes"]), by_group
    by_suite = verdict(monkeypatch, tmp_path / "b", lambda repo: under_testng(repo, tests, suites=["testng.xml"]))
    assert by_suite["passed"] is True and any("runs the TestNG suite file testng.xml: only the classes and methods it names run" in n for n in by_suite["notes"]), by_suite


def test_zero_tests_under_testng_groups_is_the_groups_doing_as_gradle_9_accepts_it_and_no_pass(monkeypatch, tmp_path):
    result = verdict(monkeypatch, tmp_path, lambda repo: under_testng(repo, {}, groupsIncluded=["nosuch"]))
    assert ":test executed and ran no test, and the build narrows it by groups" in result["notes"], result
    assert result["passed"] is False  # nothing ran anywhere


def test_zero_tests_under_a_testng_suite_file_stays_a_problem_and_does_not_blame_junit(monkeypatch, tmp_path):
    result = verdict(monkeypatch, tmp_path, lambda repo: under_testng(repo, {}, suites=["empty.xml"]))
    assert result["passed"] is False, result
    problem = next(p for p in result["problems"] if "executed and ran no test" in p)
    assert "a TestNG suite file that names no class" in problem and "useJUnitPlatform" not in problem, problem


# ---- a JDK newer than the Gradle runs on -------------------------------------------------------------------

JDK25 = FIXTURES / "jdk25_gradle8"


def jdk_fake(monkeypatch, version_text: str, console: str, exit_code: int = 1):
    """A Gradle whose `--version` prints `version_text` (exit 0) and whose runs print `console` and write no record."""
    fake = install(monkeypatch, lambda argv, cwd, manifest: (exit_code, console), version="8.10.2")
    inner = gradle_check.run_process

    def run_process(argv, cwd, timeout, merge_stderr=True):
        if argv[-1] == "--version":
            return checker.Process(version_text, "", 0, False)
        return inner(argv, cwd, timeout, merge_stderr)

    monkeypatch.setattr(gradle_check, "run_process", run_process)
    return fake


def test_gradle_8_on_jdk_25_gets_a_plain_sentence_naming_the_jdk_and_the_versions_it_runs_on(monkeypatch, tmp_path):
    jdk_fake(monkeypatch, (JDK25 / "version.txt").read_text(), (JDK25 / "console.txt").read_text())
    result = checker.run_check(project(tmp_path, "shop"), timeout=60, profile=JAVA)
    assert result["passed"] is False, result
    first = result["problems"][0]
    assert first.startswith("The JDK is too new for this Gradle: Gradle 8.10.2 is running on Java 25 (`Launcher JVM: 25.0.5`)"), first
    assert "Unsupported class file major version 69" in first and "Gradle 8.10.2 runs on Java 8 to 23" in first, first
    assert "Java 25 needs Gradle 9.1.0 or newer" in first and "Point JAVA_HOME at a JDK in that range" in first, first
    assert any("Unsupported class file major version 69" in p for p in result["problems"][1:]), "Gradle's own text stays"


def test_the_same_sentence_heads_the_refusal_when_ids_were_asked_for(monkeypatch, tmp_path):
    jdk_fake(monkeypatch, (JDK25 / "version.txt").read_text(), (JDK25 / "console.txt").read_text())
    repo = project(tmp_path, "shop")
    with pytest.raises(ValueError) as caught:
        checker.run_check(repo, tests=["com.acme.shop.CartTest.addsItems()"], timeout=60, profile=JAVA)
    message = str(caught.value)
    assert message.startswith("Gradle could not read the build's projects (exit 1): The JDK is too new for this Gradle: Gradle 8.10.2 is running on Java 25"), message
    assert "Gradle said: BUG! exception in phase 'semantic analysis'" in message, message


OTHER_FAILURES = {
    "a dependency that does not resolve": "FAILURE: Build failed with an exception.\n\n* What went wrong:\nCould not determine the dependencies of task ':compileJava'.\n> Could not resolve all dependencies for configuration ':compileClasspath'.\n\nBUILD FAILED in 2s\n",
    "a build script error": "FAILURE: Build failed with an exception.\n\n* Where:\nBuild file 'build.gradle' line: 3\n\n* What went wrong:\nA problem occurred evaluating root project 'shop'.\n> Could not find method nope() for arguments [] on root project 'shop'.\n\nBUILD FAILED in 1s\n",
    "a failure of Gradle's own": "FAILURE: Build failed with an exception.\n\n* What went wrong:\nUnsupported Gradle version 5\n\nBUILD FAILED in 1s\n",
}


@pytest.mark.parametrize("why", sorted(OTHER_FAILURES))
def test_no_such_sentence_for_a_failure_that_is_not_a_jdk_too_new(monkeypatch, tmp_path, why):
    """The same JDK 25 launcher line is there: it is the missing words in Gradle's text that keep the sentence away."""
    jdk_fake(monkeypatch, (JDK25 / "version.txt").read_text(), OTHER_FAILURES[why])
    result = checker.run_check(project(tmp_path, "shop"), timeout=60, profile=JAVA)
    assert result["passed"] is False and result["problems"], result
    assert "JDK" not in text(result) and "Java 25" not in text(result), (why, result)


def test_a_test_that_prints_the_words_does_not_make_a_pass_a_failure_or_get_a_sentence(monkeypatch, tmp_path):
    console = "> Task :test\nSomeTest > prints STANDARD_OUT\n    Unsupported class file major version 69\n\nBUILD SUCCESSFUL in 3s\n"
    repo = project(tmp_path, "shop")

    def script(argv, cwd, manifest):
        lines(manifest, *record(cwd))
        return 0, console

    install(monkeypatch, script, version="8.10.2")
    result = checker.run_check(repo, timeout=60, profile=JAVA)
    assert result["passed"] is True and result["problems"] == [], result


def test_jdk_too_new_gives_each_gradle_its_own_range_from_the_table():
    version = (JDK25 / "version.txt").read_text()
    err = "BUG! exception in phase 'semantic analysis' Unsupported class file major version 69"
    said = lambda gradle: gradle_check.jdk_too_new(err, version, gradle)
    assert "Gradle 8.14.3 runs on Java 8 to 24" in said("8.14.3") and "Java 25 needs Gradle 9.1.0 or newer" in said("8.14.3")
    assert "Gradle 9.0.0 runs on Java 17 to 24" in said("9.0.0")
    assert "too new" in said("8.10.2") and "too new" in said("9.0.0")


def test_jdk_too_new_claims_nothing_where_the_table_is_silent_or_the_jdk_is_not_the_cause():
    err = "Unsupported class file major version 75"  # Java 31: the table stops at 27
    launcher31 = "Launcher JVM:  31.0.1 (Vendor 31.0.1+9)\nDaemon JVM:    /jvm/31 (no JDK specified, using current Java home)\n"
    said = gradle_check.jdk_too_new(err, launcher31, "9.9.1")
    assert "too new" not in said and "Java 31" in said and "Gradle 9.9.1 runs on Java 17 to 27" in said and "needs Gradle" not in said, said
    launcher21 = "Launcher JVM:  21.0.13 (Eclipse Adoptium 21.0.13+9)\nDaemon JVM:    /jvm/21 (no JDK specified, using current Java home)\n"
    other = gradle_check.jdk_too_new("Unsupported class file major version 69", launcher21, "8.10.2")
    assert "too new" not in other and "built for Java 25" in other and "started with is Java 21" in other, other
    forked = gradle_check.jdk_too_new("Unsupported class file major version 69", "Launcher JVM:  25.0.5 (x)\nDaemon JVM:    /jvm/17 (from org.gradle.java.home)\n", "8.10.2")
    assert "too new" not in forked and "started with" not in forked and "is running on" not in forked, forked
    unknown = gradle_check.jdk_too_new("Unsupported class file major version 69", "", None)
    assert unknown.startswith("Gradle stopped on a class file built for Java 25") and "runs on" not in unknown, unknown
    assert gradle_check.jdk_too_new("Unsupported Gradle version 5", launcher31, "9.9.1") is None
    assert gradle_check.jdk_too_new("Unsupported class file major version 12", launcher31, "9.9.1") is None


def test_an_old_java_one_dot_eight_launcher_reads_as_java_8():
    assert gradle_check._java_major("1.8.0_392") == 8 and gradle_check._java_major("25.0.5") == 25 and gradle_check._java_major("17") == 17
    assert gradle_check._java_major("x") is None


def test_a_version_probe_that_dies_on_a_jdk_too_new_says_so(monkeypatch, tmp_path):
    dying = "FAILURE: Build failed with an exception.\n* What went wrong:\nUnsupported class file major version 69\n"
    install(monkeypatch, lambda argv, cwd, manifest: (1, ""), version="8.10.2").version_output = dying
    with pytest.raises(ValueError) as caught:
        checker.run_check(project(tmp_path, "shop"), timeout=60, profile=JAVA)
    assert "could not read the Gradle version" in str(caught.value) and "built for Java 25" in str(caught.value), str(caught.value)


# ---- runs recorded from real Gradle, replayed ----------------------------------------------------------

CAPTURES = FIXTURES / "captures"

# capture -> (passed, tests passed, failed, skipped, flaky) as `check` says it, after the fold of retried attempts
EXPECT = {
    "kotlin-backticks-g8": (False, 2, 1, 0, 0),
    "kotlin-backticks-g9": (False, 2, 1, 0, 0),
    "kotlin-backticks_green-g9": (True, 2, 0, 0, 0),
    "kotlin-beforeall_throws-g9": (False, 3, 1, 0, 0),
    "kotlin-beforeeach_throws-g9": (False, 3, 1, 0, 0),
    "kotlin-compile_error-g9": (False, 0, 0, 0, 0),
    "kotlin-disabled-g9": (True, 1, 0, 2, 0),
    "kotlin-failing-g9": (False, 4, 1, 0, 0),
    "kotlin-green-g8": (True, 4, 0, 0, 0),
    "kotlin-green-g9": (True, 4, 0, 0, 0),
    "kotlin-nested-g9": (False, 2, 1, 0, 0),
    "kotlin-parameterized-g9": (True, 6, 0, 0, 0),
    "kotlin-parameterized_empty_source-g9": (False, 3, 1, 0, 0),
    "kotlin-parameterized_failing_row-g9": (False, 5, 1, 0, 0),
    "kotlin-plugin_missing-g8": (True, 1, 0, 0, 0),
    "kotlin-plugin_missing-g9": (True, 1, 0, 0, 0),
    "kotlin-zero_alone-g9": (False, 0, 0, 0, 0),
    "kotlin-zero_with_green-g9": (True, 3, 0, 0, 0),
    "retry-flaky-g8": (True, 4, 0, 0, 1),
    "retry-flaky-g8-id-com.acme.FlakyTest.flaky": (True, 1, 0, 0, 1),
    "retry-flaky-g9": (True, 4, 0, 0, 1),
    "retry-flaky-g9-id-com.acme.FlakyTest.flaky": (True, 1, 0, 0, 1),
    "retry-flaky_class_retry-g9": (True, 2, 0, 0, 1),
    "retry-flaky_exceeds_retries-g9": (False, 2, 1, 0, 0),
    "retry-flaky_fail_on_passed-g8": (False, 3, 0, 0, 1),
    "retry-flaky_fail_on_passed-g9": (False, 3, 0, 0, 1),
    "retry-flaky_fail_on_passed-g9-id-com.acme.FlakyTest.flaky": (False, 1, 0, 0, 1),
    "retry-flaky_parameterized-g9": (True, 3, 0, 0, 1),
    "retry-flaky_parameterized-g9-id-com.acme.ParamTest.positive": (True, 3, 0, 0, 1),
    "retry-flaky_setup_throws_once-g9": (True, 3, 0, 0, 1),
    "retry-kotlin_flaky-g9": (True, 2, 0, 0, 1),
    "retry-retry_off_by_default_filter-g9": (False, 2, 1, 0, 0),
    "retry-spock_flaky-g9": (True, 2, 0, 0, 1),
    "retry-still_failing-g8": (False, 3, 1, 0, 0),
    "retry-still_failing-g9": (False, 3, 1, 0, 0),
    "retry-still_failing-g9-id-com.acme.BadTest.bad": (False, 0, 1, 0, 0),
    "retry-testng_flaky-g9": (True, 2, 0, 0, 1),
    "retry-testng_still_failing-g9": (False, 1, 1, 0, 0),
    "spock-cleanup_throws-g9": (False, 3, 1, 0, 0),
    "spock-compile_error-g9": (False, 0, 0, 0, 0),
    "spock-failing-g9": (False, 4, 1, 0, 0),
    "spock-green-g8": (True, 4, 0, 0, 0),
    "spock-green-g9": (True, 4, 0, 0, 0),
    "spock-ignored-g9": (True, 1, 0, 3, 0),
    "spock-pending_feature_passes-g9": (False, 1, 1, 0, 0),
    "spock-plugin_missing-g9": (True, 1, 0, 0, 0),
    "spock-setup_throws-g9": (False, 3, 2, 0, 0),
    "spock-setupspec_throws-g9": (False, 3, 1, 0, 0),
    "spock-stepwise-g9": (False, 1, 1, 1, 0),
    "spock-where_empty-g8": (False, 3, 0, 0, 0),
    "spock-where_empty-g9": (False, 3, 0, 0, 0),
    "spock-where_failing_row-g9": (False, 5, 1, 0, 0),
    "spock-where_rollup-g9": (False, 0, 1, 0, 0),
    "spock-where_table-g9": (True, 4, 0, 0, 0),
    "spock-zero_alone-g9": (False, 0, 0, 0, 0),
    "spock-zero_with_green-g9": (True, 3, 0, 0, 0),
    "testng-all_skipped-g9": (False, 0, 0, 1, 0),
    "testng-before_method_throws-g9": (False, 3, 1, 1, 0),
    "testng-class_level_test-g9": (True, 2, 0, 0, 0),
    "testng-compile_error-g9": (False, 0, 0, 0, 0),
    "testng-dataprovider-g8-id-com.acme.DpTest.sum_int_int_int_": (True, 3, 0, 0, 0),
    "testng-dataprovider-g9": (True, 4, 0, 0, 0),
    "testng-dataprovider-g9-id-com.acme.DpTest.sum": (True, 3, 0, 0, 0),
    "testng-dataprovider-g9-id-com.acme.DpTest.sum_int_int_int_": (True, 3, 0, 0, 0),
    "testng-dataprovider_empty-g9": (True, 3, 0, 0, 0),
    "testng-dataprovider_empty-g9-id-com.acme.DpTest.sum": (False, 0, 0, 0, 0),
    "testng-dataprovider_failing_row-g9": (False, 5, 1, 0, 0),
    "testng-dataprovider_throws-g8": (False, 3, 0, 1, 0),
    "testng-dataprovider_throws-g9": (False, 3, 0, 1, 0),
    "testng-dataprovider_throws-g9-id-com.acme.DpTest.sum": (False, 0, 0, 1, 0),
    "testng-depends_fail-g9": (False, 1, 1, 1, 0),
    "testng-depends_missing-g9": (False, 0, 0, 0, 0),
    "testng-depends_ok-g9-id-com.acme.DepTest.second": (False, 0, 0, 0, 0),
    "testng-depends_skip_only-g9": (True, 3, 0, 2, 0),
    "testng-failing-g9": (False, 4, 1, 0, 0),
    "testng-failing-g9-id-com.acme.BadTest.bad": (False, 0, 1, 0, 0),
    "testng-green-g8": (True, 5, 0, 0, 0),
    "testng-green-g9": (True, 5, 0, 0, 0),
    "testng-green-g9-id-com.acme.GreenTest.a": (True, 1, 0, 0, 0),
    "testng-groups_include-g8": (True, 1, 0, 0, 0),
    "testng-groups_include-g9": (True, 1, 0, 0, 0),
    "testng-groups_include-g9-id-com.acme.GroupTest.slowOne": (False, 0, 0, 0, 0),
    "testng-groups_include_nothing-g9": (False, 0, 0, 0, 0),
    "testng-setup_throws-g8": (False, 3, 1, 2, 0),
    "testng-setup_throws-g9": (False, 3, 1, 2, 0),
    "testng-setup_throws-g9-id-com.acme.SetupTest.a": (False, 0, 1, 1, 0),
    "testng-skipped-g8": (False, 1, 0, 1, 0),
    "testng-skipped-g9": (True, 1, 0, 1, 0),
    "testng-skipped-g9-id-com.acme.SkipTest.bails": (False, 0, 0, 1, 0),
    "testng-skipped-g9-id-com.acme.SkipTest.off": (False, 0, 0, 0, 0),
    "testng-xml_all-g9": (True, 5, 0, 0, 0),
    "testng-xml_empty-g9": (False, 0, 0, 0, 0),
    "testng-xml_missing_class-g9": (False, 0, 0, 0, 0),
    "testng-xml_partial-g8": (True, 3, 0, 0, 0),
    "testng-xml_partial-g9": (True, 3, 0, 0, 0),
    "testng-xml_partial-g9-id-com.acme.GreenTest.a": (True, 1, 0, 0, 0),
    "testng-xml_partial-g9-id-com.acme.OtherTest.x": (False, 0, 0, 0, 0),
    "testng-zero_alone-g8": (False, 0, 0, 0, 0),
    "testng-zero_alone-g9": (False, 0, 0, 0, 0),
    "testng-zero_with_green-g9": (True, 3, 0, 0, 0),
}

# captures of an id that ripple refuses (before it asks Gradle to run anything), with what the refusal must say
JAVA_ONLY = "ripple reads ids and paths in Java sources only"
REFUSED = {
    "kotlin-green-g9-id-GreenTest.kt": ("is not a Java test file", JAVA_ONLY, "Kotlin"),
    "kotlin-green-g9-id-com.acme.GreenTest": ("no test class or method of that name", JAVA_ONLY, "Kotlin"),
    "spock-green-g9-id-GreenSpec.groovy": ("is not a Java test file", JAVA_ONLY, "Groovy"),
    "spock-green-g9-id-com.acme.GreenSpec": ("no test class or method of that name", JAVA_ONLY, "Groovy"),
    "testng-class_level_test-g9-id-com.acme.AllTest.a": ("a class-level @Test, as TestNG allows, is not read",),
    "testng-zero_with_green-g9-id-com.acme.EmptyTest": ("declares no @Test method ripple reads",),
}

# what a verdict must say, beyond its numbers: capture -> substrings of the problems, failures and notes (a leading `!` means: must not appear)
SAYS = {
    "retry-flaky-g9": ["failed and then passed on retry", "FlakyTest.flaky()", "Gradle counts each as passed"],
    "retry-flaky-g8": ["failed and then passed on retry", "FlakyTest.flaky()"],
    "retry-flaky-g9-id-com.acme.FlakyTest.flaky": ["failed and then passed on retry"],
    "retry-flaky_parameterized-g9": ["ParamTest.positive(int)[2]", "!ParamTest.positive(int)[1]"],
    "retry-flaky_class_retry-g9": ["FlakyTest.flaky()"],
    "retry-flaky_setup_throws_once-g9": ["FlakyTest.a()"],
    "retry-testng_flaky-g9": ["FlakyTest.flaky"],
    "retry-spock_flaky-g9": ["FlakySpec.flaky"],
    "retry-kotlin_flaky-g9": ["FlakyTest.flaky with spaces()"],
    "retry-still_failing-g9": ["failed in all 3 attempts of the test-retry plugin", "BadTest.bad()"],
    "retry-still_failing-g8": ["failed in all 3 attempts of the test-retry plugin"],
    "retry-testng_still_failing-g9": ["failed in all 3 attempts of the test-retry plugin"],
    "retry-flaky_exceeds_retries-g9": ["failed in all 2 attempts", "!failed and then passed"],
    "retry-retry_off_by_default_filter-g9": ["FlakyTest.flaky(): first attempt", "!attempts"],
    "retry-flaky_fail_on_passed-g9": ["exited 1 but its record shows no failing test (only 1 test that failed and passed on retry)"],
    "retry-flaky_fail_on_passed-g8": ["exited 1 but its record shows no failing test (only 1 test that failed and passed on retry)"],
    "testng-dataprovider_throws-g9": ["TestNG skipped 1 test (DpTest.sum) and the exception behind the skip is not a SkipException (RuntimeException: java.lang.RuntimeException: provider broke)"],
    "testng-dataprovider_throws-g8": ["TestNG skipped 1 test (DpTest.sum)", "Gradle's record does not say which here"],
    "testng-dataprovider_throws-g9-id-com.acme.DpTest.sum": ["TestNG skipped 1 test (DpTest.sum)", "skipped or disabled, so it did not run"],
    "testng-skipped-g9": ["1 test skipped or disabled, so not run", "!TestNG skipped"],
    "testng-skipped-g8": ["TestNG skipped 1 test (SkipTest.bails)", "Gradle's record does not say which here"],
    "testng-skipped-g9-id-com.acme.SkipTest.bails": ["skipped or disabled, so it did not run"],
    "testng-depends_skip_only-g9": ["2 tests skipped or disabled, so not run", "!TestNG skipped"],
    "testng-all_skipped-g9": ["every test that ran was skipped"],
    "testng-groups_include-g9": ["narrows its tests (includeGroups fast)"],
    "testng-groups_include_nothing-g9": ["narrows it by groups", "no tests ran"],
    "testng-xml_partial-g9": ["runs the TestNG suite file testng.xml", "a test class it does not name did not"],
    "testng-xml_partial-g9-id-com.acme.OtherTest.x": ["Gradle matched no test to the `--tests` filter"],
    "testng-dataprovider_empty-g9-id-com.acme.DpTest.sum": ["Gradle matched no test to the `--tests` filter"],
    "testng-skipped-g9-id-com.acme.SkipTest.off": ["Gradle matched no test to the `--tests` filter"],
    "testng-zero_alone-g8": ["a test class that holds no @Test method", "!useJUnitPlatform"],
    "testng-zero_alone-g9": ["a test class that holds no @Test method"],
    "testng-depends_missing-g9": ["build failed: task :test: Test process encountered an unexpected problem", "!executed and ran no test"],
    "testng-xml_missing_class-g9": ["build failed: task :test: Test process encountered an unexpected problem", "!executed and ran no test"],
    "testng-depends_ok-g9-id-com.acme.DepTest.second": ["build failed: task :test: Test process encountered an unexpected problem", "!matched no test"],
    "testng-dataprovider-g9-id-com.acme.DpTest.sum_int_int_int_": ["!only other overloads", "!cannot be told"],
    "testng-dataprovider-g8-id-com.acme.DpTest.sum_int_int_int_": ["!only other overloads", "!cannot be told"],
    "testng-before_method_throws-g9": ["FAILED src/test/java/com/acme/SetupTest.java::SetupTest.setUp: setup broke"],
    "testng-compile_error-g9": ["compilation failed: BrokenTest.java:8"],
    "spock-where_empty-g9": ['failed with "There were failing tests"', "outside any test"],
    "spock-where_empty-g8": ['failed with "There were failing tests"'],
    "spock-compile_error-g9": ["compilation failed: BrokenSpec.groovy:9", "!build failed: task :compileTestGroovy"],
    "spock-failing-g9": ["BadSpec.bad one: Condition not satisfied: 1 == 2"],
    "spock-ignored-g9": ["3 tests skipped or disabled, so not run"],
    "spock-pending_feature_passes-g9": ["@PendingFeature but passes unexpectedly"],
    "spock-plugin_missing-g9": ["Groovy test files (src/test/groovy)", "the build never compiles them"],
    "spock-zero_alone-g9": ["a Spock specification with no feature", "!useJUnitPlatform"],
    "kotlin-compile_error-g9": ["compilation failed: BrokenTest.kt:10 Initializer type mismatch", "!build failed: task :compileTestKotlin"],
    "kotlin-backticks-g9": ["FAILED com.acme.SpacesTest::SpacesTest.fails when asked()"],
    "kotlin-backticks-g8": ["FAILED com.acme.SpacesTest::SpacesTest.fails when asked()"],
    "kotlin-disabled-g9": ["2 tests skipped or disabled, so not run"],
    "kotlin-nested-g9": ["OuterTest.Inner.innerFails()"],
    "kotlin-parameterized_empty_source-g9": ["You must configure at least one set of arguments"],
    "kotlin-parameterized_failing_row-g9": ["ParamTest.positive(int)[2]"],
    "kotlin-plugin_missing-g9": ["Kotlin test files (src/test/kotlin)", "reads no Kotlin classes"],
    "kotlin-plugin_missing-g8": ["Kotlin test files (src/test/kotlin)"],
    "kotlin-zero_alone-g9": ["a Kotlin class with no @Test", "!useJUnitPlatform"],
}


def capture_names() -> list[str]:
    return sorted(p.name for p in CAPTURES.iterdir() if p.is_dir())


def replay_install(monkeypatch, name: str) -> dict:
    """The Gradle of the capture `name`, call by call, answering `--version` with what the real one printed. Returns the capture's meta.json."""
    monkeypatch.setattr(gradle_check_support, "CAPTURES", CAPTURES)
    meta = json.loads((CAPTURES / name / "meta.json").read_text())
    version_file = CAPTURES / name / "version.txt"
    version_text = version_file.read_text() if version_file.exists() else ""
    found = re.search(r"^Gradle (\S+)", version_text, re.MULTILINE)
    install(monkeypatch, gradle_check_support.replay(name), version=found.group(1) if found else "9.9.1")
    inner = gradle_check.run_process

    def run_process(argv, cwd, timeout, merge_stderr=True):
        if argv[-1] == "--version" and version_text:
            return checker.Process(version_text, "", 0, False)
        return inner(argv, cwd, timeout, merge_stderr)

    monkeypatch.setattr(gradle_check, "run_process", run_process)
    return meta


def replayed(monkeypatch, tmp_path: Path, name: str) -> dict:
    meta = replay_install(monkeypatch, name)
    repo = gradle_check_support.capture_repo(tmp_path, name)
    return checker.run_check(repo, tests=meta["request"] or None, timeout=60, profile=JAVA)


def said(result: dict, name: str) -> None:
    body = text(result)
    for want in SAYS.get(name, []):
        if want.startswith("!"):
            assert want[1:] not in body, (name, want, body)
        else:
            assert want in body, (name, want, body)


def test_every_capture_has_an_expectation():
    assert set(capture_names()) == set(EXPECT) | set(REFUSED), set(capture_names()) ^ (set(EXPECT) | set(REFUSED))
    assert set(SAYS) <= set(EXPECT), set(SAYS) - set(EXPECT)


@pytest.mark.parametrize("name", sorted(EXPECT))
def test_a_run_recorded_from_real_gradle_gets_the_verdict_the_record_proves(monkeypatch, tmp_path, name):
    result = replayed(monkeypatch, tmp_path, name)
    passed, ok, failed, skipped, flaky = EXPECT[name]
    counts = result["counts"]
    assert (result["passed"], counts["passed"], counts["failed"], counts["skipped"], counts["flaky"]) == (passed, ok, failed, skipped, flaky), result
    if passed:
        assert result["problems"] == [] and result["failures"] == [], result
    else:
        assert result["problems"] or result["failures"], result
    said(result, name)


@pytest.mark.parametrize("name", sorted(REFUSED))
def test_an_id_ripple_cannot_resolve_is_refused_with_the_reason(monkeypatch, tmp_path, name):
    with pytest.raises(ValueError) as caught:
        replayed(monkeypatch, tmp_path, name)
    for part in REFUSED[name]:
        assert part in str(caught.value), (name, part, str(caught.value))


def test_the_two_gradles_say_the_same_of_every_case_recorded_on_both():
    """Where a case was recorded on 8.10.2 and on 9.9.1 the expectation is one: the listener sees the same tests on both."""
    on8 = [n for n in EXPECT if "-g8" in n and n != "testng-skipped-g8"]
    assert on8, "no case recorded on Gradle 8"
    for name in on8:
        assert EXPECT[name] == EXPECT[name.replace("-g8", "-g9")], name
    # the one difference is Gradle 9's: only it hands over the exception behind a skip, so it can tell TestNG's SkipException from a failed data provider
    assert EXPECT["testng-skipped-g8"][0] is False and EXPECT["testng-skipped-g9"][0] is True


def test_a_failure_of_a_spock_assertion_is_one_line_and_names_the_expression(monkeypatch, tmp_path):
    result = replayed(monkeypatch, tmp_path, "spock-failing-g9")
    assert len(result["failures"]) == 1 and "\n" not in result["failures"][0], result["failures"]


def test_a_retried_parameterized_method_is_one_result_per_invocation_not_one_per_attempt(monkeypatch, tmp_path):
    """The plugin re-ran all three invocations when the second failed: [1] and [3] passed twice, and count once."""
    result = replayed(monkeypatch, tmp_path, "retry-flaky_parameterized-g9")
    assert result["counts"]["passed"] == 3 and result["counts"]["flaky"] == 1 and result["passed"] is True, result


def test_the_record_of_a_retried_run_names_the_jvm_of_every_test(monkeypatch, tmp_path):
    """What `settle` stands on: each test line says its executor, and a retry round is a new one (measured on both Gradles)."""
    for name in ("retry-flaky-g9", "retry-flaky-g8"):
        manifest = gradle_check.read_manifest(CAPTURES / name / "calls" / "0.manifest")
        flaky = [r for r in manifest.results if r.name == "flaky()"]
        assert [r.outcome for r in flaky] == ["FAILURE", "SUCCESS"], name
        assert [r.executor for r in flaky] == ["Gradle Test Executor 1", "Gradle Test Executor 2"], name
        task = manifest.task(":test")
        assert task is not None and task.retries == 2, name


def test_gradle_names_testng_data_driven_tests_with_their_values_not_their_types():
    """Why a TestNG overload is not told by the parentheses of the name: `sum[0](1, 2, 3)` holds the arguments."""
    manifest = gradle_check.read_manifest(CAPTURES / "testng-dataprovider-g9" / "calls" / "0.manifest")
    names = sorted(r.name for r in manifest.results if r.cls == "com.acme.DpTest")
    assert names == ["plain", "sum[0](1, 2, 3)", "sum[1](2, 3, 5)", "sum[2](5, 5, 10)"], names
    assert manifest.task(":test").framework == "TestNGOptions"


# ---- live: the projects of the captures on real Gradle ---------------------------------------------------

REQUIRED = os.environ.get("RIPPLE_REQUIRE_LIVE_GRADLE") == "1"
GRADLES = {
    "9": (find_gradle(), os.environ.get("RIPPLE_TEST_GRADLE_HOME", "/tmp/gradle-toolchain/home")),
    "8": (
        os.environ.get("RIPPLE_TEST_GRADLE8") or next(iter(sorted(glob.glob("/tmp/java-inv-gradle/gradle-8.*/bin/gradle"))), None),
        os.environ.get("RIPPLE_TEST_GRADLE8_HOME", "/tmp/java-inv-gradle/home"),
    ),
}
JDKS = {"9": (find_java(), None if find_java() else "no JDK (set JAVA_HOME)"), "8": gradle8_java()}
# where each framework's jars sit in a Gradle user home (caches/modules-2/files-2.1/<group>/<artifact>/<version>), by what its build file says
JARS = {
    "org.testng:testng:": [("org.testng", "testng", "7.12.0")],
    "org.spockframework:spock-core:": [("org.spockframework", "spock-core", "2.4-groovy-4.0"), ("org.apache.groovy", "groovy", "4.0.27")],
    "org.jetbrains.kotlin.jvm": [("org.jetbrains.kotlin.jvm", "org.jetbrains.kotlin.jvm.gradle.plugin", "2.4.21"), ("org.jetbrains.kotlin", "kotlin-compiler-embeddable", "2.4.21")],
    "org.gradle.test-retry": [("org.gradle.test-retry", "org.gradle.test-retry.gradle.plugin", "1.6.6")],
    "junit-jupiter": [("org.junit.jupiter", "junit-jupiter", "5.11.4")],
}
LIVE = [
    "testng-green-g9", "testng-green-g8", "testng-failing-g9", "testng-dataprovider-g9-id-com.acme.DpTest.sum", "testng-dataprovider_throws-g9",
    "testng-setup_throws-g8", "testng-skipped-g9", "testng-skipped-g8", "testng-xml_partial-g9", "testng-zero_alone-g9", "testng-compile_error-g9", "testng-groups_include-g9",
    "spock-green-g9", "spock-green-g8", "spock-failing-g9", "spock-where_table-g9", "spock-setup_throws-g9", "spock-zero_alone-g9", "spock-compile_error-g9",
    "spock-ignored-g9", "spock-plugin_missing-g9",
    "kotlin-green-g9", "kotlin-green-g8", "kotlin-backticks-g9", "kotlin-parameterized-g9", "kotlin-beforeeach_throws-g9", "kotlin-zero_alone-g9",
    "kotlin-compile_error-g9", "kotlin-disabled-g9", "kotlin-plugin_missing-g9",
    "retry-flaky-g9", "retry-flaky-g8", "retry-still_failing-g9", "retry-flaky_fail_on_passed-g9", "retry-flaky-g9-id-com.acme.FlakyTest.flaky",
    "retry-testng_flaky-g9", "retry-flaky_parameterized-g9",
]


def jars_missing(name: str, home: str) -> str | None:
    """The coordinates a capture's build needs that the Gradle user home `home` does not hold, or None when it holds them all."""
    build = (CAPTURES / name / "project" / "build.gradle").read_text()
    missing = []
    for key, coordinates in JARS.items():
        if key in build:
            for group, artifact, version in coordinates:
                if not glob.glob(f"{home}/caches/modules-2/files-2.1/{group}/{artifact}/{version}/*/*"):
                    missing.append(f"{group}:{artifact}:{version}")
    return f"{', '.join(missing)} not in {home} (RIPPLE_TEST_GRADLE{'8' if '-g8' in name else ''}_HOME)" if missing else None


def live_unavailable(name: str) -> str | None:
    version = "8" if "-g8" in name else "9"
    gradle, home = GRADLES[version]
    if JDKS[version][1] is not None:
        return JDKS[version][1]
    if gradle is None or not Path(gradle).exists():
        return f"no Gradle {version} (see test_check_gradle_live_junit4.py)"
    return jars_missing(name, home)


@pytest.mark.parametrize("name", LIVE)
def test_the_projects_of_the_captures_give_the_replayed_verdict_on_real_gradle(monkeypatch, tmp_path, name):
    assert set(LIVE) <= set(EXPECT), set(LIVE) - set(EXPECT)
    why = live_unavailable(name)
    if why is not None:
        if REQUIRED:
            pytest.fail(f"RIPPLE_REQUIRE_LIVE_GRADLE=1 but the live framework tests cannot run {name}: {why}", pytrace=False)
        pytest.skip(why)
    version = "8" if "-g8" in name else "9"
    binary, home = GRADLES[version]
    java_home = JDKS[version][0]
    monkeypatch.setenv("JAVA_HOME", java_home)
    monkeypatch.setenv("PATH", f"{java_home}/bin:{Path(binary).parent}:{os.environ['PATH']}")
    monkeypatch.setenv("GRADLE_USER_HOME", home)
    for var in ("GRADLE_OPTS", "JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "JAVA_OPTS"):
        monkeypatch.delenv(var, raising=False)
    meta = json.loads((CAPTURES / name / "meta.json").read_text())
    repo = tmp_path / "repo"
    shutil.copytree(CAPTURES / name / "project", repo)
    write(repo / "gradle.properties", "org.gradle.offline=true\n")
    result = checker.run_check(repo.resolve(), tests=meta["request"] or None, timeout=1500, profile=JAVA)
    passed, ok, failed, skipped, flaky = EXPECT[name]
    counts = result["counts"]
    assert (result["passed"], counts["passed"], counts["failed"], counts["skipped"], counts["flaky"]) == (passed, ok, failed, skipped, flaky), result
    said(result, name)
