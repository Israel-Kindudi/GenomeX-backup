"use client";

import { useEffect, useRef, useState } from "react";

type BacktestPerformance = {
  available: boolean;
  metrics: {
    backtested_trades: number | null;
    net_profit_factor: number | null;
    max_drawdown_percent: number | null;
    sharpe_ratio: number | null;
  } | null;
};

function AnimatedFrameworkMetric({
  value,
  suffix = "",
  label,
  loading,
  fractionDigits = 0,
}: {
  value: number | null;
  suffix?: string;
  label: string;
  loading: boolean;
  fractionDigits?: number;
}) {
  const metricRef = useRef<HTMLLIElement>(null);
  const frameRef = useRef<number | null>(null);
  const [inView, setInView] = useState(false);
  const [count, setCount] = useState<number | null>(null);

  useEffect(() => {
    const element = metricRef.current;
    if (!element) return;

    const observer = new IntersectionObserver(
      ([entry]) => {
        if (!entry.isIntersecting) return;
        setInView(true);
        observer.disconnect();
      },
      { threshold: 0.25 }
    );

    observer.observe(element);
    return () => {
      observer.disconnect();
      if (frameRef.current !== null) cancelAnimationFrame(frameRef.current);
    };
  }, []);

  useEffect(() => {
    if (!inView || value === null) return;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      setCount(value);
      return;
    }

    const duration = 1400;
    let startTime: number | null = null;
    const animate = (time: number) => {
      startTime ??= time;
      const progress = Math.min((time - startTime) / duration, 1);
      const eased = 1 - Math.pow(1 - progress, 3);
      setCount(value * eased);
      if (progress < 1) frameRef.current = requestAnimationFrame(animate);
      else setCount(value);
    };
    frameRef.current = requestAnimationFrame(animate);

    return () => {
      if (frameRef.current !== null) cancelAnimationFrame(frameRef.current);
    };
  }, [inView, value]);

  const formattedCount = count === null
    ? null
    : new Intl.NumberFormat("en-US", {
        minimumFractionDigits: fractionDigits,
        maximumFractionDigits: fractionDigits,
      }).format(fractionDigits === 0 ? Math.round(count) : count);

  return (
    <li ref={metricRef} className="framework-stat">
      <strong className="framework-stat-value" aria-live="polite">
        {loading ? "…" : formattedCount === null ? "N/A" : `${formattedCount}${suffix}`}
      </strong>
      <span className="framework-stat-label">{label}</span>
      {(loading || value === null) && (
        <span className="framework-stat-status" role="status">
          {loading ? "Loading" : "Data unavailable"}
        </span>
      )}
    </li>
  );
}

export default function FrameworkStats() {
  const [metrics, setMetrics] = useState<BacktestPerformance["metrics"]>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const controller = new AbortController();

    const loadMetrics = async () => {
      try {
        const response = await fetch("/api/public/backtest-performance", {
          cache: "no-store",
          signal: controller.signal,
        });
        if (!response.ok) {
          throw new Error(`Backtest metrics request failed with status ${response.status}`);
        }

        const result: BacktestPerformance = await response.json();
        if (
          !result.available ||
          !result.metrics ||
          ![
            result.metrics.backtested_trades,
            result.metrics.net_profit_factor,
            result.metrics.max_drawdown_percent,
            result.metrics.sharpe_ratio,
          ].every((metric) => metric === null || (typeof metric === "number" && Number.isFinite(metric)))
        ) {
          setMetrics(null);
          return;
        }

        setMetrics(result.metrics);
      } catch (error) {
        if (controller.signal.aborted) return;
        console.error("[FrameworkStats] Failed to load public backtest metrics", error);
        setMetrics(null);
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    };

    void loadMetrics();
    return () => controller.abort();
  }, []);

  return (
    <section className="px-6 py-10 md:py-12" aria-label="GenX framework performance">
      <div className="mx-auto max-w-6xl">
        <ul className="framework-stats" aria-label="GenX framework metrics">
          <AnimatedFrameworkMetric
            value={metrics?.backtested_trades ?? null}
            label="10-year backtested trades"
            loading={loading}
            suffix="+"
          />
          <AnimatedFrameworkMetric
            value={metrics?.net_profit_factor ?? null}
            label="Net profit factor after costs"
            loading={loading}
            fractionDigits={2}
          />
          <AnimatedFrameworkMetric
            value={metrics?.max_drawdown_percent ?? null}
            label="Maximum drawdown"
            loading={loading}
            suffix="%"
            fractionDigits={2}
          />
          <AnimatedFrameworkMetric
            value={metrics?.sharpe_ratio ?? null}
            label="Sharpe ratio"
            loading={loading}
            fractionDigits={2}
          />
        </ul>
      </div>
    </section>
  );
}
