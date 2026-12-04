"""The MCP server: five tools over one repository, spoken over stdio.

Each tool is a thin wrapper around a function in queries.py or checker.py.
The graph is rebuilt only when a file's mtime or size changes (see
cache.py), so an agent can edit and ask again without reindexing by hand.

readOnlyHint tells the client a tool changes nothing, which lets editors run
it without asking the user. It is set on the four graph queries. check is
marked destructive instead: it only accepts test paths and node ids inside
the repo, but running a test suite can still do anything the tests do.
"""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from . import __version__, queries
from .cache import RepoIndex
from .checker import given_command, run_check
from .languages import RepoError, check_profile, check_repo, choices, selected_profiles, with_warnings
from .rs_tests import RUST_LIMITS

INSTRUCTIONS = """\
ripple answers questions about the call graph of this repository, written in
Python, TypeScript, JavaScript, Go, Rust, Java or a mix. Before changing a function, call impact on it to
see what calls it (grouped by file) and which tests reach it; after the
change, call check with the node_id of each of those tests (Go tests are collected too, as file_test.go::TestName, Rust
tests as file.rs::module::name, and Java tests as file.java::Class.method; what may reach the symbol and is not in that list is under
tests_not_listed with the reason (a caller that looks like a test but has no id check can run; a Rust test, or code only a test binary
holds, with a call ripple could not resolve that may be the symbol; a reached function of a test binary no listed test is known to call,
with the file to run; a test that reaches, by edges, a function with such a call, naming the function). @RUST_LIMITS@ TypeScript and
JavaScript tests are not collected yet: every caller of one of their symbols is listed as code).
A Python symbol is a full dotted path (pkg.module.Class.method), a suffix
(Class.method) or a bare name. A TypeScript or JavaScript symbol is its file path without
the extension, a colon and the member (src/util/math:clamp, src/cart/cart:Cart.add),
and Class.method, the path tail (math:clamp) or a bare member name work too. A Go symbol
is its package's import path, a colon and the member (github.com/acme/shop/cart:Total,
github.com/acme/shop/cart:Cart.Add), and Type.Method, a bare name, a file path and a
member (cart/cart.go:Total) or a directory (cart/) work too. A Rust symbol is its file path
without .rs, a colon and the member joined by :: (src/cli:parse_args, src/x:Foo::new,
src/x:<Foo as Display>::fmt), and Foo::new, a bare name or a file path work too. A Java
symbol is its fully qualified class and member with parameter types
(com.acme.shop.Cart.add(Item)), and Cart.add (every overload of it is listed when there are
several), a bare name or a file path (shop/Cart.java) work too. An
ambiguous name returns candidates; pick one, ripple never does.
The graph is static: calls through untyped values, getattr, dict dispatch,
computed keys, interface-typed values and decorators ripple cannot read are
not followed. A decorated Python function is called by its wrapper; callers
also lists, under through_wrapper, the lines that write its name. impact
lists same-named call sites it could not resolve under possible_missed_callers;
check those by hand. A TypeScript decorator is not a call edge: callers, impact and path list each place the
symbol is written as a decorator under decorations (and, where the name did not resolve, possible_decorations),
with a note that what a decorator does to what it decorates is not modelled. In a TypeScript repo, JSX makes two more kinds of edge: renders (a function that writes
<Child />, so changing Child can break it) and renderer (the component React runs Child inside, only when the
source proves it). Every answer follows all kinds by default; pass kinds (calls, renders, renderer, comma
separated) to follow some, and an entry that has a JSX edge says which kinds in edge_kinds. If a result has a warnings list, part of the repository
was left out (TypeScript, JavaScript, Go, Rust or Java without a parser that loads, or ids two languages
define): the answer covers only the rest, and the warning says what and why. In Go, a call
through an interface, and a call into a package outside the repo other than the standard
library, are unresolved rather than followed or called external: read their reasons. A call through
a repo interface also gets "implements" edges to the repo methods of the repo types that provably
have every method of the interface: they are never callers. callers lists them under
may_be_called_through_interface, impact under may_be_reached_through_interface and callees under
may_dispatch_to, each worded as "may", with a note that the list is never complete (a type from outside
the repo can satisfy the interface) and that the call itself stays unresolved; kinds=implements asks for
only these, kinds=calls leaves them out. In Rust,
a method call x.m() is an edge only when the receiver is self or a name whose type the source writes as a
type of the repo, and every other method call is unresolved, and so is a call under a #[cfg], under an
attribute macro or beside a macro that may define names: read their reasons. In Java, a
call a supertype from outside the repo could answer, an overload the written argument
types do not settle, and a call through an interface from outside the repo that a repo
class may implement are unresolved: read their reasons. For Java, tests_not_listed also names the tests that may reach the symbol
through a call ripple could not resolve whose name is the symbol's or a caller's (each entry names the call; more than 40 are one
counted line that says to run every test, and so is what a second search by name would find), and the test that reaches such a
function by edges. @JAVA_LIMITS@
"""

INSTRUCTIONS = INSTRUCTIONS.replace("@RUST_LIMITS@", RUST_LIMITS)

READ_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)
RUNS_CODE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False)

from .java_tests import JAVA_LIMITS  # noqa: E402

INSTRUCTIONS = INSTRUCTIONS.replace("@JAVA_LIMITS@", JAVA_LIMITS)


def build_server(repo: str, test_command: str | None = None, timeout: float = 300, lang: str = "auto") -> MCPServer:
    """The server for one repository. lang is "auto" (the languages its files are in) or the name of a registered language (registry.py)."""
    check_repo(repo)  # a repo that is not there fails now, with a message, not at the first question
    selected_profiles(lang)
    server_lang = lang  # the `check` tool has an argument of the same name
    index = RepoIndex(repo, lang=lang)
    server = MCPServer("ripple", version=__version__, instructions=INSTRUCTIONS)

    def parse_kinds(kinds: str):
        try:
            return queries.parse_kinds(kinds)
        except ValueError as error:
            raise ToolError(str(error)) from error

    def answer(query, *args, **kwargs) -> dict:
        """A query's result, with a `warnings` list when part of the repo was not indexed."""
        try:
            loaded = index.load()
        except RepoError as error:
            raise ToolError(str(error)) from error  # the agent sees this message; other errors are masked
        return with_warnings(query(loaded.graph, *args, **kwargs), loaded.warnings)

    @server.tool(
        annotations=READ_ONLY,
        description=(
            "List the functions and methods that directly call a symbol, with the file:line of each "
            "call site. A decorated function is called by its wrapper, so the lines that write its name "
            "are listed apart, under through_wrapper. Where a TypeScript symbol is written as a decorator, those places are listed under decorations (not calls; what a decorator does is not modelled). symbol: a Python dotted path, a TypeScript path:member id "
            "(src/util/math:clamp), a Class.method suffix, or a bare name. kinds: which edges to list, comma "
            "separated, from calls, renders (a function that writes <Symbol /> in JSX) and renderer (the component "
            "React runs the symbol inside, when proven) and implements (a Go call through an interface that may dispatch to "
            "the symbol: listed apart, under may_be_called_through_interface, and never among callers); default all. An entry "
            "with a JSX edge has edge_kinds."
        ),
    )
    def callers(symbol: str, kinds: str = "all") -> dict:
        return answer(queries.callers, symbol, kinds=parse_kinds(kinds))

    @server.tool(
        annotations=READ_ONLY,
        description=(
            "List what a function or method calls: resolved callees with call sites, plus the calls "
            "ripple could not resolve statically and why. kinds is as for callers; a TypeScript component's "
            "children are renders edges, and the elements whose renderer is not proven are listed as unresolved. What a Go "
            "function's interface calls may dispatch to is listed apart, under may_dispatch_to (possible, never complete)."
        ),
    )
    def callees(symbol: str, kinds: str = "all") -> dict:
        return answer(queries.callees, symbol, kinds=parse_kinds(kinds))

    @server.tool(
        annotations=READ_ONLY,
        description=(
            "Answer 'what breaks if I change this?': every transitive caller of a symbol up to depth "
            "hops, grouped by file, with the Python tests that reach it listed separately (each with the pytest "
            "node_id to pass to check; so are Go tests, as file_test.go::TestName, Rust tests, as file.rs::module::name, and Java tests, as file.java::Class.method), "
            "and what may reach the symbol and is not in that list is listed under tests_not_listed with the reason (a caller that looks like a Go, Rust or Java test but has no id check can run; for Rust, a test with a call ripple could not resolve that may be the symbol, a function of a test binary no listed test is known to call, and a test that reaches a function with such a call). "
            + RUST_LIMITS + " TypeScript tests are not collected, so their callers are listed as code. "
            "At most limit callers and limit tests are listed; truncated and omitted_callers / omitted_tests say how many more were found (decorator sites are cut too: decorations_omitted, and truncated counts them). Also lists unresolved call "
            "sites with the same name, which static analysis cannot rule out, and where a TypeScript symbol is written as a decorator (decorations, not calls), including where a caller it found is itself a decorator (decorations_of_callers: the reach continues past those sites). Follows every edge kind by default: a "
            "TypeScript component that writes <Symbol /> is affected too (it can break when the symbol changes), and a "
            "caller reached through one carries edge_kinds; pass kinds (calls, renders, renderer, implements) to follow fewer. "
            "A Go call through an interface that may dispatch to the symbol or to a caller found is listed apart, under "
            "may_be_reached_through_interface: possible callers, never complete, not counted in affected and not followed further. "
            "For Java, tests_not_listed also names the tests that may reach the symbol through a call ripple could not resolve (each entry names the "
            "call; more than 40 are one counted line that says to run every test). " + JAVA_LIMITS
        ),
    )
    def impact(symbol: str, depth: int = 5, limit: int = queries.MAX_LISTED, kinds: str = "all") -> dict:
        return answer(queries.impact, symbol, depth=max(1, min(depth, 20)), limit=max(1, min(limit, 1000)), kinds=parse_kinds(kinds))

    @server.tool(
        annotations=READ_ONLY,
        description=(
            "Find the shortest call chain from one symbol to another, e.g. from a test or entry point "
            "to the function you are changing. Returns each hop with the file:line it is called from, and edge_kinds "
            "on a hop that is a JSX render edge. kinds (default all) limits the edges followed, as for callers."
        ),
    )
    def path(source: str, target: str, kinds: str = "all") -> dict:
        return answer(queries.path, source, target, kinds=parse_kinds(kinds))

    @server.tool(
        annotations=RUNS_CODE,
        description=(
            "Run the repository's test command and return pass or fail, the summary line and the first "
            "failing tests, never the full log. The command is the one the server was started with; with none, "
            "the Python profile (a repo with only Python files, or --lang python) runs python -m pytest -q (the "
            "repo's .venv or venv if it has one), the Go profile (a repo with only Go files, or --lang go) runs "
            "`go test -json` in every module and reads the verdict from the event stream (a build failure, a package "
            "with no test files, a -run pattern that matches nothing, a panic, a timeout or a test binary that exits "
            "early is never reported as passed; the result also has problems and counts), the Rust profile (a repo "
            "with only Rust files, or --lang rust) runs `cargo test` per workspace and reads the verdict from cargo's "
            "JSON build events and libtest's output, cross-checked with the exit status (a build failure, a filter that "
            "matches nothing, an ignored test that was asked for, a test target with no test, a binary that exits early, "
            "aborts or is killed, a doctest failure or a timeout is never reported as passed; the result also has problems, "
            "counts and notes), the Java profile (a repo with "
            "only Java files, or --lang java) runs mvn test (mvnw if the repo has one) and reads the verdict from "
            "surefire's XML reports of that run (a selector that matches nothing, a compile failure, a module that never "
            "ran, a JVM crash, a skipped test or a stale report is never reported as passed), and the TypeScript profile "
            "(a repo with only TypeScript files, or --lang typescript) has no default and refuses. lang (optional; "
            f"{', '.join(choices())}) is needed when the repo has source files of more than one language (TypeScript and "
            "JavaScript count as one) and the server was started with no --lang and no test command: check refuses then, "
            "with an error that names the languages, and lang picks that language's runner for this call only (with a test "
            "command it picks the profile that reads the failing tests out of the output); omitted, it is the --lang the "
            "server was started with. tests: optional test "
            "file or directory paths inside the repo, or for Python pytest node ids (path::name, e.g. the node_id of each "
            "test impact listed), added to that command to run instead of the whole suite. For Go: a directory, a "
            "_test.go file, file_test.go::TestName or file_test.go::TestName/subtest, or the symbol id impact lists for "
            "a test function (example.com/mod/pkg:TestName); each runs go test -run for exactly those tests in their "
            "package. For Rust: a directory, a .rs file, file.rs::module::test_name (the id impact lists for a test; the symbol id src/lib:tests::name is taken too); "
            "each target gets its own cargo test with -p, --lib, --bin or --test "
            "and -- --exact, so a name two packages or targets share runs only where it was asked for. "
            "For Java: a directory, a test .java file, file.java::Class.method, or the id impact lists for a "
            "test method (com.acme.shop.CartTest.addsItems()); each runs mvn test -Dtest for exactly those. A TypeScript test id (ripple's "
            "own, or a runner's line filter such as a file path with :12) is refused: pass the file path. "
            "Options (anything starting with '-') are refused."
        ),
    )
    def check(tests: list[str] | None = None, lang: str | None = None) -> dict:
        try:
            # a per-call lang overrides the server's for this call only; an unknown name is selected_profiles' RepoError
            command = given_command(test_command)  # decided once: the refusal and the runner both read this
            profile = check_profile(index.repo, server_lang if lang is None else lang, has_command=command is not None, tool=True)
            return run_check(index.repo, command=command, timeout=timeout, tests=tests, profile=profile)
        except ValueError as error:  # includes RepoError, and a language with no default test command
            raise ToolError(str(error)) from error  # the agent sees this message; other errors are masked

    return server
