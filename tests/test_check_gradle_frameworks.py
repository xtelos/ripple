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


def test_a_flaky_pass_that_the_build_fails_anyway_is_not_a_pass_and_keeps_the_failed_attempt(monkeypatch, tmp_path):
    """`failOnPassedAfterRetry = true`: Gradle exits 1 with every test passed in the end. A run Gradle failed folds nothing (round 2 of the review): the
    failed attempt stays a failure, with the one true thing the record says about it, that a later attempt in another JVM passed."""
    rounds = [[("flaky()", "FAILURE", "first")], [("flaky()", "SUCCESS", None)]]
    console = "> Task :test FAILED\n\nFAILURE: Build failed with an exception.\n\n* What went wrong:\nExecution failed for task ':test'.\n> There were flaky tests\n\nBUILD FAILED in 4s\n"
    result = verdict(monkeypatch, tmp_path, lambda repo: retried(repo, rounds), exit_code=1, console=console)
    assert result["passed"] is False and result["counts"]["flaky"] == 0 and result["counts"]["failed"] == 1, result
    assert result["failure_count"] == 1 and "a later run of the same test, in another test JVM, passed" in result["failures"][0], result["failures"]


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


def test_a_line_that_names_no_jvm_is_never_folded_even_when_the_other_names_one(monkeypatch, tmp_path):
    """Rule: every line names its JVM. One line without it cannot be shown to come from another JVM than the line beside it."""
    def rows(repo):
        out = [init_line(), graph(repo, retries=2), attempt(CLS, "t()", "FAILURE", None, "first")]
        out += closing(":test", CLS, E1, [("t()", "FAILURE")])
        out += [attempt(CLS, "t()", "SUCCESS", E2)] + closing(":test", CLS, E2, [("t()", "SUCCESS")])
        return run_end(out, ["FAILURE", "SUCCESS"])

    result = verdict(monkeypatch, tmp_path, rows)
    assert result["passed"] is False and result["counts"]["flaky"] == 0 and result["failure_count"] == 1, result


def test_without_the_retry_plugin_a_failure_that_a_later_jvm_passed_is_left_exactly_as_before(monkeypatch, tmp_path):
    """Rule: the plugin is on for the task. A JUnit 4 class run directly and through a suite class gives two lines in two JVMs with no retry
    anywhere: that must read as it did before the fold existed (a failure, no word about a later run), because no retry was ever asked for."""
    rounds = [[("t()", "FAILURE", "x")], [("t()", "SUCCESS", None)]]
    result = verdict(monkeypatch, tmp_path, lambda repo: retried(repo, rounds, retries=0), exit_code=1)
    assert result["passed"] is False and result["failure_count"] == 1, result
    assert "later run" not in result["failures"][0] and result["counts"]["flaky"] == 0, result["failures"]


def test_the_executor_of_a_test_is_what_the_record_says_and_a_record_without_it_still_reads(monkeypatch, tmp_path):
    result = verdict(monkeypatch, tmp_path, lambda repo: record(repo))
    assert result["passed"] is True and result["counts"]["flaky"] == 0, result


# ---- what a fold of retried attempts may remove (round 1 of the review) ------------------------------------
#
# `settle` is the one thing that removes a failure from the record, so each rule of it is one test below, and each was a false green or a
# false red of the first version: a failure folded into a pass where nothing proved Gradle retried that test and the retry passed.

CLS = "com.acme.FlakyTest"
E1, E2, E3 = "Gradle Test Executor 1", "Gradle Test Executor 2", "Gradle Test Executor 3"


def closing(task: str, cls: str, executor: str, rows: list[tuple[str, str]], exec_result: str | None = None, error: str | None = None) -> list[str]:
    """The class suite and the test JVM's suite that Gradle writes when a JVM is done: `rows` are (name, result) of what it ran."""
    got = [r for _, r in rows]
    outcome = exec_result or ("FAILURE" if "FAILURE" in got else "SUCCESS")
    numbers = (len(got), got.count("SUCCESS"), got.count("FAILURE"), got.count("SKIPPED"))
    return [suite_line(task, cls, 2, outcome, *numbers, cls), suite_line(task, executor, 1, outcome, *numbers, error=error)]


def run_end(rows: list[str], every: list[str], task: str = ":test") -> list[str]:
    return rows + [suite_line(task, f"Gradle Test Run {task}", 0, "FAILURE" if "FAILURE" in every else "SUCCESS", len(every), every.count("SUCCESS"), every.count("FAILURE"), every.count("SKIPPED")), task_line(task)]


def test_a_run_gradle_failed_folds_nothing(monkeypatch, tmp_path):
    """Rule: Gradle exited 0. Two runs of a test in two JVMs that Gradle then failed are not shown to be a retry."""
    rounds = [[("flaky()", "FAILURE", "first")], [("flaky()", "SUCCESS", None)]]
    for code in (1, 2):
        result = verdict(monkeypatch, tmp_path / str(code), lambda repo: retried(repo, rounds), exit_code=code)
        assert result["passed"] is False and result["counts"]["flaky"] == 0 and result["failure_count"] == 1, result


def test_ignore_failures_never_makes_a_failed_attempt_a_flaky_pass(monkeypatch, tmp_path):
    """Rule: the task is not ignoreFailures. Gradle exits 0 there whatever the tests did, so its exit proves no retry passed."""
    rounds = [[("flaky()", "FAILURE", "first")], [("flaky()", "SUCCESS", None)]]
    result = verdict(monkeypatch, tmp_path, lambda repo: retried(repo, rounds, ignoreFailures=True))
    assert result["passed"] is False and result["counts"]["flaky"] == 0 and result["failure_count"] == 1, result
    assert any("ignoreFailures" in n for n in result["notes"]) and not any("failed and then passed on retry" in n for n in result["notes"]), result["notes"]
    assert any("gradle exited 0 although tests failed (ignoreFailures or the like)" in n for n in result["notes"]), result["notes"]


def test_a_failed_attempt_beside_a_pass_that_was_no_retry_stays_a_failure_when_the_run_has_more_lines_than_retries_allow(monkeypatch, tmp_path):
    """Rule: no more lines than maxRetries + 1. A test run directly and again through a suite class is not a retry of itself."""
    rounds = [[("t()", "FAILURE", "x")], [("t()", "SUCCESS", None)], [("t()", "SUCCESS", None)]]
    result = verdict(monkeypatch, tmp_path, lambda repo: retried(repo, rounds, retries=1))
    assert result["passed"] is False and result["counts"]["flaky"] == 0 and result["failure_count"] == 1, result


def test_the_last_attempt_decides_so_a_class_the_plugin_ran_again_whole_is_still_one_flaky_test(monkeypatch, tmp_path):
    """The plugin reruns a whole parameterized method or class, so a test can be F,S,S or S,F,S across its JVMs; Gradle passes the task (finding 5)."""
    for number, (shape, retries) in enumerate((("FSS", 3), ("SFS", 3), ("FFS", 3), ("FS", 2))):
        rounds = [[("p(int)[1]", {"F": "FAILURE", "S": "SUCCESS"}[c], "x" if c == "F" else None)] for c in shape]
        result = verdict(monkeypatch, tmp_path / str(number), lambda repo: retried(repo, rounds, retries=retries))
        assert result["passed"] is True and result["counts"]["flaky"] == 1 and result["counts"]["passed"] == 1 and result["failures"] == [], (shape, result)
        assert result["problems"] == [] and not any("the failures are real" in n for n in result["notes"]), (shape, result)


def test_a_last_attempt_that_fails_is_a_failure_whatever_passed_before(monkeypatch, tmp_path):
    rounds = [[("p()", "SUCCESS", None)], [("p()", "SUCCESS", None)], [("p()", "FAILURE", "late")]]
    result = verdict(monkeypatch, tmp_path, lambda repo: retried(repo, rounds, retries=3), exit_code=1)
    assert result["passed"] is False and result["counts"]["failed"] == 1 and result["counts"]["flaky"] == 0, result


def test_the_note_for_a_failure_gradle_passed_does_not_say_ignore_failures_when_the_retry_plugin_is_why(monkeypatch, tmp_path):
    """Two tests with one name in one JVM are never folded; Gradle exits 0 for the retried task (finding 5): the note must not call the failure real."""
    rounds = [[("same()", "FAILURE", "x"), ("same()", "SUCCESS", None)], [("same()", "SUCCESS", None), ("same()", "SUCCESS", None)]]
    result = verdict(monkeypatch, tmp_path, lambda repo: retried(repo, rounds))
    assert result["passed"] is False and result["failure_count"] == 1, result
    assert not any("the failures are real" in n for n in result["notes"]), result["notes"]
    assert any("the test-retry plugin retried tests here" in n for n in result["notes"]), result["notes"]


def record_where_the_first_jvm_never_closes(repo: Path, framework: str | None = None, extra_first: list[tuple[str, str, str | None]] | None = None) -> list[str]:
    """What `System.exit(0)` in a JVM that already held a failed test leaves: the retry round's lines come first, Gradle ends the first JVM's suites last."""
    options = {"framework": framework} if framework else {}
    first = [("a()", "FAILURE", "first"), ("b()", "SUCCESS", None)] + (extra_first or [])
    rows = [init_line(), graph(repo, retries=2, **options)]
    rows += [attempt(CLS, n, r, E1, e) for n, r, e in first]
    rows += [attempt(CLS, "a()", "SUCCESS", E2)]
    rows += closing(":test", CLS, E2, [("a()", "SUCCESS")])
    rows += closing(":test", CLS, E1, [(n, r) for n, r, _ in first])
    return run_end(rows, [r for _, r, _ in first] + ["SUCCESS"])


def test_a_failed_attempt_in_a_jvm_that_never_closed_itself_is_a_flaky_pass_ripple_refuses(monkeypatch, tmp_path):
    """Rule: the JVM that held a failed attempt closed itself before the next attempt began. `@AfterAll { System.exit(0) }` after a flaky test (finding 2)."""
    result = verdict(monkeypatch, tmp_path, record_where_the_first_jvm_never_closes)
    assert result["passed"] is False and result["counts"]["flaky"] == 1 and result["counts"]["passed"] == 2 and result["failures"] == [], result
    assert any("FlakyTest.a() failed in Gradle Test Executor 1 and passed on retry, but that test JVM was not closed by itself before the retry began" in p for p in result["problems"]), result["problems"]


def test_a_failed_attempt_in_a_jvm_that_closed_itself_first_is_not_doubted(monkeypatch, tmp_path):
    rounds = [[("a()", "FAILURE", "first"), ("b()", "SUCCESS", None)], [("a()", "SUCCESS", None)]]
    result = verdict(monkeypatch, tmp_path, lambda repo: retried(repo, rounds))
    assert result["passed"] is True and result["problems"] == [] and result["counts"]["flaky"] == 1, result


def test_failfast_with_a_flaky_failure_is_refused_because_the_first_round_stopped_at_it(monkeypatch, tmp_path):
    """Rule: failFast. Gradle stops the task at its first failing test and the retry round runs only that one (finding 3)."""
    rounds = [[("a()", "FAILURE", "first")], [("a()", "SUCCESS", None)]]
    result = verdict(monkeypatch, tmp_path, lambda repo: retried(repo, rounds, failFast=True))
    assert result["passed"] is False and result["counts"]["flaky"] == 1, result
    assert any("failFast set (or --fail-fast was given): Gradle stops a test task at its first failing test" in p and "FlakyTest.a()" in p for p in result["problems"]), result["problems"]
    again = verdict(monkeypatch, tmp_path / "b", lambda repo: retried(repo, rounds, failFast=False))
    assert again["passed"] is True, again


def test_a_suite_that_ended_failure_with_an_error_of_its_own_is_not_explained_by_a_flaky_pass(monkeypatch, tmp_path):
    """Rule: a container that failed (or a JVM that died) decides on its own: the fold of a failed test does not cover it."""
    def rows(repo):
        out = [init_line(), graph(repo, retries=2), attempt(CLS, "a()", "FAILURE", E1, "first")]
        out += closing(":test", CLS, E1, [("a()", "FAILURE")], error="Process 'Gradle Test Executor 1' finished with non-zero exit value 137")
        out += [attempt(CLS, "a()", "SUCCESS", E2)] + closing(":test", CLS, E2, [("a()", "SUCCESS")])
        return run_end(out, ["FAILURE", "SUCCESS"])

    result = verdict(monkeypatch, tmp_path, rows)
    assert result["passed"] is False, result
    assert any("ended FAILURE with an error of its own" in p and "non-zero exit value 137" in p for p in result["problems"]), result["problems"]


def test_the_listener_record_names_failfast_and_the_order_of_its_lines():
    """What the new rules stand on, from a real capture: the graph says failFast, and a line knows its place in the record."""
    manifest = gradle_check.read_manifest(CAPTURES / "retry-flaky-g9" / "calls" / "0.manifest")
    assert manifest.task(":test").fail_fast is False
    closes = [s.seq for s in manifest.suites if s.level == 1]
    flaky = [r.seq for r in manifest.results if r.name == "flaky()"]
    assert len(closes) == 2 and closes[0] < flaky[1] < closes[1], (closes, flaky)  # the first JVM closed itself before the retry JVM ran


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


def skipped_row(cls: str, name: str, executor: str, klass: str | None = None, message: str | None = None, supers: list[str] | None = None) -> str:
    """A TestNG skip as the init script records it on Gradle 9: the exception behind it (`klass`, `message`) and its superclass names (`supers`)."""
    row = {"event": "test", "task": ":test", "cls": cls, "name": name, "result": "SKIPPED", "ms": 0, "assumed": False, "error": None, "executor": executor}
    if klass is not None:
        row.update(skipClass=klass, skipMessage=message, skipSupers=supers)
    return json.dumps(row)


def rounds_under_testng(repo: Path, rounds: list[list[str]], results: list[list[str]], retries: int = 2, **graph_options) -> list[str]:
    """A TestNG task whose rounds are lists of record lines (`rounds`) and the results of each (`results`): every JVM closes itself after its lines."""
    out = [init_line(), graph(repo, framework="TestNGOptions", retries=retries, **graph_options)]
    every: list[str] = []
    for number, (lines_, got) in enumerate(zip(rounds, results), 1):
        out += lines_
        every += got
        executor = f"Gradle Test Executor {number}"
        out += [suite_line(":test", executor, 1, "FAILURE" if "FAILURE" in got else "SUCCESS", len(got), got.count("SUCCESS"), got.count("FAILURE"), got.count("SKIPPED"))]
    return run_end(out, every)


SKIP_SUPERS = ["org.testng.SkipException", "java.lang.RuntimeException", "java.lang.Exception", "java.lang.Throwable", "java.lang.Object"]


def test_a_broken_data_provider_is_not_hidden_by_a_flaky_test_in_the_same_task(monkeypatch, tmp_path):
    """finding 1: `DpTest.sum` is skipped for a provider that threw, `flaky` failed once and passed on retry; Gradle exits 0. The fold must not
    take away the failure the skip rule looked at: the check reads the tests after the fold (and with test-retry applied Gradle hands over no exception)."""
    rounds = [[skipped_row("com.acme.DpTest", "sum", E1), attempt("com.acme.FlakyTest", "flaky", "FAILURE", E1, "first")], [attempt("com.acme.FlakyTest", "flaky", "SUCCESS", E2)]]
    results = [["SKIPPED", "FAILURE"], ["SUCCESS"]]
    result = verdict(monkeypatch, tmp_path, lambda repo: rounds_under_testng(repo, rounds, results))
    assert result["passed"] is False and result["counts"]["flaky"] == 1 and result["counts"]["skipped"] == 1, result
    assert any("TestNG skipped 1 test (DpTest.sum)" in p and "Gradle 9 when the test-retry plugin is applied" in p for p in result["problems"]), result["problems"]


def test_a_testng_dependent_skipped_in_one_jvm_and_run_in_the_retry_jvm_is_a_test_that_ran(monkeypatch, tmp_path):
    """finding 10: `a` failed once, its dependent `b` was skipped and ran when the plugin ran both again. The skip is superseded, not unexplained."""
    first = [attempt("com.acme.DepTest", "a", "FAILURE", E1, "first"), skipped_row("com.acme.DepTest", "b", E1)]
    second = [attempt("com.acme.DepTest", "a", "SUCCESS", E2), attempt("com.acme.DepTest", "b", "SUCCESS", E2)]
    result = verdict(monkeypatch, tmp_path, lambda repo: rounds_under_testng(repo, [first, second], [["FAILURE", "SKIPPED"], ["SUCCESS", "SUCCESS"]]))
    assert result["passed"] is True and result["counts"] == {"passed": 2, "failed": 0, "errored": 0, "skipped": 0, "classes": 1, "flaky": 1}, result
    assert not any("skipped or disabled" in n for n in result["notes"]), result["notes"]


def test_a_testng_skip_that_no_retry_superseded_stays_unexplained_beside_a_flaky_test(monkeypatch, tmp_path):
    first = [attempt("com.acme.DepTest", "a", "FAILURE", E1, "first"), skipped_row("com.acme.DepTest", "b", E1), skipped_row("com.acme.DpTest", "sum", E1)]
    second = [attempt("com.acme.DepTest", "a", "SUCCESS", E2), attempt("com.acme.DepTest", "b", "SUCCESS", E2)]
    result = verdict(monkeypatch, tmp_path, lambda repo: rounds_under_testng(repo, [first, second], [["FAILURE", "SKIPPED", "SKIPPED"], ["SUCCESS", "SUCCESS"]]))
    assert result["passed"] is False and any("TestNG skipped 1 test (DpTest.sum)" in p for p in result["problems"]), result


@pytest.mark.parametrize(
    "klass, supers, deliberate",
    [
        ("org.testng.SkipException", None, True),
        ("org.testng.TimeBombSkipException", None, True),  # TestNG's own subclass, named by the class alone: Gradle cannot load it
        ("com.acme.NotHere", SKIP_SUPERS, True),  # a project's subclass, told by the superclass names the init script read
        ("com.acme.Odd", ["java.lang.RuntimeException", "java.lang.Exception", "java.lang.Throwable", "java.lang.Object"], False),
        ("java.lang.RuntimeException", None, False),
        ("com.acme.Unreadable", None, False),
    ],
)
def test_a_testng_skip_is_deliberate_when_its_exception_is_a_skip_exception_or_a_subclass_of_one(monkeypatch, tmp_path, klass, supers, deliberate):
    """finding 6: the class NAME was compared with SkipException, so TimeBombSkipException and a project's own subclass read as a thrown data provider."""
    tests = {"com.acme.S1Test": [("s", "SKIPPED")], "com.acme.GreenTest": [("a", "SUCCESS")]}

    def rows(repo):
        out = []
        for row in under_testng(repo, tests):
            data = json.loads(row)
            if data.get("event") == "test" and data.get("result") == "SKIPPED":
                data.update(skipClass=klass, skipMessage="why", skipSupers=supers)
            out.append(json.dumps(data))
        return out

    result = verdict(monkeypatch, tmp_path, rows)
    assert result["passed"] is deliberate, result
    if not deliberate:
        problem = next(p for p in result["problems"] if "TestNG skipped" in p)
        assert "TestNG also skips a test when its data provider or a method it depends on throws, and when its retry analyzer retries it" in problem, problem
        if klass == "com.acme.Unreadable":
            assert "may not be a SkipException (ripple could not read its superclasses)" in problem and "is not a SkipException" not in problem, problem
        else:
            assert "is not a SkipException (" in problem, problem


def test_a_testng_skip_that_ran_again_in_the_same_jvm_is_a_retry_analyzers_and_is_refused_in_true_words(monkeypatch, tmp_path):
    """finding 6: IRetryAnalyzer. TestNG reports the failed attempt SKIPPED with the test's own exception, then runs it again in the same JVM. The record does not
    say a retry analyzer did it, so the pass is not given, and the refusal must not claim a data provider threw."""
    rows = [skipped_row("com.acme.FlakyTest", "flaky", E1, "java.lang.AssertionError", "first", ["java.lang.Error", "java.lang.Throwable", "java.lang.Object"]), attempt("com.acme.FlakyTest", "flaky", "SUCCESS", E1)]
    result = verdict(monkeypatch, tmp_path, lambda repo: rounds_under_testng(repo, [rows], [["SKIPPED", "SUCCESS"]], retries=0))
    assert result["passed"] is False, result
    problem = next(p for p in result["problems"] if "TestNG skipped" in p)
    assert "FlakyTest.flaky ran again in the same JVM afterwards, which is what a retry analyzer does" in problem, problem
    assert "AssertionError: first" in problem and "data provider threw" not in problem, problem


def test_the_words_of_the_testng_refusal_with_no_exception_say_where_gradle_hands_over_none(monkeypatch, tmp_path):
    """finding 9: Gradle 8.10.2, and Gradle 9 with the test-retry plugin applied, give a skipped test no exception."""
    tests = {"com.acme.DpTest": [("sum", "SKIPPED")], "com.acme.GreenTest": [("a", "SUCCESS")]}
    result = verdict(monkeypatch, tmp_path, lambda repo: under_testng(repo, tests))
    problem = next(p for p in result["problems"] if "TestNG skipped" in p)
    assert "Gradle 8.10.2 hands over no exception for a skip, and nor does Gradle 9 when the test-retry plugin is applied" in problem, problem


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


def test_a_test_that_prints_a_compiler_shaped_line_is_not_a_compile_error(monkeypatch, tmp_path):
    """finding 7: a Spock test of a linter printed `/tmp/x/Broken.groovy: 9: ...` under showStandardStreams. No compile task failed, so no compile problem."""
    console = "> Task :test\nLintSpec > lints STANDARD_OUT\n    /tmp/x/Broken.groovy: 9: Unexpected input: 'x'\n    e: file:///tmp/x/Broken.kt:3:4 Unresolved reference: y\n\nBUILD SUCCESSFUL in 3s\n"
    ok = verdict(monkeypatch, tmp_path / "a", lambda repo: record(repo), console=console)
    assert ok["passed"] is True and ok["problems"] == [], ok
    failing = {"com.acme.shop.CartTest": [("a()", "FAILURE")]}
    red = verdict(monkeypatch, tmp_path / "b", lambda repo: record(repo, failing), exit_code=1, console=console)
    assert red["passed"] is False and not any("compilation failed" in p for p in red["problems"]), red


def test_a_compile_error_is_read_when_a_compile_task_failed_in_the_record(monkeypatch, tmp_path):
    console = "> Task :compileTestJava FAILED\nsrc/test/java/com/acme/BrokenTest.java:8: error: ';' expected\n\nBUILD FAILED in 2s\n"
    failure = "Execution failed for task ':compileTestJava'. <- Compilation failed; see the compiler error output for details."
    rows = lambda repo: [init_line(), graph(repo), task_line(":compileTestJava", failure=failure, test=False)]
    result = verdict(monkeypatch, tmp_path, rows, exit_code=1, console=console)
    assert result["passed"] is False and any("compilation failed: BrokenTest.java:8" in p for p in result["problems"]), result


def test_a_build_that_never_reached_its_graph_still_gets_the_compiler_lines_of_the_console(monkeypatch, tmp_path):
    console = "e: file:///tmp/x/src/test/kotlin/BrokenTest.kt:10:30 Initializer type mismatch\n\nBUILD FAILED in 2s\n"
    result = verdict(monkeypatch, tmp_path, lambda repo: [init_line()], exit_code=1, console=console)
    assert any("compilation failed: BrokenTest.kt:10" in p for p in result["problems"]), result


def test_the_jdk_sentence_is_not_said_when_the_table_says_this_gradle_runs_on_that_java():
    """finding 8: a class file of Java 25 that ASM 9.6 cannot read, or one of Java 21 that an old Groovy cannot, is not Gradle 9.9.1's doing."""
    launcher = lambda java: f"Launcher JVM:  {java}.0.1 (x)\nDaemon JVM:    /jvm/{java} (no JDK specified, using current Java home)\n"
    assert gradle_check.jdk_too_new("Unsupported class file major version 69", launcher(25), "9.9.1") is None
    assert gradle_check.jdk_too_new("Unsupported class file major version 65", launcher(21), "9.9.1") is None
    assert gradle_check.jdk_too_new("Unsupported class file major version 65", "", "8.10.2") is None
    assert gradle_check.jdk_too_new("Unsupported class file major version 69", launcher(25), "8.10.2") is not None  # 8.10.2 is not listed for Java 25


def test_java_files_in_a_kotlin_test_directory_are_not_noted_as_never_compiled(monkeypatch, tmp_path):
    """finding 11: `java.srcDir 'src/test/kotlin'` makes Gradle compile and run the Java files there. Only a file of that language is a file nothing compiles."""

    def rows(repo):
        write(repo / "src/test/kotlin/com/acme/GTest.java", "package com.acme; class GTest {}\n")
        return record(repo)

    plain = verdict(monkeypatch, tmp_path / "a", rows)
    assert plain["passed"] is True and not any("never compiles them" in n for n in plain.get("notes", [])), plain.get("notes")

    def with_kotlin(repo):
        write(repo / "src/test/kotlin/com/acme/KTest.kt", "package com.acme\nclass KTest\n")
        return record(repo)

    noted = verdict(monkeypatch, tmp_path / "b", with_kotlin)
    assert any("Kotlin test files (src/test/kotlin)" in n and "never compiles them" in n for n in noted["notes"]), noted["notes"]


def keys_of(text: str, marker: str) -> set[str]:
    """The keys of the Groovy map literal of the init script that holds `marker` (top level of the map only: a nested map, call or closure is skipped)."""
    at = text.index(marker)
    start = text.rindex("[", 0, at) + 1
    depth, i, keys = 1, start, set()
    while depth:
        ch = text[i]
        if ch in "'\"":
            i = text.index(ch, i + 1)
        elif ch in "[({":
            depth += 1
        elif ch in "])}":
            depth -= 1
        elif ch == ":" and depth == 1:
            found = re.search(r"(?:\[|,)\s*(\w+)\s*$", text[:i])
            if found:
                keys.add(found.group(1))
        i += 1
    return keys


def test_the_keys_the_init_script_writes_are_the_keys_the_captured_records_carry():
    """finding 12: the replays read captures, so renaming a key in the init script (the writer) changed nothing they could see. Every key the script emits for a
    test, a suite, a task and a task graph entry must be what the captures made by its current version carry (the ones with `skipSupers`), no more and no fewer."""
    script = gradle_check.INIT_SCRIPT
    wanted = {
        "test": keys_of(script, "event: 'test'") - {"event"},
        "suite": keys_of(script, "event: 'suite'") - {"event"},
        "task": keys_of(script, "event: 'task'") - {"event"},
        "graph": keys_of(script, "name: t.name, path: t.path"),
    }
    assert all(wanted.values()), wanted
    seen: dict[str, set[str]] = {kind: set() for kind in wanted}
    current = [m for m in sorted(CAPTURES.glob("*/calls/*.manifest")) if '"skipSupers"' in m.read_text()]
    assert current, "no capture was made by the current init script: record some with tests/fixtures/gradle_frameworks/capture.py"
    for manifest in current:
        for line in manifest.read_text().splitlines():
            data = json.loads(line)
            if data["event"] == "graph":
                seen["graph"] |= {key for project in data["projects"] for entry in project["tests"] for key in entry}
            elif data["event"] in seen:
                seen[data["event"]] |= set(data) - {"event"}
    for kind in wanted:
        assert seen[kind] == wanted[kind], (kind, sorted(seen[kind] ^ wanted[kind]))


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
    "retry-flaky_fail_on_passed-g8": (False, 3, 1, 0, 0),
    "retry-flaky_fail_on_passed-g9": (False, 3, 1, 0, 0),
    "retry-flaky_fail_on_passed-g9-id-com.acme.FlakyTest.flaky": (False, 1, 1, 0, 0),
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
    # recorded for the second review (one capture per finding; `review-<case>-g<Gradle>`, projects under /tmp/momus-w4-gradle/cases at the time)
    "review-e_afterall-g8": (False, 2, 0, 0, 1),
    "review-e_afterall-g9": (False, 2, 0, 0, 1),
    "review-e_cli-g9": (False, 2, 0, 1, 1),
    "review-e_failfast-g8": (False, 1, 0, 1, 1),
    "review-e_failfast-g9": (False, 2, 0, 0, 1),
    "review-e_ng_cli-g8": (False, 2, 0, 1, 1),
    "review-e_ng_cli-g9": (False, 2, 0, 1, 1),
    "review-e_staticinit-g9": (False, 2, 0, 0, 1),
    "review-j4_direct_first_filter_noignore-g9": (False, 1, 1, 0, 0),
    "review-j4_direct_first_maxf-g8": (False, 1, 1, 0, 0),
    "review-j4_direct_first_maxf-g9": (False, 1, 1, 0, 0),
    "review-j_class_sfs-g8": (True, 2, 0, 0, 2),
    "review-j_class_sfs-g9": (True, 2, 0, 0, 2),
    "review-j_class_ssf-g9": (False, 2, 2, 0, 0),
    "review-j_class_ssf_ignore-g9": (False, 2, 2, 0, 0),
    "review-j_failfast-g9": (False, 1, 0, 0, 1),
    "review-j_failfast_one-g9": (False, 1, 0, 1, 1),
    "review-j_param_fss-g8": (True, 2, 0, 0, 2),
    "review-j_param_fss-g9": (True, 2, 0, 0, 2),
    "review-j_param_sfs-g9": (True, 3, 0, 0, 2),
    "review-n_java_in_kotlin_dir-g9": (True, 1, 0, 0, 0),
    "review-ng_dep_flaky_retry-g8": (True, 3, 0, 0, 1),
    "review-ng_dep_flaky_retry-g9": (True, 3, 0, 0, 1),
    "review-ng_dp_throws_plus_flaky-g8": (False, 1, 0, 1, 1),
    "review-ng_dp_throws_plus_flaky-g9": (False, 1, 0, 1, 1),
    "review-ng_dp_throws_retry_noflake-g9": (False, 2, 0, 1, 0),
    "review-ng_retry_analyzer-g9": (False, 2, 0, 1, 0),
    "review-ng_setup_flaky-g9": (True, 3, 0, 0, 1),
    "review-ng_skip_subclass-g9": (True, 1, 0, 1, 0),
    "review-ng_skip_with_retry-g8": (False, 1, 0, 1, 0),
    "review-ng_skip_with_retry-g9": (False, 1, 0, 1, 0),
    "review-ng_timebomb-g9": (True, 1, 0, 1, 0),
    "review-ng_xml_two_tests_flaky-g9": (False, 5, 1, 0, 0),
    "review-s_console_path-g9": (True, 1, 0, 0, 0),
    "review-s_stepwise_retry-g9": (True, 3, 0, 0, 1),
    "review-s_unroll_same-g9": (False, 3, 1, 0, 0),
    "review-x_classfile_asm-g9": (False, 0, 0, 0, 0),
    "review-x_classfile_tool-g9": (False, 0, 0, 0, 0),
    "review-x_forkevery_flaky-g8": (True, 4, 0, 0, 1),
    "review-x_forkevery_flaky-g9": (True, 4, 0, 0, 1),
    "review-x_forks2_flaky-g8": (True, 4, 0, 0, 1),
    "review-x_forks2_flaky-g9": (True, 4, 0, 0, 1),
    # the third review: `f2_...` is a System.exit in an @AfterAll with 2 forks and a retry (exit 0), `x_...` a javac error in an included build
    "f2_exit_afterall_same-g8": (False, 3, 0, 0, 1),
    "f2_exit_afterall_same-g9": (False, 3, 0, 0, 1),
    "x_included_compile_error-g8": (False, 0, 0, 0, 0),
    "x_included_compile_error-g9": (False, 0, 0, 0, 0),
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
    "retry-flaky_fail_on_passed-g9": ["FlakyTest.flaky() (a later run of the same test, in another test JVM, passed): first attempt", "!failed and then passed on retry"],
    "retry-flaky_fail_on_passed-g8": ["FlakyTest.flaky() (a later run of the same test, in another test JVM, passed): first attempt", "!failed and then passed on retry"],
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
    "review-e_afterall-g9": ["ATest.a() failed in Gradle Test Executor 1 and passed on retry, but that test JVM was not closed by itself before the retry began"],
    "review-e_afterall-g8": ["was not closed by itself before the retry began"],
    "review-e_cli-g9": ["was not closed by itself before the retry began", "SKIPPED without finishing it"],
    "review-e_ng_cli-g9": ["was not closed by itself before the retry began"],
    "review-e_ng_cli-g8": ["was not closed by itself before the retry began"],
    "review-e_staticinit-g9": ["was not closed by itself before the retry began"],
    "review-e_failfast-g9": ["failFast set (or --fail-fast was given)", "ATest.a()"],
    "review-e_failfast-g8": ["failFast set (or --fail-fast was given)"],
    "review-j_failfast_one-g9": ["failFast set (or --fail-fast was given)"],
    "review-j_failfast-g9": ["failFast set (or --fail-fast was given)"],
    "review-j4_direct_first_maxf-g9": ["a later run of the same test, in another test JVM, passed", "gradle exited 0 although tests failed (ignoreFailures or the like)", "!failed and then passed on retry"],
    "review-j4_direct_first_maxf-g8": ["a later run of the same test, in another test JVM, passed", "!failed and then passed on retry"],
    "review-j4_direct_first_filter_noignore-g9": ["ACartTest.adds (a later run of the same test, in another test JVM, passed): no server", "!failed and then passed on retry"],
    "review-j_class_sfs-g9": ["failed and then passed on retry", "!the failures are real"],
    "review-j_class_sfs-g8": ["failed and then passed on retry", "!the failures are real"],
    "review-j_param_fss-g9": ["ATest.p(int)[1], ATest.p(int)[2]", "!the failures are real"],
    "review-j_param_fss-g8": ["ATest.p(int)[1], ATest.p(int)[2]", "!the failures are real"],
    "review-j_param_sfs-g9": ["failed and then passed on retry", "!the failures are real"],
    "review-j_class_ssf-g9": ["ATest.b(): second", "!failed and then passed on retry"],
    "review-j_class_ssf_ignore-g9": ["ATest.b(): second", "gradle exited 0 although tests failed (ignoreFailures or the like)"],
    "review-ng_dp_throws_plus_flaky-g9": ["TestNG skipped 1 test (DpTest.sum)", "failed and then passed on retry"],
    "review-ng_dp_throws_plus_flaky-g8": ["TestNG skipped 1 test (DpTest.sum)", "failed and then passed on retry"],
    "review-ng_dp_throws_retry_noflake-g9": ["TestNG skipped 1 test (DpTest.sum)"],
    "review-ng_dep_flaky_retry-g9": ["DTest.s", "!skipped or disabled", "!TestNG skipped"],
    "review-ng_dep_flaky_retry-g8": ["DTest.s", "!skipped or disabled", "!TestNG skipped"],
    "review-ng_setup_flaky-g9": ["DTest.bm", "!skipped or disabled", "!TestNG skipped"],
    "review-s_stepwise_retry-g9": ["ASpec.two", "!skipped or disabled"],
    "review-ng_timebomb-g9": ["1 test skipped or disabled, so not run", "!TestNG skipped"],
    "review-ng_skip_subclass-g9": ["1 test skipped or disabled, so not run", "!TestNG skipped"],
    "review-ng_retry_analyzer-g9": ["FlakyTest.flaky ran again in the same JVM afterwards, which is what a retry analyzer does", "AssertionError: first", "!data provider threw", "!skipped or disabled, so not run"],
    # two test JVMs closed before the retry, but the JVM that held the failed attempt (Executor 2, or 1 on Gradle 8) closed only after it
    "f2_exit_afterall_same-g9": ["ATest.a() failed in Gradle Test Executor 2 and passed on retry, but that test JVM was not closed by itself before the retry began"],
    "f2_exit_afterall_same-g8": ["ATest.a() failed in Gradle Test Executor 1 and passed on retry, but that test JVM was not closed by itself before the retry began"],
    "x_included_compile_error-g9": ["compilation failed: Lib.java:2 incompatible types", "Execution failed for task ':lib:compileJava'"],
    "x_included_compile_error-g8": ["compilation failed: Lib.java:2 incompatible types", "Execution failed for task ':lib:compileJava'"],
    "review-ng_skip_with_retry-g9": ["TestNG skipped 1 test (S1Test.s)", "nor does Gradle 9 when the test-retry plugin is applied"],
    "review-ng_skip_with_retry-g8": ["TestNG skipped 1 test (S1Test.s)", "Gradle 8.10.2 hands over no exception for a skip"],
    "review-ng_xml_two_tests_flaky-g9": ["FlakyTest.flaky: first", "the test-retry plugin retried tests here", "!the failures are real"],
    "review-s_unroll_same-g9": ["ASpec.same", "the test-retry plugin retried tests here", "!the failures are real"],
    "review-x_classfile_asm-g9": ["build failed: task :compileTestJava: Unsupported class file major version 69", "!stopped on a class file", "!is running on", "!Launcher JVM"],
    "review-x_classfile_tool-g9": ["build failed: task :compileTestJava: Unsupported class file major version 65", "!stopped on a class file", "!is running on", "!Launcher JVM"],
    "review-n_java_in_kotlin_dir-g9": ["!never compiles them"],
    "review-x_forks2_flaky-g9": ["FlakyTest.flaky()", "!was not closed"],
    "review-x_forks2_flaky-g8": ["FlakyTest.flaky()", "!was not closed"],
    "review-x_forkevery_flaky-g9": ["FlakyTest.flaky()", "!was not closed"],
    "review-x_forkevery_flaky-g8": ["FlakyTest.flaky()", "!was not closed"],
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
    on8 = [n for n in EXPECT if "-g8" in n and n != "testng-skipped-g8" and not n.startswith("review-")]
    assert on8, "no case recorded on Gradle 8"
    for name in on8:
        assert EXPECT[name] == EXPECT[name.replace("-g8", "-g9")], name
    # the one difference is Gradle 9's: only it hands over the exception behind a skip, so it can tell TestNG's SkipException from a failed data provider
    assert EXPECT["testng-skipped-g8"][0] is False and EXPECT["testng-skipped-g9"][0] is True
    # the review's captures: the verdict is one on both Gradles. The counts are not always (a failFast run stops where it stops, and a JVM that exits can lose a
    # line to the race), so only the verdict is compared there
    for name in (n for n in EXPECT if "-g8" in n and n.startswith("review-")):
        assert EXPECT[name][0] == EXPECT[name.replace("-g8", "-g9")][0], name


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
    # the review's findings, the runs whose record is the same every time (a failFast or exit race changes the counts, so those are replayed only)
    "review-ng_dp_throws_plus_flaky-g9", "review-ng_dep_flaky_retry-g9", "review-ng_setup_flaky-g9", "review-e_afterall-g9", "review-e_afterall-g8",
    "review-j_param_fss-g9", "review-j_class_sfs-g9", "review-j_class_sfs-g8", "review-ng_timebomb-g9", "review-ng_skip_subclass-g9",
    "review-ng_retry_analyzer-g9", "review-ng_skip_with_retry-g9", "review-n_java_in_kotlin_dir-g9", "review-x_forks2_flaky-g9", "review-x_forkevery_flaky-g8",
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
