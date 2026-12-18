"use client";

import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { DesktopBridgeOverview } from "@/types/genx-desktop";

type UserProfile = {
  email: string;
  full_name: string | null;
  role: string;
};

const EMPTY_DESKTOP: DesktopBridgeOverview = {
  available: false,
  connected: false,
  authenticated: false,
  configured: false,
  autoTrading: false,
  autoTradingBlocked: null,
  account: null,
  risk: {
    riskPerTradeCapPct: 0.25,
    maxOpenPositions: 3,
    dailyLossStopPct: 1,
    symbolPolicy: "Authenticated bridge allowlist",
  },
};

function money(value: number, currency: string): string {
  return new Intl.NumberFormat(undefined, {
    style: "currency",
    currency,
    maximumFractionDigits: 2,
  }).format(value);
}

export default function AccountOverview() {
  const [user, setUser] = useState<UserProfile | null>(null);
  const [userError, setUserError] = useState("");
  const [desktop, setDesktop] = useState(EMPTY_DESKTOP);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState("");

  const refreshDesktop = useCallback(async () => {
    if (!window.genxDesktop) {
      setDesktop(EMPTY_DESKTOP);
      return;
    }

    try {
      setDesktop(await window.genxDesktop.getBridgeOverview());
    } catch (error) {
      setActionError(error instanceof Error ? error.message : "Could not read the desktop bridge status.");
    }
  }, []);

  useEffect(() => {
    let active = true;
    api.get<UserProfile>("/api/auth/me")
      .then(({ data }) => {
        if (active) setUser(data);
      })
      .catch((error: unknown) => {
        if (!active) return;
        const statusCode = (error as { response?: { status?: number } })?.response?.status;
        setUserError(statusCode === 401
          ? "Your session has expired. Sign in again to view your account."
          : "Could not load your signed-in account profile.");
      });

    void refreshDesktop();
    const unsubscribe = window.genxDesktop?.onBridgeOverview((overview) => {
      if (active) setDesktop(overview);
    });

    return () => {
      active = false;
      unsubscribe?.();
    };
  }, [refreshDesktop]);

  async function toggleAutoTrading() {
    if (!window.genxDesktop || !desktop.available) return;
    setBusy(true);
    setActionError("");
    try {
      const updated = await window.genxDesktop.setAutoTrading(!desktop.autoTrading);
      setDesktop(updated);
    } catch (error) {
      setActionError(error instanceof Error ? error.message : "Could not update automatic trading.");
      await refreshDesktop();
    } finally {
      setBusy(false);
    }
  }

  const account = desktop.account;

  return (
    <section className="mb-6 rounded-2xl border border-slate-700 bg-[#111625] p-5">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <p className="text-xs uppercase tracking-wider text-slate-400">Your account</p>
          <h2 className="mt-1 text-lg font-semibold text-slate-100">
            {user?.full_name || user?.email || "Loading signed-in user…"}
          </h2>
          {user?.full_name && <p className="text-sm text-slate-400">{user.email}</p>}
          {user?.role && <p className="mt-1 text-xs text-slate-500">Role: {user.role}</p>}
          {userError && <p className="mt-2 text-sm text-rose-300">{userError}</p>}
        </div>

        <div className="min-w-[16rem] rounded-xl border border-slate-700 bg-slate-900/70 p-4">
          <div className="flex items-center justify-between gap-3">
            <div>
              <p className="text-xs uppercase tracking-wider text-slate-400">Automatic trading</p>
              <p className={`mt-1 font-semibold ${desktop.autoTrading ? "text-emerald-300" : "text-slate-300"}`}>
                {desktop.autoTrading ? "ON" : "OFF"}
              </p>
            </div>
            <button
              type="button"
              role="switch"
              aria-checked={desktop.autoTrading}
              aria-label="Automatic trading"
              disabled={!desktop.available || !desktop.authenticated || !desktop.configured || !account?.connected || busy}
              onClick={() => void toggleAutoTrading()}
              className={`relative h-8 w-14 rounded-full transition disabled:cursor-not-allowed disabled:opacity-40 ${
                desktop.autoTrading ? "bg-emerald-500" : "bg-slate-600"
              }`}
            >
              <span className={`absolute top-1 h-6 w-6 rounded-full bg-white transition ${
                desktop.autoTrading ? "left-7" : "left-1"
              }`} />
            </button>
          </div>
          <p className="mt-3 text-xs leading-5 text-slate-400">
            {desktop.autoTrading
              ? "New entries are enabled. Bridge close and stop-loss updates remain active."
              : "New entries are disabled. Close and stop-loss updates for mirrored positions remain active."}
          </p>
          {!desktop.available && (
            <p className="mt-2 text-xs text-amber-300">Open this page in GenX Desktop to pair your local MT5 account.</p>
          )}
          {desktop.available && !desktop.configured && (
            <p className="mt-2 text-xs text-amber-300">Connect and authenticate the MT5 bridge before enabling automation.</p>
          )}
        </div>
      </div>

      <div className="mt-5 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <AccountMetric label="MT5 login" value={account ? String(account.login) : "Not connected"} />
        <AccountMetric label="Broker server" value={account?.server || "—"} />
        <AccountMetric label="Balance" value={account ? money(account.balance, account.currency) : "—"} />
        <AccountMetric label="Equity" value={account ? money(account.equity, account.currency) : "—"} />
        <AccountMetric label="Free margin" value={account ? money(account.marginFree, account.currency) : "—"} />
        <AccountMetric label="Open positions" value={account ? String(account.openPositions) : "—"} />
        <AccountMetric
          label="Terminal"
          value={!account ? "Not detected" : account.connected ? "Connected" : "Disconnected"}
        />
        <AccountMetric
          label="Trading account"
          value={!account ? "—" : account.isDemo ? "Demo" : "Live"}
          warning={Boolean(account && !account.isDemo)}
        />
      </div>

      <div className="mt-4 flex flex-wrap gap-x-5 gap-y-1 text-xs text-slate-400">
        <span>Risk cap: {desktop.risk.riskPerTradeCapPct}% per trade</span>
        <span>Max open positions: {desktop.risk.maxOpenPositions}</span>
        <span>Daily loss stop: {desktop.risk.dailyLossStopPct}%</span>
        <span>Symbols: {desktop.risk.symbolPolicy}</span>
      </div>
      {desktop.autoTradingBlocked && (
        <p className="mt-2 text-sm text-amber-300">New entries paused: {desktop.autoTradingBlocked}</p>
      )}
      {actionError && <p className="mt-2 text-sm text-rose-300">{actionError}</p>}
    </section>
  );
}

function AccountMetric({
  label,
  value,
  warning = false,
}: {
  label: string;
  value: string;
  warning?: boolean;
}) {
  return (
    <div className="rounded-lg bg-slate-900/60 px-3 py-2">
      <p className="text-xs text-slate-500">{label}</p>
      <p className={`mt-1 truncate text-sm font-medium ${warning ? "text-amber-300" : "text-slate-200"}`}>
        {value}
      </p>
    </div>
  );
}
