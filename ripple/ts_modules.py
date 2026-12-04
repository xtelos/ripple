"""Which file a TypeScript or JavaScript import names, and what each file is called.

A module is its path from the repo root without the extension (`src/cart/totals`), with an `index`
file standing for its directory (`src/cart`, and plain `index` at the root), because that is
what an import of the directory means. A symbol inside it follows a colon (`src/cart/totals:sum`).

An import specifier is turned into one of four answers (see ModuleMap.resolve):
  "repo"        a file the indexer reads; the value is its module id
  "package"     something outside the repo: a package, a node builtin, a file that is not source
  "missing"     a relative path that names no file at all
  "unresolved"  not known to be a package or a repo file (the value says why): an alias of a config in the repo written
                in a file no config covers, a file of the other language (a TypeScript file importing a .js file or a
                JavaScript file a .ts one: each language is its own graph, so the import is not followed), a directory
                of the repo (its package.json picks the file, which ripple does not read), a `#` import, or the name of a
                package.json of the repo
"package" and "missing" claim that nothing of the repo can be reached, which is made only when it is so. So a relative path never
names a package where it reaches source of the repo (a file in a hidden directory, or in the root build output, which the walk skips,
a .vue, .svelte or .astro component, which ripple does not read, or one that leaves the repo by `..` and walks back in; an entry of
the repo whose name starts with `..` is inside it), and it is never "missing" where adding an extension (or `/index`) names such a
file. A bare name that is a Node builtin (which Node takes whatever `baseUrl` or `paths` map it to, and a bundler may not, esbuild for
the browser maps `node:util` as well) is "unresolved" when a config maps it into the repo. All of these hold for either language, as
do these: an absolute path, a `file:` URL (which name a file by where it is on the machine), a `data:` URL (code written in the file,
which may import a file of the repo by its `file:` URL) and a string with a backslash are "unresolved"; so is a relative specifier with
`?`, `#` or `%` (ESM and the bundlers read it as a URL, the compiler and Node's require as a path), and so is an alias with one when
the part before it is mapped (a bundler keeps the query apart and loads the repo's file); and a bare alias with a trailing slash (the
compiler takes the directory's index, a bundler the file of the same name, `lib.json` included) when a file of that name is there.
A relative path and an alias classify what they find on disk by one rule (`_unread`): a file that holds code ripple does not read is
unresolved, as is a file of any extension but `.json` (Node's require runs it as JavaScript), a JSON file or a package's file is a package,
nothing is missing (or, for an alias, the next rule).

The answers above read the file system beyond the files the walk finds (a path under a skipped directory, a component, a directory, a
link, whether a path leaves the repo and comes back). The cache fingerprint does not watch those, so every such question a ModuleMap
asks is kept (`ModuleMap.probes`, `ModuleMap.reenter`), stored with the graph (ProbeRecorder, cache.load_graph) and asked again when
the graph is loaded: a difference means the cached graph is not used.

Which file an import names is the compiler's answer, and ripple names a file only when the compiler, Node and the bundlers
agree on it. The compiler tries every TypeScript extension (.ts, .tsx, then the directory's index) and only then the
JavaScript ones (.js, .jsx), for a JavaScript importer too, and `./x.js` is the x.ts the build makes it when one is there.
Node and the bundlers run `./x.js` as written, and an extensionless `./x` is x.js for Node's require and the compiler but
x.mjs for Vite and Rollup (which also put .js before .ts). A specifier those disagree on is "unresolved", with the reason: a
guess would draw an edge to the wrong twin. The two languages share every id: x.js and x.ts are both `x`.

tsconfig.json is read for `baseUrl` and `paths` (the aliases `@app/*` and the like), and for `extends`
when it names another config in the repo by a relative path. An `extends` that names a package
(`@tsconfig/node18`) is not followed, so a `paths` that lives only there is not seen. A jsconfig.json is read the same
way (it is a tsconfig that allows JavaScript), for a TypeScript file as well as a JavaScript one: tsserver tries the
tsconfig.json and then the jsconfig.json of each directory, so a jsconfig.json is the project of every .js file the
tsconfig.json beside it does not hold. A .ts file is the build's, not the editor's: the nearest tsconfig.json that holds it
governs it, and only a file no tsconfig.json holds goes to the jsconfig.json above it that does. A config governs a .js file
only when it allows JavaScript (`allowJs` or `checkJs`, or it is a jsconfig.json). A wildcard include does not hold a file that a same-named file of a higher extension priority is
in (m.js beside m.ts, p.jsx beside p.js), as the compiler leaves it out; a file named in `files` is always held.

A config's `baseUrl` and `paths` are the aliases of the files it governs, and of no other. Every tsconfig.json
above an indexed file is read, and a file belongs to the nearest one whose `files`, `include` and `exclude`
cover it, as the compiler reads them (with no `include` and no `files`, every source file under the config's
directory; node_modules, bower_components, jspm_packages and `outDir` are left out when `exclude` is not
written). A file no config covers has no alias, so a bare import in it that needed one is never a repo file: it
names a package, except where a config above the file lists `references` and a config in that tree maps the
specifier, or a config whose include names the file keeps it out for a same-named twin (x.tsx beside x.ts: it is built
like its twin, with that config's aliases) and maps the specifier, when it is "unresolved" (which project owns the file is
then the open question). A `${configDir}` in a path of a config is the directory of the config that is compiled. A config that covers
nothing of its own (`"files": []`, the solution-style root of a Vite or shadcn app) hands a file to the first
project it `references` that covers it; references are read to MAX_REFERENCE_DEPTH levels, each config once, a
directory path meaning its tsconfig.json, and are not inherited through `extends`. The JSX settings read are the root
config's and those of the config that governs the file. `rootDirs` is not followed: a relative import that names no file
under a config that sets it is "unresolved", for the file may be in another of the roots.

Beyond the standard library this module needs the registry, to name the other language when an import reaches one of
its files, and the walk, to know which of them the other language's index reads. The parser is in ts_indexer.py.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import registry

SUFFIXES = (".ts", ".tsx", ".mts", ".cts")
JS_SUFFIXES = (".js", ".jsx", ".mjs", ".cjs")  # the JAVASCRIPT profile's source_suffixes
# `import "./x.js"` names x.ts: the compiler reads the extension the file will have after the build.
REWRITES = {".js": (".ts", ".tsx"), ".jsx": (".tsx", ".ts"), ".mjs": (".mts",), ".cjs": (".cts",)}
# What an import with no extension tries, then the same after a directory name's /index. .mjs and .cjs are never tried
# by the compiler or by Node's require, and a .mjs is named in full.
GUESSES = (".ts", ".tsx")
JS_GUESSES = (".js", ".jsx")
DECLARATIONS = (".d.ts", ".d.mts", ".d.cts")
# The order Vite's resolve.extensions tries an extensionless import in (Rollup's node-resolve puts .mjs first too), and
# the one file Node's require adds: where they name another file than the compiler does, which one runs is not known.
BUNDLER_ORDER = (".mjs", ".js", ".mts", ".ts", ".jsx", ".tsx")
NODE_ORDER = (".js",)
# esbuild's resolveExtensions (its default): no .mjs, .mts, .cjs or .cts (`./lib` beside only lib.mjs fails to resolve, run on 0.28.0), and .css
# before .json. Vite adds .mjs and .mts (BUNDLER_ORDER) and, in `vite build` only, .cjs as the last thing it tries (see `_unread`); nothing adds .cts.
ESBUILD_ORDER = (".tsx", ".ts", ".jsx", ".js", ".css", ".json")
# What Vite tries for a path with a trailing slash, `.` or `..`, before the directory: its extensions, then `.json`. (`vite build` also loads a
# `.cjs` there, but as the last thing it tries, after the directory's index: see `_unread`.) A `.js` written for what the build makes of a `.ts`
# is read the same way (`./lib.js/` loaded src/lib.ts, for either importer): Vite's own table, which has no `.ts` for a `.jsx` and no `.cts`
# for a `.js`.
VITE_ORDER = (*BUNDLER_ORDER, ".json")
VITE_REWRITES = {".js": (".ts", ".tsx"), ".jsx": (".tsx",), ".mjs": (".mts",), ".cjs": (".cts",)}
# The index files the compiler takes for a directory, in its order.
COMPILER_INDEX = (".ts", ".tsx", ".d.ts", ".js", ".jsx")
ADDED = "extension"  # the second item of an `_unread` answer that names a file only by the extension a resolver adds (`.json`)
# The extensions of a same-named file that keep a file out of a wildcard include (the compiler's extension priority:
# m.ts beside m.js holds m.ts only; a declaration file does not outrank a .js).
OUTRANKED_BY = {".tsx": (".ts",), ".js": (".ts", ".tsx"), ".jsx": (".ts", ".tsx", ".js"), ".mjs": (".mts",), ".cjs": (".cts",)}
MODULE_FORMATS = (".mjs", ".cjs")  # the suffixes a package ships a source under beside its .js (the dual-format layout)
CONFIG_NAMES = ("tsconfig.json", "jsconfig.json")  # in the order tsserver tries them in a directory
MAX_CONFIGS = 16  # tsconfig files read for one config, whatever it extends
MAX_REFERENCE_DEPTH = 4  # levels of `references` followed below a config (a config already read is not read again)
# What an include pattern may match (the compiler's supported extensions); `files` names a file outright.
SOURCE_EXTENSIONS = SUFFIXES + JS_SUFFIXES
IMPLICIT_EXCLUDES = ("node_modules", "bower_components", "jspm_packages")
# Files that hold code of the repo and that ripple does not read (no module id): a component of a framework. An import of one is
# never a package. The extensions an import may omit and a resolver adds without ripple's walk having the file: see `_on_disk`.
COMPONENTS = (".vue", ".svelte", ".astro")
CODE = SOURCE_EXTENSIONS + COMPONENTS
# What a resolver adds to a path with no extension (the compiler: .ts .tsx .d.ts .js .jsx; Node's require: .js .json .node; Vite, Rollup and
# esbuild: .mjs .js .mts .ts .jsx .tsx .json; a Vue or Svelte setup: the component's own), never .cts, and .cjs only as Vite's last resort. The one list: a file of
# one of them beside a directory is its twin (see `_file_of`), and one that holds code ripple does not read is what the import names.
PROBED = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".mts", ".json", ".node", *COMPONENTS, *DECLARATIONS)
# The modules Node 24 loads by a bare name (`require("module").builtinModules`): Node takes one of these before any package or any
# path a config maps, so `import "util"` is the builtin to Node even where `baseUrl` reaches a util.js of the repo. The names that
# only exist behind `node:` (`node:test`, `node:sqlite`, `node:sea`) are not in it: they are never a bare name.
NODE_BUILTINS = frozenset(
    (
        "assert assert/strict async_hooks buffer child_process cluster console constants crypto dgram diagnostics_channel dns "
        "dns/promises domain events fs fs/promises http http2 https inspector inspector/promises module net os path path/posix "
        "path/win32 perf_hooks process punycode querystring readline readline/promises repl stream stream/consumers stream/promises "
        "stream/web string_decoder sys timers timers/promises tls trace_events tty url util util/types v8 vm wasi worker_threads zlib "
        "_http_agent _http_client _http_common _http_incoming _http_outgoing _http_server _stream_duplex _stream_passthrough "
        "_stream_readable _stream_transform _stream_wrap _stream_writable _tls_common _tls_wrap"
    ).split()
)
CONFIG_DIR = "${configDir}"  # TypeScript 5.5: in a path of a config, the directory of the config being compiled (the extending one)


def _strip_suffix(rel: str) -> str:
    for suffix in SOURCE_EXTENSIONS:
        if rel.endswith(suffix):
            return rel[: -len(suffix)]
    return rel


def _is_index(rel: str) -> bool:
    return _strip_suffix(rel).rpartition("/")[2] == "index"


def _suffix_rank(rel: str) -> int:
    """Which of two files that fold to one id keeps it: .ts, .tsx, .mts, .cts, then .js, .jsx, .mjs, .cjs. A map holds the
    files of one language, so this only orders the suffixes of that language."""
    return next((i for i, suffix in enumerate(SOURCE_EXTENSIONS) if rel.endswith(suffix)), len(SOURCE_EXTENSIONS))


def module_id(rel: str) -> str:
    """The module a source file (a repo-relative posix path) is: no extension, index folded into its directory.

    This is the id a file has unless another file folds to the same one (see ModuleMap)."""
    stem = _strip_suffix(rel)
    head, _, tail = stem.rpartition("/")
    if tail == "index" and head:
        return head
    return stem


def strip_jsonc(text: str) -> str:
    """The JSON in a tsconfig: comments and trailing commas removed, and nothing else touched.

    A string is copied as it is (a `//` inside "http://x" is not a comment), so this cannot
    turn valid JSON into something else.
    """
    text = text.lstrip("﻿")
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(text[i : j + 1])
            i = j + 1
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
        else:
            out.append(c)
            i += 1
    stripped = "".join(out)
    # a comma followed (past white space) by a closing bracket is a trailing one
    result: list[str] = []
    i, n = 0, len(stripped)
    while i < n:
        c = stripped[i]
        if c == '"':
            j = i + 1
            while j < n and stripped[j] != '"':
                j += 2 if stripped[j] == "\\" else 1
            result.append(stripped[i : j + 1])
            i = j + 1
            continue
        if c == ",":
            j = i + 1
            while j < n and stripped[j] in " \t\r\n":
                j += 1
            if j < n and stripped[j] in "}]":
                i += 1
                continue
        result.append(c)
        i += 1
    return "".join(result)


@dataclass
class TsConfig:
    """What the import resolver reads from one tsconfig.json.

    base_url is a repo-relative directory ("." is the repo root; it may start with ".." when the config
    puts it outside the repo, and then nothing resolves through it) or None when no config sets one.
    paths maps a pattern (`@app/*`) to its targets, each already relative to the repo root.
    files lists every config that was read (this one and what it extends inside the repo): an edit
    to any of them changes what an import means.
    The last three say which files the config governs, every path repo-relative: `covered` the files it names,
    `include` and `exclude` the patterns it lists (or the compiler's defaults). A config that is not there
    covers nothing.
    """

    base_url: str | None = None
    paths: dict[str, list[str]] = field(default_factory=dict)
    problem: str = ""  # why the config could not be read, "" when it was (or was not there)
    files: list[str] = field(default_factory=list)
    # why JSX is not compiled to React's calls, "" when it is (or nothing says otherwise): a jsxFactory, jsxFragmentFactory
    # or jsxImportSource that names something else
    jsx_runtime: str = ""
    covered: tuple[str, ...] = ()
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    # the repo-relative path of this config, and the configs its `references` name that exist (each loaded the same way,
    # to MAX_REFERENCE_DEPTH levels, a config once however many name it). has_references is True when it lists any, read or not.
    path: str = ""
    references: tuple["TsConfig", ...] = ()
    has_references: bool = False
    # whether JavaScript is part of the program: `allowJs` or `checkJs`, and always for a jsconfig.json. A .js file the
    # config does not allow is no file of its program, whatever `include` says, so the config's `paths` are not its aliases.
    allow_js: bool = False
    root_dirs: bool = False  # `rootDirs` is set: a relative import may name a file in another of the roots

    def owner(self, rel: str, exists: Callable[[str], bool] | None = None) -> "TsConfig | None":
        """The config that governs the file: this one when it covers it, else the first project it references (and they
        reference, and so on) that does. A referenced project owns the files it covers, which is how a solution-style
        config (`"files": []` plus references) hands every file to the project that holds it."""
        if self.governs(rel, exists):
            return self
        for project in self.references:
            found = project.owner(rel, exists)
            if found is not None:
                return found
        return None

    def projects(self) -> list["TsConfig"]:
        """This config and every project it references, in the order they are consulted."""
        return [self, *(p for project in self.references for p in project.projects())]

    def governs(self, rel: str, exists: Callable[[str], bool] | None = None) -> bool:
        """Whether the config covers the file at this repo-relative path: it names it in `files`, or an `include`
        pattern matches it (and has a supported extension) and no `exclude` pattern does, and, when `exists` says which
        files there are, no same-named file of a higher extension priority is in the include too (see OUTRANKED_BY)."""
        if rel.endswith(JS_SUFFIXES) and not self.allow_js:
            return False
        if rel in self.covered:
            return True
        if not self._included(rel):
            return False
        suffix = next((s for s in OUTRANKED_BY if rel.endswith(s)), "")
        return not (exists is not None and any(exists(sib) and self._included(sib) for sib in (rel[: -len(suffix)] + o for o in OUTRANKED_BY.get(suffix, ()))))

    def outranked(self, rel: str, exists: Callable[[str], bool]) -> bool:
        """Whether the config's include holds the file and only a same-named file of higher extension priority (x.ts beside
        x.tsx, p.js beside p.jsx) keeps it out of the program: the file has no project, yet it is built like its twin."""
        if rel in self.covered or (rel.endswith(JS_SUFFIXES) and not self.allow_js) or not self._included(rel):
            return False
        return not self.governs(rel, exists)

    def _included(self, rel: str) -> bool:
        """Whether the include and exclude patterns hold the file, whatever else is beside it."""
        if not rel.endswith(SOURCE_EXTENSIONS):
            return False
        parts = rel.split("/")
        if any(_matches(_segments(spec), parts, 0, 0, True, False) for spec in self.exclude):
            return False
        return any(_matches(_segments(spec, include=True), parts, 0, 0, False, True) for spec in self.include)


# ---- which files a config covers: the compiler's include and exclude patterns


def _segments(spec: str, include: bool = False) -> list[str]:
    """The path parts of a pattern. An include whose last part has no `.`, `*` or `?` names a directory, so it
    gets `/**/*` after it (the compiler's rule); one whose last part is `**` names no file at all."""
    parts = [] if spec in ("", ".") else spec.split("/")
    if include:
        if parts and parts[-1] == "**":
            return ["<nothing>"]  # no path part equals this, so nothing matches
        if not parts or not re.search(r"[.*?]", parts[-1]):
            parts = [*parts, "**", "*"]
    return parts


def _part_matches(pattern: str, part: str, include: bool) -> bool:
    if "*" not in pattern and "?" not in pattern:
        return pattern == part
    if include and part in IMPLICIT_EXCLUDES:
        return False
    head, body = "", pattern
    if include and body[0] == "*":  # a wildcard at the start of a part does not match a leading dot
        head, body = "(?:[^./][^/]*)?", body[1:]
    elif include and body[0] == "?":
        head, body = "[^./]", body[1:]
    regex = head + "".join("[^/]*" if c == "*" else "[^/]" if c == "?" else re.escape(c) for c in body)
    return re.fullmatch(regex, part) is not None


def _matches(segments: list[str], parts: list[str], i: int, j: int, prefix: bool, include: bool) -> bool:
    """Whether the pattern parts from i match the path parts from j. `prefix` is an exclude, which also covers
    everything inside a directory it names; an include has to match the whole path."""
    if i == len(segments):
        return prefix or j == len(parts)
    if segments[i] == "**":
        k = j
        while True:
            if _matches(segments, parts, i + 1, k, prefix, include):
                return True
            # `**` stands for directories only. In an include it never takes a hidden one or node_modules; in an exclude it
            # takes any (the compiler's exclude matcher is `(/.+?)?`), so `**/*.stories.tsx` removes `.storybook/a.stories.tsx`
            if k >= len(parts) - 1 or (include and (parts[k].startswith(".") or parts[k] in IMPLICIT_EXCLUDES)):
                return False
            k += 1
    if j >= len(parts) or not _part_matches(segments[i], parts[j], include):
        return False
    return _matches(segments, parts, i + 1, j + 1, prefix, include)


def _slashes(path: str) -> str:
    """The path with `\\` as `/`, which is how the compiler reads every path a config writes."""
    return path.replace("\\", "/")


def _inside(repo: Path, rel: str) -> bool:
    """Whether the file the repo-relative path names is a file in the repo (a symlink may point out of it)."""
    try:
        path = repo / rel
        return path.is_file() and path.resolve().is_relative_to(repo.resolve())
    except OSError:
        return False


def _anchored(top: str, value: str) -> str | None:
    """The repo-relative path of a value written under `${configDir}` (the directory `top` of the config being compiled),
    None when it is not written that way."""
    if not value.startswith(CONFIG_DIR):
        return None
    return posixpath.normpath(posixpath.join(top, value[len(CONFIG_DIR) :].lstrip("/")))


def _read_options(repo: Path, rel: str, seen: list[str], top: str | None = None) -> tuple[dict, str]:
    """(compilerOptions with baseUrl and paths made repo-relative, a problem) of one config and its relative extends.

    seen holds the configs read so far and is shared by the whole chain, so a config is read once however many
    times it is named (a cycle, or a list that names itself) and at most MAX_CONFIGS are read in all.
    The `files`, `include` and `exclude` lists and `outDir` come back as (the directory they were written in,
    the value): a pattern is relative to the config that wrote it, not to the one that extends it. `top` is the
    directory of the config that started the chain, which a `${configDir}` in any of them stands for."""
    if rel in seen or len(seen) >= MAX_CONFIGS:
        return {}, ""
    seen.append(rel)
    top = posixpath.dirname(rel) if top is None else top
    path = repo / rel
    try:
        data = json.loads(strip_jsonc(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, UnicodeDecodeError) as error:
        return {}, f"{rel} could not be read: {error}"
    if not isinstance(data, dict):
        return {}, f"{rel} is not a JSON object"
    here = posixpath.dirname(rel)
    merged: dict = {}
    problem = ""
    parents = data.get("extends")
    for parent in parents if isinstance(parents, list) else [parents] if parents else []:
        # only a relative path into the repo; a package name is not followed
        if isinstance(parent, str) and parent.startswith("."):
            name = posixpath.normpath(posixpath.join(here, _slashes(parent)))
            if not name.endswith(".json"):
                name += ".json"
            if not name.startswith("..") and _inside(repo, name):
                options, problem_here = _read_options(repo, name, seen, top)
                merged.update(options)
                problem = problem or problem_here
    merged.pop("references", None)  # unlike the lists below, a project's references are not inherited through extends
    if isinstance(data.get("references"), list):
        merged["references"] = (here, data["references"])
    for key in ("files", "include", "exclude"):
        if isinstance(data.get(key), list):
            # a `${configDir}` pattern is made relative to this config, so it is joined to it like the others
            merged[key] = (here, [posixpath.relpath(_anchored(top, i), here or ".") if isinstance(i, str) and i.startswith(CONFIG_DIR) else i for i in data[key]])
    options = data.get("compilerOptions")
    if isinstance(options, dict):
        base = options.get("baseUrl")
        if isinstance(base, str):
            merged["baseUrl"] = _anchored(top, base) or posixpath.normpath(posixpath.join(here, _slashes(base)))
        for name in ("jsxFactory", "jsxFragmentFactory", "jsxImportSource"):
            if isinstance(options.get(name), str):
                merged[name] = options[name]
        for name in ("allowJs", "checkJs"):
            if isinstance(options.get(name), bool):
                merged[name] = options[name]
        if isinstance(options.get("outDir"), str):
            merged["outDir"] = ("", _anchored(top, options["outDir"])) if options["outDir"].startswith(CONFIG_DIR) else (here, _slashes(options["outDir"]))
        if isinstance(options.get("rootDir"), str):
            merged["rootDir"] = _anchored(top, options["rootDir"]) or posixpath.normpath(posixpath.join(here, _slashes(options["rootDir"])))
        if isinstance(options.get("rootDirs"), list):
            merged["rootDirs"] = bool(options["rootDirs"])
        paths = options.get("paths")
        if isinstance(paths, dict):
            # a target is relative to baseUrl when there is one, else to the config that wrote paths
            merged["paths"] = {k: [_slashes(t) for t in v if isinstance(t, str)] for k, v in paths.items() if isinstance(v, list)}  # a ${configDir} target is read in load_tsconfig
            merged["pathsBase"] = here
    return merged, problem


def _specs(options: dict, key: str) -> tuple[str, ...] | None:
    """The patterns written under `key`, each as a repo-relative path, None when no config along the chain wrote any."""
    if key not in options:
        return None
    base, items = options[key]
    return tuple(posixpath.normpath(posixpath.join(base, _slashes(item))) for item in items if isinstance(item, str))


def _references(repo: Path, options: dict, loaded: set[str], depth: int) -> list[TsConfig]:
    """The configs the `references` of a config name that exist, loaded. A path is relative to the config that lists it;
    a `.json` path is the config itself and any other is a directory holding a tsconfig.json (the compiler's rule).
    `loaded` is shared by the whole tree, so a config named twice, or one that names an ancestor, is read once."""
    if "references" not in options or depth >= MAX_REFERENCE_DEPTH:
        return []
    base, items = options["references"]
    found = []
    for item in items:
        path = item.get("path") if isinstance(item, dict) else None
        if not isinstance(path, str) or not path:
            continue
        name = posixpath.normpath(posixpath.join(base, _slashes(path)))
        if not name.endswith(".json"):
            name = posixpath.normpath(posixpath.join(name, "tsconfig.json"))
        if name.startswith("..") or name in loaded or not _inside(repo, name):
            continue
        loaded.add(name)
        found.append(load_tsconfig(repo, name, loaded, depth + 1))
    return found


def load_tsconfig(repo: Path, rel: str = "tsconfig.json", _loaded: set[str] | None = None, _depth: int = 0) -> TsConfig:
    """The tsconfig.json at the repo-relative path `rel` (the repo's root one by default) as a TsConfig, an empty
    one when there is none or it cannot be read. The projects it references are loaded with it (see `_references`)."""
    if not _inside(repo, rel):
        return TsConfig()
    here = posixpath.dirname(rel)
    seen: list[str] = []
    options, problem = _read_options(repo, rel, seen)
    loaded = {rel} if _loaded is None else _loaded
    projects = _references(repo, options, loaded, _depth)
    files = [f for f in seen if _inside(repo, f)]
    files += [f for project in projects for f in project.files if f not in files]
    base = options.get("baseUrl")
    # A baseUrl outside the repo stays: paths are relative to it, so they land outside the repo too and
    # name nothing ripple reads. Falling back to the config's own directory would name repo files that
    # the compiler never looks at.
    root = base if isinstance(base, str) else options.get("pathsBase", here)
    paths = {}
    for pattern, targets in options.get("paths", {}).items():
        # a target written with a trailing slash keeps it (`a/lib/`): the compiler reads it as a directory and esbuild as the file of that name first
        paths[pattern] = [
            (path + "/" if _slashes(t).endswith("/") and path not in (".", "") else path)
            for t in targets
            for path in [_anchored(here, t) or posixpath.normpath(posixpath.join(root, t))]
        ]
    runtime = ""
    for name, react in (("jsxFactory", "React.createElement"), ("jsxFragmentFactory", "React.Fragment"), ("jsxImportSource", "react")):
        if name in options and options[name] != react:
            runtime = runtime or f"{rel} sets {name} {options[name]}, not React's runtime, so when a component runs is not known"
    covered = _specs(options, "files")
    include = _specs(options, "include")
    exclude = _specs(options, "exclude")
    if include is None:  # `files` alone names the whole program; with neither, it is every file under the config
        include = () if covered is not None else (posixpath.normpath(posixpath.join(here, "**/*")),)
    if exclude is None:
        exclude = tuple(posixpath.normpath(posixpath.join(here, name)) for name in IMPLICIT_EXCLUDES)
        if "outDir" in options:
            out_base, out = options["outDir"]
            exclude += (posixpath.normpath(posixpath.join(out_base, out)),)
    return TsConfig(
        base_url=base,
        paths=paths,
        problem=problem,
        files=files,
        jsx_runtime=runtime,
        covered=covered or (),
        include=include,
        exclude=exclude,
        path=rel,
        references=tuple(projects),
        has_references=bool(options.get("references", ("", []))[1]),
        # the compiler's own default: allowJs when it is written, else checkJs
        allow_js=posixpath.basename(rel) == "jsconfig.json" or bool(options["allowJs"] if "allowJs" in options else options.get("checkJs")),
        root_dirs=bool(options.get("rootDirs")),
    )


def find_configs(repo: Path, files: list[Path]) -> list[str]:
    """The repo-relative paths of the configs that could govern one of the files (the ones in a directory above
    or holding a file), the root one first, and in a directory that has both its tsconfig.json before its jsconfig.json
    (the order tsserver tries them in, for a TypeScript file as for a JavaScript one)."""
    dirs = {""}
    for path in files:
        rel = posixpath.dirname(path.relative_to(repo).as_posix())
        while rel and rel not in dirs:
            dirs.add(rel)
            rel = posixpath.dirname(rel)
    found = []
    for directory in sorted(dirs):
        found += [posixpath.join(directory, name) for name in CONFIG_NAMES if _inside(repo, posixpath.join(directory, name))]
    return found


def _other_sources(repo: Path, files: list[Path]) -> list[str]:
    """The source files of the other language this front end reads (the .js files beside a TypeScript repo, the .ts files
    beside a JavaScript one) that the walk finds, repo-relative: the files an import of this language may name and its own
    index does not read. Only their being there matters to this language's answers, never what is in them."""
    from .indexer import find_source_files

    if not files:
        return []
    own = registry.language_of(files[0].name)
    found = [
        path.relative_to(repo).as_posix()
        for language in registry.LANGUAGES.values()
        if language.front_end == own.front_end and language.profile.name != own.profile.name
        for path in find_source_files(repo, language.profile)
    ]
    return sorted(found)


def config_files(repo: Path, files: list[Path] | None = None) -> list[str]:
    """The files besides the sources that the index of this repo depends on, whatever is in them: every config above an
    indexed file and what each extends inside the repo. `files` are the indexed files when the caller has them."""
    if files is None:
        from .indexer import find_source_files
        from .profile import TYPESCRIPT

        files = find_source_files(repo, TYPESCRIPT)
    names: list[str] = []
    for rel in find_configs(repo, files):
        names += [f for f in load_tsconfig(repo, rel).files if f not in names]
    # a package.json decides whether a directory import names its index file, and its `name` marks a bare import as one of this repo's
    names += [f for f in _package_files(repo, [path.relative_to(repo).as_posix() for path in files] + _other_sources(repo, files)) if f not in names]
    return names


def _package_files(repo: Path, rels: list[str]) -> list[str]:
    """The repo-relative paths of the package.json files in a directory holding one of the files or above it, shallowest first."""
    dirs = {""}
    for rel in rels:
        directory = posixpath.dirname(rel)
        while directory and directory not in dirs:
            dirs.add(directory)
            directory = posixpath.dirname(directory)
    return [posixpath.join(d, "package.json") for d in sorted(dirs) if _inside(repo, posixpath.join(d, "package.json"))]


def output_dirs(repo: Path, directory: str, filenames: list[str]) -> list[str]:
    """The repo-relative directories a tsconfig.json or jsconfig.json in `directory` (a repo-relative path, "" for the root)
    names as the compiler's `outDir`, through the configs it extends and the ones it references inside the repo (a
    library's tsconfig.json is often `"files": []` plus a reference to the tsconfig.build.json that holds the outDir).
    What is emitted there is built output (the compiler leaves it out of the program unless `exclude` says otherwise),
    never source: reading it would index every function twice. Only the TypeScript and JavaScript walks skip them (see
    indexer.walk_languages). A directory is not an output directory when it is, or is above, the directory of the
    config that names it, its `rootDir`, or a root of its `include` or `files` (that is in-place emit, or the sources
    themselves), nor when it holds a TypeScript source file (a .ts that is no declaration: a compiler writes none).
    Called by the walk, which lists what it skips."""
    found: list[str] = []
    seen: set[str] = set()
    for name in CONFIG_NAMES:
        if name in filenames:
            for out in _outputs_of(repo, posixpath.join(directory, name), seen, 0):
                if out not in found:
                    found.append(out)
    return found


def _outputs_of(repo: Path, rel: str, seen: set[str], depth: int) -> list[str]:
    """The output directories of the config at `rel` and of the projects it references (see output_dirs)."""
    if rel in seen or depth > MAX_REFERENCE_DEPTH or not _inside(repo, rel):
        return []
    seen.add(rel)
    here = posixpath.dirname(rel)
    options, _ = _read_options(repo, rel, [])
    found: list[str] = []
    if "outDir" in options:
        base, out = options["outDir"]
        out = posixpath.normpath(posixpath.join(base, out))
        if _is_output(repo, out, here, options):
            found.append(out)
    for item in options.get("references", ("", []))[1]:
        path = item.get("path") if isinstance(item, dict) else None
        if isinstance(path, str) and path:
            name = posixpath.normpath(posixpath.join(options["references"][0], _slashes(path)))
            if not name.endswith(".json"):
                name = posixpath.normpath(posixpath.join(name, "tsconfig.json"))
            if not name.startswith(".."):
                found += _outputs_of(repo, name, seen, depth + 1)
    return found


def _is_output(repo: Path, out: str, here: str, options: dict) -> bool:
    """Whether the directory `out` that the config in `here` names as outDir is build output (see output_dirs)."""
    if out in ("", ".") or out.startswith("..") or not _inside_dir(repo, out) or here == out or here.startswith(out + "/"):
        return False
    roots = [options["rootDir"]] if "rootDir" in options else []
    for key in ("include", "files"):
        for spec in _specs(options, key) or ():
            parts = spec.split("/")
            fixed = parts[: next((i for i, part in enumerate(parts) if re.search(r"[*?]", part)), len(parts))]  # the part before the first wildcard
            roots.append("/".join(fixed[:-1] if key == "files" or (fixed and "." in fixed[-1]) else fixed) or ".")
    if any(root == out or root.startswith(out + "/") for root in roots):
        return False
    return not _holds_typescript_source(repo / out)


def _holds_typescript_source(directory: Path) -> bool:
    """Whether a .ts, .tsx, .mts or .cts file that is no declaration is in the directory or below it."""
    for dirpath, dirnames, filenames in os.walk(directory):
        dirnames[:] = [d for d in dirnames if d not in IMPLICIT_EXCLUDES]
        if any(f.endswith(SUFFIXES) and not f.endswith(DECLARATIONS) for f in filenames):
            return True
    return False


def _inside_dir(repo: Path, rel: str) -> bool:
    try:
        return (repo / rel).resolve().is_relative_to(repo.resolve())
    except OSError:
        return False


def presence_files(repo: Path, files: list[Path]) -> list[str]:
    """The files the index of this repo depends on only by their being there (cache.fingerprint records no size or time
    for them): the other language's source files, which decide whether an import is unresolved or names nothing, and
    which same-named file keeps a file out of a config's include."""
    return _other_sources(repo, files)


def above_root(base: str) -> bool:
    """Whether a normalised repo-relative path leaves the repo (`..` or `../x`): a directory called `..x` is inside it."""
    return base == ".." or base.startswith("../")


def _url_scheme(specifier: str, scheme: str) -> bool:
    """Whether Node reads the specifier as a URL with this scheme (`file:`, `data:`). The URL parser drops leading and trailing
    control characters and spaces and every tab and newline, and takes the scheme in any case, so ` FILE://x` and `fi<tab>le://x`
    are file URLs."""
    cleaned = specifier.translate({9: None, 10: None, 13: None}).strip("".join(chr(c) for c in range(33)))
    return cleaned[: len(scheme)].lower() == scheme


def _file_url(specifier: str) -> bool:
    """Whether Node reads the specifier as a URL with the `file:` scheme."""
    return _url_scheme(specifier, "file:")


def _candidates(base: str, js: bool, directory: bool = False) -> list[str]:
    """The files an import of the path `base` (no extension, or one) may name for the TypeScript (js False) or the
    JavaScript pass of the compiler, in the order tried. `base` is `.` when `..` is written one level below the root, and
    that is the root's index file, not a file called `.ts`. A `directory` is written with a trailing slash (or is `.` or
    `..`): only its index file is a candidate."""
    pre = "" if base == "." else base + "/"
    plain = [] if base == "." or directory else [base]
    if js:
        written = plain if base.endswith(JS_SUFFIXES) else []
        return written + [b + ext for b in plain for ext in JS_GUESSES] + [f"{pre}index{ext}" for ext in JS_GUESSES]
    written = list(plain) if base.endswith(SUFFIXES) else []
    for ext, replacements in REWRITES.items():
        if base.endswith(ext) and not directory:
            written += [base[: -len(ext)] + other for other in replacements]
    return written + [b + ext for b in plain for ext in GUESSES] + [f"{pre}index{ext}" for ext in GUESSES]


def _runs_as_code(rel: str) -> bool:
    """Whether a file of this name may be run as code by a tool whatever it holds: every extension but `.json`. Node's require has a
    loader for `.js`, `.json` and `.node` and runs a file of any other extension, or of none, as JavaScript (it ran `exports.marker = 1`
    in a `.txt`, a `.svg`, a `.png` and a `.css`), so no extension but `.json` is known to be data, whatever esbuild (`.css`, `.txt`) or
    Vite (assets) make of it. The match is exact: Node, esbuild and Vite each read `.JSON` as no JSON. `rel` is the path a link leads to when
    it is one: the tools load a link by its real path."""
    return posixpath.splitext(posixpath.basename(rel))[1] != ".json"


def file_state(root: Path, rel: str) -> list:
    """What the file system holds at the repo-relative path `rel` (`root` is the repo's real path), as one short token the
    resolver's answers depend on: `[]` for nothing, `["!"]` for a path it cannot read (a link loop, a name too long), else
    `[kind]` with kind `f` (a file), `d` (a directory) or `o`, and a second item when the path is really somewhere else (a link,
    or a link in a directory above it): the repo-relative path it leads to, or None when that is outside the repo. Nothing in it is an
    absolute path."""
    try:
        path = root / rel
        if not path.exists():
            return []
        kind = "f" if path.is_file() else "d" if path.is_dir() else "o"
        real = path.resolve()
        if not real.is_relative_to(root):
            return [kind, None]
        target = real.relative_to(root).as_posix()
        target = "" if target == "." else target
        return [kind] if target == ("" if rel == "." else rel) else [kind, target]
    except (OSError, RuntimeError, ValueError):
        return ["!"]


def reenters_at(root: Path, base: str) -> bool:
    """Whether the repo-relative path `base`, which leaves the repo by `..`, lands inside it again as the file system has it
    (`../repo/a` from the root of /work/repo is /work/repo/a, and a link outside the repo may lead back in). True when it cannot be read:
    a path the file system cannot read is not claimed to be outside."""
    try:
        lexical = Path(os.path.normpath(root / base))
        return any(landing.is_relative_to(root) for landing in (lexical, lexical.resolve()))
    except (OSError, RuntimeError, ValueError):
        return True


_RECORDERS: list["ProbeRecorder"] = []
_RECORDING = threading.Lock()


class ProbeRecorder:
    """Collects, while it is open, what the file system was asked by every ModuleMap made (`ModuleMap.probes`, `ModuleMap.reenter`), as
    the record the cache stores with the graph: the answers of an import that names a file ripple does not read, a directory, a link or a
    path that leaves the repo hold only so long as these do, and none of them is a file the cache fingerprint watches. `probes_hold`
    asks the file system the same questions again. Maps made on another thread in the same window are included: that costs a cache miss
    at worst, never a stale answer."""

    def __enter__(self) -> "ProbeRecorder":
        self.maps: list[ModuleMap] = []
        with _RECORDING:
            _RECORDERS.append(self)
        return self

    def __exit__(self, *exc) -> None:
        with _RECORDING:
            _RECORDERS.remove(self)

    def record(self) -> dict:
        """{"fs": {repo-relative path: file_state}, "reenter": {repo-relative path above the root: whether it re-enters}}, both sorted."""
        fs: dict[str, list] = {}
        reenter: dict[str, bool | None] = {}
        for found in self.maps:
            for rel, state in found.probes.items():
                fs[rel] = state if fs.get(rel, state) == state else ["?"]  # a path that changed under the build matches nothing
            for base, back in found.reenter.items():
                reenter[base] = back if reenter.get(base, back) == back else None
        return {"fs": dict(sorted(fs.items())), "reenter": dict(sorted(reenter.items()))}


def probes_hold(repo: Path, record: object) -> bool:
    """Whether the file system still answers every question of a ProbeRecorder record as it did. A record that is not one (a cache
    written before records existed) holds for nothing."""
    if not isinstance(record, dict) or not isinstance(record.get("fs"), dict) or not isinstance(record.get("reenter"), dict):
        return False
    try:
        root = repo.resolve()
    except (OSError, RuntimeError):
        return False
    return all(file_state(root, rel) == state for rel, state in record["fs"].items()) and all(
        reenters_at(root, base) == back for base, back in record["reenter"].items()
    )


class ModuleMap:
    """The modules of one repo, and the answer to "which file does this import name".

    Every file has a module id of its own. Two files that fold to one id (src/a.ts and src/a/index.ts, or
    a.ts and a.tsx) do not share it: the one an import of the plain name reaches (the compiler tries a.ts,
    then a.tsx, then the directory's index) keeps the id, and the other is given an explicit one (src/a/index,
    or its whole path with the extension) and is listed in `shadowed`. A JavaScript package that ships one source
    twice (x.js and x.mjs, and x.cjs: the dual-format layout) is the same: x.js keeps `x`, and the others are
    also listed in `dual_format`, which is not a failure to read them.

    A map holds the files of one language, and resolve answers for an importer of it. A file of the other language
    that an import names is not in the map, and is told from a package (see `_pick` and `_has`).
    """

    def __init__(self, repo: Path, files: list[Path], config: TsConfig | None = None):
        # every config above a file by its directory ("" for the root one): the tsconfig.json, or the jsconfig.json
        # when there is no tsconfig.json; `config` is the root tsconfig.json. The jsconfig.json beside a tsconfig.json
        # is in `alongside`: it is the project of the files the tsconfig.json does not hold.
        self.configs: dict[str, TsConfig] = {}
        self.alongside: dict[str, TsConfig] = {}
        for rel in find_configs(repo, files):
            loaded = config if config is not None and rel == "tsconfig.json" else load_tsconfig(repo, rel)
            (self.alongside if posixpath.dirname(rel) in self.configs else self.configs)[posixpath.dirname(rel)] = loaded
        self.config = config if config is not None else self.configs.get("", TsConfig())
        # the configs (the nested ones, and the projects they reference) that could not be read, by path
        self.problems = {p.path: p.problem for c in [*self.configs.values(), *self.alongside.values()] for p in c.projects() if p.problem}
        self._governors: dict[str, TsConfig | None] = {}
        self._others: set[str] | None = None  # the other language's files the walk finds (see _has)
        self._elsewhere: dict[tuple, str] = {}  # (specifier, importer) -> _aliased_elsewhere's answer
        self._names: dict[str, str] | None = None  # package name -> its package.json (see _package_names)
        self._directories: dict[str, bool] = {}  # repo-relative path -> whether it is a directory of the repo (see _directory)
        # what the file system said outside the walk, for the cache to re-ask (see ProbeRecorder): repo-relative path -> file_state, and
        # repo-relative path above the root -> whether it re-enters the repo
        self.probes: dict[str, list] = {}
        self.reenter: dict[str, bool] = {}
        self._real_root: Path | None = None
        self.files = files
        self.modules: dict[str, str] = {}  # repo-relative path -> module id
        self.shadowed: list[str] = []  # the files that lost a clash over their id
        self.dual_format: list[str] = []  # the shadowed JavaScript files that are one source in another format of the winner's
        rels = [path.relative_to(repo).as_posix() for path in files]
        groups: dict[str, list[str]] = {}
        for rel in rels:
            groups.setdefault(module_id(rel), []).append(rel)
        used = set(groups)
        for folded, group in groups.items():
            group.sort(key=lambda rel: (_is_index(rel), _suffix_rank(rel), rel))
            self.modules[group[0]] = folded
            for rel in group[1:]:
                self.shadowed.append(rel)
                if rel.endswith(MODULE_FORMATS) and group[0].endswith(JS_SUFFIXES) and _strip_suffix(rel) == _strip_suffix(group[0]):
                    self.dual_format.append(rel)
                candidates = (_strip_suffix(rel), rel, *(f"{rel}#{n}" for n in range(2, len(rels) + 2)))
                chosen = next(c for c in candidates if c not in used)
                self.modules[rel] = chosen
                used.add(chosen)
        self.repo = repo
        with _RECORDING:
            for recorder in _RECORDERS:
                recorder.maps.append(self)

    def resolve(self, specifier: str, importer: str) -> tuple[str, str]:
        """("repo", module id), ("package", specifier), ("missing", specifier) or ("unresolved", why) for an import written in importer.

        "package" and "missing" are claims that the import cannot reach code of the repo, so they are made only when
        nothing the repo holds could be named: a directory, a package.json name or `imports` entry, or an alias of a
        config that does not govern the importer is left unresolved, because the file it names is decided by something
        ripple does not read or does not know applies."""
        if _url_scheme(specifier, "data:"):
            # the module is the text of the URL, which is code of this file, and it may import a file of the repo by its `file:` URL
            return "unresolved", (
                f"`{specifier[:40]}` is a data: URL: the module is code written in this file, and it may import a file of this repo "
                "by its file: URL, so what a call into it runs is not known"
            )
        if "\\" in specifier or _file_url(specifier):
            # a backslash is an escape sequence of the string, which is not decoded (`'\x2fabs/a.mjs'` is `/abs/a.mjs` to Node), and a
            # `file:` URL (any case, with the white space the URL parser drops) is a path on this machine
            return "unresolved", (
                f"`{specifier}` is a {'file: URL' if _file_url(specifier) else 'path written with an escape sequence'}: it may name a file of "
                "this repo, and ripple does not know where on a machine the repo is"
            )
        if specifier.startswith("."):
            if re.search(r"[?#%]", specifier):
                return "unresolved", (
                    f"`{specifier}` has a `?`, a `#` or a `%`: ESM and the bundlers read a relative specifier as a URL (a query and a fragment "
                    "are no part of the file name and `%2e` is a dot), the compiler and Node's require as a path, so which file it names is not known"
                )
            base = posixpath.normpath(posixpath.join(posixpath.dirname(importer), specifier))
            if above_root(base):  # an entry of the repo called `..x` is inside it, and is read like any other relative path
                if self._reenters(specifier, importer):
                    return "unresolved", (
                        f"`{specifier}` leaves the repo and comes back into it, so it names a file of this repo, "
                        "and ripple reads no path that goes outside it"
                    )
                return "package", specifier
            # a trailing slash, or `.` or `..` as the last part, names a directory and never a file
            directory = specifier.endswith("/") or specifier.rpartition("/")[2] in (".", "..")
            if directory:
                twin = self._slash_file(base, VITE_ORDER)
                if twin is not None:
                    return "unresolved", self._slash_reason(specifier, base, twin, "Vite (dev and build)", True)
                source = self._slash_source(base)
                if source is not None:
                    return "unresolved", (
                        f"`{specifier}` is written with a trailing slash, and Vite (dev and build) takes {source} for it, reading the written extension as what the "
                        "build makes of that source, which the other resolvers do not: which file it names is not known"
                    )
            found, why = self._pick([base], importer, specifier, directory)
            if why:
                return "unresolved", why
            if found:
                return self._reached(found, specifier, importer)
            # a file of the repo that ripple does not read (the walk skips it, or it is a component) is what the path names, written or
            # with an extension a resolver adds, and then it is no package and no missing path
            unread = self._unread(specifier, [base], directory)
            if unread is not None and unread[0] == "unresolved":
                return unread
            governor = self.governor(importer)
            if (unread is None or unread[1] == ADDED) and governor is not None and governor.root_dirs:
                return "unresolved", f"{governor.path} sets rootDirs, so `{specifier}` may name a file in another of the roots, which ripple does not follow"
            return ("package", specifier) if unread is not None else ("missing", specifier)
        if specifier.startswith("/"):
            # a path on this machine, for either language: the compiler and Node read it from the file system, a bundler from its root
            return "unresolved", f"`{specifier}` is an absolute path: it may name a file of this repo, and ripple does not know where on a machine the repo is"
        if specifier.startswith("#"):
            return "unresolved", f"`{specifier}` is a subpath import: the `imports` of the nearest package.json maps it, and ripple does not read package.json"
        governor = self.governor(importer)
        if governor is not None:
            if re.search(r"[?#%]", specifier):
                # the part before a query or fragment is what an alias maps: a bundler keeps the rest as a query and loads the repo's
                # file (esbuild bundles `src/a.mjs?v=1` for `@/a.mjs?v=1`), the compiler resolves nothing
                cut = re.search(r"[?#]", specifier)
                plain = specifier[: cut.start()] if cut else specifier
                if plain and self._reaches(plain, governor, importer):
                    return "unresolved", (
                        f"`{specifier}` has a `?`, a `#` or a `%` and `{plain}` is an alias of {governor.path}: a bundler reads the query and the "
                        "fragment apart from the file name and finds the file of the repo, the compiler does not resolve it, so which file it names is not known"
                    )
            # a trailing slash names a directory: the compiler (and Node's require) take its index, a bundler may take the file of the
            # same name, so a file `lib.js` beside or instead of `lib/` leaves the answer open
            directory = specifier.endswith("/")
            places = self._places(specifier, governor)
            if directory:
                twin = self._file_of(places)
                if twin is not None:
                    return "unresolved", (
                        f"`{specifier}` is written with a trailing slash, which names the directory (the compiler takes its index file if it has one), "
                        f"and {twin} is the file a bundler takes for it: which one it names is not known"
                    )
            if not directory:
                # a `paths` target written with a slash (`a/lib/`): the compiler takes the directory's index, esbuild the file `a/lib.js` first. Only
                # the first place that holds a file for the path is read, so a slash target behind one that holds it (`["b/x", "a/lib/"]` with a b/x.js)
                # is never asked
                targets = self._targets(specifier, governor)
                slashed = [i for i, (raw, target) in enumerate(zip(self._raw_places(specifier, governor), targets)) if target is not None and raw.endswith("/")]
                for i, place in enumerate(places[: slashed[-1] + 1] if slashed else []):
                    if i in slashed:
                        twin = self._slash_file(place, ESBUILD_ORDER)
                        if twin is not None:
                            return "unresolved", self._slash_reason(specifier, place, twin, "esbuild", False)
                    if i < slashed[-1] and self._holds(place):
                        break
            # a target written as a JSON file (`a/x.json`) that is the first to hold a file for the path: esbuild and tsc both load it (the
            # latter with resolveJsonModule off too), whatever a later target or a `.js` beside it holds, and it holds no code, so the import
            # is the package `./data.json` is. A Node builtin is the builtin to Node whatever a config maps it to.
            builtin = specifier in NODE_BUILTINS or specifier.startswith("node:")
            data = None if directory or builtin else self._leading_data(places, self._targets(specifier, governor))
            if data is not None:
                places, found, why = places[: data + 1], None, ""
            else:
                found, why = self._pick(places, importer, specifier)
            if why:
                return "unresolved", why
            if found:
                if specifier in NODE_BUILTINS or specifier.startswith("node:"):
                    return "unresolved", (
                        f"`{specifier}` is a Node builtin, which Node loads whatever {governor.path} maps it to, and the file it maps it to "
                        f"({found}) is what a bundler may load (esbuild does for the browser): which one runs is not known"
                    )
                return self._reached(found, specifier, importer)
            # a file the walk skips or ripple does not read (build output, a .vue component) is no package, as for a relative path
            unread = self._unread(specifier, places, directory)
            if unread is not None and unread[0] == "unresolved":
                return unread
        if specifier.startswith("node:"):
            return "package", specifier  # the scheme says the builtin, and no config maps it into the repo
        why = self._aliased_elsewhere(specifier, importer, governor) or self._own_package(specifier)
        return ("unresolved", why) if why else ("package", specifier)

    def _reaches(self, specifier: str, governor: TsConfig, importer: str) -> bool:
        """Whether the config's aliases give the bare specifier a file of the repo or a path into it: a `paths` entry it matches, or
        something a baseUrl, a place or a skipped directory holds at the path."""
        if self._maps(specifier, governor, importer):
            return True
        unread = self._unread(specifier, self._places(specifier, governor), specifier.endswith("/"))
        return unread is not None and unread[0] == "unresolved"

    def _unread(self, specifier: str, places: list[str], directory: bool) -> tuple[str, str] | None:
        """What the file system holds at the places of an import that no index reads, for a relative path and an alias alike.

        ("unresolved", why) when a place, or a place with an extension a resolver adds (or `/index`), is a file of the repo that
        holds code ripple does not read (a declaration file, a component, source the walk skips) or that a tool may run as code (any
        extension but `.json`: see `_runs_as_code`); ("file", "") when something is written there that holds none (a `.json` file, a
        package's file, a link out of the repo); ("file", ADDED) when the only such file is the place with `.json` added (`./data` beside
        data.json: Node's require, Vite and esbuild load it); None when nothing is. Only the first kind is a file the import may name:
        JSON and a package's file are outside the repo's code, as `./data.json` always was."""
        found = None
        for place in places:
            if above_root(place):
                continue
            if self._exists(place):
                if place.endswith(DECLARATIONS) or self._repo_source(place):
                    return "unresolved", self._unread_reason(specifier, place, written=True, directory=directory)
                where = self._workspace(place)
                if where is not None:
                    return "unresolved", (
                        f"`{specifier}` names {place}, a link to the directory {where} of this repo (a workspace package), whose entry its package.json "
                        "(`main`, `module`, `types`, `exports`) or an index file chooses, and ripple reads nothing through a link in node_modules, so which "
                        "file it names is not known"
                    )
                found = ""
                continue
            hit = self._on_disk(place, directory, self._holds_code)
            if hit is not None:
                return "unresolved", self._unread_reason(specifier, hit)
            if directory:
                continue
            if self._twin(place, ".json"):
                found = ADDED if found is None else found
                continue
            # Node's require loads x.node (a native addon) and esbuild bundles x.css, where the other tool resolves nothing: the path
            # is no missing one, and the file is not one ripple reads
            other = self._twin(place, ".node") or self._twin(place, ".css")
            if other is not None:
                return "unresolved", self._unread_reason(specifier, other)
        if found is None:
            # `vite build` adds `.cjs` as the last thing it tries (its commonjs plugin: `./lib` beside only lib.cjs loaded it, and so did `./lib/`
            # where there is no directory), after the directory's index, where esbuild, tsc and Node's require resolve nothing: a path that one tool
            # loads is no missing path. A link that leaves the repo is the file Vite loads too.
            for place in places:
                cjs = self._twin(place, ".cjs")
                if cjs is not None and (self._repo_source(cjs) or self._outside(cjs)):
                    return "unresolved", self._unread_reason(specifier, cjs, directory=directory)
        return None if found is None else ("file", found)

    def _leading_data(self, places: list[str], targets: list[str | None]) -> int | None:
        """The index of the first place that holds a file for the path when that file is a JSON file the place is written as (a `paths` target
        `a/x.json`, or a link to a `.json` file), else None: an earlier place that holds anything else (code the walk reads, a file
        `_earlier_file` finds, a directory) decides first, and the compiler's own order then applies (`_pick`). A link from node_modules to a
        directory of the repo is not tested here: the places up to the JSON one go to `_unread`, which finds it. Only a TARGET written with the
        extension counts (`targets` has each place's `paths` target before `*` is filled in, None for the baseUrl place): tsc reads the extension
        of the target, and a `.json` that the specifier or `*` supplies is a name it adds an extension to (`x.json.ts` beside `x.json`), where
        esbuild takes the JSON file, so the two disagree whenever resolveJsonModule is off."""
        for i, place in enumerate(places):
            target = targets[i] if i < len(targets) else None
            if target is not None and target.endswith(".json") and self._is_json(place):
                return i
            if self._holds(place) or self._directory(place):
                return None
        return None

    def _holds(self, place: str) -> bool:
        """Whether the place holds a file for the path: code the walk reads (either pass), or a file `_earlier_file` finds."""
        return bool(self._first([place], False, False) or self._first([place], True, False) or self._earlier_file(place))

    def _workspace(self, place: str) -> str | None:
        """The repo-relative directory the place leads to when it is a directory of the repo reached through a link from a path the repo
        keeps no code under (`node_modules/foo` linked to packages/foo, a workspace package), else None. `_directory` refuses such a path
        for being a package's, but the tools load the repo's file behind it: esbuild and tsc loaded packages/foo/lib.js for it."""
        state = [] if above_root(place) else self._probe(place)
        if not state or state[0] != "d" or len(state) < 2 or state[1] is None:
            return None
        return None if any(part in IMPLICIT_EXCLUDES for part in state[1].split("/")) else state[1]

    def _outside(self, rel: str) -> bool:
        """Whether the repo-relative path is a file that is a link leading out of the repo."""
        state = self._probe(rel)
        return bool(state) and state[0] == "f" and not self._within(state)

    def _is_json(self, place: str) -> bool:
        """Whether the place is a file really inside the repo, written with the extension `.json`, that is JSON itself or a link to a JSON file."""
        if above_root(place) or not place.endswith(".json"):
            return False
        state = self._probe(place)
        if not state or state[0] != "f" or not self._within(state):
            return False
        return (place if len(state) < 2 else state[1]).endswith(".json")

    def _slash_file(self, base: str, order: tuple[str, ...]) -> str | None:
        """The file a tool that tries the file of a directory's name first loads for `base/`, or None: `base` with the first extension of `order`
        that is a file of the repo. Vite (dev and build) does it for a relative path with a trailing slash, `.` and `..` (`./lib/` loaded
        src/lib.js, and `..` from src/sub loaded src.js beside the directory src), esbuild for a `paths` target written with one. The compiler
        and Node's require take the directory's index only. The root has no such file (`.` is the directory itself), and a path through a
        package's directory is a package's. A link that leaves the repo is the file the tools load (`_twin`), and `.cjs` is not tried here: Vite's
        build takes it after the directory's index (see `_unread`)."""
        if base == "." or above_root(base) or any(part in IMPLICIT_EXCLUDES for part in base.split("/")):
            return None
        return next((base + ext for ext in order if self._twin(base, ext)), None)

    def _slash_source(self, base: str) -> str | None:
        """The source file Vite takes for a relative path written with a trailing slash and a `.js`, `.jsx`, `.mjs` or `.cjs` extension when the
        file of that name is not there (`./lib.js/` loaded src/lib.ts, `./lib.mjs/` src/lib.mts), for an importer of either language, else None.
        Where the written file exists Vite loads it, and `_unread` judges it."""
        if base == "." or above_root(base) or any(part in IMPLICIT_EXCLUDES for part in base.split("/")) or self._twin(base, "") is not None:
            return None
        for ext, others in VITE_REWRITES.items():
            if base.endswith(ext):
                return next((name for name in (base[: -len(ext)] + other for other in others) if self._twin(name, "")), None)
        return None

    def _slash_reason(self, specifier: str, base: str, twin: str, who: str, relative: bool) -> str:
        """Why an import that names the directory `base/` and has the file `twin` beside it is unresolved. Only a tool that does what it says
        is named: the compiler takes the directory's index for a relative path and for a `paths` target alike, Node's require only for a relative
        path whose directory has an index.js (it reads no `paths`, and loads neither a .ts nor a .tsx index), and where there is no directory
        both resolve nothing."""
        pre = base + "/"
        require = "Node's require"
        if self._directory(base):
            compiler = next((f"{pre}index{ext}" for ext in COMPILER_INDEX if self._is_file(f"{pre}index{ext}")), None)
            node = f"{pre}index.js" if relative and self._is_file(f"{pre}index.js") else None
            if self._has_package_json(base):
                side = f"the directory {base}/, whose entry its package.json chooses"
            elif compiler is not None and node == compiler:
                side = f"the directory {base}/ (the compiler and {require} take its index file {compiler})"
            elif compiler is not None and node is not None:
                side = f"the directory {base}/ (the compiler takes its index file {compiler} and {require} {node})"
            elif compiler is not None:
                side = f"the directory {base}/ (the compiler takes its index file {compiler})"
            else:
                side = f"the directory {base}/, which holds no index file ripple reads"
        elif (self._probe(base) or [""])[0] == "d":
            side = f"the directory {base}/, a link that leaves the repo, which ripple does not read"
        elif relative:
            side = f"no directory (there is no {base}/, so the compiler and {require} resolve nothing for it)"
        else:
            side = f"no directory (there is no {base}/, so the compiler resolves nothing for it)"
        return (
            f"`{specifier}` names {side}, and the file {twin} to {who}, which tries the file of the directory's name before the directory, "
            "so which one it names is not known"
        )

    def _holds_code(self, rel: str) -> bool:
        """Whether a file a resolver finds by adding an extension (or `/index`) holds code ripple does not read. A `.node` addon is left to its
        own rule in `_unread` (Node's require takes `.json` before it, and no bundler adds it), though Node loads it as code."""
        return rel.endswith(DECLARATIONS) or (not rel.endswith(".node") and self._repo_source(rel))

    def _earlier_file(self, place: str) -> str | None:
        """The first file a bundler may take at a `paths` target before the one that holds the file found: anything `_on_disk` finds for the place
        (as written, with an extension a resolver adds, or as a directory's index) or `_data_at` does; None when the place holds nothing
        else. A file the walk reads is left to the compiler's own order (`_first`: its TypeScript pass runs over every place before its
        JavaScript one), so only a file the walk does not see counts here. Every question goes through `_probe`, so nothing the walk skips
        escapes the cache record."""
        return self._data_at(place) or self._on_disk(place, False, lambda name: not self._has(name))

    def _data_at(self, place: str) -> str | None:
        """The file a bundler takes at a `paths` target that holds no code ripple reads: the target itself (a.json), the target with
        `.json` or `.css` added, or the `index.json` or `index.css` of the directory of that name; else None."""
        return (
            self._twin(place, "")
            or self._twin(place, ".json")
            or self._twin(place, ".css")
            or self._twin(f"{place}/index", ".json")
            or self._twin(f"{place}/index", ".css")
        )

    def _twin(self, place: str, ext: str) -> str | None:
        """`place` with `ext` added when that is a file (a link out of the repo counts: the tools load it), else None. Node's require
        (.js, .json, .node), Vite and Rollup (.json) and esbuild (.css, .json) add the extension to a path with no extension and take
        that file before the directory of the name; tsc adds no extension for any of them."""
        if place == "." or above_root(place):
            return None
        twin = place + ext
        state = self._probe(twin)
        return twin if state and state[0] == "f" else None

    @staticmethod
    def _spellings(base: str, directory: bool) -> tuple[list[str], list[str]]:
        """(the files, then the directory's index files) that an import of `base` may name: the path as written and with each extension a
        resolver adds, and the compiler's own readings of it (a `.js` for the `.ts` it is built from). A `directory` names no file."""
        pre = "" if base == "." else base + "/"
        indexes = [f"{pre}index{ext}" for ext in PROBED]
        if directory or base == ".":
            return [], indexes
        files = [base, *_candidates(base, False), *_candidates(base, True), *(base + ext for ext in PROBED)]
        return [name for name in dict.fromkeys(files) if name not in indexes], indexes

    def _file_of(self, places: list[str]) -> str | None:
        """The first file a place names as a file, not as a directory (its own name and every extension a resolver adds), that is on disk."""
        return next((name for place in places for name in self._spellings(place, False)[0] if not above_root(name) and self._is_file(name)), None)

    def _on_disk(self, base: str, directory: bool, keep: Callable[[str], bool]) -> str | None:
        """The first file of the repo, on disk, that an import of `base` may name by adding an extension (to the path, or to `index` in the
        directory), as the compiler, Node's require and the bundlers do, and that `keep` accepts: None when there is none. The walk skips
        some files (a hidden directory, the root build output) and ripple reads no .vue, .svelte or .astro, so `_has` cannot tell them."""
        files, indexes = self._spellings(base, directory)
        return next((name for name in [*files, *indexes] if not above_root(name) and self._is_file(name) and keep(name)), None)

    def _unread_reason(self, specifier: str, path: str, written: bool = False, directory: bool = False) -> str:
        """Why an import that names the file `path` of the repo, which ripple does not read as a module, is left unresolved. Every reason
        names only tools that load the file for this specifier: a relative path is read by all of them, a bare name only through the config
        (esbuild and the compiler read baseUrl and paths, Vite needs a plugin, Node's require reaches the file only through NODE_PATH, which
        it searches after node_modules), and a Node builtin is what Node loads whatever the repo holds. `written` is a file the specifier
        names as written, where no extension was added: Node's require adds none to `x.css` or `x.node`, it loads the file by its extension."""
        bare = not specifier.startswith(".")
        if bare and (specifier in NODE_BUILTINS or specifier.startswith("node:")):
            return (
                f"`{specifier}` is a Node builtin, which Node loads before any path, and {path} is a file of the repo that a bundler or the "
                "compiler may take for it, so which one a tool takes is not known"
            )
        if path.endswith(DECLARATIONS):
            return f"`{specifier}` names {path}, a declaration file: it holds types and no code, so what a name from it runs is not known"
        if directory and not bare and written:
            # a path written with a trailing slash that is a file: Vite loads the file (dev and build), and the tools that read a slash as the
            # directory (Node's require, esbuild, the compiler) resolve nothing for it
            return (
                f"`{specifier}` is written with a trailing slash and names the file {path}: Vite (dev and build) loads the file, and Node's require, "
                "esbuild and the compiler, which read the slash as a directory, resolve nothing, so which file it names is not known"
            )
        if directory and not bare and path.endswith(".cjs"):
            return (
                f"`{specifier}` is written with a trailing slash and names no directory of the repo, and `vite build` loads the file {path} for it "
                "as the last thing it tries (its commonjs plugin; the dev server does not), where Node's require, esbuild and the compiler resolve "
                "nothing, so which file it names is not known"
            )
        if path.endswith(".cjs") and not written:
            who = "Vite (through a plugin that reads the config)" if bare else "Vite's build"
            return (
                f"`{specifier}` names {path} once `.cjs` is added, which {who} does as the last thing it tries (its commonjs plugin) and esbuild, "
                "the compiler and Node's require do not, so which file it names is not known"
            )
        if self._has(path):
            reader = "a bundler that reads the config does" if bare else "Vite and Rollup do"
            return f"`{specifier}` names {path} once an extension is added, which {reader} and Node's require does not, so which file it names is not known"
        state = self._probe(path)
        if len(state) > 1 and state[1] and state[1] != path and self._repo_source(path):
            loader = "a tool that reaches the link (a bundler or the compiler through the config)" if bare else "Node's require and the bundlers"
            return f"`{specifier}` names {path}, a link to {state[1]}, which {loader} loads by its real path and may run as code, so what it does is not known"
        if written and posixpath.splitext(posixpath.basename(path))[1] and not path.endswith(CODE) and self._repo_source(path):
            return self._written_reason(specifier, path, bare)
        if path.endswith(".node"):
            if bare:
                return (
                    f"`{specifier}` names {path}, a native addon: Node's require loads one only when NODE_PATH reaches it (it searches that after "
                    "node_modules) and a bundler does not resolve it, so which file it names is not known"
                )
            return (
                f"`{specifier}` names {path}, a native addon: Node's require may load it (it adds .node to a path) and a bundler does not "
                "resolve it, so which file it names is not known"
            )
        if path.endswith(".css"):
            return (
                f"`{specifier}` names {path}, a stylesheet: esbuild may bundle it (it adds .css to a path) and Node's require and Vite do "
                "not, so which file it names is not known"
            )
        if path.endswith(COMPONENTS):
            return f"`{specifier}` names {path}, a component file of this repo that ripple does not read (a .vue, .svelte or .astro file), so what it does is not known"
        if not path.endswith(CODE) and self._repo_source(path):
            loader = "esbuild loads as JavaScript (Node's require and Vite do when they reach the path)" if bare else "Node's require, esbuild and Vite load as JavaScript"
            return f"`{specifier}` names {path}, a file with no extension, which {loader}, so what it does is not known"
        if self._repo_source(path):
            return (
                f"`{specifier}` names {path}, a source file of this repo that ripple does not read (it is in a hidden directory, "
                "or one the walk skips), so what it does is not known"
            )
        return f"`{specifier}` names {path}, a file that ripple does not read, so what it does is not known"

    def _written_reason(self, specifier: str, path: str, bare: bool) -> str:
        """Why a written file of an extension that is not `.json` (`./data.txt`, `./logo.svg`, `./style.css`, `./x.node`) is left unresolved:
        Node's require has a loader for `.js`, `.json` and `.node` only and runs any other extension as JavaScript, where esbuild loads
        `.css` and `.txt` as data and refuses most others, Vite makes an asset of images, text and CSS, and tsc resolves none of them."""
        ext = posixpath.splitext(posixpath.basename(path))[1]
        who = "Node's require (it reaches the file only through NODE_PATH, which it searches after node_modules)" if bare else "Node's require"
        what = "loads it as a native addon" if ext == ".node" else "runs it as JavaScript, as it does any extension it has no loader for"
        others = "a bundler that reads the config may load it as data (esbuild's `.css` and `.txt` loaders)" if bare else (
            "a bundler may load it as data (esbuild's `.css` and `.txt` loaders, Vite's assets)"
        )
        return (
            f"`{specifier}` names {path}, a file of the repo with the extension `{ext}`: {who} {what}, and {others} or refuse it, so what a call "
            "through it runs is not known"
        )

    def _reached(self, found: str, specifier: str, importer: str) -> tuple[str, str]:
        """The answer for a specifier that reached the file `found` (see `_pick`): its module, or, for a file of the other
        language, why it is not followed. It is no package and no repo file ripple reads in this pass, and counting its
        calls as outside the repo would say it is code ripple cannot see when it is code ripple reads in the other pass."""
        if found in self.modules:
            return "repo", self.modules[found]
        here, there = (registry.label(registry.language_of(path).profile.name) for path in (importer, found))
        return "unresolved", f"`{specifier}` names {found}, a {there} file, whose calls ripple does not follow from {here}"

    def jsx_runtime(self, importer: str) -> str:
        """Why JSX in this file is not known to compile to React's calls, "" when nothing says otherwise: what the config
        that governs the file sets, and what the root config does (a file no config holds may still be built with it)."""
        governor = self.governor(importer)
        return (governor.jsx_runtime if governor is not None else "") or self.config.jsx_runtime

    def governor(self, importer: str) -> TsConfig | None:
        """The config whose aliases the file has: the nearest config up its directory tree that holds it, or the project
        it references that does (see TsConfig.owner). In a directory with both, the tsconfig.json is tried before the
        jsconfig.json beside it, and a JavaScript file the tsconfig.json does not hold is the jsconfig.json's, as tsserver
        assigns it.

        A TypeScript file is the build's: the nearest tsconfig.json that holds it, however near a jsconfig.json is (tsc
        compiles it with that tsconfig.json's paths, where tsserver would open it in the jsconfig.json). Only a file no
        tsconfig.json holds goes to the jsconfig.json above it that does, which is the project tsserver gives it.

        None when no config does. A config that could not be read has no aliases and, with nothing read from it,
        the compiler's default coverage (everything under its directory), so a file below it is not handed the
        next config's aliases: which config is the file's is not known."""
        if importer not in self._governors:
            if importer.endswith(SUFFIXES):
                found = self._climb(importer, ("tsconfig.json",)) or self._climb(importer, ("jsconfig.json",))
            else:
                found = self._climb(importer, CONFIG_NAMES)
            self._governors[importer] = found
        return self._governors[importer]

    def _climb(self, importer: str, names: tuple[str, ...]) -> TsConfig | None:
        """The nearest config named in `names` that holds the file, trying each directory from the file's up."""
        here = posixpath.dirname(importer)
        while True:
            for config in (self.configs.get(here), self.alongside.get(here)):
                if config is not None and posixpath.basename(config.path) in names:
                    found = config.owner(importer, self._has)
                    if found is not None:
                        return found
            if not here:
                return None
            here = posixpath.dirname(here)

    def _aliased_elsewhere(self, specifier: str, importer: str, governor: TsConfig | None) -> str:
        """Why a bare import that the governing config (or none) does not give a repo file is not known to be a package,
        "" when it is not in doubt. Two things leave a file's aliases unknown:

        - a config whose include names the file keeps it out for a same-named file of higher priority (x.tsx beside x.ts):
          the file is in no project of the compiler, but it is built like its twin, with that config's aliases, and the
          config maps the specifier;
        - a config above the file lists `references` (so which project holds the file is a question the configs answer,
          and here they answer none) and a config in that tree maps the specifier.

        Such an import is no more a package than the file the alias names, so it is left unresolved with the reason. A file
        that no include names (an app the root config leaves out) has no aliases, and its bare import is a package."""
        if governor is not None:
            return ""
        key = (specifier, importer)
        if key not in self._elsewhere:
            every = [p for c in [*self.configs.values(), *self.alongside.values()] for p in c.projects()]
            twin = list(dict.fromkeys(p.path for p in every if p.outranked(importer, self._has) and self._maps(specifier, p, importer)))
            if twin:
                self._elsewhere[key] = (
                    f"`{specifier}` is an alias in {', '.join(twin)}, whose include holds {importer} but for a same-named file of higher "
                    "priority, so which project builds it is not known"
                )
            else:
                self._elsewhere[key] = self._unattributed(specifier, importer)
        return self._elsewhere[key]

    def _unattributed(self, specifier: str, importer: str) -> str:
        """Why a bare import in a file no config governs is not known to be a package, "" when it is not in doubt.

        It is in doubt when a config above the file lists `references` and a config in that tree gives the specifier an
        alias (a `paths` pattern that is not a bare `*`, or a repo file the `*` or `baseUrl` reach)."""
        chain, here = [], posixpath.dirname(importer)
        while True:
            chain += [c for c in (self.configs.get(here), self.alongside.get(here)) if c is not None]
            if not here:
                break
            here = posixpath.dirname(here)
        if not any(c.has_references for c in chain):
            return ""
        mapping = list(dict.fromkeys(p.path for c in chain for p in c.projects() if self._maps(specifier, p, importer)))
        if not mapping:
            return ""
        return f"`{specifier}` is an alias in {', '.join(mapping)}, but no config covers {importer}, so whether this is that alias is not known"

    def _own_package(self, specifier: str) -> str:
        """Why a bare import is not known to be a package from outside the repo, "" when it is: its package name is the `name`
        of a package.json of the repo. A package imports itself by its name (its `exports` map the subpaths), and a
        workspace package is imported by its name from the others (linked into node_modules): both reach repo code through
        a package.json that ripple does not read beyond its `name`."""
        parts = specifier.split("/")
        name = "/".join(parts[:2]) if specifier.startswith("@") else parts[0]
        where = self._package_names().get(name)
        if where is None:
            return ""
        return f"`{specifier}` names the package {name}, which {where} is in this repo, and its entry is chosen by that package.json, which ripple does not follow"

    def _package_names(self) -> dict[str, str]:
        """{package name: the package.json of the repo that holds it}, from the `name` of the package.json files above the sources
        of either language (nothing else of one is read)."""
        if self._names is None:
            self._names = {}
            for rel in _package_files(self.repo, [*self.modules, *self._has_others()]):
                try:
                    data = json.loads((self.repo / rel).read_text(encoding="utf-8"))
                except (OSError, ValueError, UnicodeDecodeError):
                    continue
                if isinstance(data, dict) and isinstance(data.get("name"), str) and data["name"]:
                    self._names.setdefault(data["name"], rel)
        return self._names

    def _maps(self, specifier: str, config: TsConfig, importer: str) -> bool:
        """Whether the config gives the specifier an alias: a `paths` entry it matches (a bare `*` aside), or a repo
        file or directory its `paths` or `baseUrl` reach."""
        for key in config.paths:
            star = key.find("*")
            if star < 0:
                if key == specifier:
                    return True
            elif key != "*" and len(specifier) >= len(key) - 1 and specifier.startswith(key[:star]) and specifier.endswith(key[star + 1 :]):
                return True
        found, why = self._pick(self._places(specifier, config), importer, specifier)
        return found is not None or bool(why)

    def _places(self, specifier: str, config: TsConfig) -> list[str]:
        """The repo paths (no extension, or one) a bare specifier may name through the config, in the order the compiler
        looks: each target of the longest `paths` pattern that matches, then the specifier under `baseUrl`."""
        return [posixpath.normpath(raw) for raw in self._raw_places(specifier, config)]

    def _targets(self, specifier: str, config: TsConfig) -> list[str | None]:
        """For each place `_places` has: the `paths` target it came from as written, before `*` is filled in (`a/*`), and None for the `baseUrl`
        place. A rule about how a target is written (a slash at its end, `.json`) asks this and not the place: `*` may supply either."""
        best, _ = self._best_pattern(specifier, config)
        found: list[str | None] = list(config.paths[best]) if best is not None else []
        if config.base_url is not None:
            found.append(None)
        return found

    @staticmethod
    def _best_pattern(specifier: str, config: TsConfig) -> tuple[str | None, str]:
        """(the longest `paths` pattern that matches the specifier, what its `*` captured)."""
        best, captured = None, ""
        for pattern in config.paths:
            star = pattern.find("*")
            if star < 0:
                if pattern == specifier and (best is None or len(pattern) > len(best)):
                    best, captured = pattern, ""
                continue
            prefix, suffix = pattern[:star], pattern[star + 1 :]
            if len(specifier) >= len(prefix) + len(suffix) and specifier.startswith(prefix) and specifier.endswith(suffix):
                if best is None or len(prefix) > len(best.partition("*")[0]):
                    best, captured = pattern, specifier[len(prefix) : len(specifier) - len(suffix)]
        return best, captured

    def _raw_places(self, specifier: str, config: TsConfig) -> list[str]:
        best, captured = self._best_pattern(specifier, config)
        places = [target.replace("*", captured, 1) for target in config.paths[best]] if best is not None else []
        if config.base_url is not None:
            places.append(posixpath.join(config.base_url, specifier))
        return places

    def _pick(self, places: list[str], importer: str, specifier: str, directory: bool = False) -> tuple[str | None, str]:
        """(the file the specifier names, "") for an import written in importer, (None, why) when it names a file that is
        not known (the answer depends on a resolver ripple cannot see), or (None, "") when it names no file.

        The compiler tries the TypeScript extensions across every place first and the JavaScript ones after, for any
        importer, so a TypeScript importer reaches the .ts file wherever it is and a .js file only when no .ts file is
        there. A JavaScript importer is run by Node or a bundler, which find the .js file: where both a TypeScript and a
        JavaScript file are named, the two disagree, and so does Vite or Node with the compiler on an extensionless import
        that has twins in another format (x.js and x.mjs). A file counts when ripple reads it or the other language's
        index does (see `_has`); this is the only place a candidate path is tested, so aliases are told as relative
        imports are."""
        js = importer.endswith(JS_SUFFIXES)
        ts_hit, js_hit = self._first(places, False, directory), self._first(places, True, directory)
        if js and ts_hit is not None and js_hit is not None:
            return None, (
                f"`{specifier}` names {ts_hit[0]} to the compiler, which tries TypeScript files first, and {js_hit[0]} to Node "
                "and the bundlers, so which file it names is not known"
            )
        hit = ts_hit or js_hit
        if hit is None:
            # no file, but a directory of the repo is no package and no missing path: what its package.json or a file that is
            # not source names is not known
            named = next((place for place in places if self._directory(place)), None)
            return (None, self._directory_reason(specifier, named)) if named is not None else (None, "")
        file, place = hit
        # a directory the compiler tries before the one the file was found in: its package.json may name another file
        for earlier in places[: places.index(place)]:
            if self._directory(earlier) and self._has_package_json(earlier):
                return None, self._directory_reason(specifier, earlier)
        # a file at a place tried before: a bundler takes the first place that holds a file for the path (the path itself, with an extension
        # added, or the index of a directory of that name), wherever the walk skips it (node_modules, dist, a hidden directory) and whatever it
        # holds (data the compiler adds no extension for, code the walk does not read), and the compiler may go on to the file found later.
        # A place that holds nothing for the path, or the very file found, is no rival
        if not directory:
            for earlier in places[: places.index(place)]:
                rival = self._earlier_file(earlier)
                if rival is not None:
                    return None, (
                        f"`{specifier}` names {file}, but {rival} is at an earlier place and a bundler takes the first place that has a "
                        "file for the path, so which file it names is not known"
                    )
        # the file was reached through a directory (its index), or beside a directory that the compiler's TypeScript pass
        # enters first: either way the directory's package.json (`main`, `types`, `module`, `exports`) picks the file
        if self._directory(place) and self._has_package_json(place) and not (hit is ts_hit and not self._is_index_of(file, place)):
            return None, self._directory_reason(specifier, place)
        if file in self.modules and not place.endswith(SOURCE_EXTENSIONS):
            why = self._disagreement(file, place, directory, js, specifier)
            if why:
                return None, why
        return file, ""

    @staticmethod
    def _is_index_of(file: str, place: str) -> bool:
        """Whether `file` is the index file of the directory `place` (`.` is the root)."""
        return posixpath.dirname(file) == ("" if place == "." else place) and posixpath.basename(file).startswith("index.")

    @staticmethod
    def _directory_reason(specifier: str, place: str) -> str:
        # one wording whether or not a package.json is there: the answer must not depend on a file the cache does not watch (a
        # directory that holds no source has none of its package.json fingerprinted), and either way the entry is not known
        return (
            f"`{specifier}` names the directory {place}/, whose entry its package.json (`main`, `module`, `types`, `exports`) or an index file "
            "ripple does not read chooses, so which file it names is not known"
        )

    def _directory(self, place: str) -> bool:
        """Whether the repo-relative path is a directory of the repo that is not one of a package's (a path through
        node_modules and the like names a package)."""
        if place not in self._directories:
            ok = not above_root(place) and not any(part in IMPLICIT_EXCLUDES for part in place.split("/"))
            state = self._probe(place) if ok else []
            self._directories[place] = bool(state) and state[0] == "d" and self._within(state)
        return self._directories[place]

    def _has_package_json(self, place: str) -> bool:
        return self._is_file(posixpath.join("" if place == "." else place, "package.json"))

    def _probe(self, rel: str) -> list:
        """What the file system holds at the repo-relative path (see file_state), asked once and kept for the cache to re-ask."""
        if rel not in self.probes:
            if self._real_root is None:
                self._real_root = self.repo.resolve()
            self.probes[rel] = file_state(self._real_root, rel)
        return self.probes[rel]

    @staticmethod
    def _within(state: list) -> bool:
        """Whether a file_state is not a link that leads out of the repo."""
        return len(state) < 2 or state[1] is not None

    def _is_file(self, rel: str) -> bool:
        """Whether the repo-relative path is a file really inside the repo (a link out of it is not one of its files)."""
        state = self._probe(rel)
        return bool(state) and state[0] == "f" and self._within(state)

    def _exists(self, base: str) -> bool:
        state = self._probe(base)
        return bool(state) and state[0] != "!"

    def _first(self, places: list[str], js: bool, directory: bool) -> tuple[str, str] | None:
        """(the first file of the compiler's pass over the places, the place it was found at), or None."""
        for place in places:
            hit = next((c for c in _candidates(place, js, directory) if self._has(c)), None)
            if hit is not None:
                return hit, place
        return None

    def _disagreement(self, file: str, base: str, directory: bool, js: bool, specifier: str) -> str:
        """Why an extensionless import that reaches `file` is not known to name it: Vite and Rollup try .mjs first and .js
        before .ts, esbuild tries .tsx, .ts, .jsx, .js, .css and .json (so a lib.jsx beats a lib.js, and a lib.css a lib/index.js), and
        for a JavaScript importer Node's require tries .js, .json and .node, so they may name another file the repo has. Each tries its
        extensions after the path as written and before the directory of the name, and then in the directory's index: a lib.json beside
        lib/index.js is the file they name (the compiler adds no extension for JSON), and so is an index.json beside index.jsx for
        Node's require. A file at the path as written, with no extension, comes first for Node's require, esbuild and Vite (they load it as
        JavaScript), where the compiler adds an extension. For a TypeScript importer a `.js` or `.jsx` beside the source is its build output and
        no rival, and a `.mjs` is one (Vite takes it before the `.ts`; tsc makes it only of a `.mts`)."""
        written = None if directory or base == "." else self._twin(base, "")
        if written is not None and written != file:
            return (
                f"`{specifier}` names {file} to the compiler, which adds an extension, and {written}, the path as written, to a resolver that "
                "tries the path as written first (esbuild does, and Node's require and Vite when they reach the path), so which file it names "
                "is not known"
            )
        tried = {
            "Vite and Rollup": (*BUNDLER_ORDER, ".json"),
            "esbuild": ESBUILD_ORDER,
            **({"Node's require": (*NODE_ORDER, ".json", ".node")} if js else {}),
        }
        pre = "" if base == "." else base + "/"
        for who, order in tried.items():
            pick = None if directory or base == "." else next((base + ext for ext in order if self._named(base + ext)), None)
            pick = pick or next((f"{pre}index{ext}" for ext in order if self._named(f"{pre}index{ext}")), None)
            # for a TypeScript importer a .js or .jsx file of the same name is what the build makes of the source, not a rival to it; a .mjs
            # or .cjs is not (tsc makes those of a .mts or .cts), so Vite's .mjs beside a .ts is a file the compiler does not take
            if pick is not None and pick != file and (js or not pick.endswith((".js", ".jsx"))):
                if not specifier.startswith("."):
                    # a bare name reaches the repo through the config: esbuild and the compiler read baseUrl and paths, Vite does with a
                    # plugin, and Node's require only through NODE_PATH
                    who = {"Vite and Rollup": "Vite and Rollup (with a plugin that reads them)", "Node's require": "Node's require (when NODE_PATH reaches it)"}.get(who, who)
                return f"`{specifier}` names {file} to the compiler and {pick} to {who}, so which file it names is not known"
        return ""

    def _named(self, rel: str) -> bool:
        """Whether a resolver that adds this extension finds a file: one the walk finds (see `_has`), or a JSON file, a stylesheet or a
        native addon, which no index reads."""
        stem, dot, ext = rel.rpartition(".")
        return self._has(rel) or (ext in ("json", "node", "css") and self._twin(stem, dot + ext) is not None)

    def _has(self, rel: str) -> bool:
        """Whether the repo-relative path is a file the walk finds, of either language: one ripple reads here (in
        `modules`), or one the other language's index reads. A file the walk skips (node_modules, build output,
        a .d.ts) is no source file, whatever is on disk."""
        return rel in self.modules or rel in self._has_others()

    def _has_others(self) -> set[str]:
        if self._others is None:  # one walk, once, and only when an import reaches no file of this language
            self._others = set(_other_sources(self.repo, self.files))
        return self._others

    def _reenters(self, specifier: str, importer: str) -> bool:
        """Whether a relative specifier that leaves the repo by `..` lands inside it again, as the file system has it (see reenters_at)."""
        base = posixpath.normpath(posixpath.join(posixpath.dirname(importer), specifier))
        if base not in self.reenter:
            if self._real_root is None:
                self._real_root = self.repo.resolve()
            self.reenter[base] = reenters_at(self._real_root, base)
        return self.reenter[base]

    def _repo_source(self, base: str) -> bool:
        """Whether a repo-relative path that exists, and that no index reads, is a source file of this repo: one of the languages'
        extensions (or a component's) or any extension but `.json`, really inside the repo (a link into it from node_modules counts), and not in a directory of a
        package. What the walk skips (a hidden directory, the root dist, build or env) is not outside the repo for being skipped. A JSON file
        holds no code to follow, and a package's file is outside the repo as it was; a file of any other extension (a stylesheet, an image,
        text) is source here, for Node's require runs it as JavaScript (see `_runs_as_code`)."""
        state = self._probe(base)
        if not state or state[0] != "f" or not self._within(state):
            return False
        where = base if len(state) < 2 else state[1]
        if not (base.endswith(CODE) or _runs_as_code(where)):
            return False
        return not any(part in IMPLICIT_EXCLUDES for part in where.split("/"))
