# strategies/__init__.py
from .mean_reversion import RSIBollingerReversion, CCIBollingerReversion
from .mean_reversion_ext import (
    RSI_Divergence_Reversion, Bollinger_Squeeze_Breakout,
    VWAP_Reversion, Keltner_Reversion, Stochastic_Extreme_Reversion,
)
from .scalping import (
    VWMA_RSI_Scalp, HullStochScalp, SMCrossoverScalp, RSIBB_Scalp
)
from .trend import (
    VWMA_Crossover_Trend, PMax_NSM_Trend, Aroon_RSI_Trend,
    QQE_Bollinger_Trend, SMMA_Crossover_Trend, PMax_RSI_Trend,
)
from .trend_ext import (
    ADX_Trend, EMA_Ribbon_Trend, MACD_Histogram_Trend,
    Parabolic_SAR_Trend, Higher_Timeframe_Trend, Trend_Pullback_Continuation,
)
from .momentum_breakout import (
    Donchian_Channel_Breakout, Opening_Range_Breakout,
    Momentum_Rank_Rotation, Three_Bar_Reversal, Volatility_Contraction_Breakout,
)
from .volatility import (
    ATR_Channel_Breakout, Volatility_Regime_Switch, Gap_Fill_Reversion,
)
from .volume import (
    Volume_Weighted_Momentum, OBV_Divergence,
    Volume_Climax_Reversal, Volume_Profile_Break,
)
from .statistical import (
    ZScore_Reversion, Pairs_Trading, Hurst_Regime_Switch, Kalman_Trend,
)
from .hybrid import (
    Triple_Confirmation, Adaptive_Parameter_Strategy, Signal_Voting_Ensemble,
)

STRATEGY_REGISTRY = {
    # Mean reversion
    "rsi_bollinger_reversion": RSIBollingerReversion,
    "cci_bollinger_reversion": CCIBollingerReversion,
    "rsi_divergence_reversion": RSI_Divergence_Reversion,
    "bollinger_squeeze_breakout": Bollinger_Squeeze_Breakout,
    "vwap_reversion": VWAP_Reversion,
    "keltner_reversion": Keltner_Reversion,
    "stochastic_extreme_reversion": Stochastic_Extreme_Reversion,

    # Scalping
    "vwma_rsi_scalp": VWMA_RSI_Scalp,
    "hull_stoch_scalp": HullStochScalp,
    "sm_crossover_scalp": SMCrossoverScalp,
    "rsi_bb_scalp": RSIBB_Scalp,

    # Trend (core)
    "vwma_crossover_trend": VWMA_Crossover_Trend,
    "pmax_nsm_trend": PMax_NSM_Trend,
    "aroon_rsi_trend": Aroon_RSI_Trend,
    "qqe_bollinger_trend": QQE_Bollinger_Trend,
    "smma_crossover_trend": SMMA_Crossover_Trend,
    "pmax_rsi_trend": PMax_RSI_Trend,

    # Trend (extended)
    "adx_trend": ADX_Trend,
    "ema_ribbon_trend": EMA_Ribbon_Trend,
    "macd_histogram_trend": MACD_Histogram_Trend,
    "parabolic_sar_trend": Parabolic_SAR_Trend,
    "htf_trend": Higher_Timeframe_Trend,
    "trend_pullback_continuation": Trend_Pullback_Continuation,

    # Momentum / Breakout
    "donchian_breakout": Donchian_Channel_Breakout,
    "orb_breakout": Opening_Range_Breakout,
    "momentum_rotation": Momentum_Rank_Rotation,
    "three_bar_reversal": Three_Bar_Reversal,
    "volatility_contraction_breakout": Volatility_Contraction_Breakout,

    # Volatility
    "atr_channel_breakout": ATR_Channel_Breakout,
    "volatility_regime_switch": Volatility_Regime_Switch,
    "gap_fill_reversion": Gap_Fill_Reversion,

    # Volume
    "volume_weighted_momentum": Volume_Weighted_Momentum,
    "obv_divergence": OBV_Divergence,
    "volume_climax_reversal": Volume_Climax_Reversal,
    "volume_profile_break": Volume_Profile_Break,

    # Statistical
    "zscore_reversion": ZScore_Reversion,
    "pairs_trading": Pairs_Trading,
    "hurst_regime_switch": Hurst_Regime_Switch,
    "kalman_trend": Kalman_Trend,

    # Hybrid
    "triple_confirmation": Triple_Confirmation,
    "adaptive_parameter": Adaptive_Parameter_Strategy,
    "signal_voting_ensemble": Signal_Voting_Ensemble,
}

# strategies/__init__.py (append)
from .vol_markov import Markov_Regime_Transition
from .vol_vrp import Variance_Risk_Premium_Matrix
from .vol_carry import Term_Structure_Carry
from .vol_cascade import Vol_of_Vol_Cascade
from .vol_bayesian import Bayesian_Vol_Regime
from .vol_contagion import Volatility_Contagion_PCA
from .vol_jump import Jump_Diffusion_Vol_Regime

# strategies/__init__.py (append)
from .weltrade_ou import Weltrade_LogOU_HalfLife
from .weltrade_rv_gap import Weltrade_RealizedImpliedGap
from .weltrade_moments import Weltrade_Moment_Matrix
from .weltrade_hurst import Weltrade_Hurst_Deviation
from .weltrade_cross import Weltrade_Cross_Ratio
from .weltrade_kelly import Weltrade_GBM_Kelly
from .weltrade_microstructure import Weltrade_Serial_Correlation_Cascade
STRATEGY_REGISTRY.update({
    "markov_regime_transition": Markov_Regime_Transition,
    "variance_risk_premium_matrix": Variance_Risk_Premium_Matrix,
    "term_structure_carry": Term_Structure_Carry,
    "vol_of_vol_cascade": Vol_of_Vol_Cascade,
    "bayesian_vol_regime": Bayesian_Vol_Regime,
    "volatility_contagion_pca": Volatility_Contagion_PCA,
    "jump_diffusion_vol_regime": Jump_Diffusion_Vol_Regime,

    # Weltrade synthetic vol index strategies
    "weltrade_logou_halflife": Weltrade_LogOU_HalfLife,
    "weltrade_realized_implied_gap": Weltrade_RealizedImpliedGap,
    "weltrade_moment_matrix": Weltrade_Moment_Matrix,
    "weltrade_hurst_deviation": Weltrade_Hurst_Deviation,
    "weltrade_cross_ratio": Weltrade_Cross_Ratio,
    "weltrade_gbm_kelly": Weltrade_GBM_Kelly,
    "weltrade_serial_corr_cascade": Weltrade_Serial_Correlation_Cascade,
})
def get_strategy(name: str, config=None):
    if name not in STRATEGY_REGISTRY:
        raise ValueError(f"Unknown: {name}. Available: {list(STRATEGY_REGISTRY)}")
    cls = STRATEGY_REGISTRY[name]
    if config is None:
        from quant_strategies.core.base import StrategyConfig
        config = StrategyConfig(name=name)
    return cls(config)