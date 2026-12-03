"""Import checks for all 17 direct dependencies; no private input data."""
import importlib
from importlib.metadata import version
import sqlite3
import subprocess
import sys

PACKAGES = {
    'numpy': 'numpy', 'pandas': 'pandas', 'scipy': 'scipy',
    'openpyxl': 'openpyxl', 'joblib': 'joblib', 'scikit-learn': 'sklearn',
    'shap': 'shap', 'optuna': 'optuna', 'pymoo': 'pymoo',
    'pyswarms': 'pyswarms', 'torch': 'torch', 'xgboost': 'xgboost',
    'matplotlib': 'matplotlib', 'pytest': 'pytest', 'ruff': None,
    'psutil': 'psutil', 'threadpoolctl': 'threadpoolctl',
}

def main():
    print(sys.version)
    print('SQLite:', sqlite3.sqlite_version)
    for dist, module in PACKAGES.items():
        if module:
            importlib.import_module(module)
        else:
            subprocess.run([sys.executable, '-m', 'ruff', '--version'], check=True)
        print(f'{dist}=={version(dist)}')
    import torch
    assert torch.version.cuda is None, 'Expected CPU-only torch build'
    print('PASS: all direct dependencies and CPU torch')

if __name__ == '__main__':
    main()
