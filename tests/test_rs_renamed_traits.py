"""A trait that a call's scope has in scope under another name, or under none, is still the trait whose impl cargo runs.

`S::g()` reaches an impl of a repo trait only if the trait is in scope where the call is. ripple used to ask "does the trait's OWN name mean the
trait here" (Index.trait_visible), so `use m::Tr as T2;`, `use m::Tr as _;` and a `pub use m::Tr as T2;` reached by a glob all answered
TRAIT_NOT_VISIBLE although cargo runs the repo's impl. Index.names_in_scope now asks every name a `use ... as` gives the trait (the lookup of that
name must mean the trait here), Index.reach_anon follows a `use ... as _` (which names nothing, so nothing shadows it), and both go through the
same cfg rules as a trait named by its own name (Index.reach_trait: a hop under a `#[cfg]` the call is not also under is no certain way).

Every crate below was built and run with cargo (1.99.1), once with no feature and once with `--features a`; the scratch crates are written by a
script, not committed. `extblanket` is a foreign crate whose `impl<T> Ext for T` gives `g` the answer `ext-blanket`; the repo's trait `m::Tr` has an
`impl Tr for S` answering `repo-impl` (or no override: its default answers `repo-default`). Each case names what cargo printed with the feature off,
then on (`E0034` and the like: the build does not compile). A case where a build prints `ext-blanket` is one where an edge would be a wrong edge.
"""

import pytest

pytest.importorskip("tree_sitter_rust")

from ripple import rs_indexer as rs  # noqa: E402
from test_rs_trait_cfg import FEATURES, IN_M, IN_M_OVERRIDE, foreign, refused, result_of  # noqa: E402

IMPL_EDGE = "src/lib:m::<S as Tr>::g"
DEFAULT_EDGE = "src/lib:m::Tr::g"
GO = "pub fn go() -> &'static str { S::g() }\n"
EXTU = "use extblanket::Ext;\n"
A = '#[cfg(feature = "a")]'
NA = '#[cfg(not(feature = "a"))]'


def reasoned(make_repo, source, why, **kwargs):
    kind, got = result_of(make_repo, source, **kwargs)
    assert kind == "unresolved" and got.startswith(why.split("{}")[0]), got


# ---- 1. a rename, unconditional: the edge. cargo: `repo-impl` both ways (`repo-default` for the default-method crates)

KEPT = {
    "as T2": (IN_M_OVERRIDE + "use m::Tr as T2;\n" + GO, IMPL_EDGE),
    "as _": (IN_M_OVERRIDE + "use m::Tr as _;\n" + GO, IMPL_EDGE),
    "as T2, the trait's default": (IN_M + "use m::Tr as T2;\n" + GO, DEFAULT_EDGE),
    "as _, the trait's default": (IN_M + "use m::Tr as _;\n" + GO, DEFAULT_EDGE),
    "pub use .. as T2 in a module, imported by name": (IN_M_OVERRIDE + "mod r { pub use crate::m::Tr as T2; }\nuse r::T2;\n" + GO, IMPL_EDGE),
    "pub use .. as T2 in a module, imported by a glob": (IN_M_OVERRIDE + "mod r { pub use crate::m::Tr as T2; }\nuse r::*;\n" + GO, IMPL_EDGE),
    "pub use .. as _ in a module, imported by a glob": (IN_M_OVERRIDE + "mod r { pub use crate::m::Tr as _; }\nuse r::*;\n" + GO, IMPL_EDGE),
    "pub(crate) use .. as _ by a glob": (IN_M_OVERRIDE + "mod r { pub(crate) use crate::m::Tr as _; }\nuse r::*;\n" + GO, IMPL_EDGE),
    "as _ through two glob hops": (IN_M_OVERRIDE + "mod q { pub use crate::m::Tr as _; }\nmod p { pub use crate::q::*; }\nuse p::*;\n" + GO, IMPL_EDGE),
    "a chain of renames": (IN_M + "mod r { pub use crate::m::Tr as T2; }\nmod q { pub use crate::r::T2 as T3; }\nuse q::T3;\n" + GO, DEFAULT_EDGE),
    "as T2 in a group": (IN_M_OVERRIDE + "use m::{Tr as T2};\n" + GO, IMPL_EDGE),
    "as T2 in a nested group": (IN_M_OVERRIDE + "use crate::{m::{Tr as T2}};\n" + GO, IMPL_EDGE),
    "as T2 of a module renamed first": (IN_M_OVERRIDE + "use crate::m as mm;\nuse mm::Tr as T2;\n" + GO, IMPL_EDGE),
    "as T2 in the body of the function": (IN_M_OVERRIDE + "pub fn go() -> &'static str { use crate::m::Tr as T2; S::g() }\n", IMPL_EDGE),
    "as _ in the body of the function": (IN_M_OVERRIDE + "pub fn go() -> &'static str { use crate::m::Tr as _; S::g() }\n", IMPL_EDGE),
    # r12, r13: the call is in a block that declares an item (`struct Z;`), so its scope is the block's and the import is in the module around it
    "as _ in the module, the call in a block with an item": (
        IN_M_OVERRIDE + "use m::Tr as _;\n#[allow(dead_code)]\npub fn go() -> &'static str { struct Z; S::g() }\n",
        IMPL_EDGE,
    ),
    "as T2 in the module, the call in a block with an item": (
        IN_M_OVERRIDE + "use m::Tr as T2;\n#[allow(dead_code)]\npub fn go() -> &'static str { struct Z; S::g() }\n",
        IMPL_EDGE,
    ),
    "two renames of one trait": (IN_M_OVERRIDE + "use m::Tr as T2;\nuse m::Tr as T3;\n" + GO, IMPL_EDGE),
    "as _ beside a conditional import of the trait under its own name": (IN_M_OVERRIDE + f"use m::Tr as _;\n{A} use m::Tr;\n" + GO, IMPL_EDGE),
    # a name of a prelude trait does not make the prelude's trait the one named: cargo `repo-impl` both ways
    "as the name of a prelude trait": (IN_M_OVERRIDE + "use m::Tr as Iterator;\n" + GO, IMPL_EDGE),
    # k9: the call under the cfg of the import: cargo `repo-impl` with `a` (without it there is no `go`, E0425)
    "as T2 under a cfg, the call under the same": (IN_M_OVERRIDE + f"{A} use m::Tr as T2;\n{A} " + GO, IMPL_EDGE),
}


@pytest.mark.parametrize("source, callee", list(KEPT.values()), ids=list(KEPT))
def test_a_trait_in_scope_under_another_name_or_none_keeps_its_edge(make_repo, source, callee):
    assert result_of(make_repo, source) == ("edge", callee)


def test_a_renamed_trait_beside_another_of_the_same_name_is_the_one_the_impl_is_of(make_repo):
    """x05, x06: `a::Tr` (impl for R only) is imported by its name and `b::Tr` (impl for S) as T2, or the other way round: cargo `repo-b`, `repo-a`
    with and without the feature. The one impl of `S` is the one run."""
    one = """
    mod a { pub trait Tr { fn g() -> &'static str { "repo-a" } } impl Tr for super::R {} }
    mod b { pub trait Tr { fn g() -> &'static str { "repo-b" } } impl Tr for super::S {} }
    pub struct S;
    pub struct R;
    use a::Tr;
    use b::Tr as T2;
    """
    other = """
    mod a { pub trait Tr { fn g() -> &'static str { "repo-a" } } impl Tr for super::S {} }
    mod b { pub trait Tr { fn g() -> &'static str { "repo-b" } } impl Tr for super::R {} }
    pub struct S;
    pub struct R;
    use b::Tr;
    use a::Tr as T2;
    """
    assert result_of(make_repo, one + GO) == ("edge", "src/lib:b::Tr::g")
    assert result_of(make_repo, other + GO) == ("edge", "src/lib:a::Tr::g")


# ---- 2. a rename under a `#[cfg]`: cargo prints `ext-blanket` with the feature off and `repo-impl` with it on, so there is no edge

GATED = {
    "as T2": IN_M_OVERRIDE + f"{A} use m::Tr as T2;\n{NA} {EXTU}" + GO,
    "as _": IN_M_OVERRIDE + f"{A} use m::Tr as _;\n{NA} {EXTU}" + GO,
    "re-export as T2, imported by name": IN_M_OVERRIDE
    + f"mod r {{ {A} pub use crate::m::Tr as T2;\n {NA} pub use extblanket::Ext as T2; }}\nuse r::T2;\n"
    + GO,
    "re-export as _, imported by a glob": IN_M_OVERRIDE + f"mod r {{ {A} pub use crate::m::Tr as _; }}\nuse r::*;\n{NA} {EXTU}" + GO,
    "twin modules by a glob": IN_M_OVERRIDE
    + f"{A} pub mod r {{ pub use crate::m::Tr as T2; }}\n{NA} pub mod r {{ pub use extblanket::Ext as T2; }}\nuse r::*;\n"
    + GO,
    "in the body of the function": IN_M_OVERRIDE
    + f"pub fn go() -> &'static str {{ {A} use crate::m::Tr as T2;\n {NA} use extblanket::Ext;\n S::g() }}\n",
    "as _ in the body of the function": IN_M_OVERRIDE
    + f"pub fn go() -> &'static str {{ {A} use crate::m::Tr as _;\n {NA} use extblanket::Ext;\n S::g() }}\n",
    # c11: twin modules on the path of the import: `use r::Tr as _;` (the foreign trait in the other twin): `ext-blanket`, `repo-impl`
    "twin modules on the path of an as _": IN_M_OVERRIDE
    + f"{A} pub mod r {{ pub use crate::m::Tr; }}\n{NA} pub mod r {{ pub use extblanket::Ext as Tr; }}\nuse r::Tr as _;\n"
    + GO,
    # c10: twin modules each re-exporting a trait as _ (the foreign one in the other): `ext-blanket`, `repo-impl`
    "twin modules re-exporting as _, by a glob": IN_M_OVERRIDE
    + f"{A} pub mod r {{ pub use crate::m::Tr as _; }}\n{NA} pub mod r {{ pub use extblanket::Ext as _; }}\nuse r::*;\n"
    + GO,
    # g14: the twin modules by a glob (`ext-blanket` with `a` off) and a glob under `a` of a module that re-exports the repo trait: `ext-blanket`,
    # `repo-impl`. The gated glob is a way that exists only with `a`, so it makes the trait no more certain
    "twin modules by a glob beside a gated glob of the trait": IN_M_OVERRIDE
    + f"{A} pub mod r {{ pub use crate::m::Tr; }}\n{NA} pub mod r {{ pub use extblanket::Ext as Tr; }}\n"
    + f"mod p2 {{ pub use crate::m::Tr; }}\nuse r::*;\n{A} use p2::*;\n"
    + GO,
    "a conditional hop in a chain of renames": IN_M_OVERRIDE
    + f"mod r {{ {A} pub use crate::m::Tr as T2; }}\nmod q {{ pub use crate::r::T2 as T3; }}\nuse q::T3;\n{NA} {EXTU}"
    + GO,
}


@pytest.mark.parametrize("source", list(GATED.values()), ids=list(GATED))
def test_a_renamed_trait_under_a_cfg_the_call_is_not_under_is_unresolved(make_repo, tmp_path_factory, source):
    refused(make_repo, source, rs.CFG_UNKNOWN, cargo=foreign(tmp_path_factory))


def test_a_gated_glob_of_a_renamed_trait_is_unresolved(make_repo, tmp_path_factory):
    """c07: the glob is under the cfg, so the lookup refuses the name (as for a trait under its own name, k5): cargo `ext-blanket`, `repo-impl`."""
    source = IN_M_OVERRIDE + f"mod r {{ pub use crate::m::Tr as T2; }}\n{A} use r::*;\n{NA} {EXTU}" + GO
    refused(make_repo, source, rs.TRAIT_NOT_VISIBLE, cargo=foreign(tmp_path_factory))


def test_an_anonymous_import_in_a_module_that_is_under_a_cfg_is_unresolved(make_repo, tmp_path_factory):
    """x17, x23: `#[cfg(a)] mod r { pub use crate::m::Tr as _; }` with an unconditional `use r::*;` (no program without `a`: E0432), and with the glob
    under `a` too beside `use extblanket::Ext` under `not(a)`: `ext-blanket`, `repo-impl`."""
    one = IN_M_OVERRIDE + f"{A} mod r {{ pub use crate::m::Tr as _; }}\nuse r::*;\n" + GO
    two = IN_M_OVERRIDE + f"{A} mod r {{ pub use crate::m::Tr as _; }}\n{A} use r::*;\n{NA} {EXTU}" + GO
    refused(make_repo, one, rs.CFG_UNKNOWN)
    refused(make_repo, two, rs.CFG_UNKNOWN, cargo=foreign(tmp_path_factory))


# ---- 3. where the trait is not in scope the call is not an edge. cargo: `ext-blanket` both ways in each (the repo's trait is not in scope)

NOT_IN_SCOPE = {
    "a rename in another module": IN_M_OVERRIDE + "mod u { use crate::m::Tr as T2; }\n" + EXTU + GO,
    "an anonymous import in another module": IN_M_OVERRIDE + "mod u { use crate::m::Tr as _; }\n" + EXTU + GO,
    "an anonymous import in another function": IN_M_OVERRIDE + "#[allow(dead_code)]\nfn other() { use crate::m::Tr as _; }\n" + EXTU + GO,
    "a private anonymous import behind a glob": IN_M_OVERRIDE + "mod r { use crate::m::Tr as _; }\nuse r::*;\n" + EXTU + GO,
    "a private rename behind a glob": IN_M_OVERRIDE + "mod r { use crate::m::Tr as T2; }\nuse r::*;\n" + EXTU + GO,
    "the foreign trait imported as _": IN_M_OVERRIDE + "use extblanket::Ext as _;\n" + GO,
    "the foreign trait imported as T2": IN_M_OVERRIDE + "use extblanket::Ext as T2;\n" + GO,
}


@pytest.mark.parametrize("source", list(NOT_IN_SCOPE.values()), ids=list(NOT_IN_SCOPE))
def test_a_trait_that_is_not_in_scope_at_the_call_is_unresolved(make_repo, tmp_path_factory, source):
    refused(make_repo, source, rs.TRAIT_NOT_VISIBLE, cargo=foreign(tmp_path_factory))


def test_a_name_that_means_another_trait_at_the_call_is_not_the_traits(make_repo, tmp_path_factory):
    """x10: `use m::Tr as T2;` in one module and `use n::Other as T2;` in the module of the call (with the foreign trait in scope): cargo `ext-blanket`."""
    source = """
    mod m { pub trait Tr { fn g() -> &'static str { "repo-m" } } impl Tr for super::S {} }
    mod n { pub trait Other { fn g() -> &'static str { "repo-n" } } }
    pub struct S;
    mod u { pub use crate::m::Tr as T2; }
    pub mod v {
        use crate::n::Other as T2;
        use extblanket::Ext;
        pub fn go() -> &'static str { crate::S::g() }
    }
    """
    refused(make_repo, source, rs.TRAIT_NOT_VISIBLE, caller="src/lib:v::go", cargo=foreign(tmp_path_factory))


def test_a_local_item_of_the_alias_name_leaves_the_call_unresolved(make_repo):
    """x02: `use m::Tr as T2;` and `struct T2;` in the body: cargo `repo-impl` both ways (the trait is in scope whatever the name means). ripple does
    not draw the edge: the name means the struct here, and no other way gives the trait. An edge lost, not drawn."""
    source = IN_M_OVERRIDE + "use m::Tr as T2;\n#[allow(dead_code)]\npub fn go() -> &'static str { struct T2; S::g() }\n"
    refused(make_repo, source, rs.TRAIT_NOT_VISIBLE)


def test_two_renamed_traits_that_both_give_the_name_are_unresolved(make_repo):
    """x01: `use a::Tr as T2; use b::Tr as T3;` with both traits giving `S` a `g`: E0034 in cargo. ripple names neither."""
    source = """
    mod a { pub trait Tr { fn g() -> &'static str { "repo-a" } } impl Tr for super::S {} }
    mod b { pub trait Tr { fn g() -> &'static str { "repo-b" } } impl Tr for super::S {} }
    pub struct S;
    use a::Tr as T2;
    use b::Tr as T3;
    """
    reasoned(make_repo, source + GO, rs.SEVERAL_TRAIT_IMPLS)


def test_a_rename_onto_the_name_of_a_derived_trait_is_unresolved(make_repo):
    """x04: `#[derive(Clone)] struct S;` and `use m::Tr as Clone;` with `fn clone()` in `m::Tr`: E0034 in cargo (both traits are in scope). Not an edge."""
    source = """
    mod m { pub trait Tr { fn clone() -> &'static str { "repo-clone" } } impl Tr for super::S {} }
    #[derive(Clone)]
    pub struct S;
    use m::Tr as Clone;
    pub fn go() -> &'static str { S::clone() }
    """
    kind, _ = result_of(make_repo, source)
    assert kind == "unresolved"


@pytest.mark.parametrize("use", ["use m::Tr as T2;\n", "use m::Tr as _;\n"])
def test_a_renamed_trait_of_a_2015_crate_is_unresolved(make_repo, use):
    """e15: a 2015 crate reads `use` paths by rules ripple does not read; cargo `repo-impl` both ways. An edge lost, not drawn."""
    refused(make_repo, IN_M_OVERRIDE + use + GO, rs.EDITION, cargo=FEATURES.replace("2021", "2015"))


# ---- 4. a conditional glob beside an unconditional way to the same trait
#
# The lookup refused a name that a glob under a `#[cfg]` gives, even when what the glob gives is what the name means without it. Now it is not
# conditional when the globs under no cfg (or, in a block with none, the scope around it) give the same defs. cargo `repo-impl` with and without `a`:
#   g02 `use p1::*; #[cfg(a)] use p2::*;` (both re-export m::Tr). g03 `use m::Tr;` in the module and `#[cfg(a)] use crate::prelude::*;` in the body of
#   the function (prelude re-exports m::Tr). g04, g10: the same with an unconditional glob in the module. g09: two globs of a renamed trait. g12: the
#   second glob's module under the cfg too. g01, g11: the shapes that already had the edge (an explicit import beside the glob, a glob of other names).

PRE = "mod prelude { pub use crate::m::Tr; }\n"
GLOB_KEPT = {
    "g01 import and a gated glob in one scope": IN_M_OVERRIDE + PRE + "use m::Tr;\n" + A + " use prelude::*;\n" + GO,
    "g02 two globs, one gated, of the same trait": IN_M_OVERRIDE
    + "mod p1 { pub use crate::m::Tr; }\nmod p2 { pub use crate::m::Tr; }\nuse p1::*;\n" + A + " use p2::*;\n" + GO,
    "g03 module import, gated glob in the body": IN_M_OVERRIDE
    + PRE + "use m::Tr;\npub fn go() -> &'static str { " + A + " use crate::prelude::*;\n S::g() }\n",
    "g04 module glob, gated glob in the body": IN_M_OVERRIDE
    + PRE + "use prelude::*;\npub fn go() -> &'static str { " + A + " use crate::prelude::*;\n S::g() }\n",
    "g09 two globs of a renamed trait, one gated": IN_M_OVERRIDE
    + "mod p1 { pub use crate::m::Tr as T2; }\nmod p2 { pub use crate::m::Tr as T2; }\nuse p1::*;\n" + A + " use p2::*;\n" + GO,
    "g10 module glob, gated glob of the same module in the body": IN_M_OVERRIDE
    + "mod p1 { pub use crate::m::Tr; }\nuse p1::*;\npub fn go() -> &'static str { " + A + " use crate::p1::*;\n S::g() }\n",
    "g11 a gated glob of a module of other names": IN_M_OVERRIDE
    + "mod p1 { pub use crate::m::Tr; }\nmod p2 { pub struct Other; }\nuse p1::*;\n" + A + " use p2::*;\n" + GO,
    "g12 the second glob's module under the cfg too": IN_M_OVERRIDE
    + "mod p1 { pub use crate::m::Tr; }\n" + A + " mod p2 { pub use crate::m::Tr; }\nuse p1::*;\n" + A + " use p2::*;\n" + GO,
    # g16: with `a` the glob is of `r` that re-exports the trait; the other `r` (no `a`) has a private import, which a glob does not bring in
    "g16 the gated glob of twin modules, one with nothing the glob brings": IN_M_OVERRIDE
    + "mod p1 { pub use crate::m::Tr; }\nuse p1::*;\n" + A + " pub mod r { pub use crate::m::Tr; }\n"
    + NA + " pub mod r { use crate::m::Tr; }\n" + A + " use r::*;\n" + GO,
    "g08 a gated glob beside an unconditional rename": IN_M_OVERRIDE
    + "mod pre { pub use crate::m::Tr as T2; }\nuse m::Tr as T2;\n" + A + " use pre::*;\n" + GO,
}


@pytest.mark.parametrize("source", list(GLOB_KEPT.values()), ids=list(GLOB_KEPT))
def test_a_gated_glob_that_brings_the_trait_beside_an_unconditional_way_keeps_the_edge(make_repo, source):
    assert result_of(make_repo, source) == ("edge", IMPL_EDGE)


# Open, and why. cargo, feature off then on:
#   g07: `#[cfg(a)] use prelude::*;` and `#[cfg(not(a))] use extblanket::Ext;`: `ext-blanket`, `repo-impl` (the cfg decides which trait is in scope).
#   g06: `use p1::*;` (m::Tr) and `#[cfg(a)] use prelude::*;` where prelude re-exports `extblanket::Ext as Tr`: `repo-impl`, `ext-blanket`. Two globs
#        that give one name two meanings: with `a` on cargo runs the foreign trait, not the repo's.
#   g05: `use m::Tr;` and `#[cfg(a)] use crate::prelude::*;` in the body, prelude re-exporting the foreign trait as `Tr`: `repo-impl`, E0034 (the
#        foreign trait is in scope beside the repo's, so a build that compiles runs the repo's). ripple does not read that: the name `Tr` means the
#        other trait in the body when `a` is on, and an edge there would rest on rustc keeping a shadowed trait in scope. Left unresolved.

#   g15: `use p1::*;` (m::Tr) and `#[cfg(a)] use p2::*;` where p2 re-exports another repo trait named `Tr`: `repo-impl`, E0599 (two globs that give
#        one name two defs drop it: no trait is in scope with `a` on).

GLOB_OPEN = {
    "g15 a gated glob that gives the name another repo trait": IN_M_OVERRIDE
    + "mod other { pub trait Tr { fn g() -> &'static str { \"other\" } } }\nmod p2 { pub use crate::other::Tr; }\nmod p1 { pub use crate::m::Tr; }\n"
    + "use p1::*;\n" + A + " use p2::*;\n" + GO,
    "g07 only a gated glob": IN_M_OVERRIDE + PRE + A + " use prelude::*;\n" + NA + " " + EXTU + GO,
    "g06 a gated glob that gives the name another trait": IN_M_OVERRIDE
    + "mod prelude { pub use extblanket::Ext as Tr; }\nmod p1 { pub use crate::m::Tr; }\nuse p1::*;\n" + A + " use prelude::*;\n" + GO,
    "g05 a gated glob in the body that gives the name another trait": IN_M_OVERRIDE
    + "mod prelude { pub use extblanket::Ext as Tr; }\nuse m::Tr;\npub fn go() -> &'static str { " + A + " use crate::prelude::*;\n S::g() }\n",
}


@pytest.mark.parametrize("source", list(GLOB_OPEN.values()), ids=list(GLOB_OPEN))
def test_a_gated_glob_that_may_give_the_name_to_another_trait_stays_unresolved(make_repo, tmp_path_factory, source):
    refused(make_repo, source, rs.TRAIT_NOT_VISIBLE, cargo=foreign(tmp_path_factory))


def test_a_second_gated_glob_that_brings_something_unreadable_keeps_the_name_conditional(make_repo):
    """Not a crate cargo builds (`missing_crate` is not a dependency): it pins the guard in `_fallback`. `#[cfg(a)] use p2::*;` brings what `use p1::*;`
    does, and `#[cfg(b)] use p3::*;` brings a name ripple cannot read, which with `b` on may be another meaning of `Tr`: the name stays conditional."""
    source = (
        IN_M_OVERRIDE + "mod p1 { pub use crate::m::Tr; }\nmod p2 { pub use crate::m::Tr; }\nmod p3 { pub use missing_crate::Tr; }\n"
        'use p1::*;\n#[cfg(feature = "a")] use p2::*;\n#[cfg(feature = "b")] use p3::*;\n' + GO
    )
    refused(make_repo, source, rs.TRAIT_NOT_VISIBLE)


def test_only_a_trait_is_read_through_a_gated_glob_that_brings_what_the_others_do(make_repo):
    """f01: a function behind `use p1::*;` and `#[cfg(a)] use p2::*;` (both re-export `f::helper`): cargo `repo-helper` both ways. The rule is for
    a trait, whose every hop reach_trait reads; the other kinds of item keep the answer they had (CFG_UNKNOWN), an edge lost on purpose."""
    source = (
        'mod f { pub fn helper() -> &\'static str { "repo-helper" } }\nmod p1 { pub use crate::f::helper; }\nmod p2 { pub use crate::f::helper; }\n'
        "use p1::*;\n" + A + " use p2::*;\npub fn go() -> &'static str { helper() }\n"
    )
    refused(make_repo, source, rs.CFG_UNKNOWN)
