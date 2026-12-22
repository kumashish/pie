"""Hidden Markov Model (HMM) Market Regime & Transition State Detector."""

import logging
from typing import Any

import numpy as np
import polars as pl

logger = logging.getLogger(__name__)

MIN_HMM_OBSERVATIONS = 252
ROLLING_VOL_WINDOW = 10


def _invalid_result(reason: str) -> dict[str, Any]:
    return {
        "hmm_bull_prob": None,
        "hmm_bear_prob": None,
        "hmm_neutral_prob": None,
        "valid": False,
        "reason": reason,
    }


def calculate_hmm_regime(
    df: pl.DataFrame,
    n_states: int = 3,
    *,
    horizon_days: int = 5,
    vol_window: int = ROLLING_VOL_WINDOW,
) -> dict[str, Any]:
    """Fit a Gaussian HMM to daily log-returns and rolling realized volatility.

    Uses full forward filtering (``predict_proba(X)[-1]``), full covariance,
    minimum ``252`` valid observations, and convergence verification. Returns
    explicit ``valid=False`` (never fake 0.33/0.33/0.34 probabilities) when
    ``hmmlearn`` is unavailable, history is insufficient, or fitting fails.
    """
    if n_states != 3:
        return _invalid_result(f"Expected n_states=3, got {n_states}.")
    if "close" not in df.columns or len(df) < MIN_HMM_OBSERVATIONS + vol_window:
        return _invalid_result(
            f"Insufficient history (requires >= {MIN_HMM_OBSERVATIONS + vol_window} rows)."
        )

    try:
        from hmmlearn.hmm import GaussianHMM  # type: ignore[import-not-found]
    except ImportError:
        return _invalid_result("Optional dependency 'hmmlearn' is not installed.")

    try:
        raw_close = df["close"].cast(pl.Float64, strict=False).to_numpy()
        valid_mask = np.isfinite(raw_close) & (raw_close > 0.0)
        close = raw_close[valid_mask]
        if len(close) < MIN_HMM_OBSERVATIONS + vol_window:
            return _invalid_result("Insufficient positive finite close prices.")

        returns = np.diff(np.log(close))
        if len(returns) < MIN_HMM_OBSERVATIONS + vol_window - 1:
            return _invalid_result("Insufficient return observations.")

        # True rolling realized volatility (not collinear |r_t|)
        rolling_vol = np.array([
            float(np.std(returns[i - vol_window + 1 : i + 1], ddof=1))
            for i in range(vol_window - 1, len(returns))
        ])
        aligned_returns = returns[vol_window - 1 :]
        X = np.column_stack([aligned_returns, rolling_vol])
        if len(X) < MIN_HMM_OBSERVATIONS:
            return _invalid_result("Insufficient aligned feature rows for HMM.")

        model = GaussianHMM(
            n_components=n_states,
            covariance_type="full",
            n_iter=150,
            random_state=42,
        )
        model.fit(X)
        if hasattr(model, "monitor_") and not bool(model.monitor_.converged):
            return _invalid_result("GaussianHMM did not converge.")

        # Order states by risk-adjusted mean return (mean / vol) for stability
        means = model.means_[:, 0]
        vols = np.maximum(model.means_[:, 1], 1e-6)
        sharpe_proxy = means / vols
        sorted_indices = np.argsort(sharpe_proxy)
        bear_idx, neutral_idx, bull_idx = int(sorted_indices[0]), int(sorted_indices[1]), int(sorted_indices[2])

        # Full-sequence forward filtering (NOT single-row X[-1:]!)
        curr_probs = model.predict_proba(X)[-1]
        forward_probs = np.linalg.matrix_power(model.transmat_, max(1, horizon_days)) @ curr_probs

        bull_p = max(0.0, float(forward_probs[bull_idx]))
        bear_p = max(0.0, float(forward_probs[bear_idx]))
        neutral_p = max(0.0, float(forward_probs[neutral_idx]))
        total = bull_p + bear_p + neutral_p
        if total <= 0.0 or not np.isfinite(total):
            return _invalid_result("Degenerate transition probabilities.")

        bull_r = round(bull_p / total, 3)
        bear_r = round(bear_p / total, 3)
        neutral_r = round(max(0.0, 1.0 - bull_r - bear_r), 3)
        return {
            "hmm_bull_prob": bull_r,
            "hmm_bear_prob": bear_r,
            "hmm_neutral_prob": neutral_r,
            "valid": True,
            "reason": None,
        }
    except Exception as exc:
        logger.warning("hmm_calculation_failed: %s", exc)
        return _invalid_result(f"HMM fitting failed: {exc}")
