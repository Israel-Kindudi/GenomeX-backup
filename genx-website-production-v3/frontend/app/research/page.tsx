import type { Metadata } from "next";
import Link from "next/link";
import {
  Activity,
  ArrowRight,
  BarChart3,
  Database,
  Microscope,
  ShieldCheck,
} from "lucide-react";

const title = "Quantitative Research and Machine Learning";
const description =
  "Explore GenX's research framework for market data, statistical Market DNA, strategy evaluation, and disciplined quantitative analysis.";

export const metadata: Metadata = {
  title,
  description,
  alternates: {
    canonical: "/research",
  },
  openGraph: {
    type: "website",
    title,
    description,
    url: "/research",
  },
  twitter: {
    card: "summary",
    title,
    description,
  },
};

const researchAreas = [
  {
    icon: Database,
    label: "01 / Data foundations",
    title: "Start with the observations",
    description:
      "Price bars and recorded trade activity provide the raw context for quantitative research. Reliable analysis depends on consistent timestamps, sound data coverage, and clear assumptions about the instrument and period being studied.",
  },
  {
    icon: Activity,
    label: "02 / Market DNA",
    title: "Describe how a market behaves",
    description:
      "GenX organizes statistical characteristics into eight Market DNA dimensions, including volatility, persistence, volume bias, correlation, fractal structure, regime, efficiency, and stability. Together, they offer a structured lens on an instrument's behavior.",
  },
  {
    icon: BarChart3,
    label: "03 / Strategy evaluation",
    title: "Study strategies in context",
    description:
      "Compare strategy behavior across instruments, time horizons, and market conditions to identify where each approach is most relevant.",
  },
  {
    icon: Microscope,
    label: "04 / Model research",
    title: "Treat machine learning as a tool",
    description:
      "Statistical and machine-learning methods provide ways to explore patterns in market and trade data, compare model approaches, and assess how findings generalize across samples.",
  },
];

const workflow = [
  {
    step: "01",
    title: "Prepare",
    description:
      "Define the instrument, observation window, data source, and assumptions before drawing conclusions.",
  },
  {
    step: "02",
    title: "Characterize",
    description:
      "Use statistical features and Market DNA to frame the market conditions under study.",
  },
  {
    step: "03",
    title: "Evaluate",
    description:
      "Assess strategy behavior against its intended conditions and examine sensitivity to changing inputs.",
  },
  {
    step: "04",
    title: "Review",
    description:
      "Document findings, compare outcomes, and refine the research question.",
  },
];

const evaluationChecks = [
  "Data coverage, quality, and timestamp consistency",
  "Sensitivity to parameter choices and market conditions",
  "Transaction costs and assumptions used in a backtest",
  "Drawdowns, losing periods, and overall risk profile",
];

export default function ResearchPage() {
  return (
    <main className="min-h-screen">
      <section className="relative overflow-hidden px-6 py-20 sm:py-24">
        <div className="pointer-events-none absolute inset-0 bg-[radial-gradient(ellipse_at_50%_0%,rgba(16,185,129,0.12),transparent_58%)]" />
        <div className="relative mx-auto max-w-5xl text-center">
          <span className="section-eyebrow site-eyebrow font-semibold uppercase tracking-widest text-[#10B981]">
            Research framework
          </span>
          <h1 className="section-title mt-4 font-bold tracking-tight text-slate-100">
            Data, Market DNA &amp; Quantitative Research
          </h1>
          <p className="section-description mx-auto mt-6 max-w-3xl text-slate-400">
            GenX brings together statistical market characterization, strategy
            research, and machine-learning methods to help investigate how
            quantitative ideas behave across changing market conditions.
          </p>
        </div>
      </section>

      <section
        aria-labelledby="research-areas-heading"
        className="mx-auto max-w-7xl px-6 py-16 sm:py-20"
      >
        <div className="mb-8 max-w-3xl">
          <span className="section-eyebrow site-eyebrow font-semibold uppercase tracking-widest text-[#10B981]">
            Areas of focus
          </span>
          <h2
            id="research-areas-heading"
            className="section-title mt-3 font-semibold text-slate-100"
          >
            From market observations to testable questions
          </h2>
          <p className="mt-4 leading-7 text-slate-400">
            Each research lens frames a different part of the quantitative
            process, from identifying market behavior to evaluating strategy
            ideas and model results.
          </p>
        </div>

        <div className="grid gap-5 sm:grid-cols-2">
          {researchAreas.map(({ icon: Icon, label, title: areaTitle, description: areaDescription }) => (
            <article
              key={label}
              className="card h-full !p-6 sm:!p-7"
            >
              <div className="flex items-center gap-3">
                <span className="flex h-10 w-10 items-center justify-center rounded-xl border border-emerald-500/20 bg-emerald-500/10 text-emerald-300">
                  <Icon className="h-5 w-5" aria-hidden="true" />
                </span>
                <span className="site-eyebrow text-xs font-semibold uppercase tracking-wider text-emerald-300">
                  {label}
                </span>
              </div>
              <h3 className="mt-5 text-xl font-semibold text-slate-100">
                {areaTitle}
              </h3>
              <p className="mt-3 text-sm leading-6 text-slate-400">
                {areaDescription}
              </p>
            </article>
          ))}
        </div>
      </section>

      <section className="border-y border-slate-800/70 bg-[#0e141e] px-6 py-16 sm:py-20">
        <div className="mx-auto grid max-w-7xl gap-10 lg:grid-cols-[0.8fr_1.2fr] lg:gap-16">
          <div>
            <span className="section-eyebrow site-eyebrow font-semibold uppercase tracking-widest text-[#10B981]">
              Research cycle
            </span>
            <h2 className="section-title mt-3 font-semibold text-slate-100">
              A disciplined path from question to review
            </h2>
            <p className="mt-4 leading-7 text-slate-400">
              A consistent research cycle makes each stage clear, repeatable,
              and easier to assess.
            </p>
          </div>

          <ol className="grid gap-3 sm:grid-cols-2">
            {workflow.map((item) => (
              <li
                key={item.step}
                className="rounded-xl border border-slate-800 bg-[#111723] p-5"
              >
                <span className="font-mono text-xs font-semibold tracking-widest text-emerald-300">
                  {item.step}
                </span>
                <h3 className="mt-3 font-semibold text-slate-100">{item.title}</h3>
                <p className="mt-2 text-sm leading-6 text-slate-400">
                  {item.description}
                </p>
              </li>
            ))}
          </ol>
        </div>
      </section>

      <section className="mx-auto grid max-w-7xl gap-8 px-6 py-16 sm:py-20 lg:grid-cols-2 lg:gap-16">
        <div>
          <span className="section-eyebrow site-eyebrow font-semibold uppercase tracking-widest text-[#10B981]">
            Model evaluation
          </span>
          <h2 className="section-title mt-3 font-semibold text-slate-100">
            Evaluate performance in context
          </h2>
          <p className="mt-4 leading-7 text-slate-400">
            A complete strategy assessment considers the quality of the
            underlying data, the assumptions used in testing, and how results
            behave across different market conditions.
          </p>
        </div>

        <div className="rounded-2xl border border-slate-800 bg-[#111723] p-6 sm:p-8">
          <div className="flex items-center gap-3">
            <ShieldCheck className="h-5 w-5 text-emerald-300" aria-hidden="true" />
            <h3 className="font-semibold text-slate-100">
              Questions worth asking
            </h3>
          </div>
          <ul className="mt-5 space-y-3">
            {evaluationChecks.map((check) => (
              <li key={check} className="flex gap-3 text-sm leading-6 text-slate-400">
                <span className="mt-2 h-1.5 w-1.5 flex-shrink-0 rounded-full bg-emerald-400" />
                <span>{check}</span>
              </li>
            ))}
          </ul>
        </div>
      </section>

      <section className="mx-6 mb-16 rounded-2xl border border-emerald-500/20 bg-[linear-gradient(135deg,rgba(16,185,129,0.08),rgba(17,23,35,0.85)_55%)] px-6 py-8 sm:mx-auto sm:mb-20 sm:max-w-7xl sm:px-10 sm:py-10">
        <div className="flex flex-col gap-6 sm:flex-row sm:items-center sm:justify-between">
          <div className="max-w-2xl">
            <h2 className="text-xl font-semibold text-slate-100">
              Explore the strategy library
            </h2>
            <p className="mt-2 text-sm leading-6 text-slate-400">
              Review the strategy families and the market conditions they are
              designed to address.
            </p>
          </div>
          <Link
            href="/strategies"
            className="btn-primary inline-flex w-fit items-center gap-2"
          >
            View Strategies <ArrowRight className="h-4 w-4" aria-hidden="true" />
          </Link>
        </div>
      </section>

    </main>
  );
}
