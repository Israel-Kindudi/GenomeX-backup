# strategies/vol_bayesian.py
import pandas as pd
import numpy as np
from scipy.stats import norm
from quant_strategies.core.base import BaseStrategy, SignalType
from quant_strategies.indicators.vol_matrix import realized_vol, regime_entropy


class Bayesian_Vol_Regime(BaseStrategy):
    """
    Bayesian posterior over (mu, sigma) of log-vol.
    Uses conjugate Normal-Inverse-Gamma updating.

    Symmetric:
      - Long vol when posterior mean of log-vol is expected to rise
      - Short vol when posterior mean expected to fall
    Sizing scales with posterior precision (inverse entropy).
    """

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.config.params
        vol_window = p.get('vol_window', 21)
        prior_strength = p.get('prior_strength', 50)
        lookback = p.get('lookback', 100)

        # Log-vol as target (better statistical properties than raw VIX)
        vix = df.get('vix', df['close'])
        log_vix = np.log(vix + 1)
        log_ret = log_vix.diff()

        # Bayesian posterior update (rolling)
        # Prior: mu ~ N(mu_0, sigma^2/kappa_0), sigma^2 ~ InvGamma(a_0, b_0)
        mu_0 = log_ret.rolling(lookback * 2).mean().shift(1)
        kappa_0 = prior_strength
        a_0 = prior_strength / 2
        b_0 = log_ret.rolling(lookback * 2).var().shift(1) * prior_strength / 2

        # Posterior parameters (rolling)
        n = lookback
        x_bar = log_ret.rolling(n).mean()
        s2 = log_ret.rolling(n).var()

        kappa_n = kappa_0 + n
        mu_n = (kappa_0 * mu_0 + n * x_bar) / kappa_n
        a_n = a_0 + n / 2
        b_n = b_0 + 0.5 * (n * s2 + (kappa_0 * n * (x_bar - mu_0) ** 2) / kappa_n)

        # Posterior predictive: t-distribution
        # Mean = mu_n, Scale = sqrt(b_n/a_n * (1 + 1/kappa_n))
        post_mean = mu_n
        post_scale = np.sqrt(b_n / a_n * (1 + 1 / kappa_n))
        post_df = 2 * a_n

        # Posterior probability that next log-return > 0
        from scipy.stats import t as t_dist
        p_up = pd.Series(
            1 - t_dist.cdf(0, df=post_df, loc=post_mean, scale=post_scale),
            index=df.index,
        )

        # Entropy of binary posterior (certainty measure)
        p_up_clipped = p_up.clip(0.01, 0.99)
        entropy = -(p_up_clipped * np.log(p_up_clipped) + 
                    (1 - p_up_clipped) * np.log(1 - p_up_clipped))
        max_entropy = np.log(2)
        certainty = 1 - (entropy / max_entropy)

        # Symmetric entry: high certainty + directional posterior
        threshold = p.get('prob_threshold', 0.60)
        min_certainty = p.get('min_certainty', 0.3)

        long_entry = (p_up > threshold) & (certainty > min_certainty) & \
                     (p_up.shift(1) <= threshold)
        short_entry = (p_up < (1 - threshold)) & (certainty > min_certainty) & \
                      (p_up.shift(1) >= (1 - threshold))

        long_exit = (p_up < 0.5) | (certainty < min_certainty * 0.5)
        short_exit = (p_up > 0.5) | (certainty < min_certainty * 0.5)

        signal = pd.Series(SignalType.NEUTRAL.value, index=df.index)
        # Fixed: exits first, entries override
        signal[long_exit & ~long_entry] = SignalType.LONG_EXIT.value
        signal[short_exit & ~short_entry] = SignalType.SHORT_EXIT.value
        signal[long_entry] = SignalType.LONG_ENTRY.value
        signal[short_entry] = SignalType.SHORT_ENTRY.value
        df['signal'] = signal
        df['confidence'] = certainty.clip(0, 1)

        # Store posterior for ML / risk overlay
        df.attrs['posterior_mean'] = post_mean
        df.attrs['posterior_scale'] = post_scale
        df.attrs['p_up'] = p_up

        return self._apply_regime_filter(df)