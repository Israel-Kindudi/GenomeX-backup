const chromosomes = [
  { num: "I", name: "Volatility", text: "Short- and long-term realised volatility, including ATR." },
  { num: "II", name: "Persistence", text: "Hurst exponent and autocorrelation reveal directional memory." },
  { num: "III", name: "Volume Bias", text: "Directional volume pressure and participation." },
  { num: "IV", name: "Correlation", text: "Cross-asset dependencies and shared market drivers." },
  { num: "V", name: "Fractal Structure", text: "Fractal dimension and self-similar price behaviour." },
  { num: "VI", name: "Regime", text: "Trending, ranging, or high-volatility market states." },
  { num: "VII", name: "Efficiency", text: "Market efficiency ratio and information entropy." },
  { num: "VIII", name: "Stability", text: "Stationarity, persistence, and structural breaks." },
];

export default function VisionSection() {
  return (
    <section
      id="vision"
      className="vision-section relative overflow-hidden border-t border-slate-800/70 px-5 py-16 sm:px-8 sm:py-20 lg:px-12 lg:py-24"
    >
      <div className="pointer-events-none absolute inset-0 bg-[radial-gradient(ellipse_at_50%_0%,rgba(16,185,129,0.10),transparent_58%)]" />
      <div className="relative mx-auto w-full max-w-[1440px]">
        <header className="mx-auto max-w-4xl text-center">
          <span className="section-eyebrow site-eyebrow font-semibold uppercase tracking-widest text-[#10B981]">
            Methodology
          </span>
          <h1 className="section-title mt-4 font-bold tracking-tight">
            The GenX Vision
          </h1>
          <p className="section-description mx-auto mt-6 max-w-3xl text-slate-400">
            A framework that treats financial markets as living systems with
            genetic code, evolving strategies to match each instrument&apos;s
            statistical signature.
          </p>
        </header>

        <div className="mx-auto mt-14 grid max-w-6xl translate-y-4 gap-6 md:grid-cols-2 md:gap-12">
          <div className="flex items-start">
            <h2 className="section-title font-semibold">Why genetics?</h2>
          </div>
          <div className="section-description space-y-4 text-slate-400">
            <p>
              Markets are not random walks. They exhibit persistent statistical
              structures, including volatility clustering, momentum, mean
              reversion, and fractal dimensions that can be described and measured.
            </p>
            <p>
              GenX&apos;s hypothesis is that each market has a unique{" "}
              <strong className="text-white">DNA</strong>: a fixed-length vector of
              eight statistical chromosomes that summarises its behaviour. Strategies
              can then be matched to the statistical signature of each instrument.
            </p>
          </div>
        </div>

        <div className="mx-auto mt-12 max-w-6xl">
          <div className="mb-6 flex flex-wrap items-end justify-between gap-3">
            <h2 className="section-title font-semibold">The eight chromosomes</h2>
          </div>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4 lg:gap-5">
            {chromosomes.map((chromosome) => (
              <article
                key={chromosome.num}
                className="card relative min-h-[148px] overflow-hidden !p-4"
              >
                <span className="site-eyebrow inline-flex h-7 min-w-7 items-center justify-center rounded-full border border-emerald-500/25 bg-emerald-500/10 px-2 text-xs font-bold text-emerald-300">
                  {chromosome.num}
                </span>
                <h3 className="mt-3 text-base font-semibold text-slate-100">
                  {chromosome.name}
                </h3>
                <p className="mt-2 text-[13px] leading-relaxed text-slate-400">
                  {chromosome.text}
                </p>
              </article>
            ))}
          </div>
        </div>
      </div>
    </section>
  );
}
