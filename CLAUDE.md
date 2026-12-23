# ripple

An MCP server (and CLI) that answers call graph and impact questions about Python, TypeScript, JavaScript,
Go, Rust and Java repositories. The distribution name is `ripple-code`; the command is `ripple`.
This repository is public.

`README.md` is the specification: what each language resolves, what it leaves unresolved and why, and the
limits of every list. It is long, so search for the section (`TypeScript`, `JavaScript`, `JSX`, `Go`, `Rust`,
`Java`, `How it works`, `Known limits`) and read only that. A change in behaviour changes its section.

## Commands

```sh
uv venv && uv pip install -e ".[dev,typescript,go,rust,java]"
.venv/bin/python -m pytest -q
.venv/bin/python -m bench            # exits 1 below bench/baseline.json
.venv/bin/python -m bench.ts_score   # exits 1 below bench/baseline_ts.json
```

No linter is configured. CI is `.github/workflows/ci.yml`.

## Layout

- `ripple/server.py` (five MCP tools), `ripple/cli.py`, `ripple/queries.py` (answers), `ripple/cache.py`.
- `ripple/registry.py`: the one list of languages; its docstring says what a front end module provides.
  `ripple/profile.py`: per-language data.
- Front ends: `indexer.py` (Python), `ts_indexer.py` (TypeScript and JavaScript), `go_indexer.py`,
  `rs_indexer.py`, `java_indexer.py`. Resolvers: `resolver.py` (Python, TypeScript, JavaScript),
  `java_resolver.py`; Go and Rust resolve inside their front ends.
- `ripple/checker.py` and `go_check.py`, `rs_check.py`, `java_check.py`, `gradle_check.py`: the `check` tool.
- `tests/`, with captured real tool output under `tests/fixtures/`. `bench/`: fixtures, ground truth, and the
  oracle generators (`go_oracle/`, `go_stdlib/`, `java_jdk/`, `java_probes.py`, `rs_probe_oracle.py`).
  `bench/ts_tracer/README.md`: the TypeScript tracer and the symbol id rules.
- `eval/`: the agent eval (README, "Agent eval"). `eval.run` calls the `claude` CLI on the logged-in account,
  so CI never runs it (the harness's own tests are in `tests/`). `eval/results/` are records.

## Gotchas

- Bump `CACHE_FORMAT` in `ripple/cache.py` when the graph format or the resolution rules change, or old
  caches are served.
- A front end module must not import its parser at module level (load it inside `index_files` and raise
  `NotInstalled`). The base install depends only on `mcp`.
- Profile fields are hashed into the cache key. A new test runner goes in `checker.RUNNERS`, not in a profile.
- Tests read `README.md`, `ripple/java_resolver.py` and `ripple/java_jdk.py` for exact phrases (the Rust and
  Java limit lists, the JDK range). Run them after rewording: `test_rs_impact_tests.py`,
  `test_java_impact_tests.py`, `test_java_jdk_use.py`, `test_rs_fetched_dependency_assumption.py`,
  `test_eval_arms.py`.
- `ripple/go_stdlib.py` and `ripple/data/java_jdk.txt` are generated; change the generator under `bench/`.
- `ripple/data/*.txt` must stay in `[tool.setuptools.package-data]`; an editable install hides a missing
  entry (`tests/test_java_jdk.py` builds a wheel to catch it).
- `tests/fixtures` holds `build/` and `dist/` directories on purpose: they are fixtures, not output to clean.
  `.gitignore` keeps those names only under `tests/fixtures` and `bench/fixtures`; anywhere else, `eval/fixtures`
  included, they are ignored.
- A skipped test is not a passed one: without Go, cargo, a JDK, Maven or Gradle the live tests skip.
  CI requires the live Maven and Gradle runs (`RIPPLE_REQUIRE_LIVE_MAVEN`, `RIPPLE_REQUIRE_LIVE_GRADLE`),
  but some live tests run nowhere in CI (README, "Live tests CI does not run").
