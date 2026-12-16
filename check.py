"""Local-only N87 STEP14 E2E trial. Run from project root; no business-code edits."""
from __future__ import annotations

import argparse
import hashlib
import re
import json
import os
from pathlib import Path
import runpy
import shlex
import subprocess
import sys
import tempfile
from time import perf_counter
from unittest.mock import patch
import zipfile

PROJECT = None
VERSION = "0.4 (run01/run03 only)"
RUNS = ('run03', 'run01')
STEPS = (('run03','shadow'), ('run03','miss'), ('run03','hit'),
         ('run01','shadow'), ('run01','hit'))


def require(ok, code):
    if not ok:
        raise RuntimeError(code)


def write_json(path, value):
    with path.open('x', encoding='utf-8') as f:
        json.dump(value, f, ensure_ascii=False, indent=2)


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def digest(stream):
    h = hashlib.sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b''):
        h.update(block)
    return h.hexdigest()


def safe_path(path):
    p = Path(os.path.abspath(path))
    require(not any(x.is_symlink() for x in (p, *p.parents)), 'SYMLINK_PATH')
    return p


def find_project():
    for root in (*Path(__file__).absolute().parents, Path.cwd()):
        if all((root / "source/module" / f).is_file() for f in
               ("merge_adapter.py", "merge_adapter_v3.py", "active_cache.py", "merge_manager.py")):
            return safe_path(root)
    raise RuntimeError("PROJECT_ROOT_NOT_FOUND")


def checked_script(project, raw):
    p = safe_path(project / raw)
    require(p.is_relative_to(project), "RUN_OUTSIDE_PROJECT")
    require(p.suffix.lower() == ".py" and p.is_file(), "RUN_FILE_MISSING")
    compile(p.read_bytes(), str(p), "exec")
    return p


def discover_scripts(project):
    # Bounded search; skip data, caches, models, virtual environments and tests.
    blocked = {"source", "tools", "test", "tests", "db_local", "models", "data",
               "in", "out", "node_modules", "venv", "env", "__pycache__", "build", "dist"}
    candidates = {name: [] for name in RUNS}
    for directory, dirs, files in os.walk(project, followlinks=False):
        d = Path(directory)
        depth = len(d.relative_to(project).parts)
        dirs[:] = sorted(x for x in dirs if depth < 3 and not x.startswith(".")
                         and x.lower() not in blocked and not (d / x).is_symlink())
        for filename in sorted(files):
            m = re.fullmatch(r"run[_-]?0?([123])\.py", filename, re.IGNORECASE)
            if m and not (d / filename).is_symlink():
                name = "run0" + m[1]
                if name in candidates:
                    candidates[name].append(d / filename)
    return candidates


def select_scripts(project, overrides=None, interactive=True):
    overrides = overrides or {}
    candidates = discover_scripts(project)
    scripts = {}
    for name in RUNS:
        choices = candidates[name]
        if name in overrides:
            path = overrides[name]
        elif len(choices) == 1:
            path = choices[0]
        else:
            print(f"{name}: {'MISSING' if not choices else 'AMBIGUOUS'}", flush=True)
            for p in choices:
                print(f"  {p.relative_to(project)}", flush=True)
            if not interactive:
                continue
            path = input(f"{name} exact Python path (relative to project or absolute): ").strip()
            require(bool(path), f"RUN_FILE_MISSING_{name.upper()}")
        scripts[name] = checked_script(project, path)
        print(f"{name}: {scripts[name].relative_to(project)}", flush=True)
    require(len(scripts) == len(RUNS), "RUN_PATHS_UNRESOLVED")
    require(len(set(scripts.values())) == len(RUNS), "DUPLICATE_RUN_PATH")
    return scripts


def output_snapshots(outputs):
    records = {k: snapshot(p) for k, p in outputs.items()}
    # NOTICE may live inside OUT; compare it independently, not twice.
    out, notice = map(Path, (outputs["OUT"], outputs["NOTICE"]))
    if notice.is_relative_to(out):
        rel = notice.relative_to(out).as_posix()
        records["OUT"] = {k: v for k, v in records["OUT"].items()
                          if k != rel and not k.startswith(rel + "/")}
    return records


def file_record(p):
    require(p.is_file() and not p.is_symlink(), 'UNSAFE_OUTPUT_FILE')
    before = p.stat()
    with p.open('rb') as f:
        sha = digest(f)
    # Ignore ZIP container timestamps only; compare ALL member bytes, including metadata.
    payload = None
    if p.suffix.lower() in ('.xlsx', '.xlsm'):
        with zipfile.ZipFile(p) as z:
            names = z.namelist()
            require(len(names) == len(set(names)), 'DUPLICATE_ZIP_MEMBER')
            payload = []
            for name in sorted(names):
                with z.open(name) as f:
                    payload.append([name, digest(f)])
    after = p.stat()
    stamp = lambda s: (s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
    require(stamp(before) == stamp(after), 'OUTPUT_CHANGED_DURING_READ')
    return {'stamp': list(stamp(after)), 'sha': sha, 'xlsx': payload}


def snapshot(root):
    root = safe_path(root)
    if not root.exists():
        return {}
    if root.is_file():
        return {root.name: file_record(root)}
    require(root.is_dir(), 'INVALID_OUTPUT_ROOT')
    result = {}
    for directory, dirs, files in os.walk(root, followlinks=False):
        d = Path(directory)
        for name in dirs:
            require(not (d / name).is_symlink(), 'SYMLINK_OUTPUT_DIR')
        for name in files:
            p = d / name
            result[p.relative_to(root).as_posix()] = file_record(p)
    return result


def delta(before, after):
    require(not (set(before) - set(after)), 'OUTPUT_DELETED')
    return {k: v for k, v in after.items() if k not in before or v != before[k]}


def compare_outputs(ref, actual):
    if not ref or not actual:
        return 'NOT_RUN' if not ref and not actual else 'FAIL'
    if set(ref) != set(actual):
        return 'FAIL'
    for k, a in ref.items():
        b = actual[k]
        if a['sha'] != b['sha'] and (a['xlsx'] is None or a['xlsx'] != b['xlsx']):
            return 'REVIEW_REQUIRED'
    return 'PASS'


def child(trial, name, mode):
    sys.path.insert(0, str(PROJECT))
    import pandas as pd
    from source.module import merge_adapter as legacy, merge_adapter_v3 as v3
    from source.module.active_cache import (ActivePolicy, LotApproval, ReturnContract,
                                           approval_identity, prepare_active)
    from source.module.merge_manager import RequestApproval, resolve_product, _same_frame

    cfg = read_json(trial / 'setup.json')
    original = v3.load_merged_data
    require(not v3.ACTIVE_POLICIES, 'PRODUCTION_POLICY_NOT_EMPTY')
    require(callable(getattr(v3, 'ordered_lots_n87', None)), 'EXTRACTOR_MISSING')
    report = None
    attempted = 0
    ref_path = trial / (name + '.frame.pkl')
    key_path = trial / (name + '.key.json')
    policy_path = trial / 'policy.json'
    state = {}
    original_root = legacy.CACHE_ROOT
    require(trial.parent == safe_path(original_root), 'TRIAL_ROOT_MISMATCH')

    def wrapped(folder_dict, semi_prod_code, version, is_anhydrous):
        nonlocal report, attempted
        attempted += 1
        require(attempted == 1, 'MULTIPLE_ADAPTER_CALLS')
        manager, ctx = legacy.build_shadow_request(folder_dict, semi_prod_code, version, is_anhydrous)
        route = resolve_product(ctx.product_code, ctx.variant, manager.rules, allow_family=False)
        require(route.exact and route.product == 'N87_Bulk_A', 'NOT_EXACT_N87')
        identity = approval_identity(ctx, route.product)
        lots = v3.ordered_lots_n87(ctx)
        contract = None
        if policy_path.exists():
            fixed = read_json(policy_path)
            require(identity == fixed['identity'], 'FIXED_IDENTITY_MISMATCH')
            contract = ReturnContract(**fixed['contract'])
        else:
            require(name == 'run03' and mode == 'shadow', 'POLICY_MISSING')

        def make_policy():
            # Only isolated, owner-approved E2E tests. Never production approval.
            return ActivePolicy(identity, contract, RequestApproval(*([True] * 6)),
                                LotApproval(*([True] * 4)), v3.ordered_lots_n87)

        def key():
            p = prepare_active(manager, lambda: ctx, 'lot', make_policy())
            require(p.lots == lots, 'EXTRACTOR_INCONSISTENT')
            return [p.key.namespace, p.key.signature]

        if mode != 'shadow':
            require(key() == read_json(key_path), 'REQUEST_DIFFERS_FROM_BASELINE')
        from merge_all import MergeAll
        original_load = MergeAll.load_files
        calls = 0

        def counted(self, *args, **kwargs):
            nonlocal calls
            calls += 1
            require(mode != 'hit', 'HIT_CALLED_MERGEALL')
            return original_load(self, *args, **kwargs)

        settings = {} if mode == 'shadow' else {(ctx.product_code, ctx.variant): ('lot', make_policy())}
        with patch.dict(v3.ACTIVE_POLICIES, settings, clear=True), patch.object(MergeAll, 'load_files', counted):
            start = perf_counter()
            result = original(folder_dict, semi_prod_code, version, is_anhydrous)
            elapsed = perf_counter() - start
        expected = {'shadow': 'SHADOW_SAVED', 'miss': 'MISS_SAVED', 'hit': 'LOT_HIT'}[mode]
        # Record only controlled status codes; never include file paths or LOT IDs in summary.
        state['observed'] = result.status if result.status in ('SHADOW_SAVED','MISS_SAVED','LOT_HIT','BYPASS','CACHE_DIVERGENCE','SHADOW_DIVERGENCE') else 'OTHER'
        require(result.status == expected and not result.reason, 'UNEXPECTED_ADAPTER_STATUS')
        require(calls == (0 if mode == 'hit' else 1), 'UNEXPECTED_MERGE_CALLS')
        if contract is None:
            contract = ReturnContract.from_frame(result.frame, lot_column=manager.lot_column, lot_index=manager.lot_index)
        require(contract.accepts(result.frame, lots), 'RETURN_CONTRACT_REJECTED')
        if mode == 'shadow':
            if not policy_path.exists():
                write_json(policy_path, {'identity': identity, 'contract': {
                    'schema_json': contract.schema_json, 'lot_column': contract.lot_column,
                    'lot_index': contract.lot_index}})
            # Trusted local self-generated reference, kept only inside private trial directory.
            result.frame.to_pickle(ref_path)
            write_json(key_path, key())
        else:
            _same_frame(pd.read_pickle(ref_path), result.frame)
        require(not v3.ACTIVE_POLICIES, 'POLICY_NOT_RESTORED')
        report = {'status': expected, 'merge_calls': calls, 'seconds': round(elapsed, 6),
                  'rows': len(result.frame), 'columns': result.frame.shape[1], 'frame': 'PASS'}
        return result

    script = checked_script(PROJECT, cfg['scripts'][name])
    previous_argv = sys.argv[:]
    previous_path = sys.path[:]
    try:
        with patch.object(legacy, 'CACHE_ROOT', trial), patch.object(v3, 'load_merged_data', wrapped):
            sys.path.insert(0, str(script.parent))
            sys.argv = [str(script), *cfg['args'][name]]
            try:
                runpy.run_path(str(script), run_name='__main__')
            except SystemExit as exc:
                if exc.code not in (None, 0):
                    raise
        require(attempted == 1 and report is not None, 'ADAPTER_NOT_VERIFIED')
        require(not v3.ACTIVE_POLICIES and legacy.CACHE_ROOT == original_root, 'POLICY_NOT_RESTORED')
        write_json(trial / f'{name}.{mode}.json', report)
    except BaseException as exc:
        # Detailed traceback goes only to protected local log, not shared report.
        write_json(trial / f'{name}.{mode}.error.json', {'type': type(exc).__name__, 'observed': state.get('observed'),
            'code': str(exc) if isinstance(exc, RuntimeError) and re.fullmatch(r'[A-Z_][A-Z0-9_]{0,100}', str(exc)) else None})
        raise
    finally:
        sys.argv = previous_argv
        sys.path[:] = previous_path


def checked_trial(trial):
    trial = safe_path(trial)
    require(trial.name.startswith('step14-e2e-') and trial.is_dir()
            and trial.stat().st_uid == os.getuid()
            and trial.stat().st_mode & 0o077 == 0, 'UNSAFE_TRIAL')
    return trial


def private_json(path):
    path = safe_path(path)
    require(path.is_file() and path.stat().st_uid == os.getuid()
            and path.stat().st_mode & 0o077 == 0, 'UNSAFE_SETUP_FILE')
    return read_json(path)


def validate_outputs(outputs, root):
    require(isinstance(outputs, dict) and set(outputs) == {'OUT', 'NOTICE'}, 'INVALID_OUTPUT_CONFIG')
    result = {}
    for label, raw in outputs.items():
        require(isinstance(raw, str) and Path(raw).is_absolute(), 'ABSOLUTE_OUTPUT_PATH_REQUIRED')
        p = safe_path(raw)
        require(p != Path('/') and p != PROJECT and not p.is_relative_to(root)
                and not root.is_relative_to(p), 'UNSAFE_OUTPUT_SCOPE')
        require(p.exists() or p.parent.is_dir(), 'OUTPUT_PARENT_MISSING')
        result[label] = str(p)
    require(not Path(result['OUT']).is_relative_to(Path(result['NOTICE'])), 'NOTICE_SCOPE_MUST_BE_DISTINCT')
    return result


def selected_saved(mapping, code):
    # Accept old canonical or underscore-form keys, but never guess unknown roles.
    require(isinstance(mapping, dict), code)
    normalized = {}
    for raw, value in mapping.items():
        require(isinstance(raw, str), code)
        match = re.fullmatch(r"run[_-]?0?([123])", raw, re.IGNORECASE)
        require(match is not None, code)
        name = "run0" + match[1]
        require(name not in normalized, code + "_DUPLICATE_ROLE")
        normalized[name] = value
    require(set(RUNS).issubset(normalized), code)
    return {name: normalized[name] for name in RUNS}


def resume_setup(root):
    # Reuse configuration only; never reuse a failed trial's DB, pickle or policy.
    choices = []
    for p in root.glob('step14-e2e-*'):
        if p.is_symlink() or not p.is_dir():
            continue
        if not (p / 'summary.json').is_file() or not (p / 'setup.json').is_file():
            continue
        try:
            checked_trial(p)
            summary = private_json(p / 'summary.json')
        except (RuntimeError, OSError, ValueError):
            continue
        if summary.get('status') == 'FAIL':
            choices.append(p)
    require(bool(choices), 'NO_FAILED_TRIAL_CONFIG')
    previous = max(choices, key=lambda p: (p.stat().st_mtime_ns, p.name))
    cfg = private_json(previous / 'setup.json')
    require(isinstance(cfg, dict) and set(cfg) == {'args','outputs','scripts'}, 'INVALID_SAVED_SETUP')
    args = selected_saved(cfg['args'], 'INVALID_SAVED_ARGS')
    require(all(isinstance(v, list) and all(isinstance(x, str) for x in v)
                for v in args.values()), 'INVALID_SAVED_ARGS')
    saved_scripts = selected_saved(cfg['scripts'], 'INVALID_SAVED_SCRIPTS')
    require(all(isinstance(x, str) for x in saved_scripts.values()), 'INVALID_SAVED_SCRIPTS')
    scripts = select_scripts(PROJECT, saved_scripts, interactive=False)
    outputs = validate_outputs(cfg['outputs'], root)
    print('Reusing failed trial configuration:', previous, flush=True)
    print('Saved output locations:', outputs, flush=True)
    print('Saved launch arguments reused (not printed); review setup.json locally if needed.', flush=True)
    return scripts, args, outputs


def child_command(trial, step, probe=False):
    return [sys.executable, str(Path(__file__).resolve()),
            '--probe-child' if probe else '--child', str(trial), str(step)]


def child_entry():
    require(len(sys.argv) == 4, 'INVALID_CHILD_ARG_COUNT')
    trial = checked_trial(sys.argv[2])
    token = sys.argv[3]
    require(token in tuple(str(i) for i in range(len(STEPS))), 'INVALID_CHILD_STEP')
    name, mode = STEPS[int(token)]
    if sys.argv[1] == '--probe-child':
        cfg = private_json(trial / 'setup.json')
        checked_script(PROJECT, cfg['scripts'][name])
        print(f'CHILD_READY:{token}:{name}:{mode}', flush=True)
    else:
        child(trial, name, mode)
    return 0


def child_error_code(trial, name, mode):
    # Surface only structured internal codes / exception class, never arbitrary logs.
    p = trial / f'{name}.{mode}.error.json'
    if p.is_file():
        data = private_json(p)
        code = data.get('code') or data.get('type')
        if isinstance(code, str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,100}', code):
            return code
    with (trial / f'{name}.{mode}.log').open('rb') as f:
        f.seek(max(0, f.seek(0, os.SEEK_END) - 4096))
        tail = f.read().decode('utf-8', errors='replace')
    match = re.search(r'^PREFLIGHT/CHILD FAIL: RuntimeError: ([A-Z_][A-Z0-9_]{0,100})$', tail, re.M)
    return match.group(1) if match else 'SEE_LOCAL_LOG'


def probe_children(trial):
    for step, (name, mode) in enumerate(STEPS):
        p = subprocess.run(child_command(trial, step, probe=True), cwd=PROJECT,
                           capture_output=True, text=True, check=False)
        expected = f'CHILD_READY:{step}:{name}:{mode}'
        require(p.returncode == 0 and p.stdout.strip() == expected,
                f'CHILD_PREFLIGHT_FAILED_{step}')
    print(f'CHILD PREFLIGHT: PASS ({len(STEPS)}/{len(STEPS)}; no business execution)', flush=True)


def execute(trial, outputs):
    ref = {}
    results = []
    for step, (name, mode) in enumerate(STEPS):
        print(f'{name} {mode}: running', flush=True)
        before = output_snapshots(outputs)
        with (trial / f'{name}.{mode}.log').open('xb') as log:
            completed = subprocess.run(child_command(trial, step),
                                       cwd=PROJECT, stdout=log, stderr=subprocess.STDOUT, check=False)
        report_path = trial / f'{name}.{mode}.json'
        if completed.returncode != 0 or not report_path.is_file():
            code = child_error_code(trial, name, mode)
            print(f'CHILD ERROR: {name}/{mode} | exit={completed.returncode} | {code}', flush=True)
            raise RuntimeError(f'{name}_{mode}_CHILD_FAILED_{code}')
        after = output_snapshots(outputs)
        changes = {k: delta(before[k], after[k]) for k in outputs}
        write_json(trial / f'{name}.{mode}.outputs.json', changes)
        if mode == 'shadow':
            ref[name] = changes
            checks = {k: 'BASELINE' if changes[k] else 'NOT_RUN' for k in outputs}
        else:
            checks = {k: compare_outputs(ref[name][k], changes[k]) for k in outputs}
        result = {'run': name, 'mode': mode, **read_json(report_path), 'outputs': checks}
        results.append(result)
        write_json(trial / f'{name}.{mode}.summary.json', result)
        print(json.dumps(result, ensure_ascii=False), flush=True)
        require(checks['OUT'] not in ('NOT_RUN','FAIL'), 'OUT_MISSING_OR_FILE_SET_DIFFERS')
        require(checks['NOTICE'] != 'FAIL', 'NOTICE_FILE_SET_DIFFERS')
    verified = all(all(s == 'PASS' for s in r['outputs'].values()) for r in results if r['mode'] != 'shadow')
    summary = {'status': 'PASS' if verified else 'REVIEW_REQUIRED', 'scope': 'N87_single_bundle_run01_run03_e2e', 'run02': 'NOT_RUN',
               'runs': results, 'actual_cross_request': 'NOT_RUN', 'actual_concurrency': 'NOT_RUN',
               'activation': 'NOT_AUTHORIZED'}
    # Reference frames no longer needed after all comparisons. Keep test DB and logs locally.
    for name in RUNS:
        (trial / (name + '.frame.pkl')).unlink()
    write_json(trial / 'summary.json', summary)
    print('FINAL:', summary['status'], '| activation: NOT_AUTHORIZED', flush=True)
    return 0 if verified else 2


def main():
    global PROJECT
    os.umask(0o077)
    PROJECT = find_project()
    if len(sys.argv) > 1 and sys.argv[1] in ('--child', '--probe-child'):
        return child_entry()
    parser = argparse.ArgumentParser(description="STEP14 E2E v" + VERSION)
    parser.add_argument("--check", action="store_true", help="Preflight only; no business execution or DB writes")
    parser.add_argument("--resume", action="store_true", help="Reuse latest failed trial setup; start a fresh isolated trial")
    for name in RUNS:
        parser.add_argument("--" + name, help="Exact entrypoint path relative to project or absolute")
    opts = parser.parse_args()
    print(f"STEP14 E2E v{VERSION} | project: {PROJECT}", flush=True)
    require(not opts.resume or not (opts.check or any(getattr(opts, n) for n in RUNS)), "RESUME_OPTION_CONFLICT")
    if not opts.resume:
        scripts = select_scripts(PROJECT, {n: getattr(opts, n) for n in RUNS if getattr(opts, n)},
                                 interactive=not opts.check)
    os.chdir(PROJECT)
    sys.path.insert(0, str(PROJECT))
    from source.module import merge_adapter as legacy, merge_adapter_v3 as v3
    require(not v3.ACTIVE_POLICIES, 'PRODUCTION_POLICY_NOT_EMPTY')
    require(callable(getattr(v3, 'ordered_lots_n87', None)), 'EXTRACTOR_MISSING')
    root = safe_path(legacy.CACHE_ROOT)
    require(root.is_dir(), 'CACHE_ROOT_MISSING')
    print('PREFLIGHT: PASS | adapter imports, extractor, policy, run paths, cache root', flush=True)
    if opts.check:
        return 0
    print('N87 run01/run03 only; run02 excluded (NOT_RUN). Existing approved TEST input/output and same model/settings. No production outputs.')
    if opts.resume:
        scripts, args, outputs = resume_setup(root)
    else:
        common = shlex.split(input('Common run arguments (blank if none; exclude python/script): '))
        args = dict.fromkeys(RUNS, common)
        if input('Different arguments for any run? [y/N]: ').strip().lower() == 'y':
            for name in RUNS:
                raw = input(f'{name} args (blank = common): ')
                if raw.strip():
                    args[name] = shlex.split(raw)
        outputs = {}
        for label in ('OUT','NOTICE'):
            raw = input(f'Approved TEST {label} path (absolute file or directory): ').strip()
            require(bool(raw) and Path(raw).is_absolute(), 'ABSOLUTE_OUTPUT_PATH_REQUIRED')
            p = safe_path(raw)
            require(p != Path('/') and p != PROJECT and not p.is_relative_to(root) and not root.is_relative_to(p), 'UNSAFE_OUTPUT_SCOPE')
            require(p.exists() or p.parent.is_dir(), 'OUTPUT_PARENT_MISSING')
            outputs[label] = str(p)
        require(not Path(outputs['OUT']).is_relative_to(Path(outputs['NOTICE'])), 'NOTICE_SCOPE_MUST_BE_DISTINCT')
    print('The business code is NOT sandboxed. Test outputs may be overwritten; no live inputs/outputs/models may be modified.')
    require(input('Confirm authorized isolated test paths, normal launch environment, and sequential use [YES]: ') == 'YES', 'NOT_AUTHORIZED')
    trial = Path(tempfile.mkdtemp(prefix='step14-e2e-', dir=root))
    print('Local evidence:', trial, flush=True)
    write_json(trial / 'setup.json', {'args': args, 'outputs': outputs, 'scripts': {n: str(p.relative_to(PROJECT)) for n, p in scripts.items()}})
    try:
        probe_children(trial)
        return execute(trial, outputs)
    except BaseException as exc:
        import traceback
        with (trial / 'failure.log').open('x', encoding='utf-8') as f:
            traceback.print_exc(file=f)
        code = str(exc) if isinstance(exc, RuntimeError) and str(exc).isascii() and all(c.isalnum() or c == '_' for c in str(exc)) else type(exc).__name__
        if not (trial / 'summary.json').exists():
            write_json(trial / 'summary.json', {'status': 'FAIL', 'code': code, 'scope': 'N87_single_bundle_run01_run03_e2e', 'run02': 'NOT_RUN', 'activation': 'NOT_AUTHORIZED'})
        print('FINAL: FAIL |', code, '| local evidence retained | activation: NOT_AUTHORIZED', flush=True)
        # Never clean quarantined DBs or delete existing test outputs automatically.
        return 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (RuntimeError, OSError, SyntaxError, ImportError, EOFError, ValueError) as exc:
        print(f'PREFLIGHT/CHILD FAIL: {type(exc).__name__}: {exc}', file=sys.stderr, flush=True)
        sys.exit(1)
