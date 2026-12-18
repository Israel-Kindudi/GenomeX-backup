import type { Metadata } from "next";

const title = "Quantitative Trading Strategies";
const description =
  "Explore GenX's strategy library across trend-following, mean-reversion, breakout, and short-term trading approaches.";

export const metadata: Metadata = {
  title,
  description,
  alternates: {
    canonical: "/strategies",
  },
  openGraph: {
    type: "website",
    title,
    description,
    url: "/strategies",
  },
  twitter: {
    card: "summary",
    title,
    description,
  },
};

type StrategyCard = {
  name: string;
  family:
    | "Legacy Scalping"
    | "Legacy Trend"
    | "Mean Reversion"
    | "Breakout"
    | "Statistical"
    | "Trend Following";
  timeframe: string;
  regime: string;
  desc: string;
  starter?: boolean;
};

const STRATEGIES: StrategyCard[] = [
  {
    name: "Scalping RSI+VWMA (Default)",
    family: "Legacy Scalping",
    timeframe: "M5",
    regime: "Strong trend up/down",
    desc: "Combines an RSI-volume-weighted average crossover with SMA trend filters; exits on a loss of short-term momentum.",
  },
  {
    name: "Scalping DMI+MACD (Default)",
    family: "Legacy Scalping",
    timeframe: "M5",
    regime: "Strong trend up/down",
    desc: "Confirms directional movement with a stochastic cross and MACD histogram alignment.",
  },
  {
    name: "Scalping BB+MACD+TM (Default)",
    family: "Legacy Scalping",
    timeframe: "M5",
    regime: "Strong trend up",
    desc: "Uses a MACD histogram turn with the Trend Magic line for directional confirmation.",
  },
  {
    name: "Scalping HMA+Stoch (Default)",
    family: "Legacy Scalping",
    timeframe: "M1",
    regime: "Strong trend up/down",
    desc: "Pairs a stochastic cross with the Hull moving average and exits when price closes through the trend line.",
  },
  {
    name: "Trend Following (Default)",
    family: "Legacy Trend",
    timeframe: "H1",
    regime: "Strong trend up/down",
    desc: "A slower, higher-conviction model using 20-bar trend detection and ATR-scaled momentum.",
  },
  {
    name: "Trend Following ADX (Default)",
    family: "Legacy Trend",
    timeframe: "H1",
    regime: "Strong trend up/down",
    desc: "Requires directional strength above the ADX threshold and a confirming moving-average relationship.",
  },
  {
    name: "Trend VWMA+SOTT (Default)",
    family: "Legacy Trend",
    timeframe: "H1",
    regime: "Strong trend up",
    desc: "Confirms a volume-weighted moving-average cross with a Stochastic OTT signal.",
    starter: true,
  },
  {
    name: "Trend PMax+NSM (Default)",
    family: "Legacy Trend",
    timeframe: "H1",
    regime: "Strong trend up/down",
    desc: "Combines the PMax trend state with a normalized smoothed MACD signal.",
  },
  {
    name: "Trend Aroon+RSI+SMA (Default)",
    family: "Legacy Trend",
    timeframe: "H1",
    regime: "Strong trend up/down",
    desc: "Uses Aroon direction, RSI confirmation, and a simple moving-average price filter.",
  },
  {
    name: "RSI Bollinger Reversion",
    family: "Mean Reversion",
    timeframe: "M5",
    regime: "Ranging",
    desc: "Looks for a lower Bollinger Band touch followed by an RSI recovery; the inventory's starter shortlist.",
    starter: true,
  },
  {
    name: "CCI Bollinger Reversion",
    family: "Mean Reversion",
    timeframe: "M5",
    regime: "Ranging",
    desc: "Uses an extreme CCI reversal and requires flat Bollinger Bands to filter conditions.",
  },
  {
    name: "RSI Divergence Reversion",
    family: "Mean Reversion",
    timeframe: "M5",
    regime: "Ranging",
    desc: "Identifies bullish price/RSI divergence at an oversold level.",
  },
  {
    name: "Bollinger Squeeze Breakout",
    family: "Breakout",
    timeframe: "M5",
    regime: "Volatility expansion",
    desc: "Waits for a directional close beyond the bands after a period of compressed bandwidth.",
  },
  {
    name: "VWAP Reversion",
    family: "Mean Reversion",
    timeframe: "M5",
    regime: "Ranging",
    desc: "Combines a VWAP lower-band test with an oversold RSI recovery and a long-term price filter.",
  },
  {
    name: "Keltner Reversion",
    family: "Mean Reversion",
    timeframe: "M5",
    regime: "Ranging",
    desc: "Studies reversion from the lower ATR-based Keltner channel toward its midline.",
  },
  {
    name: "Stochastic Extreme Reversion",
    family: "Mean Reversion",
    timeframe: "M5",
    regime: "Ranging",
    desc: "Filters an oversold stochastic recovery through a longer-term EMA trend condition.",
  },
  {
    name: "Z-Score Reversion",
    family: "Mean Reversion",
    timeframe: "M5",
    regime: "Ranging",
    desc: "Uses the distance from a rolling mean, measured in standard deviations, to define reversion thresholds.",
    starter: true,
  },
  {
    name: "Hurst Regime Switch",
    family: "Statistical",
    timeframe: "H1",
    regime: "Adaptive: ranging/trending",
    desc: "Uses the Hurst exponent to switch between mean-reversion and trend-following modes.",
    starter: true,
  },
  {
    name: "ADX Trend",
    family: "Trend Following",
    timeframe: "H1",
    regime: "Strong trend up/down",
    desc: "Uses ADX to qualify trend strength and a directional-index cross to define entries.",
    starter: true,
  },
  {
    name: "EMA Ribbon Trend",
    family: "Trend Following",
    timeframe: "H1",
    regime: "Strong trend up/down",
    desc: "Requires a five-EMA aligned ribbon and exits when the shorter-term structure reverses.",
    starter: true,
  },
  {
    name: "MACD Histogram Trend",
    family: "Trend Following",
    timeframe: "H1",
    regime: "Strong trend up",
    desc: "Confirms a recovering MACD histogram with positive MACD and price above its long-term EMA.",
    starter: true,
  },
  {
    name: "Parabolic SAR Trend",
    family: "Trend Following",
    timeframe: "H1",
    regime: "Strong trend up/down",
    desc: "Combines a Parabolic SAR direction change with a long-term EMA filter.",
  },
  {
    name: "Higher-Timeframe Trend",
    family: "Trend Following",
    timeframe: "M5",
    regime: "Strong trend up/down",
    desc: "Aligns a higher-timeframe daily EMA direction with a lower-timeframe RSI pullback.",
  },
  {
    name: "Trend Pullback Continuation",
    family: "Trend Following",
    timeframe: "H1",
    regime: "Strong trend up",
    desc: "Looks for a pullback to the trend EMA followed by renewed RSI-supported continuation.",
  },
  {
    name: "VWMA Crossover Trend",
    family: "Trend Following",
    timeframe: "H1",
    regime: "Strong trend up",
    desc: "Pairs a volume-weighted moving-average cross with a SOTT confirmation.",
  },
  {
    name: "PMax NSM Trend",
    family: "Trend Following",
    timeframe: "H1",
    regime: "Strong trend up/down",
    desc: "Combines a bullish or bearish PMax state with a normalized smoothed momentum signal.",
  },
  {
    name: "Aroon RSI Trend",
    family: "Trend Following",
    timeframe: "H1",
    regime: "Strong trend up",
    desc: "Requires an Aroon direction cross, RSI strength, and price confirmation above its moving average.",
  },
  {
    name: "QQE Bollinger Trend",
    family: "Trend Following",
    timeframe: "H1",
    regime: "Strong trend up/down",
    desc: "Uses a QQE momentum cross and a Bollinger Band close for directional confirmation.",
  },
  {
    name: "SMMA Crossover Trend",
    family: "Trend Following",
    timeframe: "H1",
    regime: "Strong trend up",
    desc: "Uses a smoothed moving-average cross with a separate price-trend filter.",
  },
  {
    name: "PMax RSI Trend",
    family: "Trend Following",
    timeframe: "H1",
    regime: "Strong trend up/down",
    desc: "Combines a PMax trend direction with an RSI recovery from oversold or overbought territory.",
  },
  {
    name: "Kalman Trend",
    family: "Trend Following",
    timeframe: "H1",
    regime: "Strong trend up/down",
    desc: "Uses a Kalman-filtered price and velocity estimate to identify directional changes.",
  },
  {
    name: "Donchian Breakout",
    family: "Breakout",
    timeframe: "M15",
    regime: "Strong trend up/down",
    desc: "Enters on a close beyond the rolling channel and exits on a shorter lookback channel reversal.",
    starter: true,
  },
];

const FAMILIES: StrategyCard["family"][] = [
  "Legacy Scalping",
  "Legacy Trend",
  "Mean Reversion",
  "Breakout",
  "Statistical",
  "Trend Following",
];

function StrategyGrid({ strategies }: { strategies: StrategyCard[] }) {
  return (
    <div className="grid gap-5 md:grid-cols-2 lg:grid-cols-3">
      {strategies.map((strategy) => (
        <article
          key={strategy.name}
          className="card flex h-full flex-col"
        >
          <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
            <h3 className="text-base font-semibold text-slate-100">{strategy.name}</h3>
            {strategy.starter && (
              <span className="rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-1 text-[10px] font-semibold uppercase tracking-wide text-emerald-300">
                Safest 8
              </span>
            )}
          </div>
          <p className="flex-1 text-sm leading-relaxed text-slate-400">{strategy.desc}</p>
          <div className="mt-5 flex flex-wrap gap-2">
            {[strategy.family, strategy.timeframe, strategy.regime].map((tag) => (
              <span
                key={tag}
                className="rounded-full bg-slate-800/80 px-2.5 py-1 text-[10px] text-slate-300"
              >
                {tag}
              </span>
            ))}
          </div>
        </article>
      ))}
    </div>
  );
}

export default function StrategiesPage() {
  return (
    <main className="min-h-screen">
      <section className="px-6 py-20 text-center">
        <span className="section-eyebrow site-eyebrow font-semibold uppercase tracking-widest text-[#10B981]">
          Discover Our
        </span>
        <h1 className="section-title mb-6 mt-4 font-bold">Strategies</h1>
        <p className="section-description mx-auto max-w-3xl text-slate-400">
          Explore GenX&apos;s strategy library across trend-following,
          mean-reversion, breakout, and short-term trading approaches.
        </p>
        <p className="mx-auto mt-4 max-w-3xl text-xs leading-relaxed text-slate-500">
          “Safest 8” marks the inventory&apos;s recommended starter set.
        </p>
      </section>

      <div className="mx-auto max-w-6xl px-6 pb-20">
        {FAMILIES.map((family) => {
          const strategies = STRATEGIES.filter((strategy) => strategy.family === family);
          if (strategies.length === 0) return null;

          return (
            <section key={family} className="py-8" aria-labelledby={`family-${family}`}>
              <h2
                id={`family-${family}`}
                className="section-title mb-8 font-bold"
              >
                {family}
                <span className="ml-3 align-middle text-sm font-medium text-slate-500">
                  {strategies.length}
                </span>
              </h2>
              <StrategyGrid strategies={strategies} />
            </section>
          );
        })}
      </div>
    </main>
  );
}
