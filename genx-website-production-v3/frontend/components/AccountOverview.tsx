"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { api } from "@/lib/api";
import type { DesktopBridgeOverview } from "@/types/genx-desktop";
import BridgeControls from "@/components/BridgeControls";

type UserProfile = {
  email: string;
  full_name: string | null;
  role: string;
  email_verified: boolean;
};

type AccountBridgeAccount = Omit<
  NonNullable<DesktopBridgeOverview["account"]>,
  | "currency"
  | "balance"
  | "equity"
  | "marginFree"
  | "marginLevel"
  | "openPositions"
  | "tradeAllowed"
  | "isDemo"
> & {
  currency: string | null;
  balance: number | null;
  equity: number | null;
  marginFree: number | null;
  marginLevel: number | null;
  openPositions: number | null;
  tradeAllowed: boolean | null;
  isDemo: boolean | null;
};

type AccountBridgeOverview = Omit<DesktopBridgeOverview, "autoTrading" | "account"> & {
  autoTrading: boolean | null;
  account: AccountBridgeAccount | null;
};

const INITIAL_BRIDGE_STATE: AccountBridgeOverview = {
  available: false,
  connected: false,
  authenticated: false,
  configured: false,
  autoTrading: null,
  autoTradingBlocked: null,
  account: null,
  risk: {
    riskPerTradeCapPct: 0.25,
    maxOpenPositions: 3,
    dailyLossStopPct: 1,
    symbolPolicy: "Authenticated bridge allowlist",
  },
};

function formatCurrency(value: number, currency: string) {
  return new Intl.NumberFormat(undefined, {
    style: "currency",
    currency,
    maximumFractionDigits: 2,
  }).format(value);
}

function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : "An unexpected error occurred.";
}

export default function AccountOverview() {
  const [user, setUser] = useState<UserProfile | null>(null);
  const [userStatus, setUserStatus] = useState<"loading" | "ready" | "error">("loading");
  const [bridge, setBridge] = useState<AccountBridgeOverview>(INITIAL_BRIDGE_STATE);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const refreshBridge = useCallback(async () => {
    try {
      if (window.genxDesktop) {
        setBridge(await window.genxDesktop.getBridgeOverview());
      } else {
        const { data } = await api.get<AccountBridgeOverview>("/api/bridge/status");
        setBridge(data);
      }
      setError("");
    } catch (reason) {
      setError(errorMessage(reason));
    }
  }, []);

  useEffect(() => {
    let active = true;

    api.get<UserProfile>("/api/auth/me")
      .then(({ data }) => {
        if (!active) return;
        setUser(data);
        setUserStatus("ready");
      })
      .catch(() => {
        if (!active) return;
        setUserStatus("error");
      });

    void refreshBridge();
    const unsubscribe = window.genxDesktop?.onBridgeOverview((overview) => {
      if (active) setBridge(overview);
    });
    const timer = window.genxDesktop
      ? null
      : window.setInterval(() => void refreshBridge(), 5000);

    return () => {
      active = false;
      unsubscribe?.();
      if (timer !== null) window.clearInterval(timer);
    };
  }, [refreshBridge]);

  async function toggleAutomaticTrading() {
    if (!window.genxDesktop || !bridge.available) return;

    const enabled = bridge.autoTrading !== true;
    setBusy(true);
    setError("");
    try {
      setBridge(await window.genxDesktop.setAutoTrading(enabled));
    } catch (reason) {
      setError(errorMessage(reason));
      await refreshBridge();
    } finally {
      setBusy(false);
    }
  }

  const account = bridge.account;
  const isDesktop = typeof window !== "undefined" && Boolean(window.genxDesktop);
  const canEnable =
    bridge.available &&
    bridge.connected &&
    bridge.authenticated &&
    bridge.configured &&
    !bridge.autoTradingBlocked &&
    Boolean(
      account?.connected &&
      account.tradeAllowed &&
      account.isDemo === true
    );

  return (
    <section className="mb-6 rounded-2xl border border-slate-700 bg-[#111625] p-5">
      <div className="flex flex-wrap items-start justify-between gap-5">
        <div>
          <p className="text-xs uppercase tracking-[0.16em] text-slate-400">
            Signed-in account
          </p>
          <div className="flex flex-wrap items-center gap-3">
            <h2 className="mt-1 text-xl font-semibold text-slate-100">
              {userStatus === "loading"
                ? "Loading account…"
                : userStatus === "error"
                  ? "Account unavailable"
                  : user?.full_name || user?.email}
            </h2>
            {userStatus === "ready" && isDesktop && user?.role === "admin" && (
              <Link
                href="/dashboard/bridge-operations"
                className="rounded-lg border border-slate-600 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800"
              >
                Bridge operations
              </Link>
            )}
          </div>
          {userStatus === "ready" && user?.full_name && (
            <p className="text-sm text-slate-400">{user.email}</p>
          )}
          {userStatus === "ready" && user?.role && (
            <p className="mt-1 text-xs capitalize text-slate-500">{user.role}</p>
          )}
          {userStatus === "error" && (
            <p className="mt-2 text-sm text-rose-300">
              Could not load the signed-in user. Your session may have expired.
            </p>
          )}
        </div>

        <div className="w-full max-w-sm rounded-xl border border-slate-700 bg-slate-900/70 p-4">
          <div className="flex items-center justify-between gap-3">
            <div>
              <p className="text-xs uppercase tracking-wider text-slate-400">
                Automatic trading
              </p>
              <p className={`mt-1 font-semibold ${
                bridge.autoTrading === true
                  ? "text-emerald-300"
                  : bridge.autoTrading === false
                    ? "text-slate-300"
                    : "text-amber-300"
              }`}>
                {bridge.autoTrading === null
                  ? "UNKNOWN"
                  : bridge.autoTrading ? "ON" : "OFF"}
              </p>
            </div>
            <button
              type="button"
              role="switch"
              aria-label="Automatic trading"
              aria-checked={bridge.autoTrading === true}
              disabled={busy || !isDesktop || (bridge.autoTrading !== true && !canEnable)}
              onClick={() => void toggleAutomaticTrading()}
              className={`relative h-8 w-14 rounded-full transition-colors disabled:cursor-not-allowed disabled:opacity-40 ${
                bridge.autoTrading === true ? "bg-emerald-500" : "bg-slate-600"
              }`}
            >
              <span
                className={`absolute top-1 h-6 w-6 rounded-full bg-white transition-transform ${
                  bridge.autoTrading === true ? "translate-x-7" : "translate-x-1"
                }`}
              />
            </button>
          </div>
          <p className="mt-3 text-xs leading-5 text-slate-400">
            Connecting does not enable automation. Use this switch when ready;
            turning it off stops new entries while mirrored-position close and
            stop-loss updates continue.
          </p>
          {!bridge.available && isDesktop && (
            <p className="mt-2 text-xs text-amber-300">
              Open this overview in GenX Desktop to pair the local MT5 account.
            </p>
          )}
          {!isDesktop && bridge.connected && bridge.autoTrading === null && (
            <p className="mt-2 text-xs text-amber-300">
              The bridge is connected, but this client has not reported its automatic-trading state yet. Update GenX Desktop to see it here.
            </p>
          )}
          {!isDesktop && bridge.connected && (
            <p className="mt-2 text-xs text-slate-400">
              This status is read-only on the website. Use GenX Desktop to change automatic trading.
            </p>
          )}
          {!isDesktop && bridge.available && !bridge.connected && (
            <p className="mt-2 text-xs text-amber-300">
              No active desktop bridge session. Connect MT5 from GenX Desktop.
            </p>
          )}
          {isDesktop && bridge.connected && bridge.authenticated && !bridge.configured && (
            <p className="mt-2 text-xs text-amber-300">
              Waiting for bridge risk limits and symbol permissions.
            </p>
          )}
          {account?.isDemo === false && (
            <p className="mt-2 text-xs text-amber-300">
              Live-account trading is disabled. Use a demo MT5 account for bridge execution.
            </p>
          )}
          {userStatus === "ready" && !user?.email_verified && (
            <p className="mt-2 text-xs text-amber-300">
              Verify your GenX email before an operator can issue a bridge license.
            </p>
          )}
        </div>
      </div>

      <div className="mt-5">
        <div className="mb-3 flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-semibold text-slate-200">Connected MT5 account</h3>
          {account && account.isDemo !== null && (
            <span className={`rounded-full px-2 py-0.5 text-xs ${
              account.isDemo
                ? "bg-sky-500/10 text-sky-300"
                : "bg-amber-500/10 text-amber-300"
            }`}>
              {account.isDemo ? "Demo" : "Live"}
            </span>
          )}
          <span className="text-xs text-slate-500">
            {account?.connected ? "Terminal connected" : "Not connected"}
          </span>
        </div>

        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <Metric label="MT5 login" value={account ? String(account.login) : "—"} />
          <Metric label="Broker server" value={account?.server || "—"} />
          <Metric
            label="MT5 free margin"
            value={account && account.marginFree !== null && account.currency
              ? formatCurrency(account.marginFree, account.currency)
              : "—"}
          />
          <Metric
            label="MT5 positions"
            value={account && account.openPositions !== null
              ? String(account.openPositions)
              : "—"}
          />
          <Metric
            label="Trade permission"
            value={!account || account.tradeAllowed === null
              ? "—"
              : account.tradeAllowed ? "Allowed" : "Disabled"}
          />
        </div>

        <div className="mt-4 flex flex-wrap gap-x-5 gap-y-1 text-xs text-slate-400">
          <span>Risk cap: {bridge.risk.riskPerTradeCapPct}% per trade</span>
          <span>Maximum positions: {bridge.risk.maxOpenPositions}</span>
          <span>
            Daily loss stop: {bridge.risk.dailyLossStopPct > 0
              ? `${bridge.risk.dailyLossStopPct}%`
              : "Off (device override)"}
          </span>
          <span>Symbols: {bridge.risk.symbolPolicy}</span>
        </div>
        {bridge.autoTradingBlocked && (
          <p className="mt-2 text-sm text-amber-300">
            New entries paused: {bridge.autoTradingBlocked}
          </p>
        )}
        {error && <p className="mt-2 text-sm text-rose-300">{error}</p>}
      </div>
      <BridgeControls />
    </section>
  );
}

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-lg bg-slate-900/60 px-3 py-2">
      <p className="text-xs text-slate-500">{label}</p>
      <p className="mt-1 truncate text-sm font-medium text-slate-200">{value}</p>
    </div>
  );
}
