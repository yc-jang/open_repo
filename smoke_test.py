"""Small synthetic CPU checks; not application or concurrency validation."""
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import numpy as np
import pandas as pd
from scipy.optimize import minimize
from sklearn.decomposition import PCA
from sklearn.ensemble import ExtraTreesRegressor
import joblib
import shap
import torch
import xgboost as xgb
import optuna
from pymoo.algorithms.soo.nonconvex.ga import GA
from pymoo.optimize import minimize as pymoo_minimize
from pymoo.problems import get_problem
import pyswarms as ps
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt


def main():
    x = np.arange(24, dtype=float).reshape(8, 3)
    y = x[:, 0] / 2
    frame = pd.DataFrame(x, columns=['a', 'b', 'c'])
    with TemporaryDirectory() as temp:
        root = Path(temp)
        frame.to_excel(root / 'sample.xlsx', index=False)
        np.testing.assert_allclose(pd.read_excel(root / 'sample.xlsx'), x)
        with sqlite3.connect(root / 'sample.db') as db:
            frame.to_sql('sample', db, index=False)
            np.testing.assert_allclose(pd.read_sql_query('SELECT * FROM sample ORDER BY rowid', db), x)
        z = PCA(n_components=2).fit_transform(x)
        model = ExtraTreesRegressor(n_estimators=4, n_jobs=1, random_state=1).fit(z, y)
        pred = model.predict(z)
        joblib.dump(model, root / 'model.joblib')
        np.testing.assert_allclose(joblib.load(root / 'model.joblib').predict(z), pred)
        explainer = shap.TreeExplainer(model)
        values = explainer.shap_values(z)
        np.testing.assert_allclose(np.asarray(values).sum(axis=1) + explainer.expected_value, pred, rtol=1e-6, atol=1e-6)
        booster = xgb.XGBRegressor(n_estimators=2, n_jobs=1, device='cpu', random_state=1).fit(x, y)
        assert np.isfinite(booster.predict(x)).all()
        assert torch.version.cuda is None
        assert torch.tensor([1., 2.]).sum().item() == 3.
        assert minimize(lambda a: float((a[0] - 2)**2), [0.]).success
        study = optuna.create_study(sampler=optuna.samplers.RandomSampler(seed=1))
        study.optimize(lambda t: t.suggest_float('x', -1, 1)**2, n_trials=2)
        assert np.isfinite(study.best_value)
        res = pymoo_minimize(get_problem('sphere', n_var=2), GA(pop_size=6), ('n_gen', 2), seed=1, verbose=False)
        assert res.F is not None and np.isfinite(res.F).all()
        np.random.seed(1)
        optimizer = ps.single.GlobalBestPSO(n_particles=4, dimensions=2, options={'c1': 0.5, 'c2': 0.3, 'w': 0.9})
        cost, _ = optimizer.optimize(lambda p: np.sum(p**2, axis=1), iters=2, verbose=False)
        assert np.isfinite(cost)
        plt.plot(y)
        plt.savefig(root / 'plot.png')
        plt.close('all')
        assert (root / 'plot.png').stat().st_size > 0
    print('PASS: synthetic CPU smoke tests')

if __name__ == '__main__':
    main()
