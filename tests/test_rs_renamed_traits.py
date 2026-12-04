"""A trait that a call's scope has in scope under another name, or under none, is still the trait whose impl cargo runs.

`S::g()` reaches an impl of a repo trait only if the trait is in scope where the call is. ripple used to ask "does the trait's OWN name mean the
trait here", so `use m::Tr as T2;`, `use m::Tr as _;` and a `pub use m::Tr as T2;` reached by a glob all answered TRAIT_NOT_VISIBLE although cargo
runs the repo's impl. Index.trait_route now proves one route from the call's scope to the trait, each step certain (see README, "A trait is in scope
at the call only if there is one route"): by a name the trait has (its own or one a `use ... as` gave it) or by a `use ... as _`. Sections 1 to 4
are what the route gives for renames and for a glob under a `#[cfg]`; section 5 is what review round 1 showed the search drew without proof, and what
the proof leaves unresolved though cargo agrees.

Every crate below was built and run with cargo (1.99.1), once with no feature and once with `--features a`; the scratch crates are written by a
script, not committed. `extblanket` is a foreign crate whose `impl<T> Ext for T` gives `g` the answer `ext-blanket`; the repo's trait `m::Tr` has an
`impl Tr for S` answering `repo-impl` (or no override: its default answers `repo-default`). Each case names what cargo printed with the feature off,
then on (`E0034` and the like: the build does not compile). A case where a build prints `ext-blanket` is one where an edge would be a wrong edge.
"""

import pytest

pytest.importorskip("tree_sitter_rust")

from ripple import rs_indexer as rs  # noqa: E402
from test_rs_trait_cfg import EXT_CARGO, EXT_LIB, FEATURES, IN_M, IN_M_OVERRIDE, foreign, refused, result_of  # noqa: E402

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
    """c07: the glob is under the cfg and nothing else brings the name: cargo `ext-blanket`, `repo-impl`."""
    source = IN_M_OVERRIDE + f"mod r {{ pub use crate::m::Tr as T2; }}\n{A} use r::*;\n{NA} {EXTU}" + GO
    refused(make_repo, source, rs.CFG_UNKNOWN, cargo=foreign(tmp_path_factory))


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
# A name that a binding under a `#[cfg]` gives is what the name means without it when the bindings that are there whatever the cfg is give the same
# thing (Index.cres): the globs under no cfg or, in a block with none, the scope around it. cargo `repo-impl` with and without `a`:
#   g02 `use p1::*; #[cfg(a)] use p2::*;` (both re-export m::Tr). g03 `use m::Tr;` in the module and `#[cfg(a)] use crate::prelude::*;` in the body of
#   the function (prelude re-exports m::Tr). g04, g10: the same with an unconditional glob in the module. g09: two globs of a renamed trait. g01, g11: the shapes that already had the edge (an explicit import beside the glob, a glob of other names).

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
    # g16: twin modules `r` (cargo `repo-impl` both ways, the glob is under `a` where only the first exists): two explicit `r`, so the glob's module is
    # not one the proof can name
    "g16 the gated glob of twin modules, one with nothing the glob brings": IN_M_OVERRIDE
    + "mod p1 { pub use crate::m::Tr; }\nuse p1::*;\n" + A + " pub mod r { pub use crate::m::Tr; }\n"
    + NA + " pub mod r { use crate::m::Tr; }\n" + A + " use r::*;\n" + GO,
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
    refused(make_repo, source, rs.CFG_UNKNOWN, cargo=foreign(tmp_path_factory))


def test_only_a_trait_is_read_through_a_gated_glob_that_brings_what_the_others_do(make_repo):
    """f01: a function behind `use p1::*;` and `#[cfg(a)] use p2::*;` (both re-export `f::helper`): cargo `repo-helper` both ways. The proof (Index.cres)
    is of a trait in scope; the lookup that serves every other name is unchanged, so this keeps the answer it had (CFG_UNKNOWN)."""
    source = (
        'mod f { pub fn helper() -> &\'static str { "repo-helper" } }\nmod p1 { pub use crate::f::helper; }\nmod p2 { pub use crate::f::helper; }\n'
        "use p1::*;\n" + A + " use p2::*;\npub fn go() -> &'static str { helper() }\n"
    )
    refused(make_repo, source, rs.CFG_UNKNOWN)


# ---- 5. the proof is one route of certain steps (Index.trait_route, cres, cpath, canon), for a trait's own name as much as for an alias
#
# Review round 1 of this change found wrong edges in four classes, each a step the search took on faith. Every crate below was built and run with cargo
# (`ext-blanket` is the foreign trait, `repo-impl` the repo's), the feature off then on. `TW` is two modules each exporting the trait under `Tr`, `T2` and `_`.

TW = (
    "mod r1 { pub use crate::m::Tr; pub use crate::m::Tr as T2; pub use crate::m::Tr as _; }\n"
    "mod r2 { pub use extblanket::Ext as Tr; pub use extblanket::Ext as T2; pub use extblanket::Ext as _; }\n"
)
ALIAS = f"{A} use r1 as q;\n{NA} use r2 as q;\n"

# a module reached by a name under a cfg, or inside a module under one: cargo `ext-blanket`, `repo-impl` in each
MODULE_UNDER_CFG = {
    "e1 use q::Tr as _": IN_M_OVERRIDE + TW + ALIAS + "use q::Tr as _;\n" + GO,
    "e2 use q::Tr as T9": IN_M_OVERRIDE + TW + ALIAS + "use q::Tr as T9;\n" + GO,
    "e3 use q::Tr (its own name)": IN_M_OVERRIDE + TW + ALIAS + "use q::Tr;\n" + GO,
    "e4 use q::* of as _": IN_M_OVERRIDE
    + f"mod r1 {{ pub use crate::m::Tr as _; }}\nmod r2 {{ pub use extblanket::Ext as _; }}\n{ALIAS}use q::*;\n" + GO,
    "e5 use q::* of as T2": IN_M_OVERRIDE
    + f"mod r1 {{ pub use crate::m::Tr as T2; }}\nmod r2 {{ pub use extblanket::Ext as T3; }}\n{ALIAS}use q::*;\n" + GO,
    "e6 use q::* of the own name": IN_M_OVERRIDE
    + f"mod r1 {{ pub use crate::m::Tr; }}\nmod r2 {{ pub use extblanket::Ext as T3; }}\n{ALIAS}use q::*;\n" + GO,
    "u2 a module by two gated pub uses": IN_M_OVERRIDE
    + "mod r1 { pub mod q { pub use crate::m::Tr as _; } }\nmod r2 { pub mod q { pub use extblanket::Ext as _; } }\n"
    + f"mod w {{ {A} pub use crate::r1::q; {NA} pub use crate::r2::q; }}\nuse w::q::*;\n" + GO,
    "k_ancestor as _": IN_M_OVERRIDE
    + f"{A} mod top {{ pub mod r {{ pub use crate::m::Tr as _; }} }}\n{NA} mod top {{ pub mod r {{ pub use extblanket::Ext as _; }} }}\nuse top::r;\nuse r::*;\n" + GO,
    "k_ancestor T2": IN_M_OVERRIDE
    + f"{A} mod top {{ pub mod r {{ pub use crate::m::Tr as T2; }} }}\n{NA} mod top {{ pub mod r {{ pub use extblanket::Ext as T2; }} }}\nuse top::r;\nuse r::T2;\n" + GO,
    "k_ancestor Tr": IN_M_OVERRIDE
    + f"{A} mod top {{ pub mod r {{ pub use crate::m::Tr; }} }}\n{NA} mod top {{ pub mod r {{ pub use extblanket::Ext as Tr; }} }}\nuse top::r;\nuse r::Tr;\n" + GO,
    # l1, l2: a private import and a public one under `a`, behind two globs: the private one is no way, the public one is under the cfg
    "l1 a private alias beside a gated public one": IN_M_OVERRIDE
    + f"mod r1 {{ use crate::m::Tr as T2; }}\nmod r2 {{ {A} pub use crate::m::Tr as T2; }}\nuse r1::*;\nuse r2::*;\n{NA} {EXTU}" + GO,
    "l2 the same by the own name": IN_M_OVERRIDE
    + f"mod r1 {{ use crate::m::Tr; }}\nmod r2 {{ {A} pub use crate::m::Tr; }}\nuse r1::*;\nuse r2::*;\n{NA} {EXTU}" + GO,
    # mu: the glob is under the cfg and the module is not (the review's test put both under it)
    "mu a gated glob of an as _": IN_M_OVERRIDE + f"mod r {{ pub use crate::m::Tr as _; }}\n{A} use r::*;\n{NA} {EXTU}" + GO,
}


@pytest.mark.parametrize("source", list(MODULE_UNDER_CFG.values()), ids=list(MODULE_UNDER_CFG))
def test_a_trait_reached_through_a_module_under_a_cfg_is_unresolved(make_repo, tmp_path_factory, source):
    refused(make_repo, source, rs.CFG_UNKNOWN, cargo=foreign(tmp_path_factory))


# a name a glob or an import cannot read, or one a private item shadows: cargo `ext-blanket` with the feature off and on, in every one
def priv(body):
    return IN_M_OVERRIDE + body + EXTU + GO


NOT_READABLE = {
    # j1..j3: `p` re-exports what `q` has, and `q`'s import is private to `q`; the call is in a child of `q`, whose own glob of `p` brings nothing
    "j1 an as _ private to q, through pub use q::*": IN_M_OVERRIDE
    + "pub mod q { use crate::m::Tr as _; pub mod inner { use crate::p::*; use extblanket::Ext; pub fn go() -> &'static str { crate::S::g() } } }\n"
    + "pub mod p { pub use crate::q::*; }\npub use q::inner::go;\n",
    "j2 an alias private to q": IN_M_OVERRIDE
    + "pub mod q { use crate::m::Tr as T2; pub mod inner { use crate::p::*; use extblanket::Ext; pub fn go() -> &'static str { crate::S::g() } } }\n"
    + "pub mod p { pub use crate::q::*; }\npub use q::inner::go;\n",
    "j3 the own name private to q": IN_M_OVERRIDE
    + "pub mod q { use crate::m::Tr; pub mod inner { use crate::p::*; use extblanket::Ext; pub fn go() -> &'static str { crate::S::g() } } }\n"
    + "pub mod p { pub use crate::q::*; }\npub use q::inner::go;\n",
    # n5..n7: a private item or import of the name in `pp` shadows what `pp`'s glob brings, so `use pp::*;` brings nothing of that name
    "n5 a private struct T2 in the module of the glob": priv(
        "mod p1 { pub use crate::m::Tr as T2; }\nmod pp { pub use crate::p1::*; #[allow(dead_code)] struct T2; }\nuse pp::*;\n"
    ),
    "n6 a private import of another trait as T2": priv(
        "mod other { pub trait Oth { fn zz() {} } }\nmod p1 { pub use crate::m::Tr as T2; }\nmod pp { pub use crate::p1::*; use crate::other::Oth as T2; }\nuse pp::*;\n"
    ),
    "n7 a private import of another trait as Tr": priv(
        "mod other { pub trait Oth { fn zz() {} } }\nmod p1 { pub use crate::m::Tr; }\nmod pp { pub use crate::p1::*; use crate::other::Oth as Tr; }\nuse pp::*;\n"
    ),
    # w4: `p` globs `q` privately, so nobody that globs `p` gets `q`'s `as _`
    "w4 a private glob of a module with a pub as _": priv("mod q { pub use crate::m::Tr as _; }\nmod p { use crate::q::*; }\nuse p::*;\n"),
    "w3 pub(in path) is not visible outside the path": IN_M_OVERRIDE
    + "pub mod a1 { pub mod b1 { pub(in crate::a1) use crate::m::Tr as _; } }\npub mod z { use crate::a1::b1::*; use extblanket::Ext; pub fn go() -> &'static str { crate::S::g() } }\npub use z::go;\n",
}


INNER = {"j1", "j2", "j3"}


@pytest.mark.parametrize("name", list(NOT_READABLE))
def test_a_trait_behind_a_name_the_call_cannot_read_or_that_is_shadowed_is_unresolved(make_repo, tmp_path_factory, name):
    caller = "src/lib:q::inner::go" if name[:2] in INNER else "src/lib:z::go" if name.startswith("w3") else "src/lib:go"
    refused(make_repo, NOT_READABLE[name], rs.TRAIT_NOT_VISIBLE, cargo=foreign(tmp_path_factory), caller=caller)


# ---- 5b. a trait written as a path: `<S as Tr>::g()` is as much a route as a call through the scope
#
# s3, s4: `o::Oth` (with an impl for S that also gives `g`) imported as `Tr`, then in the body `use crate::p1::*;` (p1 exports `m::Tr` under `a`) and
# `<S as Tr>::g()`: cargo `oth-impl` with the feature off, `repo-impl` with it on. s1: `m::Tr as Default` beside std's `Default`, `<S as Default>::default()`:
# `std-impl`, `repo-impl`.

TWO_TRAITS = (
    'mod m { pub trait Tr { fn g() -> &\'static str { "tr-default" } } impl Tr for super::S { fn g() -> &\'static str { "repo-impl" } } }\n'
    'mod o { pub trait Oth { fn g() -> &\'static str { "oth-default" } } impl Oth for super::S { fn g() -> &\'static str { "oth-impl" } } }\n'
    "pub struct S;\n"
)
QUALIFIED_OPEN = {
    "s3 two gated globs in the body": TWO_TRAITS
    + f"mod p1 {{ {A} pub use crate::m::Tr; }}\nmod p2 {{ pub use crate::m::Tr; }}\nuse o::Oth as Tr;\n"
    + f"pub fn go() -> &'static str {{ use crate::p1::*; {A} use crate::p2::*; <S as Tr>::g() }}\n",
    "s4 one glob in the body that exports under a cfg": TWO_TRAITS
    + f"mod p1 {{ {A} pub use crate::m::Tr; }}\nuse o::Oth as Tr;\npub fn go() -> &'static str {{ use crate::p1::*; <S as Tr>::g() }}\n",
}


@pytest.mark.parametrize("source", list(QUALIFIED_OPEN.values()), ids=list(QUALIFIED_OPEN))
def test_a_trait_written_as_a_path_through_a_name_under_a_cfg_is_unresolved(make_repo, source):
    kind, _ = result_of(make_repo, source)
    assert kind == "unresolved"


def test_a_trait_written_as_a_path_that_certainly_names_it_keeps_its_edge(make_repo):
    """`<S as T2>::g()` after `use m::Tr as T2;` and `<S as Tr>::g()` after `use m::Tr;`: cargo `repo-impl` both ways."""
    assert result_of(make_repo, IN_M_OVERRIDE + "use m::Tr as T2;\npub fn go() -> &'static str { <S as T2>::g() }\n") == ("edge", IMPL_EDGE)
    assert result_of(make_repo, IN_M_OVERRIDE + "use m::Tr;\npub fn go() -> &'static str { <S as Tr>::g() }\n") == ("edge", IMPL_EDGE)


# ---- 5c. a 2015 crate is read by its own rules, wherever the walk reaches it
#
# r1: a 2015 dependency has `pub use m::Tr as _;` in `q`, where in 2015 `m` is the crate root's module and not `q::m`; the app (2021) implements
# `dep::q::m::Tr` for S and globs `dep::q::*`: cargo `ext-blanket` with the feature off and on. ripple read the path by 2018 rules.

DEP_2015 = {
    "dep/Cargo.toml": '[package]\nname = "dep"\nversion = "0.1.0"\nedition = "2015"\n',
    "dep/src/lib.rs": 'pub mod m { pub trait Tr { fn other() {} } }\npub mod q { pub use m::Tr as _; pub mod m { pub trait Tr { fn g() -> &\'static str { "qm-default" } } } }\n',
}


def test_an_as_underscore_of_a_2015_dependency_is_unresolved(make_repo, tmp_path_factory):
    source = (
        "mod k { impl dep::q::m::Tr for crate::S { fn g() -> &'static str { \"repo-impl\" } } }\npub struct S;\n"
        "pub mod v { use dep::q::*; use extblanket::Ext; pub fn go() -> &'static str { crate::S::g() } }\npub use v::go;\n"
    )
    cargo = foreign(tmp_path_factory) + 'dep = { path = "dep" }\n'
    refused(make_repo, source, rs.TRAIT_NOT_VISIBLE, cargo=cargo, caller="src/lib:v::go", files=DEP_2015)


# ---- 5d. a one-segment path, a cycle with a way, and the reason

def test_a_one_segment_alias_of_the_trait_keeps_its_edge_and_gives_no_false_reason(make_repo):
    """z3, z5: `pub use Tr as T5;` beside the trait (no cfg anywhere), then `use m::T5;` or `use crate::T5;`: cargo `repo-impl` both ways. It used to be
    refused with the reason CFG_UNKNOWN, which is false of a crate with no cfg."""
    z3 = (
        'pub mod m { pub trait Tr { fn g() -> &\'static str { "tr-default" } } impl Tr for super::S { fn g() -> &\'static str { "repo-impl" } } pub use Tr as T5; }\n'
        "pub struct S;\nuse m::T5;\n" + GO
    )
    z5 = (
        'pub trait Tr { fn g() -> &\'static str { "tr-default" } }\nimpl Tr for S { fn g() -> &\'static str { "repo-impl" } }\npub use Tr as T5;\npub struct S;\n'
        "pub mod v { use crate::T5; pub fn go() -> &'static str { crate::S::g() } }\npub use v::go;\n"
    )
    assert result_of(make_repo, z3) == ("edge", "src/lib:m::<S as Tr>::g")
    assert result_of(make_repo, z5, caller="src/lib:v::go") == ("edge", "src/lib:<S as Tr>::g")


def test_an_as_underscore_in_a_module_of_a_glob_cycle_is_unresolved(make_repo):
    """y_cycle: `p1` and `p2` glob each other and `p1` has `pub use m::Tr as _;`; the call globs `p2`: cargo `repo-impl` both ways. A COST, not a wrong
    answer: this kept its edge while the walk kept what it computed inside a cycle, and then the answer for a call depended on which call was asked
    first (review round 2, finding 4). A cycle is unresolved from every start now, whatever way it holds."""
    source = IN_M_OVERRIDE + "mod p1 { pub use crate::p2::*; pub use crate::m::Tr as _; }\nmod p2 { pub use crate::p1::*; }\nuse p2::*;\n" + GO
    kind, _ = result_of(make_repo, source)
    assert kind == "unresolved"


# ---- 5e. what the proof does not take on faith, though cargo agrees with the edge
#
# Each is a crate cargo builds and runs with `repo-impl` both ways (no wrong edge would be drawn); ripple leaves it unresolved because the one thing that
# would make it certain is not read: which of two things a name is when two globs give it, what a glob of a crate outside the repo may add, and a
# name under twin cfgs beside one that is there anyway. A cost, listed so that no change makes it a guess.

AMBIGUOUS = {
    "n1 two globs of one alias (m::Tr and another trait)": IN_M_OVERRIDE
    + "mod other { pub trait Oth { fn zz() {} } }\nmod p1 { pub use crate::m::Tr as T2; }\nmod p2 { pub use crate::other::Oth as T2; }\nuse p1::*;\nuse p2::*;\n" + GO,
    "n3 two globs of the own name, the other first": IN_M_OVERRIDE
    + "mod other { pub trait Oth { fn zz() {} } }\nmod p1 { pub use crate::m::Tr; }\nmod p2 { pub use crate::other::Oth as Tr; }\nuse p2::*;\nuse p1::*;\n" + GO,
    # g13: twin cfgs in one module beside a glob that gives the trait anyway
    "g13 twin gated re-exports beside an unconditional glob": IN_M_OVERRIDE
    + "mod p1 { pub use crate::m::Tr; }\n" + "mod p2 { " + A + " pub use crate::m::Tr;\n " + NA + " pub use extblanket::Ext as Tr; }\nuse p1::*;\nuse p2::*;\n" + GO,
    # p7: a module with the import under `a` and a pub glob of a crate outside: with `a` off the glob may be what gives the name
    "p7 a gated import beside a pub glob of a crate outside": IN_M_OVERRIDE
    + "mod p1 { pub use crate::m::Tr; }\nmod p2 { " + A + " pub use crate::m::Tr; pub use extblanket::globtr::*; }\nuse p1::*;\nuse p2::*;\n" + GO,
    "p7 the same by an alias": IN_M_OVERRIDE
    + "mod p1 { pub use crate::m::Tr as T2; }\nmod p2 { " + A + " pub use crate::m::Tr as T2; pub use extblanket::globtr::*; }\nuse p1::*;\nuse p2::*;\n" + GO,
    "o1 a glob of a crate outside the repo beside the glob that gives the alias": IN_M_OVERRIDE
    + "mod r { pub use crate::m::Tr as T2; }\nuse r::*;\nuse extblanket::globtr::*;\n" + GO,
    "o2 the same by the own name": IN_M_OVERRIDE + "mod r { pub use crate::m::Tr; }\nuse r::*;\nuse extblanket::globtr::*;\n" + GO,
    "o3 a glob of a crate outside the repo that has none of the names": IN_M_OVERRIDE
    + "mod r { pub use crate::m::Tr as T9; }\nuse r::*;\nuse extblanket::globempty::*;\n" + GO,
}


@pytest.mark.parametrize("source", list(AMBIGUOUS.values()), ids=list(AMBIGUOUS))
def test_a_trait_the_proof_cannot_prove_though_cargo_runs_it_is_unresolved(make_repo, tmp_path_factory, source):
    ext = tmp_path_factory.mktemp("extblanket")
    (ext / "src").mkdir()
    (ext / "Cargo.toml").write_text(EXT_CARGO)
    (ext / "src" / "lib.rs").write_text(EXT_LIB + "pub mod globtr { pub trait Tr { fn zz() {} } pub trait T2 { fn zz() {} } }\npub mod globempty { pub struct Nothing; }\n")
    cargo = FEATURES + f'[dependencies]\nextblanket = {{ path = "{ext.as_posix()}" }}\n'
    kind, _ = result_of(make_repo, source, cargo=cargo)
    assert kind == "unresolved"


def test_a_trait_named_in_a_path_is_proven_beside_a_glob_that_cannot_be_read(make_repo, tmp_path_factory):
    """`Tr::g(&S)` and `<S as Tr>::g(&S)` in a `mod tests { use super::*; use crate::sib::*; }` where `sib` globs a crate outside the repo and `super` has
    `use crate::m::Tr;` (the shape of icu_provider's tests): cargo `repo-impl` both ways. The name is written in the path, so the program that compiles has
    no second `Tr` for the glob to give, and the glob that is read gives the trait: an edge. (For a trait only brought into scope, no name is written, and the
    same unreadable glob leaves the call unresolved: o1 to o3.)"""
    ext = tmp_path_factory.mktemp("extblanket")
    (ext / "src").mkdir()
    (ext / "Cargo.toml").write_text(EXT_CARGO)
    (ext / "src" / "lib.rs").write_text(EXT_LIB + "pub mod globempty { pub struct Nothing; }\n")
    cargo = FEATURES + f'[dependencies]\nextblanket = {{ path = "{ext.as_posix()}" }}\n'
    two = (
        'mod m { pub trait Tr { fn g(&self) -> &\'static str { "tr-default" } } impl Tr for super::S { fn g(&self) -> &\'static str { "repo-impl" } } }\n'
        "pub struct S;\npub mod sib { pub use extblanket::globempty::*; }\n"
    )
    body = "pub mod outer { use crate::m::Tr; pub mod tests { use super::*; use crate::sib::*; pub fn go() -> &'static str { struct Z; %s } } }\npub use outer::tests::go;\n"
    for call in ("Tr::g(&crate::S)", "<crate::S as Tr>::g(&crate::S)"):
        kind, _ = result_of(make_repo, two + body % call, cargo=cargo, caller="src/lib:outer::tests::go")
        assert kind == "edge", call


def test_a_module_and_an_imported_function_of_one_name_leave_the_module_on_the_path(make_repo):
    """combine's shape: `pub mod parser` and `use crate::parser::function::parser;` (a function: the value namespace) in one module, then
    `use crate::parser::Tr;`. The import brings nothing into the type namespace (an item of the name is there: E0255 otherwise), so the path of the
    other import goes through the module: cargo `repo-impl` both ways. Reading the function's import as a second meaning of `parser` made the
    walk meet itself and refuse the call."""
    source = (
        "pub mod parser { pub trait Tr { fn g() -> &'static str { \"tr-default\" } } impl Tr for super::S { fn g() -> &'static str { \"repo-impl\" } } "
        "pub mod function { pub fn parser() {} } }\npub struct S;\nuse crate::parser::function::parser;\nuse crate::parser::Tr;\n" + GO + "pub fn other() { parser(); }\n"
    )
    assert result_of(make_repo, source) == ("edge", "src/lib:parser::<S as Tr>::g")


def test_a_private_glob_does_not_bring_an_alias_to_the_modules_that_glob_it(make_repo, tmp_path_factory):
    """`mod p { use crate::q::*; }` is private to `p`: `use p::*;` brings nothing, so the trait is not in scope under `T2`: cargo `ext-blanket` both ways."""
    source = priv("mod q { pub use crate::m::Tr as T2; }\nmod p { use crate::q::*; }\nuse p::*;\n")
    refused(make_repo, source, rs.TRAIT_NOT_VISIBLE, cargo=foreign(tmp_path_factory))


def test_a_trait_written_as_a_path_to_its_functions_is_a_route_too(make_repo, tmp_path_factory):
    """`Tr::g(&S)` where `Tr` is `o::Oth` imported as `Tr` and, in the body, `use crate::p1::*;` brings `m::Tr` under `a` (both traits have an impl for S):
    cargo `oth-impl` with the feature off, `repo-impl` with it on, so the name does not certainly mean `m::Tr`. The unconditional alias is an edge."""
    two = (
        'mod m { pub trait Tr { fn g(&self) -> &\'static str { "tr-default" } } impl Tr for super::S { fn g(&self) -> &\'static str { "repo-impl" } } }\n'
        'mod o { pub trait Oth { fn g(&self) -> &\'static str { "oth-default" } } impl Oth for super::S { fn g(&self) -> &\'static str { "oth-impl" } } }\n'
        "pub struct S;\n"
    )
    gated = two + f"mod p1 {{ {A} pub use crate::m::Tr; }}\nuse o::Oth as Tr;\npub fn go() -> &'static str {{ use crate::p1::*; Tr::g(&S) }}\n"
    plain = two + "use m::Tr as T2;\npub fn go() -> &'static str { T2::g(&S) }\n"
    kind, _ = result_of(make_repo, gated)
    assert kind == "unresolved"
    assert result_of(make_repo, plain) == ("edge", "src/lib:m::Tr::g")


def test_a_2015_dependency_that_renames_a_trait_is_unresolved(make_repo, tmp_path_factory):
    """r3: the same dependency with `pub use m::Tr as T2;` (no `_`): cargo `ext-blanket` both ways."""
    files = dict(DEP_2015)
    files["dep/src/lib.rs"] = files["dep/src/lib.rs"].replace("pub use m::Tr as _;", "pub use m::Tr as T2;")
    source = (
        "mod k { impl dep::q::m::Tr for crate::S { fn g() -> &'static str { \"repo-impl\" } } }\npub struct S;\n"
        "pub mod v { use dep::q::*; use extblanket::Ext; pub fn go() -> &'static str { crate::S::g() } }\npub use v::go;\n"
    )
    cargo = foreign(tmp_path_factory) + 'dep = { path = "dep" }\n'
    refused(make_repo, source, rs.TRAIT_NOT_VISIBLE, cargo=cargo, caller="src/lib:v::go", files=files)


def test_a_trait_behind_a_name_the_call_cannot_read_is_not_said_to_be_under_a_cfg(make_repo):
    """The reason for a private way is the one about scope, not the cfg one."""
    kind, got = result_of(make_repo, priv("mod q { pub use crate::m::Tr as _; }\nmod p { use crate::q::*; }\nuse p::*;\n"))
    assert (kind, got) == ("unresolved", rs.TRAIT_NOT_VISIBLE)


# ---- 6. review round 2 (cases of /tmp/momus-w4-rename2): what the proof does with source it did not read, and what it keeps from one question to the next
#
# Every crate below was built and run with cargo 1.99.1, with no feature and with `--features a`; the build that prints `ext-blanket` (or `oth-impl`)
# is the one an edge would be wrong about. Each is a case where the proof used to answer an edge and now answers unresolved.

DEPT = '[package]\nname="dep"\nversion="0.1.0"\nedition="2021"\n[features]\na=[]\n'
DEPL = 'pub trait Tr { fn g() -> &\'static str { "d" } }\n'
OTHER = "impl o::Oth for S { fn g() -> &'static str { \"oth-impl\" } }\nmod o { pub trait Oth { fn g() -> &'static str; } }\n"
VGO = "pub fn go() -> &'static str { crate::S::g() }"
UNIX = {"src/unix.rs": "pub use extblanket::Ext as Tr;\n", "src/windows.rs": "pub use extblanket::Ext as Tr;\n"}
RENAMED_T2 = "mod r { pub use crate::m::Tr as T2; }\nuse q::T2;\nuse r::*;\n"


def seen_by_cargo(make_repo, tmp_path_factory, source, files=None, extra="", caller="src/lib:go"):
    return result_of(make_repo, source, cargo=foreign(tmp_path_factory) + extra, caller=caller, files=files)


UNREAD_MOD = {
    # sys1: an ordinary platform module, its files exist but under names ripple does not read (`cfg_attr` paths); cargo `ext-blanket` both ways
    "sys1 cfg_attr paths, the name beside a glob that gives the trait": (
        IN_M_OVERRIDE + '#[cfg_attr(unix, path = "unix.rs")] #[cfg_attr(windows, path = "windows.rs")] mod sys;\nmod r { pub use crate::m::Tr; }\nuse sys::Tr;\nuse r::*;\n' + GO,
        UNIX,
    ),
    # ur1, ur2: `#[cfg_attr(all(), path = ..)]` is true, the file it names is not the one ripple looks for
    "ur1 cfg_attr(all(), path)": (
        IN_M_OVERRIDE + '#[cfg_attr(all(), path = "q2.rs")] mod q;\nmod r { pub use crate::m::Tr; }\nuse q::Tr;\nuse r::*;\n' + GO,
        {"src/q2.rs": "pub use extblanket::Ext as Tr;\n"},
    ),
    "ur2 the same by an alias": (
        IN_M_OVERRIDE + '#[cfg_attr(all(), path = "q2.rs")] mod q;\n' + RENAMED_T2 + GO,
        {"src/q2.rs": "pub use extblanket::Ext as T2;\n"},
    ),
    # ur4: the default file exists (`q.rs`), but with `a` the module is `q2.rs`: cargo `repo-impl` off, `ext-blanket` on
    "ur4 a file that exists under the default name": (
        IN_M_OVERRIDE + '#[cfg_attr(feature = "a", path = "q2.rs")] mod q;\n' + RENAMED_T2 + GO,
        {"src/q.rs": "pub use crate::m::Tr as T2;\n", "src/q2.rs": "pub use extblanket::Ext as T2;\n"},
    ),
    # sys4, sys5: the unread module has a struct of the name, which shadows the glob's trait
    "sys4 the module holds a struct of the own name": (
        IN_M_OVERRIDE + '#[cfg_attr(unix, path = "unix.rs")] mod sys;\nmod r { pub use crate::m::Tr; }\nuse sys::Tr;\nuse r::*;\n' + GO,
        {"src/unix.rs": "pub struct Tr;\n"},
    ),
    "sys5 the same by an alias": (
        IN_M_OVERRIDE + '#[cfg_attr(unix, path = "unix.rs")] mod sys;\nmod r { pub use crate::m::Tr as T2; }\nuse sys::T2;\nuse r::*;\n' + GO,
        {"src/unix.rs": "pub struct T2;\n"},
    ),
    # ur5: the module's own name is shadowed by a glob's module of the name: the own (unread) one wins
    "ur5 the unread module beside a glob's module of its name": (
        IN_M_OVERRIDE + '#[cfg_attr(all(), path = "q2.rs")] mod q;\nmod r { pub mod q { pub use crate::m::Tr as T2; } }\nuse r::*;\nuse q::T2;\n' + GO,
        {"src/q2.rs": "pub use extblanket::Ext as T2;\n"},
    ),
    # pe4: a `#[path]` with an escape in its string, which ripple reads as written
    "pe4 an escape in the path": (
        IN_M_OVERRIDE + '#[path = "q\\x32.rs"] mod q;\n' + RENAMED_T2 + GO,
        {"src/q2.rs": "pub use extblanket::Ext as T2;\n"},
    ),
    # pe5: a `#[path]` that names a file outside the tree ripple walks (here one that is not there at all)
    "pe5 a path outside the tree": (IN_M_OVERRIDE + '#[path = "../../shared_q.rs"] mod q;\n' + RENAMED_T2 + GO, {}),
    # a module that ripple reads from a file that no `mod` it can follow names, as a plain `mod q;` with no file
    "a mod that names no file": (IN_M_OVERRIDE + "mod q;\n" + RENAMED_T2 + GO, {}),
}


@pytest.mark.parametrize("source, files", list(UNREAD_MOD.values()), ids=list(UNREAD_MOD))
def test_a_step_through_a_module_ripple_did_not_read_is_unknown_not_nothing(make_repo, tmp_path_factory, source, files):
    """The import of a module that ripple could not read is not "an import that brings nothing": the glob beside it must not win the name."""
    kind, got = seen_by_cargo(make_repo, tmp_path_factory, source, files)
    assert kind == "unresolved", got


def test_an_unread_module_of_the_name_makes_a_qualified_trait_path_unknown(make_repo, tmp_path_factory):
    """ur6: `<S as Tr>::g()` with `use r::*;` (a module `q` there has `Tr`) and `use q::Tr;` of the own module `q`, which is `q2.rs` (`pub use crate::o::Oth
    as Tr;`): cargo `oth-impl` both ways, the edge to `m::Tr` is wrong."""
    source = (
        IN_M_OVERRIDE + OTHER + '#[cfg_attr(all(), path = "q2.rs")] mod q;\nmod r { pub mod q { pub use crate::m::Tr; } }\nuse r::*;\nuse q::Tr;\n'
        "pub fn go() -> &'static str { <S as Tr>::g() }\n"
    )
    kind, got = seen_by_cargo(make_repo, tmp_path_factory, source, {"src/q2.rs": "pub use crate::o::Oth as Tr;\n"})
    assert kind == "unresolved", got


def test_an_unread_module_of_a_dependency_makes_the_path_through_it_unknown(make_repo, tmp_path_factory):
    """pe9: the path is `dep2::sys::T2` and `sys` is `unix.rs` of the dependency under a `cfg_attr` path: cargo `ext-blanket` both ways."""
    files = {
        "dep2/Cargo.toml": DEPT.replace('"dep"', '"dep2"'),
        "dep2/src/lib.rs": '#[cfg_attr(unix, path = "unix.rs")] pub mod sys;\n',
        "dep2/src/unix.rs": "pub use extblanket::Ext as T2;\n",
    }
    source = IN_M_OVERRIDE + "mod r { pub use crate::m::Tr as T2; }\nuse dep2::sys::T2;\nuse r::*;\n" + GO
    kind, got = seen_by_cargo(make_repo, tmp_path_factory, source, files, extra='dep2 = { path = "dep2" }\n')
    assert kind == "unresolved", got


def test_an_import_of_a_function_still_leaves_the_glob_to_give_the_trait(make_repo):
    """pe11: `use f::T2;` names a function (the value namespace), every module is read and the name is found there: it brings nothing into the type
    namespace, and `use r::*;` gives `T2`: cargo `repo-impl` both ways. The unread-module rule must not lose this edge."""
    source = IN_M_OVERRIDE + "mod f { pub fn T2() {} }\nmod r { pub use crate::m::Tr as T2; }\nuse f::T2;\nuse r::*;\n" + GO
    assert result_of(make_repo, source) == ("edge", IMPL_EDGE)


def test_a_private_type_beside_a_public_function_of_one_name_leaves_the_glob_to_give_the_trait(make_repo):
    """x1: `mod f { struct T2 {} pub fn T2() {} }`, `use f::T2;` (the function: the private struct cannot be imported) and `use r::*;` where `T2` is the trait:
    cargo `repo-impl` both ways. The private name is on the path but not readable from here, and that is the end of an import, not a step that fails."""
    source = IN_M_OVERRIDE + "mod f { struct T2 {} pub fn T2() {} }\nmod r { pub use crate::m::Tr as T2; }\nuse f::T2;\nuse r::*;\n" + GO
    assert result_of(make_repo, source) == ("edge", IMPL_EDGE)


def test_an_extern_crate_alias_under_a_cfg_is_conditional_where_it_is_written(make_repo, tmp_path_factory):
    """x2c: `#[cfg(a)] extern crate dep as y;` and `use y::Tr as _;` in the root, the call outside the cfg: with `a` off there is no `y` (cargo does not
    build), with it on `repo-impl`. The name exists only under a cfg the call is not under: unresolved, as for any name that does."""
    source = A + " extern crate dep as y;\n" + IMPL_DEP + "use y::Tr as _;\npub fn go() -> &'static str { S::g() }\n"
    assert seen_by_cargo(make_repo, tmp_path_factory, source, DEP_Y, extra='dep = { path = "dep" }\n') == ("unresolved", rs.CFG_UNKNOWN)


DEP_Y = {"dep/Cargo.toml": DEPT, "dep/src/lib.rs": DEPL}
IMPL_DEP = "pub struct S;\nimpl dep::Tr for S { fn g() -> &'static str { \"repo-impl\" } }\n"


def y_twins(use, first="not"):
    """The extern prelude name `y` under twin cfgs, used in the module `v`: cargo `ext-blanket` with `a` off, `repo-impl` with it on."""
    gate = (NA + " extern crate extblanket as y;\n" + A + " extern crate dep as y;\n") if first == "not" else (A + " extern crate dep as y;\n" + NA + " extern crate extblanket as y;\n")
    return gate + IMPL_DEP + "pub mod v { " + use + " " + VGO + " }\npub use v::go;\n"


Y_TWINS = {
    "xc1 as _": y_twins("use y::Tr as _;"),
    "xc4 as T7": y_twins("use y::Tr as T7;"),
    "xc5 a global path": y_twins("use ::y::Tr as _;"),
    "xc3 the own name": y_twins("use y::Tr;"),
    "xc6 a glob of the crate": y_twins("use y::*;"),
    "xc2 the two lines swapped": y_twins("use y::Tr as _;", first="a"),
}


@pytest.mark.parametrize("source", list(Y_TWINS.values()), ids=list(Y_TWINS))
def test_an_extern_crate_alias_under_a_cfg_is_conditional_from_every_module(make_repo, tmp_path_factory, source):
    """The root's `#[cfg(..)] extern crate .. as y;` names `y` in every module of the crate, and which crate it is depends on the build."""
    kind, got = seen_by_cargo(make_repo, tmp_path_factory, source, DEP_Y, extra='dep = { path = "dep" }\n', caller="src/lib:v::go")
    assert (kind, got) == ("unresolved", rs.CFG_UNKNOWN)  # the cfg is why, and the reason says so


def test_a_qualified_trait_path_through_a_gated_extern_crate_alias_is_unknown(make_repo, tmp_path_factory):
    """xc7: `<crate::S as y::Tr>::g()` where `y` is `extblanket` (off) or `dep` (on): cargo `ext-blanket` off, `repo-impl` on."""
    source = y_twins("").replace(VGO, "pub fn go() -> &'static str { <crate::S as y::Tr>::g() }")
    kind, got = seen_by_cargo(make_repo, tmp_path_factory, source, DEP_Y, extra='dep = { path = "dep" }\n', caller="src/lib:v::go")
    assert (kind, got) == ("unresolved", rs.CFG_UNKNOWN)


def test_a_gated_extern_crate_alias_over_a_dependency_of_the_name_is_unknown(make_repo, tmp_path_factory):
    """xc8b: a Cargo dependency `y` (the crate `yb`, which re-exports `extblanket::Ext` as `Tr`) and `#[cfg(a)] extern crate dep as y;`: with `a` the item
    is the name, without it the dependency: cargo `ext-blanket` off, `repo-impl` on."""
    files = {
        **DEP_Y,
        "yb/Cargo.toml": '[package]\nname="yb"\nversion="0.1.0"\nedition="2021"\n[dependencies]\n' + foreign(tmp_path_factory).split("[dependencies]\n")[1],
        "yb/src/lib.rs": "pub use extblanket::Ext as Tr;\n",
    }
    source = A + " extern crate dep as y;\n" + IMPL_DEP + "pub mod v { use y::Tr as _; " + VGO + " }\npub use v::go;\n"
    kind, got = seen_by_cargo(make_repo, tmp_path_factory, source, files, extra='dep = { path = "dep" }\ny = { path = "yb", package = "yb" }\n', caller="src/lib:v::go")
    assert (kind, got) == ("unresolved", rs.CFG_UNKNOWN)


def dep2_files(lib):
    return {"dep/Cargo.toml": DEPT, "dep/src/lib.rs": DEPL, "dep2/Cargo.toml": DEPT.replace('"dep"', '"dep2"') + '[dependencies]\ndep = { path = "../dep" }\n', "dep2/src/lib.rs": lib}


DEP2_ROOT_CFG = {
    "rt1 a rename": ('#![cfg(feature = "a")]\npub use dep::Tr as T2;\n'),
    "rt2 the own name": ('#![cfg(feature = "a")]\npub use dep::Tr;\n'),
    "rt3 as _": ('#![cfg(feature = "a")]\npub use dep::Tr as _;\n'),
    "rt4 a cfg_attr that adds a cfg": ('#![cfg_attr(all(), cfg(feature = "a"))]\npub use dep::Tr as T2;\n'),
}


@pytest.mark.parametrize("lib", list(DEP2_ROOT_CFG.values()), ids=list(DEP2_ROOT_CFG))
def test_a_dependency_root_under_an_inner_cfg_is_a_conditional_step(make_repo, tmp_path_factory, lib):
    """With `a` off the dependency is an empty crate and `use dep2::*;` still compiles: cargo `ext-blanket` off, `repo-impl` on."""
    source = IMPL_DEP + "use dep2::*;\n" + NA + " use extblanket::Ext;\npub fn go() -> &'static str { S::g() }\n"
    extra = 'dep = { path = "dep" }\ndep2 = { path = "dep2" }\n'
    kind, got = seen_by_cargo(make_repo, tmp_path_factory, source, dep2_files(lib), extra=extra)
    assert kind == "unresolved", got


def test_a_dependency_root_under_only_inert_inner_attributes_keeps_its_edge(make_repo, tmp_path_factory):
    """`#![no_std]`, `#![deny(missing_docs)]` and `#![cfg_attr(docsrs, feature(doc_cfg))]` do not make the crate's items conditional: cargo `repo-impl`
    both ways."""
    lib = '#![no_std]\n#![deny(missing_docs)]\n#![cfg_attr(docsrs, feature(doc_cfg))]\npub use dep::Tr as T2;\n'
    source = IMPL_DEP + "use dep2::*;\npub fn go() -> &'static str { S::g() }\n"
    extra = 'dep = { path = "dep" }\ndep2 = { path = "dep2" }\n'
    kind, got = seen_by_cargo(make_repo, tmp_path_factory, source, dep2_files(lib), extra=extra)
    assert (kind, got) == ("edge", "src/lib:<S as Tr>::g"), got


def ring(call_in_a, b_first=False, qualified=False):
    """`a` has the trait as `_` and globs `b`, `b` globs `a` and holds `go`; the extra call in `a` is one more question to ask: cargo `repo-impl`."""
    call = "crate::S::g()" if not qualified else "<crate::S as crate::b::Tr>::g()"
    a = "pub mod a { pub use crate::m::Tr as _; pub use crate::b::*; %s }\n" % ("pub fn ga_go() -> &'static str { crate::S::g() }" if call_in_a else "")
    b = "pub mod b { pub use crate::a::*; pub fn go() -> &'static str { %s } }\n" % call
    head = IN_M_OVERRIDE.replace("mod m", "pub mod m")
    return head + (b + a if b_first else a + b)


def test_the_answer_for_a_call_does_not_depend_on_which_call_is_asked_first(make_repo):
    """ord_*: a glob cycle `a` <-> `b`. The tip answered an edge for `b::go` when `a` had no call, lost it when a call was added in `a`, and had it again
    with `mod b` written first. A cycle is unresolved from every start: the three answers are one."""
    answers = {
        "no call in a": result_of(make_repo, ring(False), caller="src/lib:b::go"),
        "a call in a": result_of(make_repo, ring(True), caller="src/lib:b::go"),
        "b written first": result_of(make_repo, ring(True, b_first=True), caller="src/lib:b::go"),
    }
    assert len(set(answers.values())) == 1, answers
    assert next(iter(answers.values()))[0] == "unresolved"


def test_a_qualified_path_in_a_glob_cycle_is_answered_the_same_whichever_call_comes_first(make_repo):
    """ord2: `<crate::S as crate::b::Tr>::g()` in `b` (a trait of the glob cycle): the same three questions, one answer."""
    answers = {
        "no call in a": result_of(make_repo, ring(False, qualified=True), caller="src/lib:b::go"),
        "a call in a": result_of(make_repo, ring(True, qualified=True), caller="src/lib:b::go"),
        "b written first": result_of(make_repo, ring(True, b_first=True, qualified=True), caller="src/lib:b::go"),
    }
    assert len(set(answers.values())) == 1, answers


AT_USE = {
    "at2 a use": ("#[pm::swap] use m::Tr;\n", "pub fn go() -> &'static str { <S as Tr>::g() }\n", "use crate::o::Oth as Tr;"),
    "at3 a pub use behind a glob": ("mod q { #[pm::swap] pub use crate::m::Tr; }\nuse q::*;\n", "pub fn go() -> &'static str { <S as Tr>::g() }\n", "pub use crate::o::Oth as Tr;"),
}


@pytest.mark.parametrize("head, call, emits", list(AT_USE.values()), ids=list(AT_USE))
def test_an_attribute_macro_on_a_use_makes_the_import_unknown_for_a_qualified_path(make_repo, tmp_path_factory, head, call, emits):
    """The macro `pm::swap` emits `emits` in place of the `use` (here `Oth`, whose impl for `S` answers `oth-impl`): cargo `oth-impl` both ways, so
    the path `<S as Tr>` cannot be read as written."""
    files = {
        "pm/Cargo.toml": '[package]\nname="pm"\nversion="0.1.0"\nedition="2021"\n[lib]\nproc-macro=true\n',
        "pm/src/lib.rs": "use proc_macro::TokenStream;\n#[proc_macro_attribute] pub fn swap(_a: TokenStream, _i: TokenStream) -> TokenStream { \"%s\".parse().unwrap() }\n" % emits,
    }
    source = IN_M_OVERRIDE + OTHER + head + call
    kind, got = seen_by_cargo(make_repo, tmp_path_factory, source, files, extra='pm = { path = "pm" }\n')
    assert (kind, got) == ("unresolved", rs.TRAIT_PATH_UNSURE)  # not a cfg: the reason must not say one


def test_the_reason_is_a_cfg_only_when_a_cfg_is_why(make_repo, tmp_path_factory):
    """rs1, rs3: the name `T2` is declared under twin cfgs (two structs) or a gated glob brings a struct `T2`, and the trait is in scope in no build
    (cargo `ext-blanket` both ways): the reason is the scope one, as on main, not CFG_UNKNOWN."""
    twins = IN_M_OVERRIDE + f"mod w {{ pub use crate::m::Tr as T2; }}\nmod o {{ pub struct P; pub struct Q; }}\n{A} use o::P as T2;\n{NA} use o::Q as T2;\n" + EXTU + GO
    gated_glob = IN_M_OVERRIDE + f"mod w {{ pub use crate::m::Tr as T2; }}\nmod o {{ pub struct T2; }}\n{A} use o::*;\nuse extblanket::globempty::*;\n" + EXTU + GO
    ext = tmp_path_factory.mktemp("extblanket")
    (ext / "src").mkdir()
    (ext / "Cargo.toml").write_text(EXT_CARGO)
    (ext / "src" / "lib.rs").write_text(EXT_LIB + "pub mod globempty { pub struct Nothing; }\n")
    cargo = FEATURES + f'[dependencies]\nextblanket = {{ path = "{ext.as_posix()}" }}\n'
    for source in (twins, gated_glob):
        assert result_of(make_repo, source, cargo=cargo) == ("unresolved", rs.TRAIT_NOT_VISIBLE)


def test_a_reason_stays_a_cfg_when_a_gated_twin_is_the_trait(make_repo, tmp_path_factory):
    """The twins `#[cfg(a)] use m::Tr as T2; #[cfg(not(a))] use o::P as T2;` and no other way to the trait: whether the trait is in scope depends on the cfg."""
    source = IN_M_OVERRIDE + f"mod o {{ pub struct P; }}\n{A} use m::Tr as T2;\n{NA} use o::P as T2;\n" + GO
    assert result_of(make_repo, source) == ("unresolved", rs.CFG_UNKNOWN)


EXTERN_COSTS = {
    # xc10: `extern crate self as app;` in the root names the crate itself: cargo `repo-impl` both ways
    "xc10 extern crate self as app": ("pub mod m { pub trait Tr { fn g() -> &'static str { \"tr-default\" } } impl Tr for super::S { fn g() -> &'static str { \"repo-impl\" } } }\npub struct S;\nextern crate self as app;\nuse app::m::Tr;\n" + GO, "src/lib:m::<S as Tr>::g", None),
    # xc12: the plain `extern crate dep;` of the root and a path that begins at it: cargo `repo-impl` both ways
    "xc12 a plain extern crate and a qualified path": ("extern crate dep;\n" + IMPL_DEP + "pub fn go() -> &'static str { <S as dep::Tr>::g() }\n", "src/lib:<S as Tr>::g", DEP_Y),
    "a plain extern crate and a use of it": ("extern crate dep;\n" + IMPL_DEP + "use dep::Tr;\n" + GO, "src/lib:<S as Tr>::g", DEP_Y),
}


@pytest.mark.parametrize("source, callee, files", list(EXTERN_COSTS.values()), ids=list(EXTERN_COSTS))
def test_a_path_that_begins_at_a_plain_extern_crate_of_the_root_keeps_its_edge(make_repo, source, callee, files):
    cargo = FEATURES + ('[dependencies]\ndep = { path = "dep" }\n' if files else "")
    assert result_of(make_repo, source, cargo=cargo, files=files) == ("edge", callee)


# ---- review round 3: what a mutation of each step of the proof showed no test held

DIAMOND = {
    "m0": "pub use crate::m4::*;",
    "m1": "pub use crate::m2::*; pub use crate::m0::*;",
    "m2": "pub use crate::m::Tr as T2;",
    "m4": "pub use crate::m0::*; pub use crate::m1::*; pub fn go4() { <crate::S as T2>::g(); }",
    "v0": "pub use crate::m4::*; pub fn go() { <crate::S as T2>::g(); }",
}


def diamond(order):
    return IN_M_OVERRIDE.replace("mod m", "pub mod m") + "".join(f"pub mod {name} {{ {DIAMOND[name]} }}\n" for name in order)


def test_a_diamond_of_glob_cycles_is_answered_the_same_in_every_order_the_modules_are_written_in(make_repo):
    """ord3: m4 and m0 glob each other, m1 globs both and m2 (the trait as `T2`), and m4 globs m1: the cycle m0, m4, m1 is entered from m4 first or
    from m1 first. A question inside a cycle that is asked again before the cycle is closed must say it is in the cycle, else it keeps an answer that
    depends on the walk (an edge for `m4::go4` when `m0` is written before `m1`, none when `m4` is). Cargo builds all of them, `tr-impl` whatever the order."""
    names = list(DIAMOND)
    orders = [names[i:] + names[:i] for i in range(len(names))] + [names[::-1], ["m0", "m1", "m2", "v0", "m4"], ["m4", "m1", "m0", "m2", "v0"]]
    answers = {}
    for order in orders:
        for caller in ("src/lib:m4::go4", "src/lib:v0::go"):
            answers.setdefault(caller, set()).add(result_of(make_repo, diamond(order), caller=caller))
    assert all(len(a) == 1 for a in answers.values()), answers
    assert all(next(iter(a))[0] == "unresolved" for a in answers.values()), answers


def test_a_crate_the_manifest_does_not_name_is_unknown_not_nothing(make_repo):
    """pq6: `use zzcrate::Ext as Tr;` beside `use r::*;` (which brings the repo trait `Tr`). ripple finds no crate `zzcrate` in Cargo.toml, and cargo can be
    given one that is not there (`--extern` in RUSTFLAGS or a config file), which makes the explicit import the name: it beats the glob, and the call
    runs `Ext`'s function, not the repo's (the review-3 fuzzer, which builds with rustc and `--extern`, met this in 9 crates). Not found is unknown."""
    source = IN_M_OVERRIDE + "mod r { pub use crate::m::Tr; }\nuse zzcrate::Ext as Tr;\nuse r::*;\n" + GO
    assert result_of(make_repo, source) == ("unresolved", rs.TRAIT_NOT_VISIBLE)


FN_ONLY = {
    "an import of a function": "use f::T2;\n",
    "a glob that has a function of the name": "use f::*;\n",
}


@pytest.mark.parametrize("head", list(FN_ONLY.values()), ids=list(FN_ONLY))
def test_a_path_to_a_name_that_is_only_a_function_leaves_the_glob_to_give_the_trait(make_repo, head):
    """pq16, pq17: the root has a function `T2` (by an import or a glob), `mod v` imports `crate::T2` (so the function, the type namespace has no `T2` there)
    and globs `r`, where `T2` is the trait: cargo `tr-impl` both ways. The name is found in another namespace, so the import brings nothing here."""
    source = (
        IN_M_OVERRIDE + "mod f { pub fn T2() {} }\n" + head + "mod r { pub use crate::m::Tr as T2; }\n"
        "mod v { use crate::T2; use crate::r::*; use crate::S; pub fn go() -> &'static str { S::g() } }\npub use v::go;\n"
    )
    assert result_of(make_repo, source, caller="src/lib:v::go") == ("edge", IMPL_EDGE)


def test_the_own_root_under_an_inner_cfg_does_not_make_its_own_extern_crate_self_conditional(make_repo):
    """pq8: `#![cfg(feature = "a")]` at the top of the crate and `extern crate self as app;`: the call is in the crate, so it is built only when the
    root is (cargo `tr-impl` with `a`; without it the crate is empty and the program does not link). The gated root is a step only from another crate."""
    source = '#![cfg(feature = "a")]\nextern crate self as app;\n' + IN_M_OVERRIDE + "use app::m::Tr as T2;\n" + GO
    assert result_of(make_repo, source) == ("edge", IMPL_EDGE)
