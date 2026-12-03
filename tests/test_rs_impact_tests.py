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
    assert "src/lib.rs::tests::runs" in printed and "src/lib:tests::slow" in printed and "have no id `check` can run (2)" in printed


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
    # a function under an attribute macro has every call unresolved: only the benchmark (no macro) is reached, the rest are
    # among the possible missed callers, as before
    assert result["tests"] == [] and [e["symbol"] for e in result["tests_not_listed"]] == ["src/lib:t8"]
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
