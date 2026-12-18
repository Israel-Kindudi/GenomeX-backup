"use client";

import { useEffect, useMemo, useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { api } from "@/lib/api";

type Trade = {
  ticket?: number | string;
  strategy?: string;
  symbol?: string;
  action?: string;
  entry_price?: number | null;
  exit_price?: number | null;
  pnl?: number | null;
  status?: string;
  entry_time?: string | null;
  exit_time?: string | null;
  regime?: string;
};

type Breakdown = {
  name: string;
  trades: number;
  closed: number;
  open: number;
  pnl: number;
  win_rate: number | null;
  profit_factor: number | null;
  expectancy: number | null;
};

type TradeMetrics = {
  trades: number;
  closed: number;
  open: number;
  stale: number;
  pnl: number;
  win_rate: number | null;
  profit_factor: number | null;
  expectancy: number | null;
  max_drawdown_pnl: number;
};

type SessionSummary = TradeMetrics & { session_id: string };

type LiveAnalytics = {
  summary: TradeMetrics & {
    sessions: number;
    active_sessions: number;
    stale: number;
    max_drawdown_pnl: number;
  };
  by_hour: Breakdown[];
  by_weekday: Breakdown[];
  by_regime: Breakdown[];
  by_symbol: Breakdown[];
  by_strategy: Breakdown[];
  by_session: (Breakdown & { session_id: string })[];
  best_sessions: (Breakdown & { session_id: string })[];
  worst_sessions: (Breakdown & { session_id: string })[];
  best_strategies: Breakdown[];
  worst_strategies: Breakdown[];
  realized_pnl_curve: { timestamp: string; pnl: number }[];
};

type SessionDetails = {
  session_id: string;
  trades: Trade[];
  equity: { timestamp?: string; equity?: number; balance?: number }[];
  analytics: { summary: TradeMetrics };
};

const money = (value: number | null | undefined) =>
  value == null
    ? "—"
    : new Intl.NumberFormat("en-US", {
        style: "currency",
        currency: "USD",
        maximumFractionDigits: 2,
      }).format(value);

function Metric({
  label,
  value,
  detail,
  tone,
}: {
  label: string;
  value: string;
  detail?: string;
  tone?: "positive" | "negative";
}) {
  return (
    <div className="rounded-xl border border-slate-800 bg-[#111723] p-4">
      <div className="text-xs text-slate-500">{label}</div>
      <div className={`mt-2 text-xl font-semibold tabular-nums ${
        tone === "positive" ? "text-emerald-400" :
          tone === "negative" ? "text-rose-400" : "text-slate-100"
      }`}>{value}</div>
      {detail && <div className="mt-1 text-[11px] text-slate-500">{detail}</div>}
    </div>
  );
}

function BreakdownChart({
  title,
  description,
  rows,
  limit = 10,
}: {
  title: string;
  description: string;
  rows: Breakdown[];
  limit?: number;
}) {
  const data = rows.slice(0, limit);
  return (
    <section className="rounded-xl border border-slate-800 bg-[#111723] p-4">
      <div>
        <h2 className="text-sm font-semibold text-slate-200">{title}</h2>
        <p className="mt-1 text-[11px] text-slate-500">{description}</p>
      </div>
      {data.length ? (
        <div className="mt-3" style={{ height: Math.max(220, data.length * 28) }}>
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={data} layout="vertical" margin={{ left: 8, right: 12 }}>
              <CartesianGrid stroke="#1e293b" horizontal={false} />
              <XAxis type="number" hide />
              <YAxis
                type="category"
                dataKey="name"
                width={115}
                tick={{ fill: "#94a3b8", fontSize: 10 }}
                axisLine={false}
                tickLine={false}
              />
              <Tooltip
                cursor={{ fill: "rgba(148,163,184,0.06)" }}
                contentStyle={{
                  background: "#0b0f17",
                  border: "1px solid #334155",
                  borderRadius: 8,
                  fontSize: 11,
                }}
                formatter={(value: number) => [money(value), "Realized PnL"]}
              />
              <Bar dataKey="pnl" radius={[0, 4, 4, 0]}>
                {data.map((row) => (
                  <Cell key={row.name} fill={row.pnl >= 0 ? "#10b981" : "#f43f5e"} />
                ))}
              </Bar>
            </BarChart>
          </ResponsiveContainer>
        </div>
      ) : (
        <p className="py-10 text-center text-xs text-slate-500">No closed-trade data yet.</p>
      )}
    </section>
  );
}

export default function LivePage() {
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [analytics, setAnalytics] = useState<LiveAnalytics | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [details, setDetails] = useState<SessionDetails | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    Promise.all([
      api.get<SessionSummary[]>("/api/live/sessions"),
      api.get<LiveAnalytics>("/api/live/analytics"),
    ])
      .then(([sessionResponse, analyticsResponse]) => {
        if (!active) return;
        setSessions(sessionResponse.data);
        setAnalytics(analyticsResponse.data);
        setSelected((current) => current ?? sessionResponse.data[0]?.session_id ?? null);
      })
      .catch((loadError: unknown) => {
        if (active) {
          setError(loadError instanceof Error ? loadError.message : "Unable to load engine analytics.");
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!selected) {
      setDetails(null);
      return;
    }
    let active = true;
    setDetails(null);
    api.get<SessionDetails>(`/api/live/sessions/${encodeURIComponent(selected)}`)
      .then((response) => {
        if (active) setDetails(response.data);
      })
      .catch((loadError: unknown) => {
        if (active) {
          setError(loadError instanceof Error ? loadError.message : "Unable to load session details.");
        }
      });
    return () => {
      active = false;
    };
  }, [selected]);

  const summary = analytics?.summary;
  const bestStrategy = analytics?.best_strategies[0];
  const sessionEquity = useMemo(
    () =>
      (details?.equity ?? [])
        .filter((point) => typeof point.equity === "number" && Number.isFinite(point.equity))
        .sort((left, right) =>
          Date.parse(left.timestamp || "") - Date.parse(right.timestamp || "")
        ),
    [details]
  );
  const bestHour = useMemo(
    () => [...(analytics?.by_hour ?? [])].sort((a, b) => a.name.localeCompare(b.name)).reduce<Breakdown | null>(
      (best, row) => row.closed >= 3 && (!best || row.expectancy! > best.expectancy!)
        ? row
        : best,
      null
    ),
    [analytics]
  );

  return (
    <div className="space-y-6">
      <header>
        <p className="mb-2 text-[10px] uppercase tracking-[0.18em] text-emerald-300">Engine analytics</p>
        <h1 className="text-2xl font-semibold tracking-tight text-slate-100">Live Sessions</h1>
        <p className="mt-1 max-w-3xl text-sm text-slate-400">
          Compare realized performance by UTC entry hour, regime, symbol, strategy, and engine session.
          Small samples are shown with their trade counts and should not be treated as predictive.
        </p>
      </header>

      {error && (
        <div role="alert" className="rounded-lg border border-rose-900/70 bg-rose-950/30 px-4 py-3 text-sm text-rose-300">
          Live analytics could not be loaded: {error}
        </div>
      )}
      {loading && <p className="text-sm text-slate-500">Loading engine history…</p>}

      {summary && (
        <>
          <section className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <Metric label="Sessions" value={String(summary.sessions)} detail={`${summary.active_sessions} with open trades`} />
            <Metric label="Closed trades" value={String(summary.closed)} detail={`${summary.open} currently open`} />
            <Metric
              label="Realized PnL"
              value={money(summary.pnl)}
              tone={summary.pnl >= 0 ? "positive" : "negative"}
              detail={`${summary.win_rate == null ? "N/A" : `${summary.win_rate.toFixed(1)}%`} win rate`}
            />
            <Metric label="Expectancy / trade" value={money(summary.expectancy)} detail={`PF ${summary.profit_factor?.toFixed(2) ?? "N/A"}`} />
          </section>

          <section className="rounded-xl border border-slate-800 bg-[#111723] p-4">
            <h2 className="text-sm font-semibold text-slate-200">Cumulative realized PnL</h2>
            <p className="mt-1 text-[11px] text-slate-500">Closed-trade PnL accumulated across the available engine sessions; this is not account equity.</p>
            <div className="mt-3 h-[260px]">
              <ResponsiveContainer width="100%" height="100%">
                <LineChart data={analytics?.realized_pnl_curve ?? []} margin={{ left: 4, right: 14, top: 8 }}>
                  <CartesianGrid stroke="#1e293b" strokeDasharray="3 3" />
                  <XAxis
                    dataKey="timestamp"
                    tickFormatter={(value: string) => new Date(value).toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" })}
                    tick={{ fill: "#64748b", fontSize: 10 }}
                    axisLine={false}
                    tickLine={false}
                    minTickGap={30}
                  />
                  <YAxis
                    tickFormatter={(value: number) => money(value)}
                    tick={{ fill: "#64748b", fontSize: 10 }}
                    axisLine={false}
                    tickLine={false}
                    width={75}
                  />
                  <Tooltip
                    labelFormatter={(value) => new Date(String(value)).toLocaleString("en-US", { timeZone: "UTC" })}
                    formatter={(value: number) => [money(value), "Cumulative realized PnL"]}
                    contentStyle={{ background: "#0b0f17", border: "1px solid #334155", borderRadius: 8, fontSize: 11 }}
                  />
                  <Line type="monotone" dataKey="pnl" stroke="#10b981" strokeWidth={2} dot={false} isAnimationActive={false} />
                </LineChart>
              </ResponsiveContainer>
            </div>
          </section>

          <div className="grid gap-4 xl:grid-cols-2">
            <BreakdownChart
              title="Performance by entry hour"
              description="UTC entry hour, ranked by realized PnL."
              rows={[...(analytics?.by_hour ?? [])].sort((a, b) => a.name.localeCompare(b.name))}
              limit={24}
            />
            <BreakdownChart
              title="Performance by weekday"
              description="Closed-trade outcomes by UTC entry weekday."
              rows={analytics?.by_weekday ?? []}
            />
            <BreakdownChart
              title="Performance by market regime"
              description="Closed trades grouped by the regime recorded by the engine."
              rows={analytics?.by_regime ?? []}
            />
            <BreakdownChart
              title="Performance by symbol"
              description="Compare realized outcomes across traded instruments."
              rows={analytics?.by_symbol ?? []}
            />
            <BreakdownChart
              title="Performance by strategy"
              description="Ranked by realized PnL; expectancy and trade count are available on hover."
              rows={analytics?.by_strategy ?? []}
            />
          </div>

          <section className="rounded-xl border border-emerald-900/50 bg-emerald-950/20 px-4 py-3 text-sm text-slate-300">
            <span className="font-semibold text-emerald-300">Readout: </span>
            {bestStrategy && bestStrategy.closed >= 3
              ? `${bestStrategy.name} leads strategies by realized PnL (${money(bestStrategy.pnl)} across ${bestStrategy.closed} closed trades). `
              : "No strategy has at least three closed trades; ranking is withheld to avoid over-reading a tiny sample. "}
            {bestHour
              ? `${bestHour.name} UTC is the strongest entry hour by expectancy (${money(bestHour.expectancy)} per trade, ${bestHour.closed} trades).`
              : "No entry hour has at least three closed trades yet."}
          </section>
        </>
      )}

      <div className="grid gap-4 lg:grid-cols-3">
        <section className="max-h-[560px] overflow-y-auto rounded-xl border border-slate-800 bg-[#111723] p-4">
          <h2 className="mb-3 text-sm font-semibold text-slate-200">Sessions</h2>
          {sessions.length === 0 && !loading && (
            <p className="py-6 text-center text-xs text-slate-500">No engine sessions have been published.</p>
          )}
          {sessions.map((session) => (
            <button
              key={session.session_id}
              type="button"
              onClick={() => setSelected(session.session_id)}
              className={`mb-2 w-full rounded-lg px-3 py-2 text-left transition-colors ${
                selected === session.session_id
                  ? "bg-emerald-500/10 text-emerald-300"
                  : "text-slate-400 hover:bg-slate-800/60"
              }`}
            >
              <div className="truncate font-mono text-xs">{session.session_id}</div>
              <div className="mt-1 flex justify-between gap-2 text-[11px]">
                <span>{session.closed} closed · {session.open} open</span>
                <span className={session.pnl >= 0 ? "text-emerald-400" : "text-rose-400"}>{money(session.pnl)}</span>
              </div>
            </button>
          ))}
        </section>

        <section className="min-w-0 space-y-4 lg:col-span-2">
          {details ? (
            <>
              <div>
                <h2 className="font-mono text-sm text-slate-200">{details.session_id}</h2>
                <p className="mt-1 text-xs text-slate-500">
                  Session-level statistics use only this run. Global comparisons above include all readable sessions.
                </p>
              </div>
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                <Metric label="Closed" value={String(details.analytics.summary.closed)} />
                <Metric label="Open" value={String(details.analytics.summary.open)} />
                <Metric label="Win rate" value={details.analytics.summary.win_rate == null ? "N/A" : `${details.analytics.summary.win_rate.toFixed(1)}%`} />
                <Metric label="Realized PnL" value={money(details.analytics.summary.pnl)} tone={details.analytics.summary.pnl >= 0 ? "positive" : "negative"} />
              </div>
              {sessionEquity.length > 1 && (
                <section className="rounded-xl border border-slate-800 bg-[#111723] p-4">
                  <h3 className="text-sm font-semibold text-slate-200">Session equity snapshots</h3>
                  <p className="mt-1 text-[11px] text-slate-500">Recorded MT5 account equity and balance for this engine session.</p>
                  <div className="mt-3 h-[220px]">
                    <ResponsiveContainer width="100%" height="100%">
                      <LineChart data={sessionEquity}>
                        <CartesianGrid stroke="#1e293b" strokeDasharray="3 3" />
                        <XAxis
                          dataKey="timestamp"
                          tickFormatter={(value: string) => new Date(value).toLocaleTimeString("en-US", { hour: "2-digit", minute: "2-digit", timeZone: "UTC" })}
                          tick={{ fill: "#64748b", fontSize: 10 }}
                          axisLine={false}
                          tickLine={false}
                          minTickGap={30}
                        />
                        <YAxis
                          tickFormatter={(value: number) => money(value)}
                          tick={{ fill: "#64748b", fontSize: 10 }}
                          axisLine={false}
                          tickLine={false}
                          width={75}
                        />
                        <Tooltip
                          labelFormatter={(value) => new Date(String(value)).toLocaleString("en-US", { timeZone: "UTC" })}
                          formatter={(value: number, name: string) => [money(value), name === "balance" ? "Balance" : "Equity"]}
                          contentStyle={{ background: "#0b0f17", border: "1px solid #334155", borderRadius: 8, fontSize: 11 }}
                        />
                        <Line type="monotone" dataKey="equity" stroke="#10b981" strokeWidth={2} dot={false} isAnimationActive={false} />
                        <Line type="monotone" dataKey="balance" stroke="#64748b" strokeWidth={1.5} dot={false} isAnimationActive={false} />
                      </LineChart>
                    </ResponsiveContainer>
                  </div>
                </section>
              )}
              <div className="overflow-x-auto rounded-xl border border-slate-800 bg-[#111723] p-4">
                <h3 className="mb-3 text-sm font-semibold text-slate-200">Trade history</h3>
                <table className="w-full min-w-[720px] text-xs">
                  <thead>
                    <tr className="border-b border-slate-800 text-left text-slate-500">
                      <th className="py-2">Strategy / regime</th>
                      <th>Symbol</th>
                      <th>Side</th>
                      <th className="text-right">Entry</th>
                      <th className="text-right">Exit</th>
                      <th className="text-right">PnL</th>
                      <th>Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {details.trades.map((trade, index) => (
                      <tr key={trade.ticket ?? index} className="border-b border-slate-800/60 text-slate-300">
                        <td className="max-w-[200px] truncate py-2">
                          {trade.strategy || "Unclassified"}
                          <span className="ml-1 text-slate-500">{trade.regime || ""}</span>
                        </td>
                        <td>{trade.symbol || "—"}</td>
                        <td className={trade.action === "BUY" ? "text-emerald-400" : "text-rose-400"}>{trade.action || "—"}</td>
                        <td className="text-right">{trade.entry_price == null ? "—" : trade.entry_price.toFixed(5)}</td>
                        <td className="text-right">{trade.exit_price == null ? "—" : trade.exit_price.toFixed(5)}</td>
                        <td className={`text-right ${trade.pnl == null ? "text-slate-500" : trade.pnl >= 0 ? "text-emerald-400" : "text-rose-400"}`}>{money(trade.pnl)}</td>
                        <td className="text-slate-500">{trade.status || "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          ) : (
            <div className="flex min-h-40 items-center justify-center rounded-xl border border-slate-800 bg-[#111723] text-sm text-slate-500">
              {selected ? "Loading selected session…" : "Select a session to inspect its trades."}
            </div>
          )}
        </section>
      </div>

      {analytics && (
        <div className="grid gap-4 xl:grid-cols-2">
          <BreakdownChart title="Best sessions" description="Top realized PnL by engine run." rows={analytics.best_sessions} />
          <BreakdownChart title="Worst sessions" description="Lowest realized PnL by engine run." rows={analytics.worst_sessions} />
          <BreakdownChart title="Best strategies" description="Top realized PnL; interpret together with sample size." rows={analytics.best_strategies} />
          <BreakdownChart title="Worst strategies" description="Lowest realized PnL among strategies with recorded closes." rows={analytics.worst_strategies} />
        </div>
      )}

      <p className="text-[11px] leading-relaxed text-slate-500">
        Trade PnL and grouping reflect the records written by the live engine. Entry-hour labels use UTC.
        Profit factor is unavailable when there are gains but no recorded losing trades; missing strategy or regime labels are grouped as Unclassified.
      </p>
    </div>
  );
}
