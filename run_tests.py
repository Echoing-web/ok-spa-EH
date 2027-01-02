"""Run the project's unittest suite with the current Python interpreter.

No arguments runs the whole suite: this is the commit / pull-request gate.
For fast iteration pass selectors to run only related test modules:

    python run_tests.py HotelEngine            # test module name substring
    python run_tests.py tests/TestHotel.py     # one test file
    python run_tests.py src/hotel/engine.py    # tests that import or mention this module
    python run_tests.py --changed              # tests related to changed files
    python run_tests.py --changed --transitive # also follow transitive src/ importers
    python run_tests.py -j 8                   # parallel LPT-sharded worker pool
    python run_tests.py --list Hotel           # print the selection, run nothing

A source module is matched against test files that import it (``from src.hotel
import engine`` included) or contain its dotted name (for example in a
``patch("src.hotel.engine.X")`` string). Pass ``--transitive`` to walk the
reverse import graph across ``src/`` so shared infrastructure edits pull in
downstream callers' tests automatically.
"""
from __future__ import annotations

import argparse
import ast
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
import warnings

ROOT = os.path.dirname(os.path.abspath(__file__))
TESTS_DIRNAME = "tests"
DEFAULT_TIMING_CACHE = os.path.join("cache", "test_timings.json")


def _test_files(root: str) -> list[str]:
    tests_dir = os.path.join(root, TESTS_DIRNAME)
    return sorted(
        f"{TESTS_DIRNAME}/{name}"
        for name in os.listdir(tests_dir)
        if name.startswith("Test") and name.endswith(".py")
    )


def _source_dotted(rel_path: str) -> str | None:
    rel = rel_path.replace("\\", "/").lstrip("./")
    if not rel.startswith("src/") or not rel.endswith(".py"):
        return None
    parts = rel[:-3].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _resolve_relative_import(
    importer_dotted: str,
    is_package: bool,
    level: int,
    module: str | None,
) -> str:
    """Resolve a relative ``from ..pkg import name`` to a dotted module path."""
    if level <= 0:
        return module or ""
    parts = importer_dotted.split(".")
    pkg_parts = parts if is_package else parts[:-1]
    drop = level - 1
    if drop > len(pkg_parts):
        return ""
    base = pkg_parts[: len(pkg_parts) - drop] if drop else pkg_parts
    if module:
        base = [*base, *module.split(".")]
    return ".".join(p for p in base if p)


def _imported_modules(
    path: str,
    *,
    importer_dotted: str | None = None,
    is_package: bool = False,
) -> set[str]:
    """Every dotted name a Python file imports, with ``from pkg import name`` assembled."""
    with open(path, encoding="utf-8", errors="replace") as handle:
        source = handle.read()
    with warnings.catch_warnings():
        # Test/source files are only scanned, never executed here.
        warnings.simplefilter("ignore", SyntaxWarning)
        try:
            tree = ast.parse(source, filename=path)
        except SyntaxError:
            return set()
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level and importer_dotted:
                module = _resolve_relative_import(
                    importer_dotted, is_package, node.level, node.module
                )
            else:
                module = node.module or ""
            if module:
                names.add(module)
            for alias in node.names:
                if alias.name != "*":
                    names.add(f"{module}.{alias.name}" if module else alias.name)
    return names


def _build_src_reverse_deps(root: str) -> dict[str, set[str]]:
    """Build ``imported_module -> {importing_src_modules}`` across ``src/``."""
    src_dir = os.path.join(root, "src")
    if not os.path.isdir(src_dir):
        return {}
    known_modules: dict[str, tuple[str, bool]] = {}
    for dirpath, _dirnames, filenames in os.walk(src_dir):
        if "__pycache__" in dirpath:
            continue
        for fname in filenames:
            if not fname.endswith(".py"):
                continue
            full = os.path.join(dirpath, fname)
            rel = os.path.relpath(full, root).replace("\\", "/")
            dotted = _source_dotted(rel)
            if dotted:
                known_modules[dotted] = (full, fname == "__init__.py")

    reverse: dict[str, set[str]] = {}
    for mod, (full, is_pkg) in known_modules.items():
        imports = _imported_modules(full, importer_dotted=mod, is_package=is_pkg)
        for imp in imports:
            if not imp.startswith("src"):
                continue
            # Match either exact known module or its nearest known parent package/module.
            candidate = imp
            while candidate and candidate != "src":
                if candidate in known_modules:
                    if candidate != mod:
                        reverse.setdefault(candidate, set()).add(mod)
                    break
                if "." not in candidate:
                    break
                candidate = candidate.rsplit(".", 1)[0]
    return reverse


def expand_transitive_sources(root: str, initial_dotted: set[str]) -> set[str]:
    """Return *initial_dotted* plus all ``src.*`` modules that transitively import them."""
    if not initial_dotted:
        return set()
    reverse = _build_src_reverse_deps(root)
    visited = set(initial_dotted)
    queue = deque(initial_dotted)
    while queue:
        cur = queue.popleft()
        for importer in reverse.get(cur, ()):
            if importer not in visited:
                visited.add(importer)
                queue.append(importer)
    return visited


def _references(path: str, dotted: str) -> bool:
    if any(name == dotted or name.startswith(dotted + ".") for name in _imported_modules(path)):
        return True
    with open(path, encoding="utf-8", errors="replace") as handle:
        text = handle.read()
    return re.search(r"(?<![\w.])" + re.escape(dotted) + r"(?![\w])", text) is not None


def _tests_for_source(
    root: str,
    rel_path: str,
    test_files: list[str],
    *,
    transitive: bool = False,
) -> list[str]:
    dotted = _source_dotted(rel_path)
    if not dotted:
        return []
    targets = expand_transitive_sources(root, {dotted}) if transitive else {dotted}
    target_prefixes = tuple(t + "." for t in targets)
    pattern = re.compile(
        r"(?<![\w.])(?:" + "|".join(re.escape(t) for t in sorted(targets, key=len, reverse=True)) + r")(?![\w])"
    )
    matched: set[str] = set()
    for rel in test_files:
        full = os.path.join(root, rel)
        imports = _imported_modules(full)
        if any(name in targets or name.startswith(target_prefixes) for name in imports):
            matched.add(rel)
            continue
        with open(full, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
        if pattern.search(text) is not None:
            matched.add(rel)
    return sorted(matched)


def _changed_files(root: str) -> list[str]:
    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args], cwd=root, capture_output=True, text=True, check=False
        )

    diff = git("diff", "--name-only", "HEAD")
    if diff.returncode != 0:
        return []
    names = set(filter(None, (line.strip() for line in diff.stdout.splitlines())))
    untracked = git("ls-files", "--others", "--exclude-standard")
    names.update(filter(None, (line.strip() for line in untracked.stdout.splitlines())))
    return sorted(names)


def select_tests(
    root: str,
    selectors: list[str] | tuple[str, ...] = (),
    *,
    changed: bool = False,
    changed_files: list[str] | None = None,
    transitive: bool = False,
) -> tuple[list[str], list[str]]:
    """Return ``(selected test files, problems)`` for the given selectors.

    Test files are paths relative to *root* (``tests/TestX.py``). Problems are
    human-readable messages: any problem makes the selection unusable.
    """
    test_files = _test_files(root)
    picked: set[str] = set()
    problems: list[str] = []

    for raw in selectors:
        selector = raw.strip().replace("\\", "/")
        if os.path.isabs(raw):
            selector = os.path.relpath(raw, root).replace("\\", "/")
        if selector.startswith("./"):
            selector = selector[2:]
        path = os.path.join(root, selector)

        is_source = (
            selector == "src" or selector.startswith("src/") or selector.startswith("src.")
        )
        if is_source:
            base: str | None = None
            if selector.endswith(".py") and os.path.isfile(path):
                base = selector
            elif "/" not in selector:
                stem = selector.replace(".", "/")
                base = next(
                    (
                        candidate
                        for candidate in (stem + ".py", stem + "/__init__.py")
                        if os.path.isfile(os.path.join(root, candidate))
                    ),
                    None,
                )
            if base is None:
                problems.append(f"{raw}: source module not found")
                continue
            related = _tests_for_source(root, base, test_files, transitive=transitive)
            if related:
                picked.update(related)
            else:
                problems.append(f"{raw}: no test imports or mentions {_source_dotted(base)}")
        elif selector.endswith(".py") or selector.startswith(f"{TESTS_DIRNAME}/"):
            if selector in test_files:
                picked.add(selector)
            else:
                problems.append(f"{raw}: not a tests/Test*.py file")
        else:
            needle = selector.rsplit(".", 1)[-1].lower()
            hits = [rel for rel in test_files if needle in os.path.basename(rel).lower()]
            if hits:
                picked.update(hits)
            else:
                problems.append(f"{raw}: no test file name contains {needle!r}")

    if changed:
        files = _changed_files(root) if changed_files is None else changed_files
        notes: list[str] = []
        for name in files:
            rel = name.replace("\\", "/")
            if rel.startswith(f"{TESTS_DIRNAME}/") and rel in test_files:
                picked.add(rel)
            elif rel.endswith(".py") and rel.startswith("src/"):
                related = _tests_for_source(root, rel, test_files, transitive=transitive)
                if related:
                    picked.update(related)
                else:
                    notes.append(f"{rel}: no test imports or mentions {_source_dotted(rel)}")
        if not picked and notes:
            problems.extend(notes)
        elif notes:
            print("note: " + "; ".join(notes), file=sys.stderr)

    return sorted(picked), problems


def _build_suite(files: list[str], root: str) -> unittest.TestSuite:
    tests_dir = os.path.join(root, TESTS_DIRNAME)
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for rel in files:
        suite.addTests(
            loader.discover(tests_dir, pattern=os.path.basename(rel), top_level_dir=tests_dir)
        )
    return suite


def _load_timing_cache(cache_path: str) -> dict[str, float]:
    try:
        with open(cache_path, encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, dict):
            return {
                str(k): float(v)
                for k, v in data.items()
                if isinstance(v, (int, float)) and v >= 0
            }
    except (OSError, ValueError, TypeError):
        pass
    return {}


def _save_timing_cache(cache_path: str, timings: dict[str, float]) -> None:
    try:
        parent = os.path.dirname(cache_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        existing = _load_timing_cache(cache_path)
        existing.update({k: round(float(v), 4) for k, v in timings.items()})
        fd, tmp_path = tempfile.mkstemp(prefix="timings_", suffix=".json", dir=parent or ".")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(existing, handle, indent=2, sort_keys=True)
            os.replace(tmp_path, cache_path)
        except Exception:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise
    except OSError:
        pass


def _expand_heavy_work_items(
    files: list[str],
    workers: int,
    *,
    timings: dict[str, float] | None = None,
    root: str | None = None,
    heavy_sec_threshold: float = 25.0,
    heavy_kb_threshold: float = 80.0,
) -> list[tuple[float, dict]]:
    """Expand files into LPT work items, splitting super-heavy modules across sub-shards.

    Each returned item is ``(estimated_weight, {"file": rel, "part": i, "parts": k})``.
    When ``parts == 1``, the entire module runs in one shard; when ``parts > 1``,
    each worker runs only tests where ``index % parts == part``, guaranteeing exact
    disjoint union coverage of every test method inside the heavy module.
    """
    cache = timings or {}
    items: list[tuple[float, dict]] = []
    max_parts = max(1, min(workers, 6))
    for rel in files:
        if rel in cache:
            est = max(0.01, float(cache[rel]))
            parts = (
                min(max_parts, max(2, int(est // heavy_sec_threshold) + 1))
                if workers > 1 and est >= heavy_sec_threshold
                else 1
            )
        elif root:
            try:
                kb = max(1.0, float(os.path.getsize(os.path.join(root, rel))) / 1024.0)
            except OSError:
                kb = 1.0
            est = kb
            parts = (
                min(max_parts, max(2, int(kb // heavy_kb_threshold) + 1))
                if workers > 1 and kb >= heavy_kb_threshold
                else 1
            )
        else:
            est = 1.0
            parts = 1

        per_part_weight = est / parts
        for part in range(parts):
            items.append((per_part_weight, {"file": rel, "part": part, "parts": parts}))
    return items


def partition_lpt(
    files: list[str],
    workers: int,
    *,
    timings: dict[str, float] | None = None,
    root: str | None = None,
) -> list[list[str]]:
    """Longest-Processing-Time-First (LPT) bin-packing of test modules into shards.

    Falls back to file byte size when no historical timing exists so large suites
    (e.g. ``tests/TestHotel.py``) are scheduled first into separate shards.
    """
    if not files:
        return []
    n_shards = max(1, min(int(workers), len(files)))
    if n_shards == 1:
        return [list(files)]

    weights: list[tuple[float, str]] = []
    cache = timings or {}
    for rel in files:
        if rel in cache:
            w = max(0.01, float(cache[rel]))
        elif root:
            try:
                w = max(1.0, float(os.path.getsize(os.path.join(root, rel))) / 1024.0)
            except OSError:
                w = 1.0
        else:
            w = 1.0
        weights.append((w, rel))

    weights.sort(key=lambda item: (-item[0], item[1]))
    loads = [0.0] * n_shards
    buckets: list[list[str]] = [[] for _ in range(n_shards)]
    for w, rel in weights:
        idx = min(range(n_shards), key=lambda i: loads[i])
        buckets[idx].append(rel)
        loads[idx] += w
    return [b for b in buckets if b]


def _partition_work_items_lpt(
    files: list[str],
    workers: int,
    *,
    timings: dict[str, float] | None = None,
    root: str | None = None,
) -> list[list[dict]]:
    """LPT-pack potentially sub-sharded module work items across *workers* shards."""
    if not files:
        return []
    work_items = _expand_heavy_work_items(files, workers, timings=timings, root=root)
    n_shards = max(1, min(int(workers), len(work_items)))
    work_items.sort(key=lambda it: (-it[0], it[1]["file"], it[1]["part"]))
    loads = [0.0] * n_shards
    buckets: list[list[dict]] = [[] for _ in range(n_shards)]
    for w, spec in work_items:
        idx = min(range(n_shards), key=lambda i: loads[i])
        buckets[idx].append(spec)
        loads[idx] += w
    return [b for b in buckets if b]


def _iter_leaf_tests(suite: unittest.TestSuite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _iter_leaf_tests(item)
        else:
            yield item


def _atomic_write_json(path: str, payload: dict) -> None:
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix="shard_", suffix=".json", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def _run_shard_worker(shard_in: str, shard_out: str, root: str) -> int:
    """Execute one shard of test specs in-process and checkpoint JSON after every item."""
    with open(shard_in, encoding="utf-8") as handle:
        payload = json.load(handle)
    raw_items = payload.get("items") or [
        {"file": f, "part": 0, "parts": 1} for f in payload.get("files", [])
    ]

    tests_dir = os.path.join(root, TESTS_DIRNAME)
    loader = unittest.TestLoader()
    module_timings: dict[str, float] = {}
    total_run = 0
    total_skipped = 0
    failures: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []
    executed_keys: list[str] = []
    t_all = time.monotonic()

    for spec in raw_items:
        rel = spec["file"]
        part = int(spec.get("part", 0))
        parts = int(spec.get("parts", 1))
        key = f"{rel}#{part}/{parts}"
        t0 = time.monotonic()
        discovered = loader.discover(
            tests_dir, pattern=os.path.basename(rel), top_level_dir=tests_dir
        )
        if parts > 1:
            leaf_tests = list(_iter_leaf_tests(discovered))
            selected = [t for idx, t in enumerate(leaf_tests) if idx % parts == part]
            suite = unittest.TestSuite(selected)
        else:
            suite = discovered
        stream = open(os.devnull, "w", encoding="utf-8")
        try:
            runner = unittest.TextTestRunner(stream=stream, verbosity=0)
            result = runner.run(suite)
        finally:
            stream.close()
        dt = round(time.monotonic() - t0, 4)
        module_timings[rel] = round(module_timings.get(rel, 0.0) + dt, 4)
        total_run += result.testsRun
        total_skipped += len(result.skipped)
        for test_case, tb in result.failures:
            failures.append({"module": rel, "test": str(test_case), "traceback": tb})
        for test_case, tb in result.errors:
            errors.append({"module": rel, "test": str(test_case), "traceback": tb})
        executed_keys.append(key)
        # Incremental atomic checkpoint so native crashes never re-run already completed items
        _atomic_write_json(
            shard_out,
            {
                "complete": False,
                "files": sorted({s["file"] for s in raw_items}),
                "executed_keys": list(executed_keys),
                "tests_run": total_run,
                "skipped": total_skipped,
                "failures": list(failures),
                "errors": list(errors),
                "module_timings": dict(module_timings),
                "elapsed_sec": round(time.monotonic() - t_all, 3),
            },
        )

    _atomic_write_json(
        shard_out,
        {
            "complete": True,
            "files": sorted({spec["file"] for spec in raw_items}),
            "executed_keys": executed_keys,
            "tests_run": total_run,
            "skipped": total_skipped,
            "failures": failures,
            "errors": errors,
            "module_timings": module_timings,
            "elapsed_sec": round(time.monotonic() - t_all, 3),
        },
    )
    return 0 if not failures and not errors else 1


def _run_parallel(
    files: list[str],
    root: str,
    workers: int,
    *,
    timing_cache_path: str | None = None,
    shard_timeout_sec: int = 600,
) -> int:
    """Run *files* across *workers* parallel Python subprocess shards with LPT scheduling."""
    cache_path = timing_cache_path or os.path.join(root, DEFAULT_TIMING_CACHE)
    cached_timings = _load_timing_cache(cache_path)
    shards = _partition_work_items_lpt(files, workers, timings=cached_timings, root=root)
    if len(shards) <= 1:
        suite = _build_suite(files, root)
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        return 0 if result.wasSuccessful() else 1

    script_path = os.path.abspath(__file__)
    worker_env = os.environ.copy()
    worker_env.setdefault("QT_QPA_PLATFORM", "offscreen")
    t0 = time.monotonic()

    with tempfile.TemporaryDirectory(prefix="ok_spa_shards_") as tmp_dir:
        def invoke_worker(tag: str, shard_items: list[dict]) -> tuple[dict | None, int, str]:
            in_path = os.path.join(tmp_dir, f"shard_{tag}_in.json")
            out_path = os.path.join(tmp_dir, f"shard_{tag}_out.json")
            with open(in_path, "w", encoding="utf-8") as handle:
                json.dump({"items": shard_items}, handle)
            cmd = [
                sys.executable,
                script_path,
                "--_shard-in",
                in_path,
                "--_shard-out",
                out_path,
                "--_shard-root",
                root,
            ]
            try:
                proc = subprocess.run(
                    cmd,
                    cwd=root,
                    env=worker_env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=shard_timeout_sec,
                )
            except subprocess.TimeoutExpired:
                return None, 124, f"Shard {tag} timed out after {shard_timeout_sec}s"
            data = None
            if os.path.isfile(out_path):
                try:
                    with open(out_path, encoding="utf-8") as handle:
                        parsed = json.load(handle)
                    if isinstance(parsed, dict):
                        data = parsed
                except (OSError, ValueError, TypeError):
                    data = None
            if data is not None and data.get("complete") is True:
                return data, proc.returncode, ""
            tail = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-800:]
            return data, proc.returncode or 1, f"Worker exited with rc={proc.returncode} before completion:\n{tail}"

        def run_one_shard(shard_idx: int, shard_items: list[dict]) -> dict:
            s0 = time.monotonic()
            data, rc, err_msg = invoke_worker(str(shard_idx), shard_items)
            if data is not None and data.get("complete") is True:
                data["shard"] = shard_idx
                data["rc"] = rc
                return data
            # Native crash recovery: preserve completed checkpoint items and isolate ONLY remaining items
            if len(shard_items) > 1 and rc != 124:
                done_keys = set(data.get("executed_keys", [])) if isinstance(data, dict) else set()
                agg_tests = int(data.get("tests_run", 0)) if isinstance(data, dict) else 0
                agg_skipped = int(data.get("skipped", 0)) if isinstance(data, dict) else 0
                agg_failures = list(data.get("failures", [])) if isinstance(data, dict) else []
                agg_errors = list(data.get("errors", [])) if isinstance(data, dict) else []
                agg_timings = dict(data.get("module_timings", {})) if isinstance(data, dict) else {}
                agg_keys = list(data.get("executed_keys", [])) if isinstance(data, dict) else []
                worst_rc = 1 if (agg_failures or agg_errors) else 0
                remaining = [
                    it
                    for it in shard_items
                    if f"{it['file']}#{int(it.get('part', 0))}/{int(it.get('parts', 1))}"
                    not in done_keys
                ]
                for sub_i, item in enumerate(remaining):
                    sub_data, sub_rc, sub_err = invoke_worker(f"{shard_idx}_iso_{sub_i}", [item])
                    if sub_data is not None and sub_data.get("complete") is True:
                        agg_tests += sub_data["tests_run"]
                        agg_skipped += sub_data["skipped"]
                        agg_failures.extend(sub_data["failures"])
                        agg_errors.extend(sub_data["errors"])
                        agg_keys.extend(sub_data.get("executed_keys", []))
                        for k, v in sub_data.get("module_timings", {}).items():
                            agg_timings[k] = round(agg_timings.get(k, 0.0) + v, 4)
                        if sub_rc != 0:
                            worst_rc = sub_rc
                    else:
                        worst_rc = sub_rc or 1
                        agg_errors.append(
                            {
                                "module": item["file"],
                                "test": f"isolated_crash_{item['file']}",
                                "traceback": sub_err,
                            }
                        )
                return {
                    "shard": shard_idx,
                    "rc": worst_rc,
                    "files": sorted({it["file"] for it in shard_items}),
                    "executed_keys": agg_keys,
                    "tests_run": agg_tests,
                    "skipped": agg_skipped,
                    "failures": agg_failures,
                    "errors": agg_errors,
                    "module_timings": agg_timings,
                    "elapsed_sec": round(time.monotonic() - s0, 3),
                }
            return {
                "shard": shard_idx,
                "rc": rc or 1,
                "files": sorted({it["file"] for it in shard_items}),
                "executed_keys": list(data.get("executed_keys", [])) if isinstance(data, dict) else [],
                "tests_run": int(data.get("tests_run", 0)) if isinstance(data, dict) else 0,
                "skipped": int(data.get("skipped", 0)) if isinstance(data, dict) else 0,
                "failures": list(data.get("failures", [])) if isinstance(data, dict) else [],
                "errors": [
                    {
                        "module": ", ".join(it["file"] for it in shard_items[:3]),
                        "test": f"shard_{shard_idx}_crash",
                        "traceback": err_msg,
                    }
                ],
                "module_timings": dict(data.get("module_timings", {})) if isinstance(data, dict) else {},
                "elapsed_sec": round(time.monotonic() - s0, 3),
            }

        shard_results: list[dict] = []
        with ThreadPoolExecutor(max_workers=len(shards)) as pool:
            futures = [
                pool.submit(run_one_shard, idx, shard_items)
                for idx, shard_items in enumerate(shards)
            ]
            for fut in as_completed(futures):
                shard_results.append(fut.result())

    shard_results.sort(key=lambda r: r["shard"])
    wall = time.monotonic() - t0

    total_run = sum(r["tests_run"] for r in shard_results)
    total_skipped = sum(r["skipped"] for r in shard_results)
    all_failures = [f for r in shard_results for f in r["failures"]]
    all_errors = [e for r in shard_results for e in r["errors"]]
    merged_timings: dict[str, float] = {}
    covered_keys_list: list[str] = []
    expected_keys = {
        f"{spec['file']}#{spec['part']}/{spec['parts']}"
        for shard_items in shards
        for spec in shard_items
    }
    for r in shard_results:
        for k, v in r.get("module_timings", {}).items():
            merged_timings[k] = round(merged_timings.get(k, 0.0) + float(v), 4)
        covered_keys_list.extend(r.get("executed_keys", []))

    if merged_timings:
        _save_timing_cache(cache_path, merged_timings)

    covered_keys = set(covered_keys_list)
    if len(covered_keys_list) != len(covered_keys):
        all_errors.append(
            {
                "module": "shard_coverage_check",
                "test": "shard_duplicate_check",
                "traceback": f"Duplicate work items executed: total={len(covered_keys_list)} unique={len(covered_keys)}",
            }
        )
    missing_keys = sorted(expected_keys - covered_keys)
    if missing_keys and not all_errors:
        all_errors.append(
            {
                "module": ", ".join(missing_keys[:5]),
                "test": "shard_coverage_check",
                "traceback": f"Missing shard work items: {missing_keys}",
            }
        )

    for r in shard_results:
        status = "OK" if r["rc"] == 0 and not r["failures"] and not r["errors"] else "FAIL"
        print(
            f"[shard {r['shard']}] {status} items={len(r.get('executed_keys', r['files']))} "
            f"tests={r['tests_run']} skipped={r['skipped']} elapsed={r['elapsed_sec']:.2f}s",
            flush=True,
        )

    if merged_timings:
        slowest = sorted(merged_timings.items(), key=lambda kv: -kv[1])[:5]
        slow_str = ", ".join(f"{os.path.basename(k)}={v:.2f}s" for k, v in slowest)
        print(f"Slowest modules: {slow_str}", flush=True)

    for item in all_failures:
        print(f"\nFAIL: {item['test']} ({item['module']})\n{item['traceback']}", file=sys.stderr)
    for item in all_errors:
        print(f"\nERROR: {item['test']} ({item['module']})\n{item['traceback']}", file=sys.stderr)

    print(
        f"\nRan {total_run} tests across {len(files)} modules in {wall:.3f}s "
        f"({len(shards)} workers)",
        flush=True,
    )
    ok = (
        not all_failures
        and not all_errors
        and all(r["rc"] == 0 for r in shard_results)
    )
    if ok:
        suffix = f" (skipped={total_skipped})" if total_skipped else ""
        print(f"OK{suffix}", flush=True)
        return 0
    print(
        f"FAILED (failures={len(all_failures)}, errors={len(all_errors)}, skipped={total_skipped})",
        file=sys.stderr,
    )
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run all tests, or only those related to the given selectors."
    )
    parser.add_argument(
        "selectors",
        nargs="*",
        help="test file / test name substring / src module path (see module docstring)",
    )
    parser.add_argument(
        "--changed",
        action="store_true",
        help="also select tests related to changed or untracked files (git)",
    )
    parser.add_argument(
        "--transitive",
        action="store_true",
        help="follow transitive reverse imports across src/ when mapping source files to tests",
    )
    parser.add_argument(
        "-j",
        "--workers",
        type=int,
        default=1,
        help="number of parallel worker processes (default: 1; pass 0 for auto CPU count up to 8)",
    )
    parser.add_argument(
        "--timing-cache",
        default=None,
        help="optional path to JSON per-module timing cache for LPT scheduling",
    )
    parser.add_argument("--list", action="store_true", help="print the selection and exit")
    # Internal worker-mode arguments (hidden from normal usage)
    parser.add_argument("--_shard-in", dest="shard_in", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--_shard-out", dest="shard_out", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--_shard-root", dest="shard_root", default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    run_root = args.shard_root or ROOT
    previous = os.getcwd()
    os.chdir(run_root)
    if run_root not in sys.path:
        sys.path.insert(0, run_root)
    try:
        if args.shard_in and args.shard_out:
            return _run_shard_worker(args.shard_in, args.shard_out, run_root)

        if not args.selectors and not args.changed:
            files = _test_files(run_root)
            if args.list:
                for rel in files:
                    print(rel)
                print(f"Listed {len(files)} test modules (no tests run).", flush=True)
                return 0
        else:
            files, problems = select_tests(
                run_root,
                args.selectors,
                changed=args.changed,
                transitive=args.transitive,
            )
            for problem in problems:
                print(f"[selector] {problem}", file=sys.stderr)
            if problems or not files:
                if not problems:
                    print("[selector] no tests selected", file=sys.stderr)
                return 2
            print(
                f"Selected {len(files)} of {len(_test_files(run_root))} test modules: "
                + ", ".join(files),
                flush=True,
            )
            if args.list:
                return 0

        workers = args.workers
        if workers == 0:
            workers = min(8, max(1, os.cpu_count() or 4))
        if workers > 1:
            return _run_parallel(
                files,
                run_root,
                workers,
                timing_cache_path=args.timing_cache,
            )

        suite = _build_suite(files, run_root)
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        return 0 if result.wasSuccessful() else 1
    finally:
        os.chdir(previous)


if __name__ == "__main__":
    raise SystemExit(main())
