"""Record a real Gradle run made through ripple's Gradle runner, so a test can replay it where no Gradle exists.

usage: GRADLE_BIN=/path/to/gradle-9.9.1/bin/gradle GRADLE_USER_HOME=<a home with the jars, online or cached> JAVA_HOME=<JDK 21> \\
       python tests/fixtures/gradle_frameworks/capture.py <name> <project-dir> [test id ...]

Like tests/fixtures/gradle_check/capture.py (which holds the format), plus `version.txt`: what `gradle --version` printed, so the
replay answers it with the real text (the Gradle version and the JDK are read from it). It runs `gradle_check.run` on a copy of the
project with the real Gradle and keeps, under captures/<name>/:

  project/            the project's files (no build output, no .gradle)
  calls/N.kind        "model" (the `help` run that finds the projects, only when ids were asked for) or "run"
  calls/N.manifest    the record ripple's init script wrote, the project's path replaced by @REPO@
  calls/N.console     what Gradle printed, the same replacement
  calls/N.exit        Gradle's exit status
  version.txt         what `--version` printed
  meta.json           the request, the Gradle's own words for it, and the verdict ripple gave when it was recorded

The projects of the captures are the ones the wave-4 matrix ran (TestNG 7.12.0, Spock 2.4-groovy-4.0 on Groovy 4.0.27, Kotlin 2.4.21
with JUnit 5.11.4, org.gradle.test-retry 1.6.6): their build files say so.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]))

from ripple import checker, gradle_check


def main(name: str, source: str, tests: list[str]) -> dict:
    out = HERE / "captures" / name
    if out.exists():
        shutil.rmtree(out)
    (out / "calls").mkdir(parents=True)
    scratch = Path(tempfile.mkdtemp(prefix="ripple-capture-"))
    repo = (scratch / "repo").resolve()
    keep = shutil.ignore_patterns("build", ".gradle", "local-build-cache")
    shutil.copytree(source, repo, ignore=keep)
    here = str(repo)
    calls: list[dict] = []
    real = checker.run_process
    binary = os.environ.get("GRADLE_BIN")
    if binary:
        os.environ["PATH"] = str(Path(binary).parent) + os.pathsep + os.environ["PATH"]

    def recording(argv, cwd, timeout, merge_stderr=True):
        outcome = real(argv, cwd, timeout, merge_stderr)
        if argv[-1] == "--version":
            (out / "version.txt").write_text(outcome.stdout)
            return outcome
        init = Path(argv[argv.index("-I") + 1])
        manifest = Path(re.search(r"def sink = '(.*)'", init.read_text()).group(1))
        kind = "model" if "help" in argv else "run"
        number = len(calls)
        text = manifest.read_text() if manifest.exists() else ""
        (out / "calls" / f"{number}.kind").write_text(kind)
        (out / "calls" / f"{number}.manifest").write_text(text.replace(here, "@REPO@"))
        (out / "calls" / f"{number}.console").write_text(outcome.stdout.replace(here, "@REPO@"))
        (out / "calls" / f"{number}.exit").write_text(str(outcome.returncode))
        calls.append({"kind": kind, "exit": outcome.returncode})
        return outcome

    gradle_check.run_process = recording
    try:
        request = gradle_check.normalize(repo, list(tests)) if tests else []
        result = gradle_check.run(repo, request, 1500)
    except ValueError as error:
        result = {"refused": str(error)}
    shutil.copytree(repo, out / "project", ignore=keep)
    (out / "meta.json").write_text(
        json.dumps(
            {"request": list(tests), "calls": calls, "recorded_verdict": {k: result[k] for k in ("passed", "summary", "problems", "failures", "notes", "refused") if k in result}},
            indent=2,
        )
        + "\n"
    )
    shutil.rmtree(scratch, ignore_errors=True)
    return result


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    done = main(sys.argv[1], sys.argv[2], sys.argv[3:])
    print(json.dumps({k: done.get(k) for k in ("passed", "summary", "problems", "failures", "notes", "refused") if done.get(k)}, indent=2))
