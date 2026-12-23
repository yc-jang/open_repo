"""Local-only merging layout refactor. Python 3.13 / pandas. No phase2 dependency.

From a stopped run_03 debugger, after folder_dict/version/is_anhydrous exist:
    import runpy; runpy.run_path('tools/validation/refactor_merging_v1.py')['apply'](folder_dict, version, is_anhydrous)
Stop other jobs first; restart the debugger after success. See accompanying guide.
"""
from __future__ import annotations

import ast
import contextlib
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import pickle
import re
import stat
import subprocess
import sys
import tempfile

VERSION = '1.0'
GROUPS = {
    'io': ('excel_data', 'folder'),
    'preprocess': ('preprocessing',),
    'material_calc': ('materials', 'material_usage', 'materials_weighted', 'material_usage_weighted'),
    'tracking': ('lot_time_mapping',),
    'operations': ('op_condition', 'op_saggar', 'op_weather', 'op_clean_vent', 'charge_by_level', 'stop_events'),
    'common': ('utils',),
}
BASE = 'source/merging/'
MOVES = {BASE + name + '.py': BASE + group + '/' + name + '.py'
         for group, names in GROUPS.items() for name in names}
MOVES['merge_all_N87.py'] = BASE + 'N87/N87_BA_10.py'
MODULES = {old[:-3].replace('/', '.'): new[:-3].replace('/', '.') for old, new in MOVES.items()}
GROUP_DIRS = tuple(BASE + group for group in (*GROUPS, 'N87'))


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def checked_path(root, relative):
    path = root / relative
    require(not Path(relative).is_absolute() and '..' not in Path(relative).parts, 'UNSAFE_PATH')
    for p in (path, *path.parents):
        if p == root:
            break
        require(not p.is_symlink(), f'SYMLINK: {relative}')
    return path


def read_source(path):
    require(path.is_file() and not path.is_symlink(), f'MISSING_SOURCE: {path.name}')
    return path.read_bytes()


def without_imports(tree):
    class Strip(ast.NodeTransformer):
        def visit_Import(self, node):
            return ast.Pass()
        visit_ImportFrom = visit_Import
    return ast.dump(Strip().visit(tree), include_attributes=False)


def rewrite_imports(raw, old, new):
    # AST byte offsets are UTF-8 offsets; preserve comments, formatting, CRLF and BOM.
    text = raw.decode('utf-8-sig')
    bom = raw.startswith(b'\xef\xbb\xbf')
    source = text.encode('utf-8')
    lines = source.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    def span(node):
        return (offsets[node.lineno-1] + node.col_offset,
                offsets[node.end_lineno-1] + node.end_col_offset)
    tree = ast.parse(text, filename=old)
    edits = []
    old_package = old[:-3].replace('/', '.').rpartition('.')[0]
    # Existing Weighted modules use `if __package__:` to distinguish direct execution.
    # Both old and new package imports are truthy; preserve that branch exactly.
    package_guards = {id(n.test) for n in ast.walk(tree) if isinstance(n, ast.If)
                      and isinstance(n.test, ast.Name) and n.test.id == '__package__'}
    for node in ast.walk(tree):
        imported = ([node.module] if isinstance(node, ast.ImportFrom) else
                    [a.name for a in node.names] if isinstance(node, ast.Import) else [])
        if any(m and m.split('.')[0] in ('merge_all', 'merge_all_N87') for m in imported):
            raise RuntimeError(f'PRODUCT_OR_LEGACY_DEPENDENCY: {old}:{node.lineno}')
        if isinstance(node, ast.Name) and node.id in ('__file__', '__package__', '__spec__'):
            require(node.id == '__package__' and bool(old_package) and id(node) in package_guards,
                    f'LOCATION_DEPENDENT_SOURCE: {old}:{node.lineno}')
        if isinstance(node, ast.ImportFrom):
            module = node.module or ''
            if node.level:
                require(bool(old_package), f'INVALID_RELATIVE_IMPORT: {old}:{node.lineno}')
                module = importlib.util.resolve_name('.' * node.level + module, old_package)
            target = MODULES.get(module, module)
            if module == 'source.merging':
                destinations = [MODULES.get(module + '.' + a.name) for a in node.names]
                if all(destinations):
                    parents = {d.rpartition('.')[0] for d in destinations}
                    if len(parents) == 1:
                        target = parents.pop()
            if node.level or target != module:
                start, end = span(node)
                prefix = re.match(rb'from\s+([.\w]+)\s+import\b', source[start:end])
                require(prefix is not None, f'UNSUPPORTED_IMPORT_FORMAT: {old}:{node.lineno}')
                edits.append((start+prefix.start(1), start+prefix.end(1), target.encode()))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                target = MODULES.get(alias.name)
                if target and alias.asname:
                    start, _ = span(alias)
                    edits.append((start, start+len(alias.name.encode()), target.encode()))
                # Bare dotted imports retain their original binding via compatibility aliases.
    for start, end, value in sorted(edits, reverse=True):
        source = source[:start] + value + source[end:]
    result = (b'\xef\xbb\xbf' if bom else b'') + source
    compile(result, new, 'exec')
    require(without_imports(ast.parse(raw)) == without_imports(ast.parse(result)),
            f'NON_IMPORT_CHANGE: {old}')
    return result


def alias_source(target):
    return (f'"""Compatibility import; implementation: {target}."""\n'
            'from importlib import import_module as _import_module\n'
            'import sys as _sys\n'
            'if __name__ == "__main__":\n'
            '    from runpy import run_module as _run_module\n'
            f'    _run_module({target!r}, run_name="__main__")\n'
            'else:\n'
            f'    _sys.modules[__name__] = _import_module({target!r})\n').encode()


def build_plan(root):
    require((root / 'source/merging/__init__.py').is_file(), 'PROJECT_ROOT_OR_MERGING_INIT_MISSING')
    observed = {}
    for path in (root / 'source/merging').rglob('*.py'):
        relative = path.relative_to(root).as_posix()
        observed[relative] = read_source(checked_path(root, relative))
    observed['merge_all.py'] = read_source(checked_path(root, 'merge_all.py'))
    observed['merge_all_N87.py'] = read_source(checked_path(root, 'merge_all_N87.py'))
    changes = {}
    for directory in GROUP_DIRS:
        require(not checked_path(root, directory).exists(), f'TARGET_ALREADY_EXISTS: {directory}')
        changes[directory + '/__init__.py'] = b'"""Merging package."""\n'
    for old, new in MOVES.items():
        require(old in observed, f'MISSING_SOURCE: {old}')
        require(not checked_path(root, new).exists(), f'TARGET_ALREADY_EXISTS: {new}')
        changes[new] = rewrite_imports(observed[old], old, new)
        changes[old] = alias_source(MODULES[old[:-3].replace('/', '.')])
    for relative, raw in changes.items():
        compile(raw, relative, 'exec')
    return observed, changes


def stage_tree(stage, observed, changes):
    for relative, raw in {**observed, **changes}.items():
        if relative == 'merge_all.py':
            continue  # legacy entry point remains at the actual project root
        path = stage / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)


def restrict_worker(scratch):
    # Best-effort guard against accidental Python-side writes, not an OS sandbox.
    scratch = scratch.resolve()
    def safe(path):
        if isinstance(path, int):
            return True
        return Path(os.fsdecode(path)).resolve().is_relative_to(scratch)
    def hook(event, args):
        if event == 'open':
            path, mode, flags = args
            write = flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
            if write and not safe(path):
                raise PermissionError('VALIDATION_WRITE_OUTSIDE_SCRATCH')
        elif event in ('os.remove', 'os.rmdir', 'os.mkdir', 'os.chmod', 'os.truncate', 'os.utime'):
            if not safe(args[0]):
                raise PermissionError('VALIDATION_MUTATION_OUTSIDE_SCRATCH')
        elif event in ('os.rename', 'os.link', 'os.symlink'):
            if not all(safe(x) for x in args[:2]):
                raise PermissionError('VALIDATION_MUTATION_OUTSIDE_SCRATCH')
        elif event in ('sqlite3.connect', 'socket.connect', 'subprocess.Popen', 'os.system', 'os.exec', 'os.posix_spawn'):
            raise PermissionError('VALIDATION_EXTERNAL_SIDE_EFFECT')
    sys.addaudithook(hook)


def worker(root, stage, scratch, request):
    import importlib
    sys.dont_write_bytecode = True
    sys.pycache_prefix = str(scratch / 'pycache')
    sys.path.insert(0, str(root))
    restrict_worker(scratch)
    import source
    if stage:
        require('source.merging' not in sys.modules, 'SOURCE_INIT_PRELOADED_MERGING')
        source.__path__ = [str(stage / 'source'), *source.__path__]
        sys.path.insert(0, str(stage))
    folder_dict, version, is_anhydrous, migrated, calculate = request
    for old, new in MODULES.items():
        original = importlib.import_module(old)
        if migrated:
            canonical = importlib.import_module(new)
            require(original is canonical, f'ALIAS_IDENTITY: {old}')
            expected = (stage or root) / (new.replace('.', '/') + '.py')
            require(Path(canonical.__file__).resolve() == expected.resolve(), f'WRONG_MODULE_ORIGIN: {new}')
    import pandas as pd
    adapter_path = root / 'source/module/merge_adapter.py'
    if adapter_path.is_file():
        adapter = importlib.import_module('source.module.merge_adapter')
        require(callable(getattr(adapter, 'load_merged_data', None)), 'UNIFIED_ADAPTER_ENTRY_MISSING')
    for path in root.glob('run_*.py'):
        compile(path.read_bytes(), str(path), 'exec')
    legacy = importlib.import_module('merge_all')
    n87 = importlib.import_module('source.merging.N87.N87_BA_10' if migrated else 'merge_all_N87')
    if not calculate:
        return {'frames': {}, 'imports': len(MODULES)}
    frames = {}
    # Independent input objects: a calculation may mutate its input dictionary.
    for label, module in (('N87', n87), ('legacy', legacy)):
        cls = getattr(module, 'MergeAll', None)
        if cls is None and label == 'N87':
            cls = getattr(module, 'MergeAllN87', None)
        require(callable(cls), f'MERGEALL_ENTRY_MISSING: {label}')
        inputs = pickle.loads(pickle.dumps(folder_dict, protocol=5))
        instance = cls(inputs, version)
        frame = instance.load_files(is_anhydrous=is_anhydrous)
        require(isinstance(frame, pd.DataFrame), f'RETURN_NOT_DATAFRAME: {label}')
        require(not frame.empty, f'EMPTY_BASELINE_OR_CANDIDATE: {label}')
        frames[label] = frame
        # Compare known diagnostic/intermediate frames when the actual N87 exposes them.
        if label == 'N87':
            excluded = getattr(instance, 'excluded_lots', None)
            if isinstance(excluded, pd.DataFrame):
                frames['N87.excluded_lots'] = excluded
            materials = getattr(instance, 'material_results', None)
            for name in ('bake', 'wash', 'heat'):
                value = materials.get(name) if isinstance(materials, dict) else getattr(materials, name, None)
                if isinstance(value, pd.DataFrame):
                    frames['N87.materials.' + name] = value
    return {'frames': frames, 'imports': len(MODULES)}


def worker_main():
    # Keep stdout exclusively for the trusted local subprocess protocol.
    root, stage, scratch = sys.argv[2:5]
    output = os.fdopen(os.dup(1), 'wb')
    os.dup2(2, 1)
    try:
        request = pickle.load(sys.stdin.buffer)
        result = worker(Path(root), Path(stage) if stage else None, Path(scratch), request)
        pickle.dump({'ok': True, 'result': result}, output, protocol=5)
    except Exception as exc:
        import traceback
        locations = [(Path(x.filename).name, x.lineno, x.name) for x in traceback.extract_tb(exc.__traceback__)]
        # The message is local-only; never print raw dataframes or captured business logs.
        pickle.dump({'ok': False, 'error': type(exc).__name__, 'message': str(exc)[:500], 'locations': locations}, output, protocol=5)
    finally:
        output.close()


def run_worker(root, stage, scratch, inputs, migrated, calculate=True):
    scratch.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update(PYTHONHASHSEED='0', PYTHONDONTWRITEBYTECODE='1', TMPDIR=str(scratch), TMP=str(scratch), TEMP=str(scratch))
    result = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()), '--worker', str(root),
                             str(stage) if stage else '', str(scratch)], cwd=root, env=env,
                            input=pickle.dumps((*inputs, migrated, calculate), protocol=5),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600)
    require(result.returncode == 0, f'VALIDATION_PROCESS_EXIT: {result.returncode}')
    try:
        response = pickle.loads(result.stdout)
    except Exception as exc:
        raise RuntimeError('VALIDATION_PROTOCOL_ERROR') from exc
    if not response['ok']:
        raise RuntimeError(f"VALIDATION_{response['error']}: {response['message']} | {response['locations'][-4:]}")
    return response['result']


def compare_frames(baseline, candidate):
    import numpy as np
    import pandas as pd
    left, right = baseline['frames'], candidate['frames']
    require(left.keys() == right.keys(), 'INTERMEDIATE_FRAME_SET_CHANGED')
    for name, frame in left.items():
        other = right[name]
        try:
            pd.testing.assert_frame_equal(frame, other, check_exact=True, check_dtype=True,
                                          check_index_type=True, check_column_type=True, check_like=False,
                                          check_flags=True, check_freq=True, check_categorical=True)
            require(pickle.dumps(frame.attrs, protocol=5) == pickle.dumps(other.attrs, protocol=5), 'ATTRS_CHANGED')
            for pos, dtype in enumerate(frame.dtypes):
                if pd.api.types.is_float_dtype(dtype):
                    a = frame.iloc[:, pos].to_numpy(dtype=float, na_value=np.nan)
                    b = other.iloc[:, pos].to_numpy(dtype=float, na_value=np.nan)
                    zeros = (a == 0) & (b == 0)
                    require(np.array_equal(np.signbit(a[zeros]), np.signbit(b[zeros])), 'SIGNED_ZERO_CHANGED')
        except (AssertionError, RuntimeError) as exc:
            # Do not emit actual LOTs, column names or values from pandas assertion output.
            reason = ('shape' if frame.shape != other.shape else
                      'index' if not frame.index.equals(other.index) else
                      'columns' if not frame.columns.equals(other.columns) else
                      'dtype' if not frame.dtypes.equals(other.dtypes) else
                      str(exc) if isinstance(exc, RuntimeError) else 'values/index metadata')
            raise RuntimeError(f'FRAME_MISMATCH: {name} {frame.shape} -> {other.shape}; {reason}') from None
        print(f'PASS {name}: {frame.shape[0]} x {frame.shape[1]}', flush=True)


def atomic_write(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.merging-refactor-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(temp, mode)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def create_backup(root, observed, changes):
    parent = checked_path(root, 'backups')
    parent.mkdir(exist_ok=True)
    backup = Path(tempfile.mkdtemp(prefix='merging_layout_', dir=parent))
    entries = {}
    for relative, data in changes.items():
        path = checked_path(root, relative)
        old = observed.get(relative)
        original_path = next((root / src for src, dst in MOVES.items() if dst == relative), None)
        mode = stat.S_IMODE(path.stat().st_mode) if old is not None else (
            stat.S_IMODE(original_path.stat().st_mode) if original_path is not None else 0o644)
        entries[relative] = {'before': digest(old) if old is not None else None, 'after': digest(data), 'mode': mode}
        if old is not None:
            atomic_write(backup / 'original' / relative, old, 0o600)
    manifest = {'version': VERSION, 'root': str(root), 'files': entries, 'directories': list(GROUP_DIRS)}
    atomic_write(backup / 'manifest.json', json.dumps(manifest, indent=2).encode(), 0o600)
    return backup, manifest


def restore(backup, manifest):
    root = Path(manifest['root']).resolve()
    # Validate every current path and backup before changing anything.
    for relative, entry in manifest['files'].items():
        path = checked_path(root, relative)
        require(not path.exists() or path.is_file(), f'ROLLBACK_NON_FILE: {relative}')
        current = digest(path.read_bytes()) if path.is_file() else None
        require(current in (entry['before'], entry['after']), f'ROLLBACK_CONFLICT: {relative}')
        if entry['before'] is not None:
            original = checked_path(backup, 'original/' + relative)
            require(digest(original.read_bytes()) == entry['before'], f'BACKUP_CORRUPT: {relative}')
    for relative, entry in manifest['files'].items():
        path = checked_path(root, relative)
        if entry['before'] is None:
            if path.exists():
                path.unlink()
        else:
            atomic_write(path, (backup / 'original' / relative).read_bytes(), entry['mode'])
    for directory in reversed(manifest['directories']):
        path = checked_path(root, directory)
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()
    print(f'ROLLBACK PASS: {backup.relative_to(root)}', flush=True)


def rollback(backup_dir):
    root = Path.cwd().resolve()
    backup = Path(backup_dir).resolve()
    require(backup.is_relative_to(root / 'backups'), 'BACKUP_OUTSIDE_PROJECT')
    manifest = json.loads((backup / 'manifest.json').read_text())
    require(Path(manifest['root']).resolve() == root, 'BACKUP_ROOT_MISMATCH')
    require(set(manifest['files']) == set(MOVES) | set(MOVES.values()) | {d + '/__init__.py' for d in GROUP_DIRS}, 'BACKUP_MANIFEST_SCOPE')
    require(set(manifest['directories']) == set(GROUP_DIRS), 'BACKUP_DIRECTORY_SCOPE')
    with project_lock(root):
        restore(backup, manifest)


@contextlib.contextmanager
def project_lock(root):
    lock = root / '.merging_layout.lock'
    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(str(os.getpid()))
        yield
    finally:
        lock.unlink(missing_ok=True)


def apply(folder_dict, version, is_anhydrous=False):
    """Validate actual N87 and legacy MergeAll before and after a local-only move."""
    root = Path.cwd().resolve()
    require((root / 'source/merging/__init__.py').is_file(), 'PROJECT_ROOT_REQUIRED')
    require(isinstance(folder_dict, dict) and bool(folder_dict), 'FOLDER_DICT_REQUIRED')
    require(type(is_anhydrous) is bool, 'BOOLEAN_REQUIRED')
    inputs = (folder_dict, version, is_anhydrous)
    with project_lock(root), tempfile.TemporaryDirectory(prefix='merging_layout_') as temporary:
        temp = Path(temporary)
        observed, changes = build_plan(root)
        stage = temp / 'candidate'
        stage_tree(stage, observed, changes)
        print(f'PASS PLAN: {len(MOVES)} moves, {len(changes)} files; import-only AST verified', flush=True)
        print('BASELINE: N87 and legacy (actual input)', flush=True)
        baseline = run_worker(root, None, temp/'baseline', inputs, False)
        print('CANDIDATE: N87 and legacy (actual input)', flush=True)
        candidate = run_worker(root, stage, temp/'staged', inputs, True)
        compare_frames(baseline, candidate)
        print('PASS STAGED IMPORTS AND OUTPUTS', flush=True)
        # Ensure nothing changed during the validation window. No preselected hashes.
        for relative, data in observed.items():
            require(read_source(checked_path(root, relative)) == data, f'SOURCE_CHANGED_DURING_VALIDATION: {relative}')
        for relative in changes.keys() - observed.keys():
            require(not checked_path(root, relative).exists(), f'TARGET_CHANGED_DURING_VALIDATION: {relative}')
        backup, manifest = create_backup(root, observed, changes)
        print(f'BACKUP: {backup.relative_to(root)}', flush=True)
        try:
            # Implementations first, compatibility entry points last.
            for relative in sorted(changes, key=lambda p: (p in MOVES, p)):
                atomic_write(checked_path(root, relative), changes[relative], manifest['files'][relative]['mode'])
            for relative, data in changes.items():
                require(checked_path(root, relative).read_bytes() == data, f'INSTALL_MISMATCH: {relative}')
            print('INSTALLED: N87 and legacy (fresh process)', flush=True)
            installed = run_worker(root, None, temp/'installed', inputs, True)
            compare_frames(baseline, installed)
        except BaseException:
            restore(backup, manifest)
            raise
        print('APPLY PASS â restart debugger before further runs', flush=True)
        return str(backup.relative_to(root))


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == '--worker':
        worker_main()
    elif len(sys.argv) == 3 and sys.argv[1] == '--rollback':
        rollback(sys.argv[2])
    elif len(sys.argv) == 2 and sys.argv[1] == '--plan':
        _, changes = build_plan(Path.cwd().resolve())
        print(f'PLAN PASS: {len(MOVES)} moves; {len(changes)} files; no writes')
        for old, new in MOVES.items():
            print(f'{old} -> {new}')
    else:
        print(__doc__)
