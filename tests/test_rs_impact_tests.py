"""`impact` on a Rust symbol lists the Rust tests that reach it, under ids `check` accepts and runs.

An id is given only when `cargo test` builds and runs that function as a test and `check` takes the id and runs exactly that one
test (ripple/rs_tests.py). Every function that looks like a test and has no id is in `tests_withheld`, with the reason, which
`impact` prints as `tests_not_listed`: never silence.

The matrix below is one cargo workspace of fixture crates with no dependencies, written once per run. What it holds is measured
against the real toolchain: the ids given must be tests `cargo test -- --list` shows, each is run through `check` and exactly one
test runs and passes, and with the symbol broken each fails. Those tests skip without cargo; the reading of the sources needs the
Rust parser and skips without it.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest
from rs_check_support import needs_rust_parser

from ripple import queries
from ripple.checker import run_check
from ripple.cli import format_impact
from ripple.indexer import build_graph
from ripple.profile import RUST

needs_cargo = pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo is not on PATH")

SYMBOL = "pub fn f() -> i32 { 1 }"
BOOM = 'pub fn boom() { panic!("boom") }'
CARGO = '[package]\nname = "{name}"\nversion = "0.1.0"\nedition = "2021"\n'


def manifest(name: str, extra: str = "") -> str:
    return CARGO.format(name=name) + extra


def files_of(**crates: dict[str, str]) -> dict[str, str]:
    """The matrix workspace: each crate under its own directory, the sources dedented."""
    out = {}
    for crate, files in crates.items():
        for rel, text in files.items():
            out[f"{crate}/{rel}"] = textwrap.dedent(text)
    return out


# ---- the matrix workspace ---------------------------------------------------------------------------------

A = {
    "Cargo.toml": manifest("a", '\n[[example]]\nname = "ex_on"\npath = "examples/ex_on.rs"\ntest = true\n'),
    "build.rs": "fn main() {}\n#[test] fn build_script_test() {}\n",
    "src/lib.rs": f"""\
        #![cfg_attr(docsrs, feature(doc_cfg))]
        #![cfg_attr(test, allow(dead_code))]
        {SYMBOL}
        {BOOM}
        #[path = "../../shared/x.rs"] mod outside;
        mod util;
        mod shared;
        mod gated_file;
        #[path = "other_name.rs"] mod renamed;
        #[path = "twice.rs"] mod twice_a;
        #[path = "twice.rs"] mod twice_b;
        #[cfg(test)] mod tests_file;
        #[cfg(not(test))] mod gated {{ #[test] fn in_gated() {{ assert_eq!(super::f(), 1); }} }}
        #[cfg(unix)] mod unixy {{ #[test] fn in_unixy() {{ assert_eq!(super::f(), 1); }} }}
        mod inner_cfg {{ #![cfg(not(test))] #[test] fn in_inner() {{ assert_eq!(super::f(), 1); }} }}
        #[cfg(test)]
        mod tests {{
            use super::*;
            #[test] fn unit() {{ assert_eq!(f(), 1); }}
            #[test] #[ignore] fn ign() {{ assert_eq!(f(), 1); }}
            #[test] #[ignore = "slow"] fn ign_reason() {{ assert_eq!(f(), 1); }}
            #[test] #[should_panic] fn sp() {{ boom(); }}
            #[test] #[should_panic(expected = "boom")] fn sp_exp() {{ boom(); }}
            #[test] fn outer_test() {{
                #[test] fn inner() {{ assert_eq!(f(), 1); }}
                assert_eq!(f(), 1);
            }}
            #[test] fn returns_result() -> Result<(), String> {{ assert_eq!(f(), 1); Ok(()) }}
            #[test] pub(crate) fn vis() {{ assert_eq!(f(), 1); }}
            #[test] fn r#try() {{ assert_eq!(f(), 1); }}
            mod deeper {{
                use super::*;
                #[test] fn deep() {{ assert_eq!(f(), 1); }}
            }}
        }}
        #[test] fn at_root() {{ assert_eq!(f(), 1); }}
        #[cfg(feature = "x")] #[test] fn featured() {{ assert_eq!(f(), 1); }}
        #[cfg(not(test))] #[test] fn not_test() {{ assert_eq!(f(), 1); }}
        #[cfg(all(test, unix))] #[test] fn all_unix() {{ assert_eq!(f(), 1); }}
        #[cfg(any(test, unix))] #[test] fn any_unix() {{ assert_eq!(f(), 1); }}
        #[cfg(all())] #[test] fn all_empty() {{ assert_eq!(f(), 1); }}
        #[cfg(any())] #[test] fn any_empty() {{ assert_eq!(f(), 1); }}
        #[cfg_attr(test, test)] fn cfg_attr_test() {{ assert_eq!(f(), 1); }}
        #[cfg_attr(unix, test)] fn cfg_attr_unix() {{ assert_eq!(f(), 1); }}
        #[cfg_attr(all(), ignore)] #[test] fn cfg_attr_ignore() {{ assert_eq!(f(), 1); }}
        #[cfg_attr(not(test), ignore)] #[test] fn cfg_attr_no_ignore() {{ assert_eq!(f(), 1); }}
        #[cfg_attr(unix, ignore)] #[test] fn cfg_attr_maybe_ignore() {{ assert_eq!(f(), 1); }}
        macro_rules! generated {{ ($n:ident) => {{ #[test] fn $n() {{ assert_eq!(f(), 1); }} }} }}
        generated!(from_macro);
        """,
    "src/util.rs": "#[test] fn util_t() { assert_eq!(crate::f(), 1); }\n",
    "src/shared.rs": "#[test] fn shared_t() { assert_eq!(1, 1); }\n",  # a module of the lib and of the bin: it names nothing of either
    "src/gated_file.rs": "#![cfg(test)]\n#[test] fn gated_file_t() { assert_eq!(crate::f(), 1); }\n",
    "src/other_name.rs": "#[test] fn renamed_t() { assert_eq!(crate::f(), 1); }\n",
    "src/twice.rs": "#[test] fn twice_t() { assert_eq!(crate::f(), 1); }\n",
    "src/tests_file.rs": "#[test] fn tests_file_t() { assert_eq!(crate::f(), 1); }\n",
    "src/main.rs": "mod shared;\nfn main() {}\n#[test] fn bin_t() { assert_eq!(a::f(), 1); }\n",
    "src/bin/other.rs": "fn main() {}\n#[test] fn other_t() { assert_eq!(a::f(), 1); }\n",
    "src/bin/multi/main.rs": "mod helper;\nfn main() {}\n",
    "src/bin/multi/helper.rs": "#[test] fn multi_helper_t() { assert_eq!(a::f(), 1); }\n",
    "tests/it.rs": "mod common;\n#[test] fn it_t() { assert_eq!(a::f(), 1); }\n",
    "tests/it2.rs": "mod common;\n#[test] fn it2_t() { assert_eq!(a::f(), 1); }\n",
    "tests/common/mod.rs": "pub fn help() {}\n#[test] fn common_t() { assert_eq!(a::f(), 1); }\n",
    "tests/solo.rs": "mod helper;\n#[test] fn solo_t() { assert_eq!(a::f(), 1); helper::h(); }\n",
    "tests/helper/mod.rs": "pub fn h() {}\n#[test] fn helper_t() { assert_eq!(a::f(), 1); }\n",
    "tests/dir_main/main.rs": "#[test] fn dir_main_t() { assert_eq!(a::f(), 1); }\n",
    "examples/ex_off.rs": "fn main() {}\n#[test] fn example_off_t() { assert_eq!(a::f(), 1); }\n",
    "examples/ex_on.rs": "fn main() {}\n#[test] fn example_on_t() { assert_eq!(a::f(), 1); }\n",
    "benches/b.rs": "#[test] fn bench_file_t() { assert_eq!(a::f(), 1); }\n",
}
FEAT = {
    "Cargo.toml": manifest(
        "feat",
        '\n[features]\ndefault = ["dflt"]\ndflt = []\nfast = []\n'
        '\n[[test]]\nname = "needs_fast"\npath = "tests/needs_fast.rs"\nrequired-features = ["fast"]\n'
        '\n[[test]]\nname = "needs_dflt"\npath = "tests/needs_dflt.rs"\nrequired-features = ["dflt"]\n'
        '\n[[test]]\nname = "off"\npath = "tests/off.rs"\ntest = false\n'
        '\n[[test]]\nname = "own"\npath = "tests/own.rs"\nharness = false\n',
    ),
    "src/lib.rs": f"{SYMBOL}\n",
    "tests/needs_fast.rs": "#[test] fn needs_fast_t() { assert_eq!(feat::f(), 1); }\n",
    "tests/needs_dflt.rs": "#[test] fn needs_dflt_t() { assert_eq!(feat::f(), 1); }\n",
    "tests/off.rs": "#[test] fn off_t() { assert_eq!(feat::f(), 1); }\n",
    "tests/own.rs": "fn main() { assert_eq!(feat::f(), 1); }\n#[test] fn own_t() { panic!(\"never compiled\") }\n",
}
NOLIB = {
    "Cargo.toml": manifest("nolib", '\n[lib]\ntest = false\n\n[[bin]]\nname = "b1"\npath = "src/b1.rs"\ntest = false\n'),
    "src/lib.rs": f"{SYMBOL}\n#[test] fn lib_off_t() {{ assert_eq!(f(), 1); }}\n",
    "src/b1.rs": "fn main() {}\n#[test] fn bin_off_t() { assert_eq!(nolib::f(), 1); }\n",
    "tests/ok.rs": "#[test] fn ok_t() { assert_eq!(nolib::f(), 1); }\n",
}
BAD = {
    "Cargo.toml": manifest("bad"),
    "src/lib.rs": f"""\
        {SYMBOL}
        #[cfg(test)]
        mod tests {{
            use super::*;
            #[test] fn fine_here() {{ assert_eq!(f(), 1); }}
            #[test] fn with_arg(x: i32) {{ assert_eq!(f(), x); }}
            #[test] async fn is_async() {{ assert_eq!(f(), 1); }}
            #[test] fn generic<T>() {{ assert_eq!(f(), 1); }}
            #[test] unsafe fn is_unsafe() {{ assert_eq!(f(), 1); }}
        }}
        """,
    "tests/fine.rs": "#[test] fn fine() { assert_eq!(bad::f(), 1); }\n",
}
METH = {
    "Cargo.toml": manifest("meth"),
    "src/lib.rs": f"{SYMBOL}\nstruct S;\nimpl S {{ #[test] fn method_t() {{}} }}\n",
    "tests/fine.rs": "#[test] fn fine_meth() { assert_eq!(meth::f(), 1); }\n",
}
METH_DEP = {
    "Cargo.toml": manifest("meth_dep", '\n[dependencies]\nmeth = { path = "../meth" }\n'),
    "src/lib.rs": "pub fn g() -> i32 { meth::f() }\n",
    "tests/dep.rs": "#[test] fn dep_t() { assert_eq!(meth_dep::g(), 1); }\n",
}
MYMACROS = {
    "Cargo.toml": manifest("mymacros", "\n[lib]\nproc-macro = true\n"),
    "src/lib.rs": """\
        extern crate proc_macro;
        use proc_macro::TokenStream;
        /// `#[my_test]`: the function, marked `#[test]`, under its own name.
        #[proc_macro_attribute]
        pub fn my_test(_a: TokenStream, item: TokenStream) -> TokenStream {
            format!("#[test] {}", item).parse().unwrap()
        }
        /// `#[renamed_test]`: a test, under another name (`NAME_renamed`), and the function itself is dropped.
        #[proc_macro_attribute]
        pub fn renamed_test(_a: TokenStream, item: TokenStream) -> TokenStream {
            let text = item.to_string().replacen("fn ", "fn renamed_", 1);
            format!("#[test] {}", text).parse().unwrap()
        }
        """,
}
MACROUSER = {
    "Cargo.toml": manifest("macrouser", '\n[dependencies]\nmymacros = { path = "../mymacros" }\n'),
    "src/lib.rs": f"""\
        {SYMBOL}
        #[cfg(test)]
        mod tests {{
            use super::*;
            #[mymacros::my_test] fn kept() {{ assert_eq!(f(), 1); }}
            #[mymacros::renamed_test] fn made() {{ assert_eq!(f(), 1); }}
        }}
        """,
}
SHARED = {"x.rs": "#[test] fn outside_t() { assert_eq!(1, 1); }\n"}
RET = {
    "Cargo.toml": manifest("ret"),
    "src/lib.rs": f"""\
        {SYMBOL}
        type R = Result<(), ()>;
        #[test] fn returns_i32() -> i32 {{ assert_eq!(f(), 1); 0 }}
        #[test] fn returns_alias() -> R {{ assert_eq!(f(), 1); Ok(()) }}
        """,
}
SIG = {
    "Cargo.toml": manifest("sig"),
    "src/lib.rs": """\
        pub const fn f() -> i32 { 1 }
        #[test] const fn const_t() { assert!(f() == 1); }
        #[test] extern "C" fn extern_t() { assert!(f() == 1); }
        #[test] fn unit_t() -> () { assert!(f() == 1); }
        #[test] fn exit_t() -> std::process::ExitCode { assert!(f() == 1); std::process::ExitCode::SUCCESS }
        #[test] fn boxed_t() -> Result<(), Box<dyn std::error::Error>> { assert!(f() == 1); Ok(()) }
        #[test] fn where_t() where { assert!(f() == 1); }
        #[test] fn lifetime_t<'a>() { assert!(f() == 1); }
        """,
}
NOAUTO = {
    "Cargo.toml": manifest("noauto", "").replace('edition = "2021"\n', 'edition = "2021"\nautotests = false\n')
    + '\n[[test]]\nname = "declared"\npath = "tests/declared.rs"\n',
    "src/lib.rs": f"{SYMBOL}\n",
    "tests/declared.rs": "#[test] fn declared_t() { assert_eq!(noauto::f(), 1); }\n",
    "tests/auto.rs": "#[test] fn auto_t() { assert_eq!(noauto::f(), 1); }\n",
}
DUP = {
    "Cargo.toml": manifest("dup"),
    "src/lib.rs": f"{SYMBOL}\n#[cfg(test)]\nmod t {{\n    use super::*;\n    #[test] fn twin() {{ assert_eq!(f(), 1); }}\n    #[test] fn twin() {{ assert_eq!(f(), 1); }}\n}}\n",
}
EXCLUDED = {"Cargo.toml": manifest("ex"), "src/lib.rs": f"{SYMBOL}\n#[test] fn ex_t() {{ assert_eq!(f(), 1); }}\n"}
NESTED = {
    "Cargo.toml": manifest("nested") + "\n[workspace]\n",
    "src/lib.rs": f"{SYMBOL}\n#[test] fn nested_t() {{ assert_eq!(f(), 1); }}\n",
}
UNLISTED = {"Cargo.toml": manifest("unlisted"), "src/lib.rs": f"{SYMBOL}\n#[test] fn unlisted_t() {{ assert_eq!(f(), 1); }}\n"}
ROOT = (
    '[workspace]\nmembers = ["a", "feat", "nolib", "bad", "meth", "meth_dep", "ret", "sig", "noauto", "dup", "mymacros", "macrouser"]\nexclude = ["ex"]\nresolver = "2"\n'
)
MATRIX = {"Cargo.toml": ROOT, **files_of(a=A, feat=FEAT, nolib=NOLIB, bad=BAD, meth=METH, meth_dep=METH_DEP, ret=RET, mymacros=MYMACROS, macrouser=MACROUSER, shared=SHARED, sig=SIG, noauto=NOAUTO, dup=DUP, ex=EXCLUDED, nested=NESTED, unlisted=UNLISTED)}

# What each function of the matrix is: a test id check runs (the file it is in, written as check takes it), or a reason (a word of it).
IDS = {
    "a": {
        "unit": "a/src/lib.rs::tests::unit", "sp": "a/src/lib.rs::tests::sp", "sp_exp": "a/src/lib.rs::tests::sp_exp",
        "outer_test": "a/src/lib.rs::tests::outer_test", "returns_result": "a/src/lib.rs::tests::returns_result",
        "vis": "a/src/lib.rs::tests::vis", "try": "a/src/lib.rs::tests::try", "deep": "a/src/lib.rs::tests::deeper::deep",
        "at_root": "a/src/lib.rs::at_root", "any_unix": "a/src/lib.rs::any_unix", "all_empty": "a/src/lib.rs::all_empty",
        "cfg_attr_test": "a/src/lib.rs::cfg_attr_test", "cfg_attr_no_ignore": "a/src/lib.rs::cfg_attr_no_ignore",
        "util_t": "a/src/util.rs::util_t", "gated_file_t": "a/src/gated_file.rs::gated_file_t",
        "renamed_t": "a/src/other_name.rs::renamed_t", "tests_file_t": "a/src/tests_file.rs::tests_file_t",
        "bin_t": "a/src/main.rs::bin_t", "other_t": "a/src/bin/other.rs::other_t",
        "multi_helper_t": "a/src/bin/multi/helper.rs::multi_helper_t",
        "it_t": "a/tests/it.rs::it_t", "it2_t": "a/tests/it2.rs::it2_t", "solo_t": "a/tests/solo.rs::solo_t",
        "helper_t": "a/tests/helper/mod.rs::helper_t", "dir_main_t": "a/tests/dir_main/main.rs::dir_main_t",
        "example_on_t": "a/examples/ex_on.rs::example_on_t",
    },
    "feat": {"needs_dflt_t": "feat/tests/needs_dflt.rs::needs_dflt_t"},
    "nolib": {"ok_t": "nolib/tests/ok.rs::ok_t"},
    "bad": {"fine": "bad/tests/fine.rs::fine"},
    "sig": {
        "const_t": "sig/src/lib.rs::const_t", "extern_t": "sig/src/lib.rs::extern_t", "unit_t": "sig/src/lib.rs::unit_t",
        "exit_t": "sig/src/lib.rs::exit_t", "boxed_t": "sig/src/lib.rs::boxed_t", "where_t": "sig/src/lib.rs::where_t",
        "lifetime_t": "sig/src/lib.rs::lifetime_t",
    },
    "noauto": {"declared_t": "noauto/tests/declared.rs::declared_t"},
}
WITHHELD = {
    "a": {
        "ign": "#[ignore]", "ign_reason": "#[ignore]", "inner": "cannot test inner items", "in_gated": "is false in a test build",
        "in_unixy": "does not evaluate", "in_inner": "is false in a test build", "featured": "does not evaluate",
        "not_test": "is false in a test build", "all_unix": "does not evaluate", "any_empty": "is false in a test build",
        "cfg_attr_unix": "cannot evaluate", "cfg_attr_ignore": "#[ignore]", "cfg_attr_maybe_ignore": "cannot evaluate",
        "shared_t": "declared 2 times", "twice_t": "declared 2 times", "common_t": "declared 2 times",
        "example_off_t": "runs none of its tests", "bench_file_t": "compiled only into a bench target",
        "build_script_test": "compiled only into a build target",
    },
    "feat": {
        "needs_fast_t": "requires the features fast", "off_t": "`test = false`", "own_t": "harness = false", "main": "harness = false",
    },
    "nolib": {"lib_off_t": "`test = false`", "bin_off_t": "`test = false`"},
    "bad": {
        "fine_here": "cannot build the test binary", "with_arg": "can not have any arguments",
        "is_async": "cannot be used for tests", "generic": "non-lifetime generic", "is_unsafe": "cannot be used for tests",
    },
    "meth": {"method_t": "free function", "fine_meth": "on a method, which rustc refuses in every build"},
    "meth_dep": {"dep_t": "on a method, which rustc refuses in every build"},
    "ret": {"returns_i32": "return type `i32`", "returns_alias": "return type `R`"},
    "macrouser": {"kept": "attribute macro ripple has not run", "made": "attribute macro ripple has not run"},
    "shared": {"outside_t": "not in the directory of the package"},
    "dup": {"twin": "declared 2 times"},
    "ex": {"ex_t": "`exclude` in Cargo.toml leaves it out"},
    "nested": {"nested_t": "workspace of its own"},
    "unlisted": {"unlisted_t": "does not name it and no member depends on it by path"},
}
# the reasons that say cargo does not run the function at all: cargo's own list must not show it
NOT_RUN = (
    "is false in a test build", "cannot test inner items", "`test = false`", "harness = false", "requires the features",
    "runs none of its tests", "compiled only into a",
)


@pytest.fixture(scope="module")
def cargo_env(tmp_path_factory):
    """Offline cargo with a target directory of its own, and none of the settings that change what is built."""
    patch = pytest.MonkeyPatch()
    patch.setenv("CARGO_NET_OFFLINE", "true")
    patch.setenv("CARGO_TARGET_DIR", str(tmp_path_factory.mktemp("target")))
    for key in ("RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS", "CARGO_BUILD_RUSTFLAGS", "CARGO_BUILD_TARGET", "RUST_TEST_NOCAPTURE", "RUST_TEST_THREADS", "RUSTC_WRAPPER"):
        patch.delenv(key, raising=False)
    yield
    patch.undo()


def write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


@pytest.fixture(scope="module")
def matrix(tmp_path_factory):
    repo = write(tmp_path_factory.mktemp("matrix"), MATRIX)
    return repo, build_graph(repo, RUST)


def cargo_list(repo: Path, package: str, *selectors: str) -> set[str] | None:
    """The names `cargo test -p PACKAGE -- --list` shows (every test binary of the package, or the one SELECTORS name), None when it does not build."""
    out = subprocess.run(["cargo", "test", "-p", package, *selectors, "--", "--list"], cwd=repo, capture_output=True, text=True)
    if out.returncode != 0:
        return None
    return {line[: -len(": test")].replace("r#", "") for line in out.stdout.splitlines() if line.endswith(": test")}  # libtest writes `r#try` as written


def where(graph, package: str, name: str) -> str:
    found = [s.id for s in graph.symbols.values() if s.kind == "function" and s.file.startswith(package + "/") and s.name == name]
    assert len(found) == 1, (package, name, found)
    return found[0]


# ---- A2: the matrix, read without cargo --------------------------------------------------------------------


@needs_rust_parser
@pytest.mark.parametrize("package", sorted(IDS))
def test_every_function_the_matrix_gives_an_id_is_listed_under_exactly_that_id(matrix, package):
    _, graph = matrix
    got = {sym.name: graph.test_ids[sym.id] for sym in graph.symbols.values() if sym.id in graph.test_ids and sym.file.startswith(package + "/")}
    assert got == IDS[package]


@needs_rust_parser
@pytest.mark.parametrize("package", sorted(WITHHELD))
def test_every_other_function_that_looks_like_a_test_is_withheld_with_the_reason_that_is_true(matrix, package):
    _, graph = matrix
    got = {sym.name: graph.tests_withheld[sym.id] for sym in graph.symbols.values() if sym.id in graph.tests_withheld and sym.file.startswith(package + "/")}
    assert sorted(got) == sorted(WITHHELD[package])
    for name, word in WITHHELD[package].items():
        assert word in got[name], (name, got[name])


@needs_rust_parser
def test_no_function_has_an_id_and_a_reason(matrix):
    _, graph = matrix
    assert not set(graph.test_ids) & set(graph.tests_withheld)


LOOKS = re.compile(
    r"(?:#\[[^\]\n]*\]\s*)*#\[[^\]\n]*(?:test|bench)[^\]\n]*\]\s*(?:#\[[^\]\n]*\]\s*)*(?:pub(?:\([a-z]+\))?\s+)?"
    r"(?:const\s+|async\s+|unsafe\s+|extern\s+\"C\"\s+)*fn\s+(?:r#)?(\w+)"
)


@needs_rust_parser
def test_every_function_the_matrix_writes_as_a_test_has_an_id_or_a_reason_except_those_no_symbol_stands_for(matrix):
    """The fixtures' own `#[test]` functions found by a plain reading of the text: each is in test_ids or tests_withheld, but the
    ones a macro writes (no function) and a file no crate reads (`tests/auto.rs`: autotests = false), which cargo does not build."""
    repo, graph = matrix
    unread = {"auto_t"}
    seen = set()
    for rel in MATRIX:
        if not rel.endswith(".rs"):
            continue
        for name in LOOKS.findall(MATRIX[rel]):
            seen.add(name)
            if name in unread:
                assert not [s for s in graph.symbols.values() if s.file == rel and s.kind == "function"], name
                continue
            sids = [s.id for s in graph.symbols.values() if s.kind in ("function", "method") and s.file == rel and s.name == name]
            assert sids and all(sid in graph.test_ids or sid in graph.tests_withheld for sid in sids), (rel, name)
    assert len(seen) >= 70
    assert any("tests/auto.rs" in line for line in graph.unread)


@needs_rust_parser
def test_a_test_a_macro_writes_has_no_symbol_and_so_is_neither_listed_nor_named(matrix):
    _, graph = matrix
    assert not [s for s in graph.symbols.values() if s.name == "from_macro"]


# ---- A2 and A3 against the real toolchain -----------------------------------------------------------------


@needs_rust_parser
@needs_cargo
def test_the_ids_given_are_tests_cargo_lists_and_the_functions_said_not_to_run_are_not_listed(matrix, cargo_env):
    repo, graph = matrix
    shown: dict[str, set[str] | None] = {}
    for package in [*IDS, *WITHHELD]:
        if package in ("ex", "nested"):
            continue  # outside the workspace: cargo is not asked here
        shown[package] = cargo_list(repo, package, *(("--test", "fine") if package == "bad" else ()))
    for package in ("meth", "meth_dep", "ret", "dup"):
        assert shown[package] is None, package  # they do not build, as said
    assert cargo_list(repo, "bad") is None
    for package, ids in IDS.items():
        listed = shown[package]
        assert listed is not None, package
        for name, ident in ids.items():
            module_path = ident.split("::")[1:]
            assert any(entry == "::".join(module_path) or entry.endswith("::" + "::".join(module_path[-1:])) for entry in listed), (ident, sorted(listed))
    for package, reasons in WITHHELD.items():
        listed = shown.get(package)
        if listed is None:
            continue
        for name, word in reasons.items():
            if any(claim in graph.tests_withheld[where(graph, package, name)] for claim in NOT_RUN):
                assert not any(entry.split("::")[-1] == name for entry in listed), (package, name, word)


@needs_rust_parser
@needs_cargo
def test_a_package_that_does_not_build_says_why_it_has_no_ids_and_cargo_agrees(matrix, cargo_env):
    repo, _ = matrix
    out = subprocess.run(["cargo", "test", "-p", "bad", "--lib", "--no-run"], cwd=repo, capture_output=True, text=True)
    assert out.returncode != 0
    for message in (
        "functions used as tests can not have any arguments",
        "async functions cannot be used for tests",
        "can not have any non-lifetime generic parameters",
        "unsafe functions cannot be used for tests",
    ):
        assert message in out.stderr, message
    fine = subprocess.run(["cargo", "test", "-p", "bad", "--test", "fine"], cwd=repo, capture_output=True, text=True)
    assert fine.returncode == 0 and "1 passed" in fine.stdout  # a malformed test breaks the test build of its own crate only
    for command in (["-p", "meth", "--test", "fine"], ["-p", "meth_dep", "--test", "dep"]):  # a `#[test]` method breaks every build of the crate and of its dependents
        broken = subprocess.run(["cargo", "test", *command], cwd=repo, capture_output=True, text=True)
        assert broken.returncode != 0 and "may only be used on a free function" in broken.stderr, command


@needs_rust_parser
@needs_cargo
def test_an_attribute_macro_may_keep_the_name_or_change_it_which_is_why_none_is_trusted(matrix, cargo_env):
    repo, graph = matrix
    listed = cargo_list(repo, "macrouser")
    assert listed is not None
    assert "tests::kept" in listed  # one macro keeps the name, so an id for it would have run
    assert "tests::renamed_made" in listed and "tests::made" not in listed  # the other writes the test under another name: `file::made` runs nothing
    assert not [sid for sid in graph.test_ids if sid.startswith("macrouser/")]
    assert {graph.symbols[sid].name for sid in graph.tests_withheld if sid.startswith("macrouser/")} == {"kept", "made"}


@needs_rust_parser
@needs_cargo
def test_every_id_given_runs_exactly_one_test_and_it_passes(matrix, cargo_env):
    repo, graph = matrix
    bad = []
    for ident in sorted(graph.test_ids.values()):
        result = run_check(repo, tests=[ident], profile=RUST, timeout=300)
        counts = result["counts"]
        if not (result["passed"] and counts["passed"] == 1 and counts["failed"] == 0 and counts["ignored"] == 0 and not result["problems"]):
            bad.append((ident, counts, result["problems"][:2]))
    assert bad == []
    assert len(graph.test_ids) == sum(len(ids) for ids in IDS.values())


@needs_rust_parser
@needs_cargo
def test_with_the_symbol_broken_every_id_given_fails(matrix, cargo_env, tmp_path, monkeypatch):
    repo, graph = matrix
    assert len(graph.test_ids) == sum(len(ids) for ids in IDS.values())  # not vacuous: there are ids to break
    broken = tmp_path / "broken"
    shutil.copytree(repo, broken)
    for path in broken.rglob("*.rs"):
        text = path.read_text()
        changed = text.replace("-> i32 { 1 }", "-> i32 { 2 }").replace(BOOM, "pub fn boom() {}")
        if changed != text:
            path.write_text(changed)
    monkeypatch.setenv("CARGO_TARGET_DIR", str(tmp_path / "broken-target"))
    survivors = []
    for ident in sorted(graph.test_ids.values()):
        result = run_check(broken, tests=[ident], profile=RUST, timeout=300)
        # a panic in an `extern "C"` function aborts the test binary: no failed test to count, and a problem that says so
        if result["passed"] or result["counts"]["passed"] != 0 or (result["counts"]["failed"] != 1 and not result["problems"]):
            survivors.append((ident, result["counts"], result["problems"][:2]))
    assert survivors == []


@needs_rust_parser
@needs_cargo
def test_cargo_does_not_run_a_function_whose_test_attribute_is_another_macro(make_repo, cargo_env):
    repo = make_repo(
        {
            "Cargo.toml": '[workspace]\nmembers = ["shadowmacro", "shadow"]\nresolver = "2"\n',
            "shadowmacro/Cargo.toml": manifest("shadowmacro", "\n[lib]\nproc-macro = true\n"),
            "shadowmacro/src/lib.rs": "extern crate proc_macro;\nuse proc_macro::TokenStream;\n#[proc_macro_attribute]\npub fn test(_a: TokenStream, item: TokenStream) -> TokenStream { item }\n",
            "shadow/Cargo.toml": manifest("shadow", '\n[dependencies]\nshadowmacro = { path = "../shadowmacro" }\n'),
            "shadow/src/lib.rs": f"use shadowmacro::test;\n{SYMBOL}\n#[test] fn masked() {{ assert_eq!(f(), 2); }}\n",
        }
    )
    assert cargo_list(repo, "shadow") == set()  # `masked` would fail if it ran: it is not a test at all
    assert build_graph(repo, RUST).test_ids == {}


@needs_rust_parser
def test_a_path_check_cannot_carry_withholds_the_test_in_it(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": manifest("odd", '\n[lib]\npath = "@lib.rs"\n\n[[test]]\nname = "d"\npath = "-d.rs"\n'),
            "@lib.rs": '#[path = "we::ird.rs"] mod weird;\n#[test] fn atted() {}\n',
            "we::ird.rs": "#[test] fn colons() {}\n",
            "-d.rs": "#[test] fn dashed() {}\n",
        }
    )
    graph = build_graph(repo, RUST)
    assert graph.test_ids == {}
    assert sorted(graph.tests_withheld) == ["-d:dashed", "@lib:atted", "we::ird:colons"]
    assert all("cannot be written in an id" in why for why in graph.tests_withheld.values())


def members_repo(make_repo):
    def lib(name, extra=""):
        return {f"{name}/Cargo.toml": manifest(name, extra), f"{name}/src/lib.rs": f"pub fn f() {{}}\n#[test] fn {name}_t() {{ f(); }}\n"}

    return make_repo(
        {
            "Cargo.toml": '[workspace]\nmembers = ["a"]\nresolver = "2"\n',
            **lib("a", '\n[dependencies]\nb = { path = "../b" }\n'),
            **lib("b", '\n[dependencies]\nc = { path = "../c" }\n'),
            **lib("c"),
            **lib("d"),
        }
    )


@needs_rust_parser
def test_a_path_dependency_of_a_member_is_a_member_and_a_package_nothing_names_is_not(make_repo):
    graph = build_graph(members_repo(make_repo), RUST)
    assert sorted(graph.test_ids.values()) == ["a/src/lib.rs::a_t", "b/src/lib.rs::b_t", "c/src/lib.rs::c_t"]
    assert list(graph.tests_withheld) == ["d/src/lib:d_t"]
    assert "does not name it and no member depends on it by path" in graph.tests_withheld["d/src/lib:d_t"]


@needs_rust_parser
@needs_cargo
def test_cargo_runs_the_path_dependencies_of_a_member_and_refuses_the_package_nothing_names(make_repo, cargo_env):
    repo = members_repo(make_repo)
    out = subprocess.run(["cargo", "test", "--workspace", "--", "--list"], cwd=repo, capture_output=True, text=True)
    assert out.returncode == 0
    assert sorted(line[: -len(": test")] for line in out.stdout.splitlines() if line.endswith(": test")) == ["a_t", "b_t", "c_t"]
    for ident in ("b/src/lib.rs::b_t", "c/src/lib.rs::c_t"):  # members through a path dependency, and `check` runs them
        result = run_check(repo, tests=[ident], profile=RUST, timeout=300)
        assert result["passed"] is True and result["counts"]["passed"] == 1, (ident, result["problems"])
    refused = subprocess.run(["cargo", "test", "--", "--list"], cwd=repo / "d", capture_output=True, text=True)
    assert refused.returncode != 0 and "workspace.members" in refused.stderr


@needs_rust_parser
def test_a_test_method_under_a_cfg_ripple_cannot_evaluate_may_break_the_build_and_one_under_a_false_cfg_does_not(make_repo):
    def crate(name, impl_cfg):
        return {
            f"{name}/Cargo.toml": manifest(name),
            f"{name}/src/lib.rs": f"pub fn f() {{}}\nstruct S;\n{impl_cfg}\nimpl S {{ #[test] fn method_t() {{}} }}\n",
            f"{name}/tests/it.rs": f"#[test] fn it_{name}() {{ {name}::f(); }}\n",
        }

    repo = make_repo(
        {"Cargo.toml": '[workspace]\nmembers = ["maybe", "never"]\nresolver = "2"\n', **crate("maybe", "#[cfg(unix)]"), **crate("never", "#[cfg(not(test))]")}
    )
    graph = build_graph(repo, RUST)
    assert sorted(graph.test_ids.values()) == ["never/tests/it.rs::it_never"]  # a method under a cfg that is false in a test build breaks nothing
    assert "may not build" in graph.tests_withheld["maybe/tests/it:it_maybe"]
    assert "does not build" not in graph.tests_withheld["maybe/tests/it:it_maybe"]
    assert "free function" in graph.tests_withheld["never/src/lib:S::method_t"]


# ---- A1: impact lists the unit test and the integration test, and `check` runs just those ----------------------------


A1 = {
    "Cargo.toml": manifest("adder"),
    "src/lib.rs": """\
        pub fn add(a: i32, b: i32) -> i32 { a + b }
        pub fn twice(n: i32) -> i32 { add(n, n) }
        #[cfg(test)]
        mod tests {
            use super::*;
            #[test] fn adds() { assert_eq!(add(1, 2), 3); }
            #[test] fn doubles() { assert_eq!(twice(2), 4); }
            #[test] fn unrelated_fails() { assert_eq!(1, 2); }
        }
        """,
    "tests/it.rs": """\
        use adder::add;
        #[test] fn it_adds() { assert_eq!(add(2, 2), 4); }
        #[test] fn it_unrelated_fails() { panic!("does not reach add"); }
        """,
}


@needs_rust_parser
def test_impact_lists_the_unit_test_and_the_integration_test_that_reach_a_symbol_under_ids_check_takes(make_repo):
    repo = make_repo(A1)
    result = queries.impact(build_graph(repo, RUST), "add")
    assert [(t["node_id"], t["symbol"], t["distance"], t["file"]) for t in result["tests"]] == [
        ("src/lib.rs::tests::adds", "src/lib:tests::adds", 1, "src/lib.rs"),
        ("tests/it.rs::it_adds", "tests/it:it_adds", 1, "tests/it.rs"),
        ("src/lib.rs::tests::doubles", "src/lib:tests::doubles", 2, "src/lib.rs"),
    ]
    assert result["test_count"] == 3
    assert [e["symbol"] for e in result["by_file"]["src/lib.rs"]] == ["src/lib:twice"]  # code to update: the test functions are not callers any more
    assert "tests_not_listed" not in result  # every caller that is a test has an id


@needs_rust_parser
@needs_cargo
def test_the_ids_impact_lists_run_exactly_those_tests_through_check(make_repo, cargo_env):
    repo = make_repo(A1)
    ids = [t["node_id"] for t in queries.impact(build_graph(repo, RUST), "add")["tests"]]
    for ident in ids:
        result = run_check(repo, tests=[ident], profile=RUST, timeout=300)
        assert result["passed"] is True and result["counts"]["passed"] == 1, (ident, result["problems"])
    together = run_check(repo, tests=ids, profile=RUST, timeout=300)
    assert together["passed"] is True and together["counts"]["passed"] == 3  # the failing tests that do not reach add did not run
    assert run_check(repo, tests=["src/lib.rs::tests::unrelated_fails"], profile=RUST, timeout=300)["passed"] is False  # and they do fail


# ---- the answer: what impact says about what it leaves out ----------------------------------------------------


@needs_rust_parser
def test_a_reached_test_that_has_no_id_is_named_with_why_and_stays_among_the_callers(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": manifest("w"),
            "src/lib.rs": """\
                pub fn f() -> i32 { 1 }
                #[cfg(test)]
                mod tests {
                    use super::*;
                    #[test] fn runs() { assert_eq!(f(), 1); }
                    #[test] #[ignore] fn slow() { assert_eq!(f(), 1); }
                    #[test] #[cfg(unix)] fn only_unix() { assert_eq!(f(), 1); }
                    #[test] fn does_not_reach() {}
                }
                """,
        }
    )
    result = queries.impact(build_graph(repo, RUST), "f")
    assert [t["node_id"] for t in result["tests"]] == ["src/lib.rs::tests::runs"]
    named = {e["symbol"]: e["reason"] for e in result["tests_not_listed"]}
    assert sorted(named) == ["src/lib:tests::only_unix", "src/lib:tests::slow"]
    assert "#[ignore]" in named["src/lib:tests::slow"] and "does not evaluate" in named["src/lib:tests::only_unix"]
    assert [e["symbol"] for e in result["by_file"]["src/lib.rs"]] == ["src/lib:tests::only_unix", "src/lib:tests::slow"]
    printed = format_impact(result)
    assert "src/lib.rs::tests::runs" in printed and "src/lib:tests::slow" in printed and "are not in the list above (2)" in printed


@needs_rust_parser
def test_a_function_that_does_not_reach_the_symbol_is_neither_listed_nor_named(make_repo):
    repo = make_repo({"Cargo.toml": manifest("w"), "src/lib.rs": f"{SYMBOL}\n#[test] fn alone() {{}}\n#[test] #[ignore] fn alone_ignored() {{}}\n"})
    result = queries.impact(build_graph(repo, RUST), "f")
    assert result["tests"] == [] and "tests_not_listed" not in result


@needs_rust_parser
def test_the_ids_survive_the_cache(make_repo):
    from ripple.cache import load_repo

    repo = make_repo(A1)
    cold = queries.impact(load_repo(repo).graph, "add")["tests"]
    warm = queries.impact(load_repo(repo).graph, "add")["tests"]
    assert cold == warm and len(cold) == 3


# ---- what is read of the attribute, the cfg and the manifest ------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("test", True), ("not(test)", False), ("all(test, unix)", None), ("any(test, unix)", True), ("all()", True), ("any()", False),
        ("not(not(test))", True), ("not(any(unix, windows))", None), ('feature = "x"', None), ("all(test, not(feature = \"x\"))", None),
        ("any(not(test), feature = \"x\")", None), ("all(not(test), feature = \"x\")", False), ("unix", None), ("debug_assertions", None),
        ("true", True), ("false", False), ("not()", None), ("test test", None), ("test(x)", None),
    ],
)
@needs_rust_parser
def test_a_cfg_condition_is_true_or_false_only_where_a_test_build_decides_it(text, value):
    from ripple import rs_tests
    from ripple.rs_indexer import load_parser

    src = f"#[cfg({text})] fn f() {{}}".encode()
    root = load_parser().parse(src).root_node
    attribute = next(c for c in root.children if c.type == "attribute_item").named_children[0]
    arguments = next(c for c in attribute.named_children if c.type == "token_tree")
    assert rs_tests.condition(arguments.children[1:-1], src)[0] is value


# ---- a custom `test` attribute: what ripple trusts ----------------------------------------------------------


SHADOW_LIB = f"{SYMBOL}\n"


@needs_rust_parser
def test_a_test_attribute_that_a_macro_of_the_repo_may_replace_is_withheld(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": '[workspace]\nmembers = ["shadowmacro", "shadow", "plain"]\nresolver = "2"\n',
            "shadowmacro/Cargo.toml": manifest("shadowmacro", "\n[lib]\nproc-macro = true\n"),
            "shadowmacro/src/lib.rs": "extern crate proc_macro;\nuse proc_macro::TokenStream;\n#[proc_macro_attribute]\npub fn test(_a: TokenStream, item: TokenStream) -> TokenStream { item }\n",
            "shadow/Cargo.toml": manifest("shadow", '\n[dependencies]\nshadowmacro = { path = "../shadowmacro" }\n'),
            "shadow/src/lib.rs": f"use shadowmacro::test;\n{SYMBOL}\n#[test] fn masked() {{ assert_eq!(f(), 1); }}\n",
            "plain/Cargo.toml": manifest("plain"),
            "plain/src/lib.rs": f"{SYMBOL}\n#[test] fn plain_t() {{ assert_eq!(f(), 1); }}\n",
        }
    )
    graph = build_graph(repo, RUST)
    assert graph.test_ids == {}
    assert sorted(graph.tests_withheld) == ["plain/src/lib:plain_t", "shadow/src/lib:masked"]
    assert all("may not be the standard library's" in why for why in graph.tests_withheld.values())


@needs_rust_parser
def test_a_use_that_gives_the_name_test_withholds_the_functions_under_it_and_only_those(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": manifest("u"),
            "src/lib.rs": f"{SYMBOL}\nmod a {{ use std::prelude::v1::test; #[test] fn imported() {{ assert_eq!(super::f(), 1); }} }}\n"
            "mod b { #[test] fn plain() { assert_eq!(super::f(), 1); } }\n",
        }
    )
    graph = build_graph(repo, RUST)
    assert graph.test_ids == {"src/lib:b::plain": "src/lib.rs::b::plain"}
    assert "a use gives the name test" in graph.tests_withheld["src/lib:a::imported"]


@needs_rust_parser
def test_attribute_macros_that_make_tests_are_withheld_not_trusted(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": manifest("m"),
            "src/lib.rs": f"""\
                {SYMBOL}
                #[tokio::test] async fn t1() {{ f(); }}
                #[rstest] fn t2() {{ f(); }}
                #[test_case(1)] fn t3() {{ f(); }}
                #[test] #[serial] fn t4() {{ f(); }}
                #[async_std::test] async fn t5() {{ f(); }}
                #[quickcheck] fn t6() {{ f(); }}
                #[wasm_bindgen_test] fn t7() {{ f(); }}
                #[bench] fn t8() {{ f(); }}
                #[test_log::test] fn t9() {{ f(); }}
                """,
        }
    )
    graph = build_graph(repo, RUST)
    assert graph.test_ids == {}
    assert sorted(graph.tests_withheld) == [f"src/lib:t{i}" for i in range(1, 10)]
    assert all("attribute macro" in why or "benchmark" in why for why in graph.tests_withheld.values())
    result = queries.impact(graph, "f")
    # a function under an attribute macro has every call unresolved: only the benchmark (no macro) is reached by an edge. The rest are
    # among the possible missed callers, and each is named too, at the call, as a test that may reach `f`
    assert result["tests"] == []
    assert [e["symbol"] for e in result["tests_not_listed"]] == [f"src/lib:t{i}" for i in range(1, 10)]
    assert all("could not resolve" in e["reason"] for e in result["tests_not_listed"] if e["symbol"] != "src/lib:t8")
    assert result["possible_missed_total"] == 8


# ---- a `harness = false` target: its main is the test ---------------------------------------------------------


@needs_rust_parser
def test_the_main_of_a_harness_false_target_is_named_with_the_file_to_pass_to_check(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": manifest("h", '\n[[test]]\nname = "own"\npath = "tests/own.rs"\nharness = false\n'),
            "src/lib.rs": f"{SYMBOL}\n",
            "tests/own.rs": "fn main() { assert_eq!(h::f(), 1); }\n",
        }
    )
    result = queries.impact(build_graph(repo, RUST), "f")
    assert result["tests"] == []
    [entry] = result["tests_not_listed"]
    assert entry["symbol"] == "tests/own:main" and "harness = false" in entry["reason"] and "tests/own.rs" in entry["reason"]


@needs_rust_parser
def test_a_repo_of_python_and_rust_lists_each_languages_tests_under_its_own_ids(make_repo):
    from ripple.cache import load_repo

    repo = make_repo(
        {
            "lib.py": "def py_add(a, b):\n    return a + b\n",
            "test_lib.py": "from lib import py_add\n\ndef test_add():\n    assert py_add(1, 2) == 3\n",
            "Cargo.toml": manifest("m"),
            "src/lib.rs": "pub fn rs_add(a: i32, b: i32) -> i32 { a + b }\n#[cfg(test)]\nmod tests { use super::*; #[test] fn adds() { assert_eq!(rs_add(1, 2), 3); } }\n",
        }
    )
    graph = load_repo(repo).graph
    assert [t["node_id"] for t in queries.impact(graph, "py_add")["tests"]] == ["test_lib.py::test_add"]
    assert [t["node_id"] for t in queries.impact(graph, "rs_add")["tests"]] == ["src/lib.rs::tests::adds"]
    assert graph.test_ids == {"src/lib:tests::adds": "src/lib.rs::tests::adds"}


# ---- the rest of the repo is read as before ---------------------------------------------------------------------


@needs_rust_parser
def test_a_non_test_function_of_a_rust_repo_is_still_a_caller_and_the_answer_has_no_new_keys_without_tests(make_repo):
    repo = make_repo({"Cargo.toml": manifest("p"), "src/lib.rs": "pub fn f() {}\npub fn g() { f() }\n"})
    result = queries.impact(build_graph(repo, RUST), "f")
    assert result["tests"] == [] and [e["symbol"] for e in result["by_file"]["src/lib.rs"]] == ["src/lib:g"]
    assert "tests_not_listed" not in result
    assert build_graph(repo, RUST).to_dict().get("test_ids") is None


# ---- round 2: a test that reaches the symbol is in a list -------------------------------------------------------
#
# `impact` names every test that may reach the symbol and that no edge proves: a call ripple could not resolve whose name is the
# symbol's or a reached caller's, and a reached function of a test binary that no listed test is known to call. Each crate below is
# one shape cargo measured: with `f` broken (`BRK` set, which `FLEX` reads) the tests named here fail, and nothing that fails is in
# neither list.

FLEX = 'pub fn f() -> i32 { if std::env::var("BRK").is_ok() { 2 } else { 1 } }'
PM = {
    "Cargo.toml": manifest("pm", "\n[lib]\nproc-macro = true\n"),
    "src/lib.rs": "use proc_macro::TokenStream;\n#[proc_macro_attribute]\npub fn serial(_a: TokenStream, i: TokenStream) -> TokenStream { i }\n",
}
WRAP = {
    "Cargo.toml": manifest("wrap", '\n[dependencies]\npm = { path = "../pm" }\n'),
    "src/lib.rs": f"""\
        {FLEX}
        pub fn wrapper() -> i32 {{ f() }}
        #[cfg(test)] mod tests {{
            use super::*;
            #[test] #[pm::serial] fn s_direct() {{ assert_eq!(f(), 1); }}
            #[test] #[pm::serial] fn s_via() {{ assert_eq!(wrapper(), 1); }}
            #[test] #[cfg_attr(miri, ignore)] fn miri_via() {{ assert_eq!(wrapper(), 1); }}
            #[cfg_attr(unix, test)] fn cfgattr_via() {{ assert_eq!(wrapper(), 1); }}
            #[test] fn unrelated() {{ assert_eq!(2 + 2, 4); }}
        }}
        """,
}
ITM = {
    "Cargo.toml": manifest("itm"),
    "src/lib.rs": f"""\
        {FLEX}
        pub fn wrapper() -> i32 {{ f() }}
        #[cfg(test)] mod tests {{
            use super::*;
            macro_rules! tcase {{ ($n:ident, $e:expr) => {{ #[test] fn $n() {{ assert_eq!($e, 1); }} }} }}
            tcase!(gen_a, f());
            #[test] fn plain_direct() {{ assert_eq!(f(), 1); }}
            #[test] fn plain_via() {{ assert_eq!(wrapper(), 1); }}
            #[test] fn unrelated() {{ assert_eq!(2 + 2, 4); }}
        }}
        """,
}
STE = {
    "Cargo.toml": manifest("ste"),
    "src/lib.rs": f"{FLEX}\n",
    "tests/suite.rs": """\
        struct S;
        trait Suite { fn test_one(&self); fn test_two(&self) { assert_eq!(ste::f(), 1); } }
        impl Suite for S { fn test_one(&self) { assert_eq!(ste::f(), 1); } }
        #[test] fn dynd() { let s: Box<dyn Suite> = Box::new(S); s.test_one(); s.test_two(); }
        fn gen<T: Suite>(t: T) { t.test_one() }
        #[test] fn generic() { gen(S) }
        #[test] fn unrelated() { assert_eq!(2 + 2, 4); }
        """,
}
TBL = {
    "Cargo.toml": manifest("tbl"),
    "src/lib.rs": f"{FLEX}\n",
    "tests/table.rs": """\
        fn case_a() { assert_eq!(tbl::f(), 1); }
        static CASES: &[fn()] = &[case_a];
        #[test] fn table_t() { for c in CASES { c(); } }
        #[test] fn table_local() { let cs: [fn(); 1] = [case_a]; for c in cs { c(); } }
        fn run(g: fn()) { g() }
        #[test] fn by_value() { run(case_a); }
        #[test] fn unrelated() { assert_eq!(2 + 2, 4); }
        """,
}
LOCM = {
    "Cargo.toml": manifest("locm"),
    "src/lib.rs": f"""\
        {FLEX}
        #[cfg(test)] mod tests {{
            use super::*;
            fn helper_only() -> i32 {{ f() }}
            macro_rules! body {{ ($e:expr) => {{ assert_eq!($e, 1) }} }}
            #[test] fn inbody() {{ body!(helper_only()); }}
            #[test] fn mapg() {{ fn h(_: ()) -> i32 {{ f() }} assert_eq!(Some(()).map(h).unwrap(), 1); }}
            #[test] fn unrelated() {{ assert_eq!(2 + 2, 4); }}
        }}
        """,
}
CTOR = {
    "Cargo.toml": manifest("ctor"),
    "src/lib.rs": f"{FLEX}\n",
    "tests/a.rs": """\
        use std::sync::LazyLock;
        static V: LazyLock<i32> = LazyLock::new(|| ctor::f());
        thread_local! { static T: i32 = ctor::f(); }
        #[test] fn lazy_t() { assert_eq!(*V, 1); }
        #[test] fn tl() { T.with(|t| assert_eq!(*t, 1)); }
        """,
    "tests/ctor2.rs": """\
        #[used] #[link_section = ".init_array"]
        static INIT: extern "C" fn() = init;
        extern "C" fn init() { if ctor::f() != 1 { std::process::abort(); } }
        #[test] fn nothing2() {}
        """,
}
HARN = {
    "Cargo.toml": manifest(
        "harn",
        '\n[lib]\nharness = false\n'
        '\n[[test]]\nname = "own"\npath = "tests/own.rs"\nharness = false\n'
        '\n[[test]]\nname = "own3"\npath = "tests/own3.rs"\nharness = false\n'
        '\n[[bin]]\nname = "hb"\npath = "src/hb.rs"\nharness = false\n'
        '\n[[example]]\nname = "e"\npath = "examples/e.rs"\nharness = false\ntest = true\n'
        '\n[[bench]]\nname = "b"\npath = "benches/b.rs"\ntest = true\n'
        '\n[[bench]]\nname = "c"\npath = "benches/c.rs"\nharness = false\ntest = true\n',
    ),
    "src/lib.rs": f"{FLEX}\n#[cfg(test)] fn main() {{ assert_eq!(f(), 1); }}\n",
    "src/hb.rs": "fn main() { assert_eq!(harn::f(), 1); }\n",
    "examples/e.rs": "fn main() { assert_eq!(harn::f(), 1); }\n",
    "benches/b.rs": "#[test] fn bench_t() { assert_eq!(harn::f(), 1); }\n",
    "benches/c.rs": "fn main() { assert_eq!(harn::f(), 1); }\n",
    "tests/own.rs": "mod case { pub fn c1() { assert_eq!(harn::f(), 1); } }\nfn main() { case::c1(); }\n",
    "tests/own3.rs": 'fn c3() { assert_eq!(harn::f(), 1); }\nfn main() { let t: Vec<(&str, fn())> = vec![("c3", c3)]; for (_, f) in t { f(); } }\n',
}
OPTDEP = {"Cargo.toml": manifest("optdep"), "src/lib.rs": "pub fn g() {}\n"}
OPTF = {
    "Cargo.toml": manifest(
        "optf",
        '\n[features]\ndefault = ["opt"]\n\n[dependencies]\nopt = { package = "optdep", path = "../optdep", optional = true }\n'
        '\n[[test]]\nname = "rf"\npath = "tests/rf.rs"\nrequired-features = ["opt"]\n',
    ),
    "src/lib.rs": f"{FLEX}\n",
    "tests/rf.rs": "#[test] fn rft() { assert_eq!(optf::f(), 1); }\n",
}
NOM = {
    "Cargo.toml": manifest("nom"),
    "src/lib.rs": f"{FLEX}\n",
    "tests/nomain2.rs": '#![cfg_attr(test, no_main)]\n#[no_mangle] pub extern "C" fn main() -> i32 { 0 }\n#[test] fn nomain2t() { assert_eq!(nom::f(), 1); }\n',
    "tests/plain.rs": "#[test] fn plain_t() { assert_eq!(nom::f(), 1); }\n",
}
def own_name(**crates: dict[str, str]) -> dict[str, str]:
    """files_of, with the `f` and the `wrapper` of each crate renamed `f_<crate>`, `wrapper_<crate>`: a call is matched to a symbol by its name, so crates that each
    have an `f` would be candidates for one another's calls (ripple keeps no dependency graph between the packages of a workspace)."""
    return files_of(**{c: {rel: re.sub(r"\b(f|wrapper)\b", lambda m, c=c: f"{m[1]}_{c}", text) if rel.endswith(".rs") else text for rel, text in files.items()} for c, files in crates.items()})


REACH = {
    "Cargo.toml": '[workspace]\nmembers = ["pm", "wrap", "itm", "ste", "tbl", "locm", "ctor", "harn", "optf", "optdep", "nom"]\nresolver = "2"\n',
    **own_name(pm=PM, wrap=WRAP, itm=ITM, ste=STE, tbl=TBL, locm=LOCM, ctor=CTOR, harn=HARN, optdep=OPTDEP, optf=OPTF, nom=NOM),
}


@pytest.fixture(scope="module")
def reach(tmp_path_factory):
    repo = write(tmp_path_factory.mktemp("reach"), REACH)
    return repo, build_graph(repo, RUST)


def impact_of(graph, package: str) -> dict:
    return queries.impact(graph, f"{package}/src/lib:f_{package}", limit=1000)


def named(result: dict) -> dict[str, dict]:
    return {e["symbol"].split(":", 1)[-1]: e for e in result.get("tests_not_listed", [])}


def files_named(result: dict) -> set[str]:
    return {e["file"] for e in result.get("tests_not_listed", [])} | {t["file"] for t in result["tests"]}


@needs_rust_parser
@pytest.mark.parametrize(
    ("package", "expected", "via"),
    [
        ("wrap", {"tests::s_direct", "tests::s_via", "tests::miri_via", "tests::cfgattr_via"}, "tests::s_via"),
        ("itm", {"tests::plain_direct", "tests::plain_via"}, "tests::plain_via"),
    ],
)
def test_a_test_whose_calls_ripple_could_not_resolve_is_named_with_the_call_site(reach, package, expected, via):
    _, graph = reach
    result = impact_of(graph, package)
    got = named(result)
    assert set(got) == expected  # `unrelated` does not call anything of the repo, so it is not named
    for name, entry in got.items():
        assert "ripple could not resolve" in entry["reason"] and f"{package}/src/lib.rs:{entry['line']}" in entry["reason"], name
        assert entry["file"] == f"{package}/src/lib.rs"
    assert got[via]["distance"] == 2  # one hop past `wrapper`
    assert result["tests"] == []


@needs_rust_parser
def test_a_named_test_says_whether_it_has_an_id_check_runs_and_why_it_has_none(reach):
    _, graph = reach
    plain = named(impact_of(graph, "itm"))["tests::plain_via"]["reason"]
    assert "It has the id `itm/src/lib.rs::tests::plain_via`" in plain
    withheld = named(impact_of(graph, "wrap"))["tests::s_via"]["reason"]
    assert "It has no id" in withheld and "attribute macro" in withheld


@needs_rust_parser
@pytest.mark.parametrize(
    ("package", "file", "function"),
    [
        ("ste", "ste/tests/suite.rs", "gen"),  # a suite driven through a generic and through `dyn`
        ("tbl", "tbl/tests/table.rs", "case_a"),  # a table of function pointers
        ("locm", "locm/src/lib.rs", "inbody"),  # a call inside a macro of the file
        ("locm", "locm/src/lib.rs", "h"),  # a function handed to `map`
        ("ctor", "ctor/tests/ctor2.rs", "init"),  # an `.init_array` function
        ("ctor", "ctor/tests/a.rs", "a"),  # a static initialiser and `thread_local!`: the module of the file
        ("harn", "harn/tests/own3.rs", "c3"),  # a `harness = false` table
    ],
)
def test_a_function_of_a_test_binary_that_no_test_is_known_to_call_names_the_file_to_run(reach, package, file, function):
    _, graph = reach
    result = impact_of(graph, package)
    entries = [e for e in result.get("tests_not_listed", []) if e["file"] == file and graph.symbols[e["symbol"]].name == function]
    assert entries, (function, sorted(named(result)))
    assert f"check {file}" in entries[0]["reason"] or "which ripple could not resolve" in entries[0]["reason"]


@needs_rust_parser
def test_a_reached_helper_a_listed_test_calls_is_not_named_as_uncalled(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": manifest("h"),
            "src/lib.rs": f"""\
                {SYMBOL}
                #[cfg(test)] mod tests {{
                    use super::*;
                    fn helper() -> i32 {{ f() }}
                    fn orphan() -> i32 {{ f() }}
                    #[test] fn calls_helper() {{ assert_eq!(helper(), 1); }}
                }}
                """,
        }
    )
    result = queries.impact(build_graph(repo, RUST), "f")
    assert [t["node_id"] for t in result["tests"]] == ["src/lib.rs::tests::calls_helper"]
    assert sorted(named(result)) == ["tests::orphan"]  # `helper` is run by the test that calls it
    assert "no listed or withheld test is known to call it" in named(result)["tests::orphan"]["reason"]


NOISE = """\
pub struct S;
impl S { pub fn g(&self) -> i32 { 1 } }
pub fn f() -> i32 { 1 }
pub fn make() -> S { S }
mod other { pub fn h() {} }
#[cfg(test)] mod tests {
    use super::*;
    #[test] fn method_named_f() { let v = make(); v.f(); }
    #[test] fn method_named_g() { let v = make(); v.g(); }
    #[test] fn bare_g() { g(); }
    #[test] fn bare_h() { h(); }
    #[test] fn element_f() { let fs = [|| 1]; fs[0](); }
    #[test] fn unrelated() { let v = make(); v.other(); }
}
"""


@needs_rust_parser
@pytest.mark.parametrize(
    ("symbol", "expected"),
    [
        ("f", []),  # a method call is no call of a function, and the call of an element is no call of a repo function
        ("src/lib:S::g", ["tests::method_named_g"]),  # a method call may run a method; a bare `g()` never runs an associated function
        ("src/lib:other::h", ["tests::bare_h"]),  # a bare name may run a function
    ],
)
def test_an_unresolved_call_that_cannot_be_the_symbol_does_not_name_its_test(make_repo, symbol, expected):
    repo = make_repo({"Cargo.toml": manifest("x"), "src/lib.rs": NOISE})
    result = queries.impact(build_graph(repo, RUST), symbol)
    assert sorted(named(result)) == expected and result["tests"] == []


@needs_rust_parser
def test_a_call_with_the_symbols_name_in_a_test_nothing_reaches_is_named_when_nothing_calls_the_symbol_by_a_resolved_edge(make_repo):
    repo = make_repo({"Cargo.toml": manifest("x"), "src/lib.rs": NOISE})
    result = queries.impact(build_graph(repo, RUST), "src/lib:other::h")
    assert result["affected"] == 0 and "tests::bare_h" in named(result)


@needs_rust_parser
def test_more_tests_with_such_a_call_than_a_list_can_use_become_one_counted_line(make_repo):
    from ripple import rs_tests

    many = "".join(f"    #[test] #[serial] fn t{i}() {{ f(); }}\n" for i in range(rs_tests.CAP + 5))
    repo = make_repo({"Cargo.toml": manifest("x"), "src/lib.rs": f"{SYMBOL}\n#[cfg(test)] mod tests {{\n    use super::*;\n{many}}}\n"})
    result = queries.impact(build_graph(repo, RUST), "f")
    [entry] = result["tests_not_listed"]
    assert f"{rs_tests.CAP + 5} tests and functions of test binaries" in entry["symbol"] and "could not resolve" in entry["reason"]
    assert "`check` with no arguments" in entry["reason"]
    few = "".join(f"    #[test] #[serial] fn t{i}() {{ f(); }}\n" for i in range(3))
    repo2 = make_repo({"Cargo.toml": manifest("y"), "src/lib.rs": f"{SYMBOL}\n#[cfg(test)] mod tests {{\n    use super::*;\n{few}}}\n"})
    assert len(queries.impact(build_graph(repo2, RUST), "f")["tests_not_listed"]) == 3


@needs_rust_parser
def test_the_counted_line_is_shown_by_the_cli(make_repo):
    from ripple import rs_tests

    many = "".join(f"    #[test] #[serial] fn t{i}() {{ f(); }}\n" for i in range(rs_tests.CAP + 5))
    repo = make_repo({"Cargo.toml": manifest("x"), "src/lib.rs": f"{SYMBOL}\n#[cfg(test)] mod tests {{\n    use super::*;\n{many}}}\n"})
    printed = format_impact(queries.impact(build_graph(repo, RUST), "f"))
    assert "are not in the list above (1)" in printed and "could not resolve" in printed


# a test that takes the symbol as a value and calls it through the value reaches it, and nothing in the graph says so
@needs_rust_parser
@pytest.mark.xfail(strict=True, reason="KNOWN-WRONG: a function named as a value (`let p = f;`) is neither an edge nor an unresolved call, so no test that does it is named")
def test_a_test_that_calls_the_symbol_through_a_function_pointer_is_named(make_repo):
    repo = make_repo({"Cargo.toml": manifest("x"), "src/lib.rs": f"{SYMBOL}\n#[test] fn fnptr() {{ let p = f; assert_eq!(p(), 1); }}\n"})
    result = queries.impact(build_graph(repo, RUST), "f")
    assert "fnptr" in {t["symbol"].split(":", 1)[1] for t in result["tests"]} | set(named(result))


@needs_rust_parser
@pytest.mark.xfail(strict=True, reason="KNOWN-WRONG: a test in a file another file pulls in with `include!` is in no file ripple reads, so no symbol stands for it")
def test_a_test_in_an_included_file_is_named(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": manifest("x"),
            "src/lib.rs": f'{SYMBOL}\npub fn wrapper() -> i32 {{ f() }}\ninclude!("more.rs");\n',
            "src/more.rs": "#[test] fn in_more() { assert_eq!(crate::wrapper(), 1); }\n",
        }
    )
    result = queries.impact(build_graph(repo, RUST), "f")
    assert "in_more" in {t["symbol"].split(":", 1)[1] for t in result["tests"]} | set(named(result)) or "src/more.rs" in files_named(result)


# ---- the same shapes against cargo -------------------------------------------------------------------------------


def cargo_failures(repo: Path, package: str, broken: bool) -> tuple[int, list[str], list[str]]:
    """(exit code, the tests that FAILED, the targets that failed as programs: `--test own3`) of `cargo test -p PACKAGE`, with `f` broken or not."""
    import os

    env = {k: v for k, v in os.environ.items() if k != "BRK"}
    if broken:
        env["BRK"] = "1"
    out = subprocess.run(["cargo", "test", "-p", package, "--no-fail-fast", "--", "--test-threads=1"], cwd=repo, env=env, capture_output=True, text=True)
    failed = [m.group(1) for m in re.finditer(r"^test (\S+) \.\.\. FAILED", out.stdout, re.M)]
    programs = re.findall(r"error: test failed, to rerun pass `-p \S+ ([^`]+)`", out.stderr)
    return out.returncode, failed, programs


PROGRAM_FILE = {"--lib": "src/lib.rs", "--test own": "tests/own.rs", "--test own3": "tests/own3.rs", "--bin hb": "src/hb.rs", "--example e": "examples/e.rs", "--bench c": "benches/c.rs", "--bench b": "benches/b.rs"}


@needs_rust_parser
@needs_cargo
@pytest.mark.parametrize("package", ["wrap", "itm", "ste", "tbl", "locm", "ctor", "harn"])
def test_with_the_symbol_broken_nothing_cargo_fails_is_in_no_list(reach, cargo_env, package):
    repo, graph = reach
    code, failed, programs = cargo_failures(repo, package, broken=False)
    assert code == 0, package  # and with `f` as it is, everything passes
    code, failed, programs = cargo_failures(repo, package, broken=True)
    assert failed or programs, package  # not vacuous
    result = impact_of(graph, package)
    names = {graph.symbols[t["symbol"]].name for t in result["tests"]} | {graph.symbols[e["symbol"]].name for e in result.get("tests_not_listed", [])}
    files = files_named(result)
    missing = []
    for name in failed:
        last = name.split("::")[-1]
        hosts = {s.file for s in graph.symbols.values() if s.name == last and s.file.startswith(package + "/") and s.kind in ("function", "method")}
        if last not in names and not hosts & files:
            missing.append(name)
    if package == "harn":  # programs with no test names: the file of each is named
        assert set(programs) == set(PROGRAM_FILE), programs
        missing += [program for program in programs if f"harn/{PROGRAM_FILE[program]}" not in files]
    # a test a `macro_rules!` writes has no symbol (README says so): `gen_a` of `itm` is the one such test here
    assert [m for m in missing if m != "tests::gen_a"] == []


@needs_rust_parser
@needs_cargo
def test_the_ids_that_impact_lists_for_the_new_shapes_still_run_one_passing_test_and_fail_when_broken(reach, cargo_env, monkeypatch):
    repo, graph = reach
    ids = sorted(i for sid, i in graph.test_ids.items() if sid.split("/", 1)[0] in {"itm", "ste", "tbl", "locm", "optf"})
    assert ids  # not vacuous
    for ident in ids:
        monkeypatch.delenv("BRK", raising=False)
        ok = run_check(repo, tests=[ident], profile=RUST, timeout=300)
        assert ok["passed"] is True and ok["counts"]["passed"] == 1, (ident, ok["problems"])
    monkeypatch.setenv("BRK", "1")
    for ident in ("itm/src/lib.rs::tests::plain_via", "ste/tests/suite.rs::dynd"):
        broken = run_check(repo, tests=[ident], profile=RUST, timeout=300)
        assert broken["passed"] is False, ident


# ---- harness = false programs of every kind, and benches ------------------------------------------------------------


@needs_rust_parser
def test_the_main_of_every_program_run_without_libtest_is_named_with_what_check_does_with_it(reach):
    _, graph = reach
    mains = {sid.split(":", 1)[0] + ":" + sid.split(":", 1)[1]: why for sid, why in graph.tests_withheld.items() if sid.startswith("harn/") and sid.endswith(":main")}
    assert sorted(mains) == [
        "harn/benches/c:main", "harn/examples/e:main", "harn/src/hb:main", "harn/src/lib:main", "harn/tests/own3:main", "harn/tests/own:main",
    ]
    assert "Pass its file (harn/src/hb.rs) to `check`" in mains["harn/src/hb:main"]
    assert "Pass its file (harn/examples/e.rs) to `check`" in mains["harn/examples/e:main"]
    assert "a bench target" in mains["harn/benches/c:main"] and "`check` takes no id (and no file)" in mains["harn/benches/c:main"]


@needs_rust_parser
def test_a_bench_with_test_true_is_not_said_to_be_run_by_neither_and_one_without_it_is(reach, make_repo):
    _, graph = reach
    why = graph.tests_withheld["harn/benches/b:bench_t"]
    assert "test = true" in why and "a bare `check` runs them" in why and "compiled only into" not in why
    plain = build_graph(make_repo({"Cargo.toml": manifest("p"), "src/lib.rs": "pub fn f() {}\n", "benches/b.rs": "#[test] fn bt() { p::f(); }\n"}), RUST)
    assert "compiled only into a bench target" in plain.tests_withheld["benches/b:bt"]


@needs_rust_parser
@needs_cargo
def test_cargo_runs_what_the_harness_false_names_say_it_runs_and_check_takes_the_files_it_names(reach, cargo_env, monkeypatch):
    repo, _ = reach
    listed = subprocess.run(["cargo", "test", "-p", "harn", "--bench", "b", "--", "--list"], cwd=repo, capture_output=True, text=True)
    assert "bench_t: test" in listed.stdout  # cargo does run the tests of a bench with `test = true`
    monkeypatch.setenv("BRK", "1")
    for file in ("src/hb.rs", "examples/e.rs", "tests/own3.rs", "src/lib.rs"):
        result = run_check(repo, tests=[f"harn/{file}"], profile=RUST, timeout=300)
        assert result["passed"] is False and result["summary"].endswith("with its own harness)"), (file, result["summary"])
    for refused in ("harn/benches/c.rs", "harn/benches/b.rs::bench_t"):
        with pytest.raises(ValueError, match="bench"):
            run_check(repo, tests=[refused], profile=RUST, timeout=300)


# ---- an optional dependency `default` turns on is a feature that is on ---------------------------------------------------


@needs_rust_parser
def test_a_required_feature_that_is_an_optional_dependency_in_default_is_on_and_the_test_has_its_id(reach):
    _, graph = reach
    assert graph.test_ids["optf/tests/rf:rft"] == "optf/tests/rf.rs::rft"


@pytest.mark.parametrize(
    ("features", "on"),
    [
        ('default = ["opt"]\nx = []', {"default", "opt"}),
        ('default = ["opt/x"]\nx = []', {"default", "opt"}),
        ('default = ["opt?/x"]\nx = []', {"default"}),
        ('default = ["dep:opt"]\nx = []', {"default"}),
        ('default = ["x"]\nx = ["opt"]', {"default", "x", "opt"}),
        ("x = []", set()),
    ],
)
def test_the_features_a_plain_test_run_has_on(features, on):
    from ripple import rs_modules, rs_tests

    assert rs_tests.enabled_features(rs_modules._toml().loads(f"[features]\n{features}\n")) == on


@needs_rust_parser
@needs_cargo
def test_cargo_runs_the_test_that_requires_an_optional_dependency_default_turns_on(reach, cargo_env):
    repo, _ = reach
    assert "rft" in (cargo_list(repo, "optf", "--test", "rf") or set())
    result = run_check(repo, tests=["optf/tests/rf.rs::rft"], profile=RUST, timeout=300)
    assert result["passed"] is True and result["counts"]["passed"] == 1


# ---- `#![no_main]` ------------------------------------------------------------------------------------------------------


NO_MAIN_FILES = {
    "tests/a_plain.rs": "#![no_main]\n#[test] fn plain() {}\n",
    "tests/b_test.rs": "#![cfg_attr(test, no_main)]\n#[test] fn on_test() {}\n",
    "tests/c_not.rs": "#![cfg_attr(not(test), no_main)]\n#[test] fn off_in_test() {}\n",
    "tests/d_unix.rs": "#![cfg_attr(unix, no_main)]\n#[test] fn maybe() {}\n",
    "tests/e_none.rs": "#[test] fn none() {}\n",
}


@needs_rust_parser
def test_a_crate_root_with_no_main_in_a_test_build_has_no_ids_and_one_that_may_have_it_says_so(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": manifest("nm"),
            "src/lib.rs": f"{SYMBOL}\nmod inner {{ #![no_main] #[test] fn inner_t() {{ assert_eq!(super::f(), 1); }} }}\n",
            **NO_MAIN_FILES,
        }
    )
    graph = build_graph(repo, RUST)
    assert sorted(graph.test_ids.values()) == ["src/lib.rs::inner::inner_t", "tests/c_not.rs::off_in_test", "tests/e_none.rs::none"]
    assert "#![no_main]" in graph.tests_withheld["tests/a_plain:plain"] and "no libtest `main`" in graph.tests_withheld["tests/a_plain:plain"]
    assert "#![no_main]" in graph.tests_withheld["tests/b_test:on_test"]
    assert "cannot evaluate" in graph.tests_withheld["tests/d_unix:maybe"] and "no_main" in graph.tests_withheld["tests/d_unix:maybe"]


@needs_rust_parser
@needs_cargo
def test_cargo_lists_no_tests_for_a_crate_root_with_no_main_and_no_main_in_a_module_does_nothing(reach, cargo_env, make_repo):
    repo, _ = reach
    own = subprocess.run(["cargo", "test", "-p", "nom", "--test", "nomain2", "--", "--list"], cwd=repo, capture_output=True, text=True)
    assert own.returncode == 0 and ": test" not in own.stdout  # its own `main` ran: no list of tests, so `check` cannot name one
    plain = subprocess.run(["cargo", "test", "-p", "nom", "--test", "plain", "--", "--list"], cwd=repo, capture_output=True, text=True)
    assert "plain_t: test" in plain.stdout
    inner = make_repo({"Cargo.toml": manifest("nm"), "src/lib.rs": f"{SYMBOL}\nmod inner {{ #![no_main] #[test] fn inner_t() {{ assert_eq!(super::f(), 1); }} }}\n"})
    assert "inner::inner_t" in (cargo_list(inner, "nm") or set())


@needs_rust_parser
def test_the_nomain_target_is_withheld_in_the_graph_of_the_reach_workspace(reach):
    _, graph = reach
    assert "nom/tests/nomain2.rs::nomain2t" not in graph.test_ids.values()
    assert "#![no_main]" in graph.tests_withheld["nom/tests/nomain2:nomain2t"]
    assert graph.test_ids["nom/tests/plain:plain_t"] == "nom/tests/plain.rs::plain_t"


# ---- what the answer costs: nothing is read per test that is the same for every test -------------------------------------


@needs_rust_parser
def test_the_members_of_a_workspace_and_the_attributes_of_a_module_are_read_once_not_once_per_test(tmp_path, monkeypatch):
    from ripple import rs_modules, rs_tests

    calls = {"members": 0, "steps": 0, "workspace": 0}
    real = {"members": rs_modules._member_dirs, "steps": rs_tests._module_step, "workspace": rs_tests.workspace_reason}

    def counted(key):
        def inner(*args, **kwargs):
            calls[key] += 1
            return real[key](*args, **kwargs)

        return inner

    monkeypatch.setattr(rs_modules, "_member_dirs", counted("members"))
    monkeypatch.setattr(rs_tests, "_module_step", counted("steps"))
    monkeypatch.setattr(rs_tests, "workspace_reason", counted("workspace"))

    def build(tests: int) -> dict[str, int]:
        files = {"Cargo.toml": '[workspace]\nmembers = ["crates/*"]\nresolver = "2"\n'}
        for i in range(6):
            body = "".join(f"#[test] fn t{j}() {{ assert_eq!(f(), 1); }}\n" for j in range(tests))
            files[f"crates/c{i}/Cargo.toml"] = manifest(f"c{i}")
            files[f"crates/c{i}/src/lib.rs"] = f"pub fn f() -> i32 {{ 1 }}\n#[cfg(test)] mod tests {{\nuse super::*;\n{body}}}\n"
        repo = write(tmp_path / f"t{tests}", files)
        calls.update(members=0, steps=0, workspace=0)
        assert len(build_graph(repo, RUST).test_ids) == 6 * tests
        return dict(calls)

    none, few, many = build(0), build(1), build(25)
    assert few["steps"] == many["steps"] > 0  # 25 times the tests, the same reading of the modules
    assert few["workspace"] == many["workspace"] == 6  # once for each package
    assert few["members"] - none["members"] == many["members"] - none["members"] == 1  # and the glob is read once for the workspace


# ---- what the mutants the first round left standing say ----------------------------------------------------------------


@needs_rust_parser
def test_a_module_under_an_attribute_macro_withholds_its_tests(make_repo):
    repo = make_repo({"Cargo.toml": manifest("x"), "src/lib.rs": f"{SYMBOL}\n#[serial_mod] mod m {{ #[test] fn t() {{ assert_eq!(super::f(), 1); }} }}\n"})
    graph = build_graph(repo, RUST)
    assert graph.test_ids == {} and "an attribute macro may have rewritten" in graph.tests_withheld["src/lib:m::t"]


@needs_rust_parser
def test_a_module_under_a_cfg_attr_ripple_cannot_evaluate_whose_payload_matters_withholds_its_tests(make_repo):
    repo = make_repo({"Cargo.toml": manifest("x"), "src/lib.rs": f'{SYMBOL}\n#[cfg_attr(unix, path = "other.rs")] mod m {{ #[test] fn t() {{ assert_eq!(super::f(), 1); }} }}\n'})
    graph = build_graph(repo, RUST)
    assert graph.test_ids == {} and "a module around it has `#[cfg_attr(unix, path)]`" in graph.tests_withheld["src/lib:m::t"].replace("..", "")


@needs_rust_parser
def test_a_file_that_begins_with_an_inner_attribute_ripple_cannot_read_withholds_its_tests(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": manifest("x"),
            "src/lib.rs": f"{SYMBOL}\nmod m;\n",
            "src/m.rs": "#! /* c */ [cfg(not(test))]\n#[test] fn t() { assert_eq!(super::f(), 1); }\n",
        }
    )
    graph = build_graph(repo, RUST)
    assert graph.test_ids == {} and "begins with an inner attribute ripple cannot read" in graph.tests_withheld["src/m:t"]


@needs_rust_parser
def test_a_members_list_with_an_entry_ripple_cannot_read_withholds_the_tests_of_the_packages_below_it(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": '[workspace]\nmembers = ["a", "b/**"]\nresolver = "2"\n',
            "a/Cargo.toml": manifest("a"),
            "a/src/lib.rs": "#[test] fn a_t() {}\n",
            "z/Cargo.toml": manifest("z"),
            "z/src/lib.rs": "#[test] fn z_t() {}\n",
        }
    )
    graph = build_graph(repo, RUST)
    assert "has an entry ripple cannot read" in graph.tests_withheld["z/src/lib:z_t"]


@needs_rust_parser
def test_two_tables_for_one_target_make_the_file_a_target_twice_before_the_settings_are_asked(make_repo):
    """`target_reason`'s answer for a target whose table is not one (`table is None`) is behind this: two tables of one name are two crates
    of one file, which `TWICE` withholds first, so that branch is reached by no source (an equivalent mutant of it)."""
    repo = make_repo(
        {
            "Cargo.toml": manifest("x", '\n[[test]]\nname = "dup"\n\n[[test]]\nname = "dup"\nharness = false\n'),
            "src/lib.rs": "pub fn f() {}\n",
            "tests/dup.rs": "#[test] fn t() { x::f(); }\n",
        }
    )
    graph = build_graph(repo, RUST)
    assert graph.test_ids == {} and "declared 2 times" in graph.tests_withheld["tests/dup:t"]


@needs_rust_parser
def test_a_test_a_resolved_edge_reaches_is_listed_once_even_with_a_call_ripple_could_not_resolve(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": manifest("x"),
            "src/lib.rs": f"""\
                {SYMBOL}
                pub struct S;
                impl S {{ pub fn g(&self) -> i32 {{ f() }} }}
                pub fn make() -> S {{ S }}
                #[cfg(test)] mod tests {{
                    use super::*;
                    #[test] fn both() {{ f(); let v = make(); v.g(); }}
                }}
                """,
        }
    )
    result = queries.impact(build_graph(repo, RUST), "f")
    assert [t["node_id"] for t in result["tests"]] == ["src/lib.rs::tests::both"]
    assert "tests_not_listed" not in result


@needs_rust_parser
def test_a_function_a_named_test_may_call_by_its_name_is_not_named_again_as_uncalled(reach):
    _, graph = reach
    result = impact_of(graph, "ste")
    assert {graph.symbols[e["symbol"]].name for e in result["tests_not_listed"]} == {"dynd", "gen", "generic"}  # `test_one` and `test_two` are what `dynd` and `gen` call, and `generic` calls `gen`


@needs_rust_parser
def test_a_function_in_the_files_of_a_harness_false_program_that_nothing_calls_names_the_file_of_the_program(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": manifest("p", '\n[[example]]\nname = "e"\nharness = false\ntest = true\n'),
            "src/lib.rs": f"{SYMBOL}\n",
            "examples/e/main.rs": "mod helper;\nfn main() { let table: [fn(); 1] = [helper::run]; for case in table { case(); } }\n",
            "examples/e/helper.rs": "pub fn run() { assert_eq!(p::f(), 1); }\n",
        }
    )
    result = queries.impact(build_graph(repo, RUST), "f")
    [entry] = [e for e in result["tests_not_listed"] if e["file"] == "examples/e/helper.rs"]
    assert "a module of the program of `examples/e/main.rs`" in entry["reason"] and "harness = false" in entry["reason"]
    assert "run the program with `check examples/e/main.rs`" in entry["reason"]


@needs_rust_parser
def test_a_plain_function_beside_a_test_at_the_root_of_a_file_is_not_named_as_test_code(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": manifest("p"),
            "src/lib.rs": f"{SYMBOL}\npub fn g() -> i32 {{ f() }}\n#[test] fn at_root() {{ assert_eq!(2 + 2, 4); }}\n",
        }
    )
    result = queries.impact(build_graph(repo, RUST), "f")
    assert result["tests"] == [] and "tests_not_listed" not in result and [e["symbol"] for e in result["by_file"]["src/lib.rs"]] == ["src/lib:g"]


@needs_rust_parser
def test_a_test_in_a_bench_with_harness_false_is_not_compiled_as_a_test_and_says_so(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": manifest("p", '\n[[bench]]\nname = "c"\npath = "benches/c.rs"\nharness = false\ntest = true\n'),
            "src/lib.rs": f"{SYMBOL}\n",
            "benches/c.rs": "fn main() { assert_eq!(p::f(), 1); }\n#[test] fn never_compiled() { panic!(); }\n",
        }
    )
    graph = build_graph(repo, RUST)
    assert "`harness = false`" in graph.tests_withheld["benches/c:never_compiled"] and "no libtest" in graph.tests_withheld["benches/c:never_compiled"]
    assert "a bench target with `harness = false` and `test = true`" in graph.tests_withheld["benches/c:main"]


@needs_rust_parser
def test_a_module_file_declared_under_an_attribute_macro_withholds_its_tests(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": manifest("x"),
            "src/lib.rs": f"{SYMBOL}\n#[serial_mod]\nmod m;\n",
            "src/m.rs": "#[test] fn t() { assert_eq!(crate::f(), 1); }\n",
        }
    )
    graph = build_graph(repo, RUST)
    assert graph.test_ids == {} and "attribute macro" in graph.tests_withheld["src/m:t"]


@needs_rust_parser
def test_a_module_under_a_cfg_attr_that_adds_an_attribute_macro_in_a_test_build_withholds_its_tests(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": manifest("x"),
            "src/lib.rs": f"{SYMBOL}\n#[cfg_attr(test, serial_mod)]\nmod m {{ #[test] fn t() {{ assert_eq!(super::f(), 1); }} }}\n",
        }
    )
    graph = build_graph(repo, RUST)
    assert graph.test_ids == {} and "attribute macro" in graph.tests_withheld["src/lib:m::t"]


@needs_rust_parser
def test_the_main_of_a_program_the_test_run_skips_is_not_named(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": manifest(
                "x",
                '\n[[example]]\nname = "e2"\nharness = false\n'
                '\n[[bin]]\nname = "nb"\npath = "src/nb.rs"\nharness = false\ntest = false\n'
                '\n[[bench]]\nname = "b2"\npath = "benches/b2.rs"\nharness = false\n',
            ),
            "src/lib.rs": f"{SYMBOL}\n",
            "src/nb.rs": "fn main() { assert_eq!(x::f(), 1); }\n",
            "examples/e2.rs": "fn main() { assert_eq!(x::f(), 1); }\n",
            "benches/b2.rs": "fn main() { assert_eq!(x::f(), 1); }\n",
        }
    )
    graph = build_graph(repo, RUST)
    assert graph.tests_withheld == {} and graph.test_ids == {}


@needs_rust_parser
def test_a_module_under_an_attribute_macro_and_a_false_cfg_is_withheld_as_rewritten_not_as_not_compiled(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": manifest("x"),
            "src/lib.rs": f"{SYMBOL}\n#[serial_mod]\n#[cfg(not(test))]\nmod m {{ #[test] fn t() {{ assert_eq!(super::f(), 1); }} }}\n",
        }
    )
    graph = build_graph(repo, RUST)
    assert "an attribute macro may have rewritten" in graph.tests_withheld["src/lib:m::t"]  # the macro may drop the cfg: it is not known to be compiled out


@needs_rust_parser
def test_a_program_in_src_names_only_its_own_file_not_the_library_beside_it(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": manifest("p", '\n[[bin]]\nname = "hb"\npath = "src/hb.rs"\nharness = false\n'),
            "src/lib.rs": f"{SYMBOL}\npub fn g() -> i32 {{ f() }}\n",
            "src/hb.rs": "fn main() { let table: [fn() -> i32; 1] = [p::g]; for call in table { assert_eq!(call(), 1); } }\n",
        }
    )
    result = queries.impact(build_graph(repo, RUST), "f")
    assert "tests_not_listed" not in result  # `g` is reached and nothing is known to call it, but it is the library's: `hb` has its modules in `src` too


@needs_rust_parser
def test_a_function_of_a_bench_program_with_harness_false_says_to_run_every_test_since_check_takes_no_bench_file(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": manifest("p", '\n[[bench]]\nname = "c"\npath = "benches/c/main.rs"\nharness = false\ntest = true\n'),
            "src/lib.rs": f"{SYMBOL}\n",
            "benches/c/main.rs": "mod helper;\nfn main() { let table: [fn(); 1] = [helper::run]; for case in table { case(); } }\n",
            "benches/c/helper.rs": "pub fn run() { assert_eq!(p::f(), 1); }\n",
        }
    )
    result = queries.impact(build_graph(repo, RUST), "f")
    [entry] = [e for e in result["tests_not_listed"] if e["file"] == "benches/c/helper.rs"]
    assert "run every test (`check` with no arguments)" in entry["reason"] and "check benches/c/helper.rs" not in entry["reason"]


# ---- round 3: a test that reaches a function with a call ripple could not resolve ---------------------------------------
#
# `fn helper() { let v = mk(); v.wrapper(); }` and `#[test] fn t() { helper(); }`: the unresolved call is in a function that is no test,
# and the test reaches that function by edges. `impact` names the test, the helper and the call.

HL = {
    "Cargo.toml": manifest("hl"),
    "src/lib.rs": f"""\
        {FLEX.replace("f()", "f_hl()")}
        pub struct S;
        impl S {{
            pub fn wrapper_hl(&self) -> i32 {{ f_hl() }}
            pub fn via_hl(&self) {{ let v = mk_hl(); assert_eq!(v.wrapper_hl(), 1); }}
        }}
        pub fn mk_hl() -> S {{ S }}
        fn helper_hl() {{ let v = mk_hl(); assert_eq!(v.wrapper_hl(), 1); }}
        fn helper2_hl() {{ helper_hl(); }}
        fn outer_hl() {{ let v = mk_hl(); v.via_hl(); }}
        #[cfg(test)] mod tests {{
            use super::*;
            #[test] fn one_deep() {{ helper_hl(); }}
            #[test] fn two_deep() {{ helper2_hl(); }}
            #[test] fn by_name_of_helper() {{ outer_hl(); }}
            #[test] fn unrelated() {{ assert_eq!(2 + 2, 4); }}
        }}
        """,
}
HL2 = {
    "Cargo.toml": manifest("hl2", '\n[dependencies]\nhl = { path = "../hl" }\n'),
    "src/lib.rs": "pub fn across_hl2() { let v = hl::mk_hl(); assert_eq!(v.wrapper_hl(), 1); }\n",
}
HL3 = {
    "Cargo.toml": manifest("hl3", '\n[dependencies]\nhl2 = { path = "../hl2" }\n'),
    "src/lib.rs": "\n",
    "tests/across.rs": "#[test] fn across_t() { hl2::across_hl2(); }\n#[test] fn unrelated_three() { assert_eq!(2 + 2, 4); }\n",
}
HELPERS = {"Cargo.toml": '[workspace]\nmembers = ["hl", "hl2", "hl3"]\nresolver = "2"\n', **files_of(hl=HL, hl2=HL2, hl3=HL3)}


@pytest.fixture(scope="module")
def helpers(tmp_path_factory):
    repo = write(tmp_path_factory.mktemp("helpers"), HELPERS)
    return repo, build_graph(repo, RUST)


@needs_rust_parser
def test_a_test_that_reaches_a_function_with_an_unresolved_call_that_may_be_the_symbol_is_named_with_the_helper_and_the_call(helpers):
    _, graph = helpers
    result = queries.impact(graph, "hl/src/lib:f_hl", limit=1000)
    by_test = {graph.symbols[e["symbol"]].name: e for e in result["tests_not_listed"] if e["symbol"] in graph.symbols}  # the counted entry has no symbol
    assert {"one_deep", "two_deep", "across_t"} <= set(by_test)
    assert "unrelated" not in by_test and "unrelated_three" not in by_test
    one, two, across = by_test["one_deep"], by_test["two_deep"], by_test["across_t"]
    assert "`hl/src/lib:helper_hl`" in one["reason"] and "`v.wrapper_hl` at hl/src/lib.rs:" in one["reason"] and "1 call of the repo lead" in one["reason"]
    assert "2 calls of the repo lead" in two["reason"] and "`hl/src/lib:helper_hl`" in two["reason"]
    assert across["file"] == "hl2/src/lib.rs" and "`hl2/src/lib:across_hl2`" in across["reason"] and "It has the id `hl3/tests/across.rs::across_t`" in across["reason"]
    assert result["tests"] == []  # no edge proves any of them


@needs_rust_parser
def test_the_walk_is_one_round_and_the_name_of_a_possibly_reaching_function_joins_the_search_only_when_it_repeats(helpers, monkeypatch):
    """Repeating names the whole suite on rs-ripgrep (36 of 50 symbols, median 519 entries), so one round is what ships: `by_name_of_helper`
    reaches `via_hl`, which has the unresolved call, only through `outer_hl`, whose own call is of the name `via_hl`."""
    from ripple import rs_tests

    _, graph = helpers
    answer = queries.impact(graph, "hl/src/lib:f_hl", limit=1000)["tests_not_listed"]
    one_round = {graph.symbols[e["symbol"]].name for e in answer if e["symbol"] in graph.symbols}
    assert "by_name_of_helper" not in one_round and {"one_deep", "two_deep"} <= one_round  # not named, but counted in one entry (round 5)
    [counted] = [e for e in answer if e["symbol"] not in graph.symbols]
    assert "1 more test may reach the symbol through two or more calls" in counted["reason"] and "by_name_of_helper" in counted["reason"]
    monkeypatch.setattr(rs_tests, "REPEAT", True)
    repeated = {graph.symbols[e["symbol"]].name for e in queries.impact(graph, "hl/src/lib:f_hl", limit=1000)["tests_not_listed"]}
    assert "by_name_of_helper" in repeated  # repeating names it, and then there is nothing left to count


@needs_rust_parser
def test_the_walk_from_a_possibly_reaching_function_to_a_test_is_as_long_as_the_limit_says(make_repo, monkeypatch):
    from ripple import rs_tests

    chain = "".join(f"fn h{i}() {{ h{i - 1}(); }}\n" for i in range(1, 8))
    repo = make_repo(
        {
            "Cargo.toml": manifest("w"),
            "src/lib.rs": f"{SYMBOL}\npub struct S;\nimpl S {{ pub fn go(&self) {{ f(); }} }}\npub fn mk() -> S {{ S }}\nfn h0() {{ let v = mk(); v.go(); }}\n{chain}"
            "#[test] fn near() { h2(); }\n#[test] fn far() { h7(); }\n",
        }
    )
    graph = build_graph(repo, RUST)
    got = {graph.symbols[e["symbol"]].name for e in queries.impact(graph, "f", limit=1000)["tests_not_listed"]}
    assert "near" in got and "far" not in got  # h7 is 7 calls from h0
    monkeypatch.setattr(rs_tests, "WALK_DEPTH", 8)
    assert "far" in {graph.symbols[e["symbol"]].name for e in queries.impact(graph, "f", limit=1000)["tests_not_listed"]}


@needs_rust_parser
def test_a_function_with_an_unresolved_call_that_cannot_be_the_symbol_does_not_name_the_tests_that_reach_it(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": manifest("w"),
            "src/lib.rs": f"{SYMBOL}\npub struct S;\npub fn mk() -> S {{ S }}\nfn helper() {{ let v = mk(); v.f(); let fs = [|| 1]; fs[0](); }}\n#[test] fn t() {{ helper(); }}\n",
        }
    )
    result = queries.impact(build_graph(repo, RUST), "f")
    assert "tests_not_listed" not in result  # a method call against a function, and the call of an element's value


@needs_rust_parser
@needs_cargo
@pytest.mark.parametrize("package", ["hl", "hl3"])
def test_with_the_symbol_broken_the_tests_that_reach_it_through_a_helper_are_in_a_list(helpers, cargo_env, package):
    repo, graph = helpers
    assert cargo_failures(repo, package, broken=False)[0] == 0
    _, failed, _ = cargo_failures(repo, package, broken=True)
    assert {name.split("::")[-1] for name in failed} >= ({"one_deep", "two_deep", "by_name_of_helper"} if package == "hl" else {"across_t"})
    result = queries.impact(graph, "hl/src/lib:f_hl", limit=1000)
    names = {graph.symbols[e["symbol"]].name for e in result["tests_not_listed"] if e["symbol"] in graph.symbols} | {graph.symbols[t["symbol"]].name for t in result["tests"]}
    # `by_name_of_helper` reaches the symbol through `outer_hl`, whose own call is of the name `via_hl`, a possibly reaching function: one round does
    # not name it (repeating names the whole suite on rs-ripgrep), so the one counted entry holds it. It is the only failing test not named.
    unnamed = [n for n in failed if n.split("::")[-1] not in names]
    assert unnamed == (["tests::by_name_of_helper"] if package == "hl" else [])
    counted = [e["reason"] for e in result["tests_not_listed"] if e["symbol"] not in graph.symbols]
    assert (len(counted) == 1 and "by_name_of_helper" in counted[0]) if package == "hl" else True


@needs_rust_parser
def test_a_python_file_in_a_tests_directory_is_not_read_by_the_rust_rules(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": manifest("m"),
            "src/lib.rs": f"{SYMBOL}\npub struct S;\nimpl S {{ pub fn wrapper(&self) {{ f(); }} }}\n",
            "tests/test_py.py": "def test_x(obj):\n    obj.wrapper()\n",
        }
    )
    from ripple.cache import load_repo

    graph = load_repo(repo).graph
    assert any(s.file == "tests/test_py.py" for s in graph.symbols.values())  # the Python file is in the graph
    assert any(u.file == "tests/test_py.py" for u in graph.unresolved)
    result = queries.impact(graph, "src/lib:f")
    assert "tests_not_listed" not in result


def _old_unlisted(self, distance, targets):
    """`_Collections.unlisted` as it was before it asked the language of the targets (the languages of the reached callers only)."""
    by_language: dict = {}
    for sid, hops in distance.items():
        profile = queries._profile_of(self.graph.symbols[sid], self.profile)
        by_language.setdefault(profile.name, (profile, {}))[1][sid] = hops
    found: list = []
    for name, (profile, reached) in by_language.items():
        if name not in self.built:
            self.built[name] = profile.test_collection(self.graph)
        method = getattr(self.built[name], "unlisted", None)
        if method is not None:
            found += method(reached, targets)
    return found


LANGUAGE_REPOS = {
    "PYTHON": (
        {"lib.py": "def add(a, b):\n    return a + b\n\ndef twice(n):\n    return add(n, n)\n", "test_lib.py": "from lib import add, twice\n\ndef test_add():\n    assert add(1, 2) == 3\n\ndef test_twice():\n    assert twice(2) == 4\n"},
        (),
    ),
    "GO": (
        {
            "go.mod": "module example.com/m\n\ngo 1.21\n",
            "m.go": "package m\n\nfunc Add(a, b int) int { return a + b }\n\nfunc Twice(n int) int { return Add(n, n) }\n\nfunc init() { Add(0, 0) }\n",
            "m_test.go": 'package m\n\nimport "testing"\n\nfunc TestAdd(t *testing.T) { Add(1, 2) }\n\nfunc TestMain(m *testing.M) { Twice(1) }\n',
        },
        ("go_parser",),
    ),
    "TYPESCRIPT": (
        {"src/util.ts": "export function add(a: number, b: number) { return a + b }\n", "src/use.ts": "import { add } from './util'\nexport function twice(n: number) { return add(n, n) }\n"},
        ("tree_sitter_typescript",),
    ),
    "JAVA": (
        {"src/main/java/m/Cart.java": "package m;\npublic class Cart { public int add(int a, int b) { return a + b; } public int twice(int n) { return add(n, n); } }\n"},
        ("tree_sitter_java",),
    ),
}


@pytest.mark.parametrize("language", sorted(LANGUAGE_REPOS))
def test_asking_the_language_of_the_symbol_too_changes_no_answer_of_python_go_typescript_or_java(make_repo, monkeypatch, language):
    from ripple import profile as profiles

    files, parsers = LANGUAGE_REPOS[language]
    for module in parsers:
        pytest.importorskip("tree_sitter_go" if module == "go_parser" else module)
    graph = build_graph(make_repo(files), getattr(profiles, language))
    symbols = sorted(sid for sid, s in graph.symbols.items() if s.kind != "module")
    assert symbols
    new = {sid: queries.impact(graph, sid, limit=1000) for sid in symbols}
    monkeypatch.setattr(queries._Collections, "unlisted", _old_unlisted)
    old = {sid: queries.impact(graph, sid, limit=1000) for sid in symbols}
    assert new == old
    assert any(r["affected"] for r in new.values())  # not vacuous: some symbol has callers, and some has none
    assert any(not r["affected"] for r in new.values())


@needs_rust_parser
def test_a_test_a_reached_function_leads_to_is_not_named_again_through_a_helper_that_function_calls(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": manifest("w"),
            "src/lib.rs": f"""\
                {SYMBOL}
                pub struct S;
                impl S {{ pub fn go(&self) {{ f(); }} }}
                pub fn mk() -> S {{ S }}
                fn h() {{ let v = mk(); v.go(); }}
                fn g() {{ f(); h(); }}
                #[test] fn t() {{ g(); }}
                """,
        }
    )
    result = queries.impact(build_graph(repo, RUST), "f")
    assert [t["node_id"] for t in result["tests"]] == ["src/lib.rs::t"]
    assert "tests_not_listed" not in result  # `t` is listed: reaching `h` as well names it nowhere again


@needs_rust_parser
def test_a_test_with_a_call_of_its_own_ripple_could_not_resolve_is_named_at_that_call_not_at_a_helper_it_also_reaches(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": manifest("w"),
            "src/lib.rs": f"""\
                {SYMBOL}
                pub struct S;
                impl S {{ pub fn go(&self) {{ f(); }} }}
                pub fn mk() -> S {{ S }}
                fn h() {{ let v = mk(); v.go(); }}
                #[test] fn t() {{ let v = mk(); v.go(); h(); }}
                """,
        }
    )
    [entry] = queries.impact(build_graph(repo, RUST), "f")["tests_not_listed"]
    assert entry["reason"].startswith("calls `v.go`")


# ---- round 4: the second review ------------------------------------------------------------------------------------
#
# What a call may be left out for, the one list of limits, and the commands `impact` prints. Each case below failed on the branch before this section
# (b29633d), measured with `f` broken: the test cargo fails is in a list now, or its limit is said.

RULE_LET = {
    "Cargo.toml": manifest("rl"),
    "src/lib.rs": f"""\
        {SYMBOL}
        pub fn load() -> i32 {{ f() }}
        pub fn w() -> i32 {{ f() }}
        #[cfg(test)] mod tests {{
            use super::*;
            #[test] fn t_same() {{ let load = load(); assert_eq!(load, 1); }}
            #[test] fn t_inner() {{ assert_eq!(w(), 1); {{ let w = 5; assert_eq!(w, 5); }} }}
            #[test] fn t_closure() {{ let g = || 1; assert_eq!(g(), 1); }}
        }}
        """,
    "tests/direct.rs": "use rl::f;\n#[test] fn t_letf() { let f = f(); assert_eq!(f, 1); }\n",
}


@needs_rust_parser
def test_a_call_of_a_name_the_function_also_binds_is_named_because_the_binding_may_not_be_in_effect_at_the_call(make_repo):
    """`let x = x();` calls the function x: the `let` takes effect after its own initializer. The graph holds no order of bindings, so a call of a name
    some `let` binds is looked up like any other (cargo: t_same, t_inner and t_letf all fail with `f` broken). A closure no repo name is called is not named."""
    result = queries.impact(build_graph(make_repo(RULE_LET), RUST), "f", limit=1000)
    got = named(result)
    assert {"tests::t_same", "tests::t_inner", "t_letf"} <= set(got), sorted(got)
    assert "tests::t_closure" not in got  # `g` is the name of no function that reaches the symbol
    assert "ripple does not know whether that binding is in effect at the call" in got["tests::t_same"]["reason"]


RULE_SPELLINGS = {
    "Cargo.toml": manifest("rs"),
    "src/lib.rs": f"""\
        {SYMBOL}
        pub struct Q;
        impl Q {{ pub fn r#type(&self) -> i32 {{ f() }} }}
        pub fn w32() -> i32 {{ f() }}
        #[cfg(test)] mod tests {{
            use super::*;
            #[test] fn t_rawm() {{ let q = Q; assert_eq!(q.r#type(), 1); }}
            #[test] fn t_paren() {{ assert_eq!((w32)(), 1); }}
            #[test] fn t_deref() {{ let p = &|| 1; assert_eq!((*p)(), 1); }}
            #[test] fn t_field() {{ let t = (|| 1,); assert_eq!((t.0)(), 1); }}
        }}
        """,
}


@needs_rust_parser
def test_a_raw_method_name_and_a_parenthesised_path_are_calls_of_that_name_and_the_value_of_an_expression_is_not(make_repo):
    got = named(queries.impact(build_graph(make_repo(RULE_SPELLINGS), RUST), "src/lib:w32", limit=1000))
    assert "tests::t_paren" in got, sorted(got)
    assert "tests::t_deref" not in got and "tests::t_field" not in got  # `(*p)` and `(t.0)` are values of expressions, not paths
    got = named(queries.impact(build_graph(make_repo(RULE_SPELLINGS), RUST), "src/lib:Q::type", limit=1000))
    assert "tests::t_rawm" in got, sorted(got)  # `q.r#type()` runs the method `type`: the compiler drops the `r#`


WALK = {
    "Cargo.toml": manifest("wk"),
    "src/lib.rs": f"""\
        {SYMBOL}
        pub fn c1() -> i32 {{ f() }}
        pub fn c2() -> i32 {{ c1() }}
        pub fn c3() -> i32 {{ c2() }}
        pub fn c4() -> i32 {{ c3() }}
        pub struct Z;
        impl Z {{ pub fn far(&self) -> i32 {{ c4() }} pub fn near(&self) -> i32 {{ f() }} }}
        pub fn helper_near(v: &[Z], on: bool) -> i32 {{ if on {{ v.iter().map(|z| z.near()).sum() }} else {{ 1 }} }}
        pub fn helper_far(v: &[Z]) -> i32 {{ v.iter().map(|z| z.far()).sum() }}
        pub fn m1(v: &[Z]) -> i32 {{ helper_far(v) }}
        pub fn n1(v: &[Z]) -> i32 {{ helper_near(v, false) }}
        pub fn n2(v: &[Z]) -> i32 {{ n1(v) }}
        pub fn n3(v: &[Z]) -> i32 {{ n2(v) }}
        pub fn n4(v: &[Z]) -> i32 {{ n3(v) }}
        pub fn n5(v: &[Z]) -> i32 {{ n4(v) * m1(v) }}
        #[cfg(test)] mod tests {{
            use super::*;
            #[test] fn t_both() {{ assert_eq!(n5(&[Z]), 1) }}
            #[test] fn t_far() {{ assert_eq!(m1(&[Z]), 1) }}
        }}
        """,
}


@needs_rust_parser
def test_a_test_beyond_the_walk_of_one_helper_but_within_it_of_another_is_named_by_the_route_that_reaches_it(make_repo):
    """`t_both` is 6 calls from `helper_near` (n5, n4, n3, n2, n1, helper_near) and 3 from `helper_far` (n5, m1, helper_far). `helper_near` is nearer to the
    symbol, so its route reaches n5 first, with its 5 calls used up: the walk must visit n5 again by the route with fewer calls (`t_both` fails in cargo)."""
    result = queries.impact(build_graph(make_repo(WALK), RUST), "f", limit=1000)
    got = named(result)
    assert {"tests::t_both", "tests::t_far"} <= set(got), sorted(got)
    assert "3 calls of the repo lead from it to `src/lib:helper_far`" in got["tests::t_both"]["reason"]


@needs_rust_parser
def test_the_counted_line_says_how_many_of_its_tests_have_no_id_and_that_a_bare_check_does_not_run_some_of_those(make_repo):
    from ripple import rs_tests

    plain = "".join(f"    #[test] fn u{i}() {{ m!(f()); }}\n" for i in range(rs_tests.CAP))
    ignored = "    #[test] #[ignore] fn iu0() { m!(f()); }\n    #[test] #[ignore] fn iu1() { m!(f()); }\n"
    macro = "    macro_rules! m { ($e:expr) => { $e } }\n"
    repo = make_repo({"Cargo.toml": manifest("x"), "src/lib.rs": f"{SYMBOL}\n#[cfg(test)] mod tests {{\n    use super::*;\n{macro}{plain}{ignored}}}\n"})
    result = queries.impact(build_graph(repo, RUST), "f", limit=1000)
    [entry] = result["tests_not_listed"]
    assert f"{rs_tests.CAP + 2} tests and functions of test binaries" in entry["symbol"]
    assert "2 of them have no id, and a bare `check` does not run some of those" in entry["reason"]
    assert "`#[ignore]`d" in entry["reason"]
    repo2 = make_repo({"Cargo.toml": manifest("y"), "src/lib.rs": f"{SYMBOL}\n#[cfg(test)] mod tests {{\n    use super::*;\n{macro}{plain}    #[test] fn one_more() {{ m!(f()); }}\n}}\n"})
    [entry2] = queries.impact(build_graph(repo2, RUST), "f", limit=1000)["tests_not_listed"]
    assert "have no id" not in entry2["reason"]  # every one of them has an id: a bare `check` runs all


COMMON = {
    "Cargo.toml": manifest("cm"),
    "src/lib.rs": f"{FLEX}\n",
    "tests/common/mod.rs": "pub fn chk() { assert_eq!(cm::f(), 1); }\n",
    "tests/z.rs": "mod common;\n#[test] fn t_common() { let c = [common::chk as fn()]; for f in c { f() } }\n",
}


@needs_rust_parser
def test_a_file_below_tests_that_holds_no_test_with_an_id_is_not_told_to_run_by_itself_but_every_test_is(make_repo):
    """`check tests/common/mod.rs` fails: "no test is listed below the module common". It is a module the test files declare with `mod common;`."""
    result = queries.impact(build_graph(make_repo(COMMON), RUST), "f", limit=1000)
    [entry] = [e for e in result["tests_not_listed"] if e["file"] == "tests/common/mod.rs"]
    assert "run every test (`check` with no arguments)" in entry["reason"]
    assert "check tests/common/mod.rs" not in entry["reason"]
    assert "holds test code and no test with an id" in entry["reason"]


HARNESS_DIR = {
    "Cargo.toml": manifest("hd", '\n[[test]]\nname = "own"\npath = "tests/own.rs"\nharness = false\n'),
    "src/lib.rs": f"{FLEX}\n",
    "tests/own.rs": "mod shared;\nfn main() { let table: [fn(); 1] = [shared::helper]; for case in table { case(); } }\n",
    "tests/shared/mod.rs": "pub fn helper() { assert_eq!(hd::f(), 1); }\n",
}


@needs_rust_parser
def test_a_file_that_may_be_a_module_of_a_harness_false_program_is_told_to_run_the_program_and_with_two_programs_every_test(make_repo):
    one = queries.impact(build_graph(make_repo(HARNESS_DIR), RUST), "f", limit=1000)
    [entry] = [e for e in one["tests_not_listed"] if e["file"] == "tests/shared/mod.rs"]
    assert "run the program with `check tests/own.rs`" in entry["reason"] and "check tests/shared/mod.rs" not in entry["reason"]
    two = {**HARNESS_DIR, "Cargo.toml": manifest("hd", '\n[[test]]\nname = "own"\npath = "tests/own.rs"\nharness = false\n[[test]]\nname = "own2"\npath = "tests/own2.rs"\nharness = false\n'), "tests/own2.rs": "fn main() {}\n"}
    result = queries.impact(build_graph(make_repo(two), RUST), "f", limit=1000)
    [entry] = [e for e in result["tests_not_listed"] if e["file"] == "tests/shared/mod.rs"]
    assert "run every test (`check` with no arguments)" in entry["reason"] and "check tests/own" not in entry["reason"].split("run every test")[-1]


UNRESOLVED_HELD = {
    "Cargo.toml": manifest("uh"),
    "src/lib.rs": f"{SYMBOL}\n",
    "tests/common/mod.rs": "pub struct Fx;\nimpl Fx { pub fn new() -> Fx { chk(); Fx } pub fn m(&self) { chk() } }\npub fn chk() { assert_eq!(uh::f(), 1); }\n",
    "tests/a.rs": "mod common;\n#[test] fn ta2() { let x = common::Fx::new(); x.m(); }\n",
}


@needs_rust_parser
def test_a_function_a_listed_test_may_call_through_a_call_ripple_could_not_resolve_is_not_said_to_be_uncalled(make_repo):
    """`ta2` is listed (it reaches `chk` through `Fx::new`) and holds the call `x.m`, which ripple cannot resolve: it may be `Fx::m`, so no entry may say that
    no listed test holds a call of that name."""
    result = queries.impact(build_graph(make_repo(UNRESOLVED_HELD), RUST), "f", limit=1000)
    assert [t["node_id"] for t in result["tests"]] == ["tests/a.rs::ta2"]
    said = [e for e in result.get("tests_not_listed", []) if "hold a call of its name" in e["reason"]]
    assert [e["symbol"] for e in said] == [], said


# ---- the limits, once ------------------------------------------------------------------------------------------------

LIMIT_KEYS = (
    "doc tests", "macro_rules!", "include!", "used as a value", "imported from another file", "implicit calls", "starts the crate's binary",
    "past one round", "renamed imports",
)


def test_the_limits_of_what_impact_names_for_rust_are_one_list_of_nine_that_the_readme_and_the_server_each_say_whole(tmp_path):
    import sys

    from conftest import FIXTURES
    from stdio_client import StdioClient

    from ripple import rs_tests, server

    assert len(rs_tests.LIMITS) == len(LIMIT_KEYS) == 9
    for key in LIMIT_KEYS:
        assert sum(key in item for item in rs_tests.LIMITS) == 1, key
    sentence = rs_tests.RUST_LIMITS
    assert all(item in sentence for item in rs_tests.LIMITS) and "depth asked" in sentence and sentence.startswith("A Rust test") and sentence.endswith("depth asked.") and "\n" not in sentence  # one sentence
    assert sentence in server.INSTRUCTIONS
    client = StdioClient([sys.executable, "-m", "ripple", "serve", "--repo", str(FIXTURES / "shop")], env={"RIPPLE_CACHE_DIR": str(tmp_path)})
    try:
        client.initialize()
        tools = {t["name"]: t for t in client.request("tools/list")["result"]["tools"]}
    finally:
        assert client.close() == 0
    assert sentence in tools["impact"]["description"]
    readme = (Path(__file__).resolve().parent.parent / "README.md").read_text()
    section = readme[readme.index("**Rust tests in `impact`.**") : readme.index("**`check` for Rust**")]
    for key in LIMIT_KEYS:
        assert key in section, key


@needs_rust_parser
def test_the_cli_prints_the_list_of_limits_after_a_rust_answer_and_after_no_other(make_repo):
    from ripple import rs_tests
    from ripple.profile import PYTHON

    repo = make_repo({"Cargo.toml": manifest("x"), "src/lib.rs": f"{SYMBOL}\n#[test] fn t() {{ assert_eq!(f(), 1); }}\n"})
    assert rs_tests.RUST_LIMITS in format_impact(queries.impact(build_graph(repo, RUST), "f"))
    python = make_repo({"a.py": "def f():\n    return 1\n\n\ndef test_f():\n    assert f() == 1\n"})
    assert rs_tests.RUST_LIMITS not in format_impact(queries.impact(build_graph(python, PYTHON), "f"))


# What stays unnamed is asserted as unnamed only by a strict xfail: the day one of these is fixed, the mark must go (and the list above with it).
LIMIT_CASES = {
    "macro_body": (
        {"Cargo.toml": manifest("x"), "src/lib.rs": f"{SYMBOL}\npub fn w2() -> i32 {{ f() }}\n#[cfg(test)] mod tests {{ use super::*;\n macro_rules! check {{ () => {{ assert_eq!(w2(), 1) }} }}\n #[test] fn t_mdef() {{ check!() }}\n}}\n"},
        "t_mdef",
    ),
    "renamed_import": (
        {"Cargo.toml": manifest("x"), "src/lib.rs": f"{SYMBOL}\npub fn w1() -> i32 {{ f() }}\n#[cfg(test)] mod tests {{ use super::w1 as zed;\n #[test] #[serial] fn t_ren() {{ assert_eq!(zed(), 1) }}\n}}\n"},
        "t_ren",
    ),
    "implicit_drop": (
        {"Cargo.toml": manifest("x"), "src/lib.rs": f"{SYMBOL}\npub struct D;\nimpl Drop for D {{ fn drop(&mut self) {{ f(); }} }}\n#[cfg(test)] mod tests {{ use super::*;\n #[test] fn t_drop() {{ let _d = D; }}\n}}\n"},
        "t_drop",
    ),
    "binary": (
        {"Cargo.toml": manifest("x"), "src/lib.rs": f"{SYMBOL}\n", "src/main.rs": "fn main() { std::process::exit(x::f() - 1) }\n", "tests/cli.rs": 'use std::process::Command;\n#[test] fn t_proc() { assert!(Command::new(env!("CARGO_BIN_EXE_x")).status().unwrap().success()) }\n'},
        "t_proc",
    ),
}


@needs_rust_parser
@pytest.mark.parametrize("case", [pytest.param(name, marks=pytest.mark.xfail(strict=True, reason=f"KNOWN-WRONG: {name} is a stated limit (README, Rust tests in impact)")) for name in LIMIT_CASES])
def test_a_test_that_reaches_the_symbol_through_a_stated_limit_is_named_anyway(make_repo, case):
    files, test = LIMIT_CASES[case]
    result = queries.impact(build_graph(make_repo(files), RUST), "f", limit=1000)
    names = {t["symbol"].split(":", 1)[1].split("::")[-1] for t in result["tests"]} | {e["symbol"].split(":", 1)[1].split("::")[-1] for e in result.get("tests_not_listed", [])}
    assert test in names


@needs_rust_parser
@pytest.mark.xfail(strict=True, reason="KNOWN-WRONG: a main a `harness = false` target imports from another file (`use im::main;`) is no function in the target's root, so no program is named")
def test_the_program_of_a_harness_false_target_whose_main_is_imported_is_named(make_repo):
    repo = make_repo(
        {
            "Cargo.toml": manifest("x", '\n[[test]]\nname = "top"\npath = "top.rs"\nharness = false\n'),
            "src/lib.rs": f"{SYMBOL}\npub fn w() -> i32 {{ f() }}\n",
            "top.rs": '#[path = "top_impl.rs"] mod im;\nuse im::main;\n',
            "top_impl.rs": "pub fn main() { assert_eq!(x::w(), 1) }\n",
        }
    )
    assert "top.rs" in files_named(queries.impact(build_graph(repo, RUST), "f", limit=1000))


# ---- the commands impact prints, run on intact code ----------------------------------------------------------------

PRINTED = {"Cargo.toml": '[workspace]\nmembers = ["cm", "hd"]\nresolver = "2"\n', **own_name(cm=COMMON, hd=HARNESS_DIR)}


def commands_in(reason: str) -> list[str]:
    found = [m[1] for m in re.finditer(r"`check ([^`\s][^`]*)`", reason)] + [m[1] for m in re.finditer(r"Pass its file \(([^)]+)\) to `check`", reason)]
    return found + ([""] if "`check` with no arguments" in reason else [])


@needs_rust_parser
@needs_cargo
def test_every_command_impact_prints_for_the_shapes_of_the_second_review_passes_on_intact_code_and_fails_when_the_symbol_is_broken(cargo_env, make_repo, monkeypatch):
    repo = make_repo(PRINTED)
    graph = build_graph(repo, RUST)
    seen = []
    for symbol in ("cm/src/lib:f_cm", "hd/src/lib:f_hd"):
        for entry in queries.impact(graph, symbol, limit=1000).get("tests_not_listed", []):
            seen += [(c, entry["symbol"]) for c in commands_in(entry["reason"])]
    assert len(seen) >= 2, seen  # not vacuous: the shared module and the program each print one
    for command, who in seen:
        monkeypatch.delenv("BRK", raising=False)
        ok = run_check(repo, tests=[command] if command else [], profile=RUST, timeout=300)
        assert ok["passed"] is True and not ok["problems"], (command, who, ok["problems"])
        monkeypatch.setenv("BRK", "1")
        broken = run_check(repo, tests=[command] if command else [], profile=RUST, timeout=300)
        assert broken["passed"] is False, (command, who)  # the command does run what reaches the symbol


# ---- round 5: what the first round does not name is counted --------------------------------------------------------
#
# A test that reaches the symbol through two or more calls ripple could not resolve (`a.go()` calling `self.svc.process()`; a default method of a
# trait calling `self.base()`) was in no list. The repeating search finds it and names the whole suite on rs-ripgrep, so it is counted in one entry.

TWO_CALLS = {
    "Cargo.toml": manifest("tc"),
    "src/lib.rs": f"""\
        {FLEX}
        pub struct Svc {{ pub n: i32 }}
        impl Svc {{
            pub fn make() -> Svc {{ Svc {{ n: 0 }} }}
            fn step(&self) -> i32 {{ f() }}
            pub fn process(&self) -> i32 {{ self.step() }}
        }}
        pub struct App {{ pub svc: Svc }}
        impl App {{ pub fn go(&self) -> i32 {{ self.svc.process() }} }}
        #[cfg(test)] mod tests {{
            use super::*;
            #[test] fn t_two() {{ let s = Svc::make(); assert_eq!(s.process(), 1) }}
            #[test] fn t_field() {{ let a = App {{ svc: Svc::make() }}; assert_eq!(a.go(), 1) }}
            #[test] #[ignore] fn t_field_ignored() {{ let a = App {{ svc: Svc::make() }}; assert_eq!(a.go(), 1) }}
        }}
        """,
}
DEFAULT_METHOD = {
    "Cargo.toml": manifest("dm"),
    "src/lib.rs": f"""\
        {FLEX}
        pub fn total() -> i32 {{ f() }}
        pub struct W {{ pub n: i32 }}
        pub trait Run {{ fn base(&self) -> i32; fn run(&self) -> i32 {{ self.base() }} }}
        impl Run for W {{ fn base(&self) -> i32 {{ total() }} }}
        #[cfg(test)] mod tests {{
            use super::*;
            #[test] fn t_trait() {{ let w = W {{ n: 0 }}; assert_eq!(w.run(), 1) }}
            #[test] fn t_dyn() {{ let b: Box<dyn Run> = Box::new(W {{ n: 0 }}); assert_eq!(b.run(), 1) }}
            #[test] fn t_plain() {{ assert_eq!(total(), 1) }}
        }}
        """,
    "tests/it.rs": "use dm::{Run, W};\n#[test] fn it_generic() { fn go<T: Run>(t: T) -> i32 { t.run() } assert_eq!(go(W { n: 0 }), 1) }\n",
}


def counted(result: dict) -> list[dict]:
    return [e for e in result.get("tests_not_listed", []) if "more test" in e["symbol"] or "tests and functions" in e["symbol"]]


@needs_rust_parser
def test_a_test_that_reaches_the_symbol_through_a_field_and_two_unresolved_calls_is_counted_in_one_entry(make_repo):
    result = queries.impact(build_graph(make_repo(TWO_CALLS), RUST), "f", limit=1000)
    [entry] = counted(result)
    assert entry["symbol"] == "(2 more tests)"
    assert "2 more tests may reach the symbol through two or more calls ripple could not resolve (the first is src/lib:tests::t_field, through the call `a.go` at src/lib.rs:" in entry["reason"]
    assert "run every test (`check` with no arguments)" in entry["reason"]
    assert "1 of them have no id, and a bare `check` does not run some of those" in entry["reason"]  # t_field_ignored is `#[ignore]`d
    assert "tests::t_two" in named(result)  # what the first round names stays an entry of its own


@needs_rust_parser
def test_tests_that_reach_the_symbol_through_a_default_method_a_dyn_and_a_generic_are_counted_in_one_entry(make_repo):
    result = queries.impact(build_graph(make_repo(DEFAULT_METHOD), RUST), "f", limit=1000)
    [entry] = counted(result)
    assert entry["symbol"] == "(3 more tests)" and "have no id" not in entry["reason"]
    assert "3 more tests may reach the symbol" in entry["reason"]


@needs_rust_parser
def test_where_the_repeating_search_finds_nothing_more_the_answer_has_no_counted_entry(make_repo):
    quiet = {**TWO_CALLS, "src/lib.rs": TWO_CALLS["src/lib.rs"].replace("pub fn go(&self) -> i32 { self.svc.process() }", "pub fn go(&self) -> i32 { 1 }")}
    result = queries.impact(build_graph(make_repo(quiet), RUST), "f", limit=1000)
    assert counted(result) == [] and "tests::t_two" in named(result)
    assert counted(queries.impact(build_graph(make_repo(RULE_LET), RUST), "f", limit=1000)) == []
    assert counted(queries.impact(build_graph(make_repo(WALK), RUST), "f", limit=1000)) == []


@needs_rust_parser
def test_the_counted_entry_is_folded_into_the_line_of_forty_where_that_is_there(make_repo):
    from ripple import rs_tests

    plain = "".join(f"    #[test] fn u{i}() {{ m!(f()); }}\n" for i in range(rs_tests.CAP + 1))
    macro = "    macro_rules! m { ($e:expr) => { $e } }\n"
    body = TWO_CALLS["src/lib.rs"].split("#[cfg(test)]")[0]
    later = "    #[test] fn t_field() { let a = App { svc: Svc::make() }; assert_eq!(a.go(), 1) }\n    #[test] #[ignore] fn t_field_ignored() { let a = App { svc: Svc::make() }; assert_eq!(a.go(), 1) }\n"
    repo = make_repo({"Cargo.toml": manifest("x"), "src/lib.rs": f"{body}#[cfg(test)] mod tests {{\n    use super::*;\n{macro}{plain}{later}}}\n"})
    result = queries.impact(build_graph(repo, RUST), "f", limit=1000)
    [entry] = result["tests_not_listed"]  # one line, not two
    assert f"({rs_tests.CAP + 3} tests and functions of test binaries)" == entry["symbol"]
    assert "2 of them reach it only through two or more calls ripple could not resolve (the first is src/lib:tests::t_field" in entry["reason"]
    assert "1 of them have no id" in entry["reason"]


@needs_rust_parser
@needs_cargo
@pytest.mark.parametrize(("files", "package"), [(TWO_CALLS, "tc"), (DEFAULT_METHOD, "dm")])
def test_with_the_symbol_broken_every_test_cargo_fails_is_named_or_counted_and_the_counted_command_passes_on_intact_code(cargo_env, make_repo, monkeypatch, files, package):
    repo = make_repo(files)
    graph = build_graph(repo, RUST)
    result = queries.impact(graph, "f", limit=1000)
    names = {graph.symbols[t["symbol"]].name for t in result["tests"]} | {graph.symbols[e["symbol"]].name for e in result["tests_not_listed"] if e["symbol"] in graph.symbols}
    [entry] = counted(result)
    monkeypatch.setenv("BRK", "1")
    _, failed, _ = cargo_failures(repo, package, broken=True)
    assert failed
    unnamed = [n for n in failed if n.split("::")[-1] not in names]
    assert 0 < len(unnamed) <= int(entry["symbol"].strip("(").split()[0])  # every failing test not named is one of the tests the entry counts
    monkeypatch.delenv("BRK")
    assert run_check(repo, tests=[], profile=RUST, timeout=300)["passed"] is True
