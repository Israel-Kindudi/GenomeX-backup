"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { isAdmin } from "@/lib/auth";

type NewsletterPreferences = {
  opted_in: boolean;
  consented_at: string | null;
};

type TradeReport = {
  report_date: string;
  currency: string;
  closed_count: number;
  winner_count: number;
  loser_count: number;
  breakeven_count: number;
  net_pnl: number;
  win_rate_pct: number | null;
  profitable_trades: {
    strategy: string;
    symbol: string;
    action: string;
    pnl: number;
  }[];
};

type DailyPreview = {
  report: TradeReport;
  eligible_recipients: number;
  send_enabled: boolean;
};

export default function NewsletterSettingsPage() {
  const [preferences, setPreferences] = useState<NewsletterPreferences | null>(null);
  const [preview, setPreview] = useState<DailyPreview | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const admin = isAdmin();

  async function loadPreferences() {
    try {
      const { data } = await api.get<NewsletterPreferences>("/api/newsletter/preferences");
      setPreferences(data);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not load email preferences.");
    }
  }

  async function loadPreview() {
    setBusy(true);
    setError("");
    try {
      const { data } = await api.get<DailyPreview>("/api/newsletter/operator/daily-preview");
      setPreview(data);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not load the daily report preview.");
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    void loadPreferences();
    if (admin) void loadPreview();
  }, [admin]);

  async function updateSubscription(optedIn: boolean) {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const { data } = await api.put<NewsletterPreferences>(
        "/api/newsletter/preferences",
        { opted_in: optedIn },
      );
      setPreferences(data);
      setMessage(optedIn
        ? "You are subscribed. Daily emails begin after email verification and system activation."
        : "You are unsubscribed. No further newsletter emails will be queued.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not update email preferences.");
    } finally {
      setBusy(false);
    }
  }

  async function queueExistingWelcome() {
    if (!window.confirm("Queue one welcome email for each verified, opted-in user? Unsubscribed and non-consenting users will be excluded.")) {
      return;
    }
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const { data } = await api.post<{
        queued: number;
        eligible_recipients: number;
        send_enabled: boolean;
      }>("/api/newsletter/operator/welcome-existing");
      setMessage(
        `${data.queued} welcome email(s) queued for consented recipients. ` +
        (data.send_enabled ? "The sender is enabled." : "Sending is disabled until NEWSLETTER_ENABLED=true."),
      );
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not queue the welcome campaign.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="mx-auto w-full max-w-5xl space-y-6 p-5">
      <header>
        <h1 className="text-2xl font-semibold text-slate-100">Email preferences</h1>
        <p className="mt-2 text-sm text-slate-400">
          Manage optional GenX updates and daily historical master-trade summaries.
          Emails include an unsubscribe link.
        </p>
      </header>

      <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
        <h2 className="font-medium text-slate-100">GenX newsletter</h2>
        {preferences === null ? (
          <p className="mt-3 text-sm text-slate-400">Loading preference…</p>
        ) : (
          <>
            <label className="mt-4 flex cursor-pointer items-start gap-3 text-sm text-slate-300">
              <input
                type="checkbox"
                checked={preferences.opted_in}
                disabled={busy}
                onChange={(event) => void updateSubscription(event.target.checked)}
                className="mt-1 h-4 w-4 accent-emerald-500"
              />
              <span>
                Send me GenX product updates and daily historical master-trade
                performance summaries. Optional; unsubscribe at any time.
              </span>
            </label>
            <p className="mt-3 text-xs text-slate-500">
              Reports highlight profitable closed trades and include all-closed-trade
              counts and net recorded P&amp;L for the same UTC day. Historical results
              do not guarantee future performance.
            </p>
          </>
        )}
        {message && <p role="status" className="mt-3 text-sm text-emerald-300">{message}</p>}
        {error && <p role="alert" className="mt-3 text-sm text-rose-300">{error}</p>}
      </section>

      {admin && (
        <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="font-medium text-slate-100">Newsletter operator preview</h2>
              <p className="mt-1 text-xs text-slate-400">
                Data source: public master/operator closed-trade history only. No client-account trades are included.
              </p>
            </div>
            <button
              type="button"
              disabled={busy}
              onClick={() => void loadPreview()}
              className="rounded-lg border border-slate-700 px-3 py-2 text-xs text-slate-200 disabled:opacity-50"
            >
              Refresh preview
            </button>
          </div>
          {preview && (
            <div className="mt-4 space-y-3 text-sm text-slate-300">
              <p>
                {preview.report.report_date} UTC · {preview.eligible_recipients} eligible
                opted-in recipient(s) · sending {preview.send_enabled ? "enabled" : "disabled"}
              </p>
              <p>
                Closed {preview.report.closed_count} · wins {preview.report.winner_count} ·
                losses {preview.report.loser_count} · breakeven {preview.report.breakeven_count} ·
                net {preview.report.net_pnl} {preview.report.currency} ·
                win rate {preview.report.win_rate_pct === null
                  ? "N/A"
                  : `${preview.report.win_rate_pct}%`}
              </p>
              <p className="text-xs text-slate-500">
                {preview.report.winner_count === 0
                  ? "No profitable closes: the configured daily policy skips sending."
                  : `${preview.report.profitable_trades.length} recent profitable close(s) will be highlighted.`}
              </p>
            </div>
          )}
          <button
            type="button"
            disabled={busy}
            onClick={() => void queueExistingWelcome()}
            className="mt-4 rounded-lg bg-emerald-700 px-3 py-2 text-xs font-medium text-white disabled:opacity-50"
          >
            Queue welcome for existing opted-in users
          </button>
          <p className="mt-2 text-xs text-slate-500">
            This does not send immediately. Non-consenting, unverified, inactive, or unsubscribed users are excluded.
          </p>
        </section>
      )}
    </main>
  );
}
