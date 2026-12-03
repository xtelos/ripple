"""The three leftovers of the JS resolver twins work: a written extension Node's require has no loader for, the four extensions
esbuild does not add, and an earlier `paths` target that is itself `a/x.json`.

Every answer was run through the real toolchain before it was written down (Node 24.0.1 `createRequire(...)` for require and a `.mjs`
importer for ESM, esbuild 0.28.0 `--bundle --metafile`, Vite 7.3 `build` in library mode with `configFile: false`, TypeScript 6.0.3
`--traceResolution` with moduleResolution bundler). The table at the end is what each tool loaded for each shape, as the scratch script
`gen_table.py` recorded it, and `test_every_answer_agrees_with_every_tool_that_applies` holds ripple to it: an edge only where every tool
that applies loads that file, a `package` only where none runs a file of the repo as code, a `missing` only where none loads anything.

What the runs showed, written extension (`./data.EXT` from a `.js` importer; the same from a `.ts` importer):

  - `.json`: Node's require, esbuild, Vite and tsc all load it as data. A package.
  - every other extension: Node's require runs the file as JavaScript (it ran `exports.marker = 1` in a `.txt`, `.svg`, `.png`, `.css`,
    `.html`, `.md`, `.graphql`, `.wasm`, `.json5`, `.JSON` and `.TXT`, and loads a `.node` as a native addon). esbuild loads `.css` and `.txt` as
    data, refuses `.svg`, `.png`, `.html`, `.md`, `.graphql`, `.wasm`, `.node` and `.json5` ("No loader is configured") and every
    upper-case extension (its loader table is case sensitive). Vite takes `.svg`, `.png`, `.txt`, `.css`, `.html` and `.md` as assets
    and reads `.graphql`, `.wasm`, `.node`, `.json5`, `.JSON` as JavaScript (it fails when the file does not parse). tsc resolves none of them.
    Node's ESM `import` refuses every extension but `.json` (and then asks for an import attribute). So no extension but `.json` is proven
    data, and `.svg` and `.png` are no exception: Node's require runs a file of that name as JavaScript, and a bundler that is given a
    loader for it may turn it into anything. The cost is that a call through `import logo from './logo.svg'` is unresolved where it was
    outside the repo (see the pull request for the count on the corpora).

What the runs showed, the four extensions (`./lib` from a `.js` or `.ts` importer): esbuild adds none of `.mjs`, `.cjs`, `.mts`, `.cts`
(`./lib` beside only `lib.mjs` fails to resolve), tsc and Node's require add none either. Vite adds `.mjs` and `.mts` (its
`resolve.extensions`, after the path as written and before the directory) and, in `vite build` only, `.cjs` as the last thing it tries
(the commonjs plugin's extension list is `.js .cjs`): `./lib` beside only `lib.cjs` loads it, beside any other file or directory index it
loads that. Nothing adds `.cts`. A `.mjs` beside a `.ts` is not what the build makes of the `.ts` (that is `.js`), so a TypeScript importer
that names `./lib` beside `lib.ts` and `lib.mjs` is two files: Vite loads `lib.mjs`, tsc and esbuild `lib.ts`.
"""

import json

import pytest

from ripple.indexer import find_source_files
from ripple.profile import JAVASCRIPT, TYPESCRIPT
from ripple.ts_modules import ModuleMap

EXPORT = "export function f() {}\n"
REAL_CONTENT = {".svg": '<svg xmlns="http://www.w3.org/2000/svg"></svg>\n', ".png": "\x89PNG\r\n", ".txt": "hello\n", ".css": "a { color: red }\n"}
CONFIGS = {
    None: {},
    "jsbase": {"jsconfig.json": json.dumps({"compilerOptions": {"baseUrl": "src"}})},
    "tsbase": {"tsconfig.json": json.dumps({"compilerOptions": {"baseUrl": "src", "allowJs": True}})},
    "paths-ab-js": {"jsconfig.json": json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["a/*", "b/*"]}}})},
    "paths-ab-ts": {"tsconfig.json": json.dumps({"compilerOptions": {"baseUrl": ".", "allowJs": True, "paths": {"@/*": ["a/*", "b/*"]}}})},
    "paths-exact-js": {"jsconfig.json": json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/x": ["a/x.json", "b/x.js"]}}})},
    "paths-exact-ts": {"tsconfig.json": json.dumps({"compilerOptions": {"baseUrl": ".", "allowJs": True, "paths": {"@/x": ["a/x.json", "b/x.ts"]}}})},
    "paths-exact-ts-nojson": {
        "tsconfig.json": json.dumps({"compilerOptions": {"baseUrl": ".", "allowJs": True, "resolveJsonModule": False, "paths": {"@/x": ["a/x.json", "b/x.ts"]}}})
    },
    "paths-wild-json-js": {"jsconfig.json": json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["a/*.json", "b/*"]}}})},
    "paths-empty-first-js": {"jsconfig.json": json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/x": ["c/x.json", "a/x.json", "b/x.js"]}}})},
    "paths-code-first-js": {"jsconfig.json": json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/x": ["b/x.js", "a/x.json"]}}})},
    "paths-css-js": {"jsconfig.json": json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/x": ["a/x.css", "b/x.js"]}}})},
    "paths-txt-js": {"jsconfig.json": json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/x": ["a/x.txt", "b/x.js"]}}})},
    "paths-svg-js": {"jsconfig.json": json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/x": ["a/x.svg", "b/x.js"]}}})},
    "paths-upper-js": {"jsconfig.json": json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/x": ["a/x.JSON", "b/x.js"]}}})},
    "paths-slash-js": {"jsconfig.json": json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/x": ["a/lib/"], "@/y/*": ["a/*/"]}}})},
    "paths-json-only-js": {"jsconfig.json": json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/x": ["a/x.json"]}}})},
    "paths-exact-js-then-star": {"jsconfig.json": json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/x": ["a/x.json"], "*": ["b/*"]}}})},
}


def needs_parser():
    pytest.importorskip("tree_sitter", reason="TypeScript support is not installed (pip install 'ripple-code[typescript]')")
    pytest.importorskip("tree_sitter_typescript", reason="TypeScript support is not installed (pip install 'ripple-code[typescript]')")


def modules_of(repo, profile=JAVASCRIPT):
    return ModuleMap(repo, find_source_files(repo, profile))


def profile_of(importer):
    return TYPESCRIPT if importer.endswith((".ts", ".tsx", ".mts", ".cts")) else JAVASCRIPT


def graph_of(repo, profile=JAVASCRIPT):
    needs_parser()
    from ripple.indexer import build_graph

    return build_graph(repo, profile)


def load(repo, cache, profile=JAVASCRIPT):
    needs_parser()
    from ripple.cache import load_graph

    return load_graph(repo, cache, profile=profile)


def resolve(make_repo, files, importer, spec, config=None):
    repo = make_repo({**CONFIGS[config], **files, importer: files.get(importer, "")})
    return modules_of(repo, profile_of(importer)).resolve(spec, importer)


# ---- 1: a written file of an extension Node's require has no loader for

NOT_DATA = [".txt", ".svg", ".png", ".css", ".html", ".md", ".graphql", ".wasm", ".node", ".json5", ".JSON", ".TXT", ".Css"]


@pytest.mark.parametrize("importer", ["src/main.js", "src/main.ts"])
@pytest.mark.parametrize("ext", NOT_DATA)
def test_a_written_file_of_an_extension_node_runs_as_javascript_is_unresolved_never_a_package(make_repo, importer, ext):
    """Node's require ran src/data.EXT as JavaScript, whatever the extension, where esbuild, Vite and tsc each load it as something else
    or not at all. It is a file of the repo whose behaviour is not known."""
    kind, why = resolve(make_repo, {f"src/data{ext}": REAL_CONTENT.get(ext, "x")}, importer, f"./data{ext}")
    assert kind == "unresolved" and f"src/data{ext}" in why and "Node's require" in why, (kind, why)


@pytest.mark.parametrize("importer", ["src/main.js", "src/main.ts"])
def test_a_written_json_file_is_still_data_for_every_tool(make_repo, importer):
    assert resolve(make_repo, {"src/data.json": "{}"}, importer, "./data.json") == ("package", "./data.json")


def test_a_json_file_that_is_a_link_to_a_file_that_runs_as_javascript_is_unresolved(make_repo):
    """A link is judged by its target: Node's require loads src/real.txt, the target of src/data.json, by its real path, as JavaScript."""
    repo = make_repo({"src/real.txt": "exports.f = 1;\n", "src/main.js": ""})
    (repo / "src" / "data.json").symlink_to("real.txt")
    kind, why = modules_of(repo).resolve("./data.json", "src/main.js")
    assert kind == "unresolved" and "src/real.txt" in why, (kind, why)


@pytest.mark.parametrize("spec, files", [("../node_modules/pkg/logo.svg", {"node_modules/pkg/logo.svg": "<svg/>"}), ("pkg/logo.svg", {"node_modules/pkg/logo.svg": "<svg/>"})])
def test_a_file_under_node_modules_and_a_bare_package_specifier_keep_their_answer(make_repo, spec, files):
    assert resolve(make_repo, files, "src/main.js", spec) == ("package", spec)


@pytest.mark.parametrize("importer, config", [("src/main.js", "jsbase"), ("src/main.ts", "tsbase")])
def test_a_bare_name_under_the_base_url_that_reaches_an_image_of_the_repo_is_unresolved(make_repo, importer, config):
    """esbuild and the compiler read baseUrl, Node's require reaches the file only through NODE_PATH (where it runs it as JavaScript), and
    a bare name that no config reaches is still a package."""
    kind, why = resolve(make_repo, {"src/logo.svg": "<svg/>"}, importer, "logo.svg", config)
    assert kind == "unresolved" and "src/logo.svg" in why and "NODE_PATH" in why, (kind, why)
    assert resolve(make_repo, {"src/logo.svg": "<svg/>"}, importer, "other.svg", config) == ("package", "other.svg")


def test_a_path_that_names_no_file_is_still_missing_beside_files_of_other_extensions(make_repo):
    repo = make_repo({"src/data.txt": "x", "src/logo.svg": "<svg/>", "src/main.js": ""})
    modules = modules_of(repo)
    for spec in ("./data.text", "./logo.svg2", "./nothing.svg"):
        assert modules.resolve(spec, "src/main.js") == ("missing", spec), spec


def test_a_call_through_an_image_import_is_unresolved_and_no_outside_call(make_repo):
    repo = make_repo({"src/logo.svg": "<svg/>", "src/main.js": "import logo from './logo.svg';\nlogo.trim();\n"})
    graph = graph_of(repo)
    assert graph.external_calls == 0 and graph.edges == []
    assert [u.line for u in graph.unresolved] == [2] and "src/logo.svg" in graph.unresolved[0].reason


def test_a_call_through_a_json_import_is_still_an_outside_call(make_repo):
    repo = make_repo({"src/data.json": "{}", "src/main.js": "import data from './data.json';\ndata.trim();\n"})
    graph = graph_of(repo)
    assert graph.external_calls == 1 and graph.edges == [] and graph.unresolved == []


@pytest.mark.parametrize("ext", [".css", ".node"])
def test_a_reason_for_a_written_stylesheet_or_addon_says_what_node_does_with_a_written_path(make_repo, ext):
    """Node's require does not add `.css` or `.node` to a written path: it loads the file as the extension says (a native addon) or runs it
    as JavaScript. A reason that said it adds the extension would name a step that did not happen."""
    kind, why = resolve(make_repo, {f"src/data{ext}": "x"}, "src/main.js", f"./data{ext}")
    assert kind == "unresolved" and "adds" not in why and "Node's require" in why, (kind, why)
    if ext == ".css":
        assert "JavaScript" in why, why


# ---- 2: the four extensions esbuild does not add


@pytest.mark.parametrize(
    "importer, files, spec",
    [
        pytest.param("src/main.js", {"src/lib.cjs": EXPORT}, "./lib", id="js-file"),
        pytest.param("src/main.ts", {"src/lib.cjs": EXPORT}, "./lib", id="ts-file"),
    ],
)
def test_a_file_only_vites_build_adds_cjs_to_is_unresolved_never_missing(make_repo, importer, files, spec):
    """`vite build` loaded src/lib.cjs for `./lib` (its commonjs plugin adds .cjs when nothing else matches); esbuild, tsc and Node's require
    resolve nothing. A path one tool loads is no missing path. (A trailing slash is section 4.)"""
    kind, why = resolve(make_repo, files, importer, spec)
    assert kind == "unresolved" and "src/lib.cjs" in why and "Vite" in why, (kind, why)


@pytest.mark.parametrize("ext", [".mjs", ".cjs"])
def test_a_bare_name_under_the_base_url_beside_only_a_cjs_file_is_unresolved_as_the_mjs_is(make_repo, ext):
    """Vite reads baseUrl only through a plugin, which then loads the file as for a relative path."""
    kind, why = resolve(make_repo, {f"src/lib{ext}": EXPORT}, "src/main.js", "lib", "jsbase")
    assert kind == "unresolved" and f"src/lib{ext}" in why, (ext, kind, why)


@pytest.mark.parametrize("importer, config", [("src/main.js", None), ("src/main.ts", None)])
def test_a_file_no_tool_adds_cts_to_is_still_missing(make_repo, importer, config):
    """esbuild, Vite (dev and build), tsc and Node's require all resolve nothing for `./lib` beside only lib.cts."""
    assert resolve(make_repo, {"src/lib.cts": EXPORT}, importer, "./lib", config) == ("missing", "./lib")


@pytest.mark.parametrize(
    "files, importer, expected",
    [
        pytest.param({"src/lib.cjs": EXPORT, "src/lib.js": EXPORT}, "src/main.js", ("repo", "src/lib"), id="cjs-beside-js"),
        pytest.param({"src/lib.cjs": EXPORT, "src/lib/index.js": EXPORT}, "src/main.js", ("repo", "src/lib/index"), id="cjs-beside-dir-index"),
        pytest.param({"src/lib.cjs": EXPORT, "src/lib/index.ts": EXPORT}, "src/main.ts", ("repo", "src/lib"), id="cjs-beside-dir-index-ts"),
        pytest.param({"src/lib.cjs": EXPORT, "src/lib.json": "{}"}, "src/main.js", ("package", "./lib"), id="cjs-beside-json"),
        pytest.param({"src/lib.cjs": EXPORT, "src/lib.ts": EXPORT}, "src/main.ts", ("repo", "src/lib"), id="cjs-beside-ts"),
        pytest.param({"src/lib.cts": EXPORT, "src/lib.ts": EXPORT}, "src/main.ts", ("repo", "src/lib"), id="cts-beside-ts"),
        pytest.param({"src/lib.cts": EXPORT, "src/lib/index.ts": EXPORT}, "src/main.ts", ("repo", "src/lib/index"), id="cts-beside-dir-index"),
        pytest.param({"src/lib.js": EXPORT, "src/lib.mts": EXPORT}, "src/main.js", ("repo", "src/lib"), id="js-beside-mts"),
    ],
)
def test_a_twin_every_tool_agrees_on_keeps_its_answer(make_repo, files, importer, expected):
    """.cjs is the last thing Vite's build tries and .cts and .mts come after .js in every order, so these twins change nothing."""
    assert resolve(make_repo, files, importer, "./lib") == expected


@pytest.mark.parametrize(
    "files, names",
    [
        pytest.param({"src/lib.ts": EXPORT, "src/lib.mjs": EXPORT}, ("src/lib.ts", "src/lib.mjs"), id="ts-beside-mjs"),
        pytest.param({"src/lib.tsx": EXPORT, "src/lib.mjs": EXPORT}, ("src/lib.tsx", "src/lib.mjs"), id="tsx-beside-mjs"),
        pytest.param({"src/lib/index.ts": EXPORT, "src/lib/index.mjs": EXPORT}, ("src/lib/index.ts", "src/lib/index.mjs"), id="index-ts-beside-index-mjs"),
        pytest.param({"src/lib/index.ts": EXPORT, "src/lib.mjs": EXPORT}, ("src/lib/index.ts", "src/lib.mjs"), id="dir-index-ts-beside-file-mjs"),
        pytest.param({"src/lib.ts": EXPORT, "src/lib.mts": EXPORT, "src/lib.mjs": EXPORT}, ("src/lib.ts", "src/lib.mjs"), id="ts-beside-mts-and-mjs"),
        pytest.param({"src/lib.ts": EXPORT, "src/lib.mts": EXPORT}, ("src/lib.ts", "src/lib.mts"), id="ts-beside-mts"),
    ],
)
def test_same_stem_code_twins_vite_and_the_compiler_pick_differently_between_are_unresolved_with_both_names(make_repo, files, names):
    """Vite tries `.mjs` and `.mts` before `.ts` (and the file before the directory's index): it loads the module file, tsc and esbuild the
    `.ts` (esbuild adds neither .mjs nor .mts). A `.mjs` is not what the build makes of a `.ts`, so it is a rival to it."""
    kind, why = resolve(make_repo, files, "src/main.ts", "./lib")
    assert kind == "unresolved" and all(name in why for name in names), (kind, why)


def test_a_jsx_file_beside_a_ts_file_of_its_name_is_still_what_the_build_makes_of_it(make_repo):
    """Vite, esbuild and tsc all load src/lib.ts (Vite tries .jsx after .ts)."""
    assert resolve(make_repo, {"src/lib.ts": EXPORT, "src/lib.jsx": EXPORT}, "src/main.ts", "./lib") == ("repo", "src/lib")


@pytest.mark.xfail(
    strict=True,
    reason="KNOWN-WRONG: Vite's order tries .js before .ts and loaded src/lib.js (Node's require too), tsc and esbuild loaded src/lib.ts; ripple takes "
    "the .js beside a .ts for the build output of it, as tests/test_js_modules.py pins for a joint map, and draws the edge to lib.ts",
)
def test_ts_importer_ts_beside_js_is_not_what_vite_loads(make_repo):
    assert resolve(make_repo, {"src/lib.ts": EXPORT, "src/lib.js": EXPORT}, "src/main.ts", "./lib")[0] == "unresolved"


# ---- 3: an earlier `paths` target that is itself a JSON file

JS_CODE = {"b/x.js": EXPORT}


@pytest.mark.parametrize(
    "config, files, importer",
    [
        pytest.param("paths-exact-js", {"a/x.json": "{}", **JS_CODE}, "main.js", id="exact-then-js"),
        pytest.param("paths-exact-ts", {"a/x.json": "{}", "b/x.ts": EXPORT}, "main.ts", id="exact-then-ts"),
        pytest.param("paths-exact-ts-nojson", {"a/x.json": "{}", "b/x.ts": EXPORT}, "main.ts", id="exact-then-ts-without-resolveJsonModule"),
        pytest.param("paths-wild-json-js", {"a/x.json": "{}", **JS_CODE}, "main.js", id="wildcard-suffix"),
        pytest.param("paths-empty-first-js", {"a/x.json": "{}", **JS_CODE}, "main.js", id="after-a-target-that-holds-nothing"),
        pytest.param("paths-json-only-js", {"a/x.json": "{}"}, "main.js", id="json-only"),
        pytest.param("paths-exact-js", {"a/x.json": "{}", "a/x.json.js": EXPORT, **JS_CODE}, "main.js", id="beside-a-json-js-file"),
        pytest.param("paths-exact-js-then-star", {"a/x.json": "{}", "b/x.js": EXPORT}, "main.js", id="exact-key-and-star-key"),
    ],
)
def test_an_earlier_paths_target_that_is_a_json_file_is_a_package(make_repo, config, files, importer):
    """esbuild and tsc both loaded a/x.json (tsc with `resolveJsonModule` off too), so no code of the repo runs: the answer `./data.json`
    always had."""
    spec = "@/x"
    assert resolve(make_repo, files, importer, spec, config) == ("package", spec)


@pytest.mark.parametrize(
    "config, files, named",
    [
        pytest.param("paths-css-js", {"a/x.css": "a {}", **JS_CODE}, "a/x.css", id="css-first"),
        pytest.param("paths-txt-js", {"a/x.txt": "x", **JS_CODE}, "a/x.txt", id="txt-first"),
        pytest.param("paths-svg-js", {"a/x.svg": "<svg/>", **JS_CODE}, "a/x.svg", id="svg-first"),
        pytest.param("paths-upper-js", {"a/x.JSON": "{}", **JS_CODE}, "a/x.JSON", id="upper-case-json-first"),
        pytest.param("paths-code-first-js", {"a/x.json": "{}", **JS_CODE}, None, id="code-before-the-json"),
    ],
)
def test_an_earlier_paths_target_the_tools_do_not_agree_on_is_not_a_package(make_repo, config, files, named):
    """esbuild loads a/x.css (and a/x.txt) and tsc goes on to b/x.js; esbuild refuses a/x.svg and a/x.JSON and tsc goes on to b/x.js. When
    b/x.js comes first, every tool takes it."""
    kind, why = resolve(make_repo, files, "main.js", "@/x", config)
    if named is None:
        assert (kind, why) == ("repo", "b/x"), (kind, why)
    else:
        assert kind == "unresolved" and named in why, (kind, why)


def test_a_json_target_that_is_a_link_to_code_is_unresolved_and_one_that_is_a_link_to_data_is_a_package(make_repo):
    repo = make_repo({**CONFIGS["paths-exact-js"], "a/real.js": EXPORT, "a/real.json": "{}", **JS_CODE, "main.js": ""})
    (repo / "a" / "x.json").symlink_to("real.js")
    kind, why = modules_of(repo).resolve("@/x", "main.js")
    assert kind == "unresolved" and ("a/real.js" in why or "a/x.json" in why), (kind, why)
    (repo / "a" / "x.json").unlink()
    (repo / "a" / "x.json").symlink_to("real.json")
    assert modules_of(repo).resolve("@/x", "main.js") == ("package", "@/x")


def test_a_node_builtin_mapped_to_a_json_target_is_still_unresolved(make_repo):
    """Node loads the builtin whatever a config maps `util` to, and esbuild (browser) bundles a/util.json."""
    config = {"jsconfig.json": json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"util": ["a/util.json", "b/util.js"]}}})}
    repo = make_repo({**config, "a/util.json": "{}", "b/util.js": EXPORT, "main.js": ""})
    kind, why = modules_of(repo).resolve("util", "main.js")
    assert kind == "unresolved", (kind, why)


def test_a_call_through_an_import_of_an_earlier_json_target_is_an_outside_call(make_repo):
    repo = make_repo({**CONFIGS["paths-exact-js"], "a/x.json": "{}", **JS_CODE, "main.js": "import data from '@/x';\ndata.trim();\n"})
    graph = graph_of(repo)
    assert graph.external_calls == 1 and graph.edges == [] and graph.unresolved == []


# ---- the cache: a graph is thrown away when the file that flips an answer appears or goes


def test_a_file_that_runs_as_javascript_that_appears_where_a_written_path_looked_is_not_served_from_a_stale_cache(make_repo, tmp_path_factory):
    repo = make_repo({"src/main.js": "import data from './data.txt';\ndata.trim();\n"})
    cache = tmp_path_factory.mktemp("cache")
    graph, hit = load(repo, cache)
    assert not hit and graph.external_calls == 0 and not any("src/data.txt" in u.reason for u in graph.unresolved)  # nothing there: missing
    (repo / "src" / "data.txt").write_text("exports.trim = function () {};\n")
    graph, hit = load(repo, cache)
    assert not hit and graph.external_calls == 0 and any("src/data.txt" in u.reason for u in graph.unresolved)
    graph, hit = load(repo, cache)
    assert hit and any("src/data.txt" in u.reason for u in graph.unresolved)
    (repo / "src" / "data.txt").unlink()
    graph, hit = load(repo, cache)
    assert not hit and not any("src/data.txt" in u.reason for u in graph.unresolved)


def test_a_cjs_file_that_appears_where_an_extensionless_path_looked_is_not_served_from_a_stale_cache(make_repo, tmp_path_factory):
    repo = make_repo({"src/main.js": "import { f } from './lib';\nf();\n"})
    cache = tmp_path_factory.mktemp("cache")
    graph, hit = load(repo, cache)
    assert not hit and not any("src/lib.cjs" in u.reason for u in graph.unresolved)
    (repo / "src" / "lib.cjs").write_text("exports.f = function () {};\n")
    graph, hit = load(repo, cache)
    assert not hit and any("src/lib.cjs" in u.reason for u in graph.unresolved)
    (repo / "src" / "lib.cjs").unlink()
    graph, hit = load(repo, cache)
    assert not hit and not any("src/lib.cjs" in u.reason for u in graph.unresolved)


def test_a_module_file_that_appears_beside_a_ts_file_a_ts_importer_names_is_not_served_from_a_stale_cache(make_repo, tmp_path_factory):
    repo = make_repo({"src/lib.ts": EXPORT, "src/main.ts": "import { f } from './lib';\nf();\n"})
    cache = tmp_path_factory.mktemp("cache")
    graph, hit = load(repo, cache, TYPESCRIPT)
    assert not hit and len(graph.edges) == 1
    (repo / "src" / "lib.mjs").write_text(EXPORT)
    graph, hit = load(repo, cache, TYPESCRIPT)
    assert not hit and graph.edges == [] and any("src/lib.mjs" in u.reason for u in graph.unresolved)
    (repo / "src" / "lib.mjs").unlink()
    graph, hit = load(repo, cache, TYPESCRIPT)
    assert not hit and len(graph.edges) == 1


def test_a_json_target_that_appears_in_an_earlier_place_is_not_served_from_a_stale_cache(make_repo, tmp_path_factory):
    repo = make_repo({**CONFIGS["paths-exact-js"], **JS_CODE, "main.js": "import { f } from '@/x';\nf();\n"})
    cache = tmp_path_factory.mktemp("cache")
    graph, hit = load(repo, cache)
    assert not hit and len(graph.edges) == 1 and graph.external_calls == 0
    (repo / "a").mkdir()
    (repo / "a" / "x.json").write_text("{}")  # the walk reads no JSON: only the probe record sees it
    graph, hit = load(repo, cache)
    assert not hit and graph.edges == [] and graph.external_calls == 1 and graph.unresolved == []
    graph, hit = load(repo, cache)
    assert hit and graph.external_calls == 1
    (repo / "a" / "x.json").unlink()
    graph, hit = load(repo, cache)
    assert not hit and len(graph.edges) == 1 and graph.external_calls == 0


def test_a_json_target_that_turns_into_a_link_to_code_is_not_served_from_a_stale_cache(make_repo, tmp_path_factory):
    repo = make_repo({**CONFIGS["paths-exact-js"], "a/x.json": "{}", "a/real.js": EXPORT, **JS_CODE, "main.js": "import data from '@/x';\ndata.trim();\n"})
    cache = tmp_path_factory.mktemp("cache")
    graph, hit = load(repo, cache)
    assert not hit and graph.external_calls == 1
    (repo / "a" / "x.json").unlink()
    (repo / "a" / "x.json").symlink_to("real.js")
    graph, hit = load(repo, cache)
    assert not hit and graph.external_calls == 0 and graph.unresolved


def test_a_cjs_file_in_a_directory_the_walk_skips_that_appears_is_not_served_from_a_stale_cache(make_repo, tmp_path_factory):
    """The walk reads no hidden directory, so the fingerprint cannot see src/.gen/lib.cjs: only the probe record of the `.cjs` question can."""
    repo = make_repo({"src/main.js": "import { f } from './.gen/lib';\nf();\n"})
    cache = tmp_path_factory.mktemp("cache")
    graph, hit = load(repo, cache)
    assert not hit and not any("lib.cjs" in u.reason for u in graph.unresolved)
    (repo / "src" / ".gen").mkdir()
    (repo / "src" / ".gen" / "lib.cjs").write_text("exports.f = function () {};\n")
    graph, hit = load(repo, cache)
    assert not hit and any("src/.gen/lib.cjs" in u.reason for u in graph.unresolved)
    (repo / "src" / ".gen" / "lib.cjs").unlink()
    graph, hit = load(repo, cache)
    assert not hit and not any("lib.cjs" in u.reason for u in graph.unresolved)


# ---- 4: a trailing slash, `.` and `..`
#
# Run through Node require, Node ESM, esbuild, Vite (library build and dev `pluginContainer.resolveId`) and tsc: for `./lib/`, `../lib/`, `.`, `./`,
# `..` and `../` Node's require, esbuild and tsc take the directory's index file and nothing else (they resolve nothing for `./lib/` beside only
# lib.js). Vite, dev and build, tries the file of the directory's name first: it loaded src/lib.js, src/lib.json, src/lib.mjs, src/lib.mts and
# src/lib.ts for `./lib/` (also for `../lib/`), beside src/lib/index.js too, and src.js beside the directory src for `.`, `./`, `..` and `../`.
# `vite build` also loaded src/lib.cjs; the dev server resolved nothing for it. Nothing loaded src/lib.cts. A `paths` target written `a/lib/`:
# tsc takes the index and nothing else, esbuild loaded a/lib.js (beside a/lib/index.js too) and a/lib.json.

SLASH_FILES = [
    pytest.param({"src/lib.js": EXPORT}, "src/main.js", id="only-lib.js"),
    pytest.param({"src/lib.js": EXPORT, "src/lib/index.js": EXPORT}, "src/main.js", id="lib.js-and-index"),
    pytest.param({"src/lib.json": "{}"}, "src/main.js", id="lib.json"),
    pytest.param({"src/lib.json": "{}", "src/lib/index.js": EXPORT}, "src/main.js", id="lib.json-and-index"),
    pytest.param({"src/lib.mjs": EXPORT}, "src/main.js", id="lib.mjs"),
    pytest.param({"src/lib.mts": EXPORT}, "src/main.ts", id="lib.mts"),
    pytest.param({"src/lib.cjs": EXPORT}, "src/main.js", id="lib.cjs"),
    pytest.param({"src/lib.ts": EXPORT}, "src/main.ts", id="lib.ts"),
    pytest.param({"src/lib.ts": EXPORT, "src/lib/index.ts": EXPORT}, "src/main.ts", id="lib.ts-and-index"),
]


@pytest.mark.parametrize("files, importer", SLASH_FILES)
def test_a_trailing_slash_beside_the_file_of_the_directorys_name_is_unresolved_and_names_the_file(make_repo, files, importer):
    """Vite loads the file for `./lib/`; the others take the index or resolve nothing, so no answer is theirs together."""
    kind, why = resolve(make_repo, files, importer, "./lib/")
    twin = next(name for name in files if name.startswith("src/lib.") )
    assert kind == "unresolved" and twin in why, (kind, why)
    index = next((name for name in files if name.startswith("src/lib/index.")), None)
    assert index is None or index in why, (kind, why)


def test_a_trailing_slash_names_the_parent_directory_the_same_way(make_repo):
    files = {"src/lib.js": EXPORT, "src/lib/index.js": EXPORT}
    kind, why = resolve(make_repo, files, "src/sub/main.js", "../lib/")
    assert kind == "unresolved" and "src/lib.js" in why and "src/lib/index.js" in why, (kind, why)
    assert resolve(make_repo, {"src/lib.js": EXPORT}, "src/sub/main.js", "../lib/")[0] == "unresolved"


def test_a_file_nothing_adds_cts_to_is_still_missing_with_a_trailing_slash(make_repo):
    assert resolve(make_repo, {"src/lib.cts": EXPORT}, "src/main.ts", "./lib/") == ("missing", "./lib/")


@pytest.mark.parametrize(
    "files, importer, spec, expected",
    [
        pytest.param({"src/lib/index.js": EXPORT}, "src/main.js", "./lib/", ("repo", "src/lib"), id="slash-index"),
        pytest.param({"src/lib/index.ts": EXPORT}, "src/main.ts", "./lib/", ("repo", "src/lib"), id="slash-index-ts"),
        pytest.param({"src/lib/index.js": EXPORT}, "src/sub/main.js", "../lib/", ("repo", "src/lib"), id="parent-slash-index"),
        pytest.param({"src/index.js": EXPORT}, "src/main.js", ".", ("repo", "src"), id="dot"),
        pytest.param({"src/index.js": EXPORT}, "src/main.js", "./", ("repo", "src"), id="dot-slash"),
        pytest.param({"src/index.js": EXPORT}, "src/sub/main.js", "..", ("repo", "src"), id="dot-dot"),
        pytest.param({"src/index.js": EXPORT}, "src/sub/main.js", "../", ("repo", "src"), id="dot-dot-slash"),
        pytest.param({"index.js": EXPORT}, "main.js", ".", ("repo", "index"), id="dot-at-the-root"),
        pytest.param({"index.js": EXPORT}, "main.js", "./", ("repo", "index"), id="dot-slash-at-the-root"),
        pytest.param({"src/lib.cts": EXPORT, "src/lib/index.ts": EXPORT}, "src/main.ts", "./lib/", ("repo", "src/lib/index"), id="cts-beside-index"),
    ],
)
def test_the_plain_directory_import_keeps_its_edge(make_repo, files, importer, spec, expected):
    """Every tool loads the directory's index file: nothing of the directory's name beside it (Vite adds no .cts)."""
    assert resolve(make_repo, files, importer, spec) == expected


@pytest.mark.parametrize("spec, importer", [(".", "src/main.js"), ("./", "src/main.js"), ("..", "src/sub/main.js"), ("../", "src/sub/main.js")])
def test_a_file_of_the_directorys_name_beside_the_directory_is_what_vite_loads_for_dot(make_repo, spec, importer):
    """Vite loaded src.js (beside the directory src) for `.`, `./`, `..` and `../`, where the others take src/index.js."""
    kind, why = resolve(make_repo, {"src.js": EXPORT, "src/index.js": EXPORT}, importer, spec)
    assert kind == "unresolved" and "src.js" in why and "src/index.js" in why, (kind, why)
    kind, why = resolve(make_repo, {"src.mjs": EXPORT, "src/other.js": EXPORT}, importer, spec)
    assert kind == "unresolved" and "src.mjs" in why, (kind, why)


def test_a_slash_import_of_a_directory_in_node_modules_is_still_a_package(make_repo):
    repo = make_repo({"node_modules/pkg.js": EXPORT, "node_modules/pkg/index.js": EXPORT, "src/main.js": ""})
    assert modules_of(repo).resolve("../node_modules/pkg/", "src/main.js") == ("package", "../node_modules/pkg/")


@pytest.mark.parametrize(
    "files, expected",
    [
        pytest.param({"a/lib.js": EXPORT}, "unresolved", id="only-lib.js"),
        pytest.param({"a/lib.js": EXPORT, "a/lib/index.js": EXPORT}, "unresolved", id="lib.js-and-index"),
        pytest.param({"a/lib/index.js": EXPORT}, ("repo", "a/lib"), id="only-index"),
    ],
)
def test_a_paths_target_written_with_a_trailing_slash_is_the_directory_to_tsc_and_the_file_first_to_esbuild(make_repo, files, expected):
    result = resolve(make_repo, {**files, "main.js": ""}, "main.js", "@/x", "paths-slash-js")
    assert result == expected if isinstance(expected, tuple) else result[0] == expected and "a/lib.js" in result[1], result


def test_a_paths_target_with_a_slash_beside_json_is_unresolved_and_without_a_file_keeps_its_edge(make_repo):
    kind, why = resolve(make_repo, {"a/lib.json": "{}", "main.js": ""}, "main.js", "@/y/lib", "paths-slash-js")
    assert kind == "unresolved" and "a/lib.json" in why, (kind, why)


def test_a_file_that_appears_beside_a_directory_written_with_a_slash_is_not_served_from_a_stale_cache(make_repo, tmp_path_factory):
    repo = make_repo({"src/lib/index.js": EXPORT, "src/main.js": "import { f } from './lib/';\nf();\n"})
    cache = tmp_path_factory.mktemp("cache")
    graph, hit = load(repo, cache)
    assert not hit and len(graph.edges) == 1
    (repo / "src" / "lib.json").write_text("{}")  # the walk reads no JSON: only the probe record sees it
    graph, hit = load(repo, cache)
    assert not hit and graph.edges == [] and any("src/lib.json" in u.reason for u in graph.unresolved)
    (repo / "src" / "lib.json").unlink()
    graph, hit = load(repo, cache)
    assert not hit and len(graph.edges) == 1


def test_a_file_beside_the_directory_a_dot_names_is_not_served_from_a_stale_cache(make_repo, tmp_path_factory):
    repo = make_repo({"src/index.js": EXPORT, "src/main.js": "import { f } from '.';\nf();\n"})
    cache = tmp_path_factory.mktemp("cache")
    graph, hit = load(repo, cache)
    assert not hit and len(graph.edges) == 1
    (repo / "src.json").write_text("{}")  # beside the directory src, outside it
    graph, hit = load(repo, cache)
    assert not hit and graph.edges == [] and any("src.json" in u.reason for u in graph.unresolved)
    (repo / "src.json").unlink()
    graph, hit = load(repo, cache)
    assert not hit and len(graph.edges) == 1


def test_a_target_slash_file_that_appears_is_not_served_from_a_stale_cache(make_repo, tmp_path_factory):
    repo = make_repo({**CONFIGS["paths-slash-js"], "a/lib/index.js": EXPORT, "main.js": "import { f } from '@/x';\nf();\n"})
    cache = tmp_path_factory.mktemp("cache")
    graph, hit = load(repo, cache)
    assert not hit and len(graph.edges) == 1
    (repo / "a" / "lib.json").write_text("{}")
    graph, hit = load(repo, cache)
    assert not hit and graph.edges == [] and any("a/lib.json" in u.reason for u in graph.unresolved)
    (repo / "a" / "lib.json").unlink()
    graph, hit = load(repo, cache)
    assert not hit and len(graph.edges) == 1


# ---- the table: specifier shape x tool -> what the tool really loaded, and ripple's answer
#
# Recorded by running the four tools on each little repo (see the docstring for versions). A cell is what the tool did:
#   "data:P"  loaded P as data (JSON; an asset, text or a stylesheet, which no tool reads as code)
#   "code:P"  loaded P as code of the repo
#   "run:P"   ran P as JavaScript because it has no loader for the extension (Node's require; Vite for what it has no asset rule for)
#   "none"    resolved nothing, or refused the file
#   "n/a"     the tool is not asked: Vite and Node's require read no `baseUrl` or `paths` (a bare name), and Node's require is not asked for
#             an import with no extension from a TypeScript file (test_js_resolver_twins.py pins that), but is asked for a written extension
# Columns: Node's require, esbuild, Vite (library build), tsc (moduleResolution bundler). A file with a fixed extension has the content
# its extension suggests; the scratch script ran each data file twice (its own content and a JavaScript one) to tell an asset loader from
# a JavaScript one.
#
# The rule the test holds ripple to: an edge only where every tool that loaded anything loaded that one file (a tool that refused the
# import does not run the program that way), `package` only where no tool ran a file of the repo as code, `missing` only where every tool
# resolved nothing. `unresolved` is always allowed, and the expected column pins what ripple answers today.

TABLE = [
    # (id, files, importer, spec, config, (require, esbuild, vite, tsc), ripple's answer)
    ('js-written.json', {'src/data.json': 'json'}, 'src/main.js', './data.json', None, ('data:src/data.json', 'data:src/data.json', 'data:src/data.json', 'data:src/data.json'), 'package'),
    ('js-written.txt', {'src/data.txt': 'data'}, 'src/main.js', './data.txt', None, ('run:src/data.txt', 'data:src/data.txt', 'data:src/data.txt', 'none'), 'unresolved'),
    ('js-written.svg', {'src/data.svg': 'data'}, 'src/main.js', './data.svg', None, ('run:src/data.svg', 'none', 'data:src/data.svg', 'none'), 'unresolved'),
    ('js-written.png', {'src/data.png': 'data'}, 'src/main.js', './data.png', None, ('run:src/data.png', 'none', 'data:src/data.png', 'none'), 'unresolved'),
    ('js-written.css', {'src/data.css': 'data'}, 'src/main.js', './data.css', None, ('run:src/data.css', 'data:src/data.css', 'data:src/data.css', 'none'), 'unresolved'),
    ('js-written.html', {'src/data.html': 'data'}, 'src/main.js', './data.html', None, ('run:src/data.html', 'none', 'data:src/data.html', 'none'), 'unresolved'),
    ('js-written.md', {'src/data.md': 'data'}, 'src/main.js', './data.md', None, ('run:src/data.md', 'none', 'data:src/data.md', 'none'), 'unresolved'),
    ('js-written.graphql', {'src/data.graphql': 'data'}, 'src/main.js', './data.graphql', None, ('run:src/data.graphql', 'none', 'run:src/data.graphql', 'none'), 'unresolved'),
    ('js-written.wasm', {'src/data.wasm': 'data'}, 'src/main.js', './data.wasm', None, ('run:src/data.wasm', 'none', 'none', 'none'), 'unresolved'),
    ('js-written.node', {'src/data.node': 'data'}, 'src/main.js', './data.node', None, ('run:src/data.node', 'none', 'run:src/data.node', 'none'), 'unresolved'),
    ('js-written.json5', {'src/data.json5': 'data'}, 'src/main.js', './data.json5', None, ('run:src/data.json5', 'none', 'run:src/data.json5', 'none'), 'unresolved'),
    ('js-written.JSON', {'src/data.JSON': 'data'}, 'src/main.js', './data.JSON', None, ('run:src/data.JSON', 'none', 'run:src/data.JSON', 'none'), 'unresolved'),
    ('js-written.TXT', {'src/data.TXT': 'data'}, 'src/main.js', './data.TXT', None, ('run:src/data.TXT', 'none', 'data:src/data.TXT', 'none'), 'unresolved'),
    ('ts-written.json', {'src/data.json': 'json'}, 'src/main.ts', './data.json', None, ('data:src/data.json', 'data:src/data.json', 'data:src/data.json', 'data:src/data.json'), 'package'),
    ('ts-written.txt', {'src/data.txt': 'data'}, 'src/main.ts', './data.txt', None, ('run:src/data.txt', 'data:src/data.txt', 'data:src/data.txt', 'none'), 'unresolved'),
    ('ts-written.svg', {'src/data.svg': 'data'}, 'src/main.ts', './data.svg', None, ('run:src/data.svg', 'none', 'data:src/data.svg', 'none'), 'unresolved'),
    ('ts-written.png', {'src/data.png': 'data'}, 'src/main.ts', './data.png', None, ('run:src/data.png', 'none', 'data:src/data.png', 'none'), 'unresolved'),
    ('ts-written.css', {'src/data.css': 'data'}, 'src/main.ts', './data.css', None, ('run:src/data.css', 'data:src/data.css', 'data:src/data.css', 'none'), 'unresolved'),
    ('js-bare-baseurl-svg', {'src/logo.svg': 'data'}, 'src/main.js', 'logo.svg', 'jsbase', ('n/a', 'none', 'n/a', 'none'), 'unresolved'),
    ('ts-bare-baseurl-svg', {'src/logo.svg': 'data'}, 'src/main.ts', 'logo.svg', 'tsbase', ('n/a', 'none', 'n/a', 'none'), 'unresolved'),
    ('js-bare-baseurl-json', {'src/data.json': 'json'}, 'src/main.js', 'data.json', 'jsbase', ('n/a', 'data:src/data.json', 'n/a', 'data:src/data.json'), 'package'),
    ('js-node-modules-svg', {'node_modules/pkg/logo.svg': 'data'}, 'src/main.js', '../node_modules/pkg/logo.svg', None, ('run:node_modules/pkg/logo.svg', 'none', 'data:node_modules/pkg/logo.svg', 'none'), 'package'),
    ('js-installed-package-svg', {'node_modules/pkg/logo.svg': 'data'}, 'src/main.js', 'pkg/logo.svg', None, ('n/a', 'none', 'n/a', 'none'), 'package'),
    ('mjs-alone', {'src/lib.mjs': 'js'}, 'src/main.js', './lib', None, ('none', 'none', 'code:src/lib.mjs', 'none'), 'unresolved'),
    ('mjs-alone-bare', {'src/lib.mjs': 'js'}, 'src/main.js', 'lib', 'jsbase', ('n/a', 'none', 'n/a', 'none'), 'unresolved'),
    ('mjs-alone-slash', {'src/lib.mjs': 'js'}, 'src/main.js', './lib/', None, ('none', 'none', 'code:src/lib.mjs', 'none'), 'unresolved'),
    ('mjs-beside-js', {'src/lib.mjs': 'js', 'src/lib.js': 'js'}, 'src/main.js', './lib', None, ('code:src/lib.js', 'code:src/lib.js', 'code:src/lib.mjs', 'code:src/lib.js'), 'unresolved'),
    ('mjs-index-alone', {'src/lib/index.mjs': 'js'}, 'src/main.js', './lib', None, ('none', 'none', 'code:src/lib/index.mjs', 'none'), 'unresolved'),
    ('mjs-index-beside-index.js', {'src/lib/index.mjs': 'js', 'src/lib/index.js': 'js'}, 'src/main.js', './lib', None, ('code:src/lib/index.js', 'code:src/lib/index.js', 'code:src/lib/index.mjs', 'code:src/lib/index.js'), 'unresolved'),
    ('mjs-beside-dir-index.js', {'src/lib.mjs': 'js', 'src/lib/index.js': 'js'}, 'src/main.js', './lib', None, ('code:src/lib/index.js', 'code:src/lib/index.js', 'code:src/lib.mjs', 'code:src/lib/index.js'), 'unresolved'),
    ('mjs-beside-json', {'src/lib.mjs': 'js', 'src/lib.json': 'json'}, 'src/main.js', './lib', None, ('data:src/lib.json', 'data:src/lib.json', 'code:src/lib.mjs', 'none'), 'unresolved'),
    ('mjs-written', {'src/lib.mjs': 'js'}, 'src/main.js', './lib.mjs', None, ('code:src/lib.mjs', 'code:src/lib.mjs', 'code:src/lib.mjs', 'code:src/lib.mjs'), 'repo:src/lib'),
    ('mjs-beside-jsx', {'src/lib.mjs': 'js', 'src/lib.jsx': 'js'}, 'src/main.js', './lib', None, ('none', 'code:src/lib.jsx', 'code:src/lib.mjs', 'code:src/lib.jsx'), 'unresolved'),
    ('mjs-index-beside-index-json', {'src/lib/index.mjs': 'js', 'src/lib/index.json': 'json'}, 'src/main.js', './lib', None, ('data:src/lib/index.json', 'data:src/lib/index.json', 'code:src/lib/index.mjs', 'none'), 'unresolved'),
    ('mjs-beside-css', {'src/lib.mjs': 'js', 'src/lib.css': 'data'}, 'src/main.js', './lib', None, ('none', 'data:src/lib.css', 'code:src/lib.mjs', 'none'), 'unresolved'),
    ('mjs-beside-node', {'src/lib.mjs': 'js', 'src/lib.node': 'data'}, 'src/main.js', './lib', None, ('run:src/lib.node', 'none', 'code:src/lib.mjs', 'none'), 'unresolved'),
    ('cjs-alone', {'src/lib.cjs': 'js'}, 'src/main.js', './lib', None, ('none', 'none', 'code:src/lib.cjs', 'none'), 'unresolved'),
    ('cjs-alone-bare', {'src/lib.cjs': 'js'}, 'src/main.js', 'lib', 'jsbase', ('n/a', 'none', 'n/a', 'none'), 'unresolved'),
    ('cjs-alone-slash', {'src/lib.cjs': 'js'}, 'src/main.js', './lib/', None, ('none', 'none', 'code:src/lib.cjs', 'none'), 'unresolved'),
    ('cjs-beside-js', {'src/lib.cjs': 'js', 'src/lib.js': 'js'}, 'src/main.js', './lib', None, ('code:src/lib.js', 'code:src/lib.js', 'code:src/lib.js', 'code:src/lib.js'), 'repo:src/lib'),
    ('cjs-index-alone', {'src/lib/index.cjs': 'js'}, 'src/main.js', './lib', None, ('none', 'none', 'code:src/lib/index.cjs', 'none'), 'unresolved'),
    ('cjs-index-beside-index.js', {'src/lib/index.cjs': 'js', 'src/lib/index.js': 'js'}, 'src/main.js', './lib', None, ('code:src/lib/index.js', 'code:src/lib/index.js', 'code:src/lib/index.js', 'code:src/lib/index.js'), 'repo:src/lib'),
    ('cjs-beside-dir-index.js', {'src/lib.cjs': 'js', 'src/lib/index.js': 'js'}, 'src/main.js', './lib', None, ('code:src/lib/index.js', 'code:src/lib/index.js', 'code:src/lib/index.js', 'code:src/lib/index.js'), 'repo:src/lib/index'),
    ('cjs-beside-json', {'src/lib.cjs': 'js', 'src/lib.json': 'json'}, 'src/main.js', './lib', None, ('data:src/lib.json', 'data:src/lib.json', 'data:src/lib.json', 'none'), 'package'),
    ('cjs-written', {'src/lib.cjs': 'js'}, 'src/main.js', './lib.cjs', None, ('code:src/lib.cjs', 'code:src/lib.cjs', 'code:src/lib.cjs', 'code:src/lib.cjs'), 'repo:src/lib'),
    ('cjs-beside-jsx', {'src/lib.cjs': 'js', 'src/lib.jsx': 'js'}, 'src/main.js', './lib', None, ('none', 'code:src/lib.jsx', 'code:src/lib.jsx', 'code:src/lib.jsx'), 'repo:src/lib'),
    ('cjs-index-beside-index-json', {'src/lib/index.cjs': 'js', 'src/lib/index.json': 'json'}, 'src/main.js', './lib', None, ('data:src/lib/index.json', 'data:src/lib/index.json', 'data:src/lib/index.json', 'none'), 'unresolved'),
    ('cjs-beside-css', {'src/lib.cjs': 'js', 'src/lib.css': 'data'}, 'src/main.js', './lib', None, ('none', 'data:src/lib.css', 'code:src/lib.cjs', 'none'), 'unresolved'),
    ('cjs-beside-node', {'src/lib.cjs': 'js', 'src/lib.node': 'data'}, 'src/main.js', './lib', None, ('run:src/lib.node', 'none', 'code:src/lib.cjs', 'none'), 'unresolved'),
    ('mts-alone', {'src/lib.mts': 'js'}, 'src/main.ts', './lib', None, ('n/a', 'none', 'code:src/lib.mts', 'none'), 'unresolved'),
    ('mts-alone-bare', {'src/lib.mts': 'js'}, 'src/main.ts', 'lib', 'tsbase', ('n/a', 'none', 'n/a', 'none'), 'unresolved'),
    ('mts-alone-slash', {'src/lib.mts': 'js'}, 'src/main.ts', './lib/', None, ('n/a', 'none', 'code:src/lib.mts', 'none'), 'unresolved'),
    ('mts-beside-ts', {'src/lib.mts': 'js', 'src/lib.ts': 'js'}, 'src/main.ts', './lib', None, ('n/a', 'code:src/lib.ts', 'code:src/lib.mts', 'code:src/lib.ts'), 'unresolved'),
    ('mts-index-alone', {'src/lib/index.mts': 'js'}, 'src/main.ts', './lib', None, ('n/a', 'none', 'code:src/lib/index.mts', 'none'), 'unresolved'),
    ('mts-index-beside-index.ts', {'src/lib/index.mts': 'js', 'src/lib/index.ts': 'js'}, 'src/main.ts', './lib', None, ('n/a', 'code:src/lib/index.ts', 'code:src/lib/index.mts', 'code:src/lib/index.ts'), 'unresolved'),
    ('mts-beside-dir-index.ts', {'src/lib.mts': 'js', 'src/lib/index.ts': 'js'}, 'src/main.ts', './lib', None, ('n/a', 'code:src/lib/index.ts', 'code:src/lib.mts', 'code:src/lib/index.ts'), 'unresolved'),
    ('mts-beside-json', {'src/lib.mts': 'js', 'src/lib.json': 'json'}, 'src/main.ts', './lib', None, ('n/a', 'data:src/lib.json', 'code:src/lib.mts', 'none'), 'unresolved'),
    ('mts-written', {'src/lib.mts': 'js'}, 'src/main.ts', './lib.mts', None, ('code:src/lib.mts', 'code:src/lib.mts', 'code:src/lib.mts', 'code:src/lib.mts'), 'repo:src/lib'),
    ('mts-beside-tsx', {'src/lib.mts': 'js', 'src/lib.tsx': 'js'}, 'src/main.ts', './lib', None, ('n/a', 'code:src/lib.tsx', 'code:src/lib.mts', 'code:src/lib.tsx'), 'unresolved'),
    ('mts-index-beside-index-json', {'src/lib/index.mts': 'js', 'src/lib/index.json': 'json'}, 'src/main.ts', './lib', None, ('n/a', 'data:src/lib/index.json', 'code:src/lib/index.mts', 'none'), 'unresolved'),
    ('mts-beside-css', {'src/lib.mts': 'js', 'src/lib.css': 'data'}, 'src/main.ts', './lib', None, ('n/a', 'data:src/lib.css', 'code:src/lib.mts', 'none'), 'unresolved'),
    ('mts-beside-node', {'src/lib.mts': 'js', 'src/lib.node': 'data'}, 'src/main.ts', './lib', None, ('n/a', 'none', 'code:src/lib.mts', 'none'), 'unresolved'),
    ('cts-alone', {'src/lib.cts': 'js'}, 'src/main.ts', './lib', None, ('n/a', 'none', 'none', 'none'), 'missing'),
    ('cts-alone-bare', {'src/lib.cts': 'js'}, 'src/main.ts', 'lib', 'tsbase', ('n/a', 'none', 'n/a', 'none'), 'package'),
    ('cts-alone-slash', {'src/lib.cts': 'js'}, 'src/main.ts', './lib/', None, ('n/a', 'none', 'none', 'none'), 'missing'),
    ('cts-beside-ts', {'src/lib.cts': 'js', 'src/lib.ts': 'js'}, 'src/main.ts', './lib', None, ('n/a', 'code:src/lib.ts', 'code:src/lib.ts', 'code:src/lib.ts'), 'repo:src/lib'),
    ('cts-index-alone', {'src/lib/index.cts': 'js'}, 'src/main.ts', './lib', None, ('n/a', 'none', 'none', 'none'), 'unresolved'),
    ('cts-index-beside-index.ts', {'src/lib/index.cts': 'js', 'src/lib/index.ts': 'js'}, 'src/main.ts', './lib', None, ('n/a', 'code:src/lib/index.ts', 'code:src/lib/index.ts', 'code:src/lib/index.ts'), 'repo:src/lib'),
    ('cts-beside-dir-index.ts', {'src/lib.cts': 'js', 'src/lib/index.ts': 'js'}, 'src/main.ts', './lib', None, ('n/a', 'code:src/lib/index.ts', 'code:src/lib/index.ts', 'code:src/lib/index.ts'), 'repo:src/lib/index'),
    ('cts-beside-json', {'src/lib.cts': 'js', 'src/lib.json': 'json'}, 'src/main.ts', './lib', None, ('n/a', 'data:src/lib.json', 'data:src/lib.json', 'none'), 'package'),
    ('cts-written', {'src/lib.cts': 'js'}, 'src/main.ts', './lib.cts', None, ('code:src/lib.cts', 'code:src/lib.cts', 'code:src/lib.cts', 'code:src/lib.cts'), 'repo:src/lib'),
    ('cts-beside-tsx', {'src/lib.cts': 'js', 'src/lib.tsx': 'js'}, 'src/main.ts', './lib', None, ('n/a', 'code:src/lib.tsx', 'code:src/lib.tsx', 'code:src/lib.tsx'), 'repo:src/lib'),
    ('cts-index-beside-index-json', {'src/lib/index.cts': 'js', 'src/lib/index.json': 'json'}, 'src/main.ts', './lib', None, ('n/a', 'data:src/lib/index.json', 'data:src/lib/index.json', 'none'), 'unresolved'),
    ('cts-beside-css', {'src/lib.cts': 'js', 'src/lib.css': 'data'}, 'src/main.ts', './lib', None, ('n/a', 'data:src/lib.css', 'none', 'none'), 'unresolved'),
    ('cts-beside-node', {'src/lib.cts': 'js', 'src/lib.node': 'data'}, 'src/main.ts', './lib', None, ('n/a', 'none', 'none', 'none'), 'unresolved'),
    ('mts-js-importer', {'src/lib.mts': 'js'}, 'src/main.js', './lib', None, ('none', 'none', 'code:src/lib.mts', 'none'), 'unresolved'),
    ('cts-js-importer', {'src/lib.cts': 'js'}, 'src/main.js', './lib', None, ('none', 'none', 'none', 'none'), 'missing'),
    ('cjs-ts-importer', {'src/lib.cjs': 'js'}, 'src/main.ts', './lib', None, ('n/a', 'none', 'code:src/lib.cjs', 'none'), 'unresolved'),
    ('mjs-ts-importer-beside-ts', {'src/lib.mjs': 'js', 'src/lib.ts': 'js'}, 'src/main.ts', './lib', None, ('n/a', 'code:src/lib.ts', 'code:src/lib.mjs', 'code:src/lib.ts'), 'unresolved'),
    ('mjs-ts-importer-beside-tsx', {'src/lib.mjs': 'js', 'src/lib.tsx': 'js'}, 'src/main.ts', './lib', None, ('n/a', 'code:src/lib.tsx', 'code:src/lib.mjs', 'code:src/lib.tsx'), 'unresolved'),
    ('mjs-ts-importer-index-ts', {'src/lib.mjs': 'js', 'src/lib/index.ts': 'js'}, 'src/main.ts', './lib', None, ('n/a', 'code:src/lib/index.ts', 'code:src/lib.mjs', 'code:src/lib/index.ts'), 'unresolved'),
    ('index-mjs-ts-importer-index-ts', {'src/lib/index.mjs': 'js', 'src/lib/index.ts': 'js'}, 'src/main.ts', './lib', None, ('n/a', 'code:src/lib/index.ts', 'code:src/lib/index.mjs', 'code:src/lib/index.ts'), 'unresolved'),
    ('mjs-mts-ts-importer-ts', {'src/lib.mjs': 'js', 'src/lib.mts': 'js', 'src/lib.ts': 'js'}, 'src/main.ts', './lib', None, ('n/a', 'code:src/lib.ts', 'code:src/lib.mjs', 'code:src/lib.ts'), 'unresolved'),
    ('cjs-ts-importer-beside-ts', {'src/lib.cjs': 'js', 'src/lib.ts': 'js'}, 'src/main.ts', './lib', None, ('n/a', 'code:src/lib.ts', 'code:src/lib.ts', 'code:src/lib.ts'), 'repo:src/lib'),
    ('cjs-ts-importer-beside-dts', {'src/lib.cjs': 'js', 'src/lib.d.ts': 'js'}, 'src/main.ts', './lib', None, ('n/a', 'none', 'code:src/lib.cjs', 'code:src/lib.d.ts'), 'unresolved'),
    ('ts-importer-ts-beside-jsx', {'src/lib.ts': 'js', 'src/lib.jsx': 'js'}, 'src/main.ts', './lib', None, ('n/a', 'code:src/lib.ts', 'code:src/lib.ts', 'code:src/lib.ts'), 'repo:src/lib'),
    ('ts-importer-ts-beside-js', {'src/lib.ts': 'js', 'src/lib.js': 'js'}, 'src/main.ts', './lib', None, ('n/a', 'code:src/lib.ts', 'code:src/lib.js', 'code:src/lib.ts'), 'repo:src/lib'),
    ('js-importer-js-beside-mts', {'src/lib.js': 'js', 'src/lib.mts': 'js'}, 'src/main.js', './lib', None, ('code:src/lib.js', 'code:src/lib.js', 'code:src/lib.js', 'code:src/lib.js'), 'repo:src/lib'),
    ('js-importer-js-beside-cts', {'src/lib.js': 'js', 'src/lib.cts': 'js'}, 'src/main.js', './lib', None, ('code:src/lib.js', 'code:src/lib.js', 'code:src/lib.js', 'code:src/lib.js'), 'repo:src/lib'),
    ('js-importer-jsx-beside-mts', {'src/lib.jsx': 'js', 'src/lib.mts': 'js'}, 'src/main.js', './lib', None, ('none', 'code:src/lib.jsx', 'code:src/lib.mts', 'code:src/lib.jsx'), 'unresolved'),
    ('js-importer-index-js-beside-file-mts', {'src/lib/index.js': 'js', 'src/lib.mts': 'js'}, 'src/main.js', './lib', None, ('code:src/lib/index.js', 'code:src/lib/index.js', 'code:src/lib.mts', 'code:src/lib/index.js'), 'unresolved'),
    ('written-mjs-for-mts', {'src/lib.mts': 'js'}, 'src/main.ts', './lib.mjs', None, ('none', 'code:src/lib.mts', 'code:src/lib.mts', 'code:src/lib.mts'), 'repo:src/lib'),
    ('written-cjs-for-cts', {'src/lib.cts': 'js'}, 'src/main.ts', './lib.cjs', None, ('none', 'code:src/lib.cts', 'code:src/lib.cts', 'code:src/lib.cts'), 'repo:src/lib'),
    ('written-js-for-mts', {'src/lib.mts': 'js'}, 'src/main.ts', './lib.js', None, ('none', 'none', 'none', 'none'), 'missing'),
    ('written-mjs-for-ts', {'src/lib.ts': 'js'}, 'src/main.ts', './lib.mjs', None, ('none', 'none', 'none', 'none'), 'missing'),
    ('paths-exact-json-then-js', {'a/x.json': 'json', 'b/x.js': 'js'}, 'main.js', '@/x', 'paths-exact-js', ('n/a', 'data:a/x.json', 'n/a', 'data:a/x.json'), 'package'),
    ('paths-exact-json-only', {'a/x.json': 'json'}, 'main.js', '@/x', 'paths-json-only-js', ('n/a', 'data:a/x.json', 'n/a', 'data:a/x.json'), 'package'),
    ('paths-exact-json-then-ts', {'a/x.json': 'json', 'b/x.ts': 'js'}, 'main.ts', '@/x', 'paths-exact-ts', ('n/a', 'data:a/x.json', 'n/a', 'data:a/x.json'), 'package'),
    ('paths-exact-json-then-ts-no-json-module', {'a/x.json': 'json', 'b/x.ts': 'js'}, 'main.ts', '@/x', 'paths-exact-ts-nojson', ('n/a', 'data:a/x.json', 'n/a', 'data:a/x.json'), 'package'),
    ('paths-wild-json-then-js', {'a/x.json': 'json', 'b/x.js': 'js'}, 'main.js', '@/x', 'paths-wild-json-js', ('n/a', 'data:a/x.json', 'n/a', 'data:a/x.json'), 'package'),
    ('paths-json-after-empty-place', {'a/x.json': 'json', 'b/x.js': 'js'}, 'main.js', '@/x', 'paths-empty-first-js', ('n/a', 'data:a/x.json', 'n/a', 'data:a/x.json'), 'package'),
    ('paths-json-after-code-place', {'a/x.json': 'json', 'b/x.js': 'js'}, 'main.js', '@/x', 'paths-code-first-js', ('n/a', 'code:b/x.js', 'n/a', 'code:b/x.js'), 'repo:b/x'),
    ('paths-json-link-to-code', {'a/x.json': 'link:real.js', 'a/real.js': 'js', 'b/x.js': 'js'}, 'main.js', '@/x', 'paths-exact-js', ('n/a', 'code:a/real.js', 'n/a', 'code:a/real.js'), 'unresolved'),
    ('paths-json-link-to-json', {'a/x.json': 'link:real.json', 'a/real.json': 'json', 'b/x.js': 'js'}, 'main.js', '@/x', 'paths-exact-js', ('n/a', 'data:a/real.json', 'n/a', 'data:a/real.json'), 'package'),
    ('paths-css-then-js', {'a/x.css': 'data', 'b/x.js': 'js'}, 'main.js', '@/x', 'paths-css-js', ('n/a', 'data:a/x.css', 'n/a', 'code:b/x.js'), 'unresolved'),
    ('paths-txt-then-js', {'a/x.txt': 'data', 'b/x.js': 'js'}, 'main.js', '@/x', 'paths-txt-js', ('n/a', 'data:a/x.txt', 'n/a', 'code:b/x.js'), 'unresolved'),
    ('paths-svg-then-js', {'a/x.svg': 'data', 'b/x.js': 'js'}, 'main.js', '@/x', 'paths-svg-js', ('n/a', 'none', 'n/a', 'code:b/x.js'), 'unresolved'),
    ('paths-upper-json-then-js', {'a/x.JSON': 'data', 'b/x.js': 'js'}, 'main.js', '@/x', 'paths-upper-js', ('n/a', 'none', 'n/a', 'code:b/x.js'), 'unresolved'),
    ('paths-json-beside-json-js', {'a/x.json': 'json', 'a/x.json.js': 'js', 'b/x.js': 'js'}, 'main.js', '@/x', 'paths-exact-js', ('n/a', 'data:a/x.json', 'n/a', 'data:a/x.json'), 'package'),
    ('paths-json-dir-named-json', {'a/x.json/index.js': 'js', 'b/x.js': 'js'}, 'main.js', '@/x', 'paths-exact-js', ('n/a', 'code:a/x.json/index.js', 'n/a', 'code:a/x.json/index.js'), 'repo:a/x.json'),
    ('slash-only-lib.js', {'src/lib.js': 'js'}, 'src/main.js', './lib/', None, ('none', 'none', 'code:src/lib.js', 'none'), 'unresolved'),
    ('slash-lib.js+index', {'src/lib.js': 'js', 'src/lib/index.js': 'js'}, 'src/main.js', './lib/', None, ('code:src/lib/index.js', 'code:src/lib/index.js', 'code:src/lib.js', 'code:src/lib/index.js'), 'unresolved'),
    ('slash-lib.json', {'src/lib.json': 'json'}, 'src/main.js', './lib/', None, ('none', 'none', 'data:src/lib.json', 'none'), 'unresolved'),
    ('slash-lib.json+index', {'src/lib.json': 'json', 'src/lib/index.js': 'js'}, 'src/main.js', './lib/', None, ('code:src/lib/index.js', 'code:src/lib/index.js', 'data:src/lib.json', 'code:src/lib/index.js'), 'unresolved'),
    ('slash-lib.mjs', {'src/lib.mjs': 'js'}, 'src/main.js', './lib/', None, ('none', 'none', 'code:src/lib.mjs', 'none'), 'unresolved'),
    ('slash-lib.mts', {'src/lib.mts': 'js'}, 'src/main.ts', './lib/', None, ('n/a', 'none', 'code:src/lib.mts', 'none'), 'unresolved'),
    ('slash-lib.cjs', {'src/lib.cjs': 'js'}, 'src/main.js', './lib/', None, ('none', 'none', 'code:src/lib.cjs', 'none'), 'unresolved'),
    ('slash-lib.cts', {'src/lib.cts': 'js'}, 'src/main.ts', './lib/', None, ('n/a', 'none', 'none', 'none'), 'missing'),
    ('slash-only-index', {'src/lib/index.js': 'js'}, 'src/main.js', './lib/', None, ('code:src/lib/index.js', 'code:src/lib/index.js', 'code:src/lib/index.js', 'code:src/lib/index.js'), 'repo:src/lib'),
    ('slash-lib.ts', {'src/lib.ts': 'js'}, 'src/main.ts', './lib/', None, ('n/a', 'none', 'code:src/lib.ts', 'none'), 'unresolved'),
    ('slash-lib.ts+index.ts', {'src/lib.ts': 'js', 'src/lib/index.ts': 'js'}, 'src/main.ts', './lib/', None, ('n/a', 'code:src/lib/index.ts', 'code:src/lib.ts', 'code:src/lib/index.ts'), 'unresolved'),
    ('slash-only-index.ts', {'src/lib/index.ts': 'js'}, 'src/main.ts', './lib/', None, ('n/a', 'code:src/lib/index.ts', 'code:src/lib/index.ts', 'code:src/lib/index.ts'), 'repo:src/lib'),
    ('slash-lib.cjs+index', {'src/lib.cjs': 'js', 'src/lib/index.js': 'js'}, 'src/main.js', './lib/', None, ('code:src/lib/index.js', 'code:src/lib/index.js', 'code:src/lib/index.js', 'code:src/lib/index.js'), 'unresolved'),
    ('parent-slash-only-lib.js', {'src/lib.js': 'js'}, 'src/sub/main.js', '../lib/', None, ('none', 'none', 'code:src/lib.js', 'none'), 'unresolved'),
    ('parent-slash-lib.js+index', {'src/lib.js': 'js', 'src/lib/index.js': 'js'}, 'src/sub/main.js', '../lib/', None, ('code:src/lib/index.js', 'code:src/lib/index.js', 'code:src/lib.js', 'code:src/lib/index.js'), 'unresolved'),
    ('parent-slash-only-index', {'src/lib/index.js': 'js'}, 'src/sub/main.js', '../lib/', None, ('code:src/lib/index.js', 'code:src/lib/index.js', 'code:src/lib/index.js', 'code:src/lib/index.js'), 'repo:src/lib'),
    ('dot-index', {'src/index.js': 'js'}, 'src/main.js', '.', None, ('code:src/index.js', 'code:src/index.js', 'code:src/index.js', 'code:src/index.js'), 'repo:src'),
    ('dot-no-index', {'src/other.js': 'js'}, 'src/main.js', '.', None, ('none', 'none', 'none', 'none'), 'unresolved'),
    ('dot-file-of-the-directory-name-and-index', {'src.js': 'js', 'src/index.js': 'js'}, 'src/main.js', '.', None, ('code:src/index.js', 'code:src/index.js', 'code:src.js', 'code:src/index.js'), 'unresolved'),
    ('dotslash-index', {'src/index.js': 'js'}, 'src/main.js', './', None, ('code:src/index.js', 'code:src/index.js', 'code:src/index.js', 'code:src/index.js'), 'repo:src'),
    ('dotslash-no-index', {'src/other.js': 'js'}, 'src/main.js', './', None, ('none', 'none', 'none', 'none'), 'unresolved'),
    ('dotslash-file-of-the-directory-name-and-index', {'src.js': 'js', 'src/index.js': 'js'}, 'src/main.js', './', None, ('code:src/index.js', 'code:src/index.js', 'code:src.js', 'code:src/index.js'), 'unresolved'),
    ('dotdot-index', {'src/index.js': 'js'}, 'src/sub/main.js', '..', None, ('code:src/index.js', 'code:src/index.js', 'code:src/index.js', 'code:src/index.js'), 'repo:src'),
    ('dotdot-no-index', {'src/other.js': 'js'}, 'src/sub/main.js', '..', None, ('none', 'none', 'none', 'none'), 'unresolved'),
    ('dotdot-file-of-the-directory-name-and-index', {'src.js': 'js', 'src/index.js': 'js'}, 'src/sub/main.js', '..', None, ('code:src/index.js', 'code:src/index.js', 'code:src.js', 'code:src/index.js'), 'unresolved'),
    ('dotdotslash-index', {'src/index.js': 'js'}, 'src/sub/main.js', '../', None, ('code:src/index.js', 'code:src/index.js', 'code:src/index.js', 'code:src/index.js'), 'repo:src'),
    ('dotdotslash-no-index', {'src/other.js': 'js'}, 'src/sub/main.js', '../', None, ('none', 'none', 'none', 'none'), 'unresolved'),
    ('dotdotslash-file-of-the-directory-name-and-index', {'src.js': 'js', 'src/index.js': 'js'}, 'src/sub/main.js', '../', None, ('code:src/index.js', 'code:src/index.js', 'code:src.js', 'code:src/index.js'), 'unresolved'),
    ('dotdot-mjs-of-the-directory-name-no-index', {'src.mjs': 'js', 'src/other.js': 'js'}, 'src/sub/main.js', '..', None, ('none', 'none', 'code:src.mjs', 'none'), 'unresolved'),
    ('paths-slash-target-only-lib.js', {'a/lib.js': 'js'}, 'main.js', '@/x', 'paths-slash-js', ('n/a', 'code:a/lib.js', 'n/a', 'none'), 'unresolved'),
    ('paths-slash-target-lib.js+index', {'a/lib.js': 'js', 'a/lib/index.js': 'js'}, 'main.js', '@/x', 'paths-slash-js', ('n/a', 'code:a/lib.js', 'n/a', 'code:a/lib/index.js'), 'unresolved'),
    ('paths-slash-target-only-index', {'a/lib/index.js': 'js'}, 'main.js', '@/x', 'paths-slash-js', ('n/a', 'code:a/lib/index.js', 'n/a', 'code:a/lib/index.js'), 'repo:a/lib'),
    ('paths-slash-target-lib.json', {'a/lib.json': 'json'}, 'main.js', '@/y/lib', 'paths-slash-js', ('n/a', 'data:a/lib.json', 'n/a', 'none'), 'unresolved'),
]

# The rows whose answer a tool contradicts and this change leaves alone (strict xfail: the day one is fixed the mark must go).
KNOWN_WRONG = {
    "ts-importer-ts-beside-js": "KNOWN-WRONG: Vite's order tries .js before .ts and loaded src/lib.js, tsc and esbuild loaded src/lib.ts; ripple takes the "
    ".js beside a .ts for the build output of it, which tests/test_js_modules.py pins for a joint map",
}

FILE_CONTENT = {".json": "{}\n", ".cjs": "exports.f = function f() {};\n", ".cts": "exports.f = function f() {};\n"}


def materialize(files):
    out = {}
    for path, kind in files.items():
        ext = path[path.rfind(".") :] if "." in path.rpartition("/")[2] else ""
        if kind == "js":
            out[path] = FILE_CONTENT.get(ext, EXPORT)
        elif kind == "json":
            out[path] = "{}\n"
        elif kind == "data":
            out[path] = REAL_CONTENT.get(ext, "x\n")
        elif kind.startswith("link:"):
            out[path] = ("link", kind[5:])
        else:
            raise ValueError(kind)
    return out


def build(make_repo, files, importer, config):
    repo = make_repo({**CONFIGS[config], **{p: c for p, c in materialize(files).items() if not isinstance(c, tuple)}, importer: ""})
    for path, content in materialize(files).items():
        if isinstance(content, tuple):
            (repo / path).symlink_to(content[1])
    return repo


def contradiction(cells, kind, file):
    """Why a tool contradicts the answer, or ''."""
    applied = [c for c in cells if c != "n/a"]
    if kind == "repo":
        loaded = [c for c in applied if c != "none"]
        if not loaded or any(c != f"code:{file}" for c in loaded):
            return f"an edge to {file}, and the tools loaded {applied}"
    elif kind == "package":
        ran = [c for c in applied if c.partition(":")[0] in ("code", "run") and "node_modules/" not in c]
        if ran:
            return f"a package, and {ran} ran as code of the repo"
    elif kind == "missing":
        if any(c != "none" for c in applied):
            return f"a missing path, and the tools loaded {applied}"
    return ""


def row_params():
    for row in TABLE:
        marks = [pytest.mark.xfail(strict=True, reason=KNOWN_WRONG[row[0]])] if row[0] in KNOWN_WRONG else []
        yield pytest.param(*row, id=row[0], marks=marks)


@pytest.mark.parametrize("rid, files, importer, spec, config, cells, expected", list(row_params()))
def test_every_answer_agrees_with_every_tool_that_applies(make_repo, rid, files, importer, spec, config, cells, expected):
    repo = build(make_repo, files, importer, config)
    modules = modules_of(repo, profile_of(importer))
    kind, detail = modules.resolve(spec, importer)
    file = next((rel for rel, mid in modules.modules.items() if mid == detail), None) if kind == "repo" else None
    assert contradiction(cells, kind, file) == "", (kind, detail)
    assert (f"repo:{detail}" if kind == "repo" else kind) == expected, (kind, detail)


def test_the_table_holds_each_shape_for_both_importers_and_every_extension_this_work_names():
    """A guard against a row that quietly stopped being run: every extension of the work, the four, and the three `paths` shapes."""
    ids = {row[0] for row in TABLE}
    for ext in (".txt", ".svg", ".png", ".css", ".html", ".md", ".graphql", ".wasm", ".node", ".json5", ".JSON", ".TXT", ".json"):
        assert f"js-written{ext}" in ids
    for four in ("mjs", "cjs", "mts", "cts"):
        assert all(f"{four}-{shape}" in ids for shape in ("alone", "alone-bare", "index-alone", "beside-json", "written"))
    assert {"paths-exact-json-then-js", "paths-css-then-js", "paths-json-link-to-code"} <= ids
