"""Hidden Markov regime model with CAUSAL (filtered) state probabilities.

hmmlearn's `predict` / `predict_proba` use Viterbi / forward-backward smoothing, i.e. they look at FUTURE
observations: using them for trading decisions would be look-ahead. We fit the parameters with hmmlearn on
training data only and compute filtered probabilities P(state_t | x_1..x_t) with our own forward recursion."""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.special import logsumexp
from scipy.stats import multivariate_normal

HMM_FEATURES = ["ret_1", "vol_12"]


class CausalGaussianHMM:
    def __init__(self, n_states: int = 2, seed: int = 7, n_iter: int = 200):
        self.n_states, self.seed, self.n_iter = n_states, seed, n_iter
        self.model = None
        self.mean_ = self.scale_ = None
        self.state_return_rank: list[int] = []

    def fit(self, X: pd.DataFrame) -> CausalGaussianHMM:
        from hmmlearn.hmm import GaussianHMM
        x = X[HMM_FEATURES].to_numpy(float)
        self.mean_, self.scale_ = x.mean(0), x.std(0)
        z = (x - self.mean_) / self.scale_
        # Deterministic initialisation (no k-means, whose multithreaded float reductions made the fitted parameters
        # vary between runs): states start as volatility quantile groups, sticky transitions, uniform start.
        k = self.n_states
        groups = np.array_split(np.argsort(z[:, 1], kind="stable"), k)
        m = GaussianHMM(n_components=k, covariance_type="full", n_iter=self.n_iter, random_state=self.seed,
                        init_params="", params="stmc")
        m.startprob_ = np.full(k, 1.0 / k)
        m.transmat_ = np.full((k, k), 0.1 / (k - 1)) + np.eye(k) * (0.9 - 0.1 / (k - 1))
        m.means_ = np.array([z[g].mean(0) for g in groups])
        m.covars_ = np.array([np.cov(z[g].T) + 1e-6 * np.eye(z.shape[1]) for g in groups])
        m.fit(z)
        self.model = m
        # Rank states by their mean return (feature 0) as estimated on TRAINING data only.
        self.state_return_rank = list(np.argsort(-m.means_[:, 0]))
        return self

    def filtered_proba(self, X: pd.DataFrame) -> pd.DataFrame:
        m = self.model
        z = (X[HMM_FEATURES].to_numpy(float) - self.mean_) / self.scale_
        log_b = np.column_stack([multivariate_normal(m.means_[k], m.covars_[k], allow_singular=True).logpdf(z)
                                 for k in range(self.n_states)])
        with np.errstate(divide="ignore"):
            log_a, log_pi = np.log(m.transmat_), np.log(m.startprob_)
        out = np.empty_like(log_b)
        prev = None
        for t in range(len(z)):
            if prev is None:
                la = log_pi + log_b[t]
            else:
                la = logsumexp(prev[:, None] + log_a, axis=0) + log_b[t]
            la -= logsumexp(la)
            out[t] = la
            prev = la
        return pd.DataFrame(np.exp(out), index=X.index, columns=[f"p_state_{k}" for k in range(self.n_states)])

    def p_best(self, X: pd.DataFrame) -> pd.Series:
        """Filtered probability of the state with the highest training-period mean return."""
        return self.filtered_proba(X)[f"p_state_{self.state_return_rank[0]}"]

    def describe(self) -> dict:
        m = self.model
        return {"n_states": self.n_states,
                "means_z": m.means_.round(4).tolist(), "transmat": m.transmat_.round(4).tolist(),
                "state_return_rank": [int(s) for s in self.state_return_rank],
                "converged": bool(m.monitor_.converged), "features": HMM_FEATURES}
