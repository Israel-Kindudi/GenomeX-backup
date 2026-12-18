# indicators/vol_matrix.py
import pandas as pd
import numpy as np
from scipy.linalg import expm
from scipy.stats import norm


def realized_vol(returns: pd.Series, window: int = 21, annualize: int = 252) -> pd.Series:
    return returns.rolling(window).std() * np.sqrt(annualize) * 100


def term_structure_slope(front: pd.Series, back: pd.Series) -> pd.Series:
    """Contango > 0, backwardation < 0."""
    return (back - front) / front


def build_transition_matrix(states: pd.Series, n_states: int) -> np.ndarray:
    """
    Empirical Markov transition matrix.
    P[i,j] = P(state_{t+1}=j | state_t=i)
    Laplace-smoothed to avoid zero probabilities.
    """
    P = np.ones((n_states, n_states))  # Laplace prior
    s = states.values
    for i in range(len(s) - 1):
        if 0 <= s[i] < n_states and 0 <= s[i+1] < n_states:
            P[int(s[i]), int(s[i+1])] += 1
    P = P / P.sum(axis=1, keepdims=True)
    return P


def stationary_distribution(P: np.ndarray) -> np.ndarray:
    """Left eigenvector of P with eigenvalue 1 (normalized)."""
    eigvals, eigvecs = np.linalg.eig(P.T)
    idx = np.argmin(np.abs(eigvals - 1.0))
    pi = np.real(eigvecs[:, idx])
    pi = np.abs(pi)
    return pi / pi.sum()


def regime_entropy(probs: np.ndarray) -> float:
    """Shannon entropy — high = uncertain regime."""
    p = np.clip(probs, 1e-12, 1.0)
    return -np.sum(p * np.log(p))


def discrete_state(series: pd.Series, n_states: int = 5) -> pd.Series:
    """Quantile-based state discretization."""
    return pd.qcut(series.rank(method='first'), n_states, labels=False)


def kalman_filter_1d(z: np.ndarray, Q: float = 1e-4, R: float = 1e-2):
    """Simple 1D Kalman smoother for latent state extraction."""
    n = len(z)
    x_hat = np.zeros(n)
    P = np.zeros(n)
    x_hat[0] = z[0]
    P[0] = 1.0
    for i in range(1, n):
        x_pred = x_hat[i-1]
        P_pred = P[i-1] + Q
        K = P_pred / (P_pred + R)
        x_hat[i] = x_pred + K * (z[i] - x_pred)
        P[i] = (1 - K) * P_pred
    return x_hat