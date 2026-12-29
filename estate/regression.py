import numpy as np
from catboost import CatBoostRegressor


class LogCatBoost(CatBoostRegressor):
    """Fit absolute errors in log space while exposing predictions in MAD."""

    def fit(self, X, y, **kwargs):
        return super().fit(X, np.log(y), **kwargs)

    def predict(self, X, **kwargs):
        return np.exp(super().predict(X, **kwargs))
