"use client";

import { useEffect, useRef, useState } from "react";
import { decodeToken, getToken } from "@/lib/auth";
import type { DesktopClientAnalytics } from "@/types/genx-desktop";

export type LiveTrade = {
  ticket: number;
  session_id: string;
  strategy: string;
  symbol: string;
  action: string;
  entry_price: number | null;
  exit_price: number | null;
  lot: number | null;
  sl: number | null;
  tp: number | null;
  pnl: number | null;
  status: "open" | "closed";
  entry_time: string | null;
  exit_time: string | null;
  regime?: string;
};

export type LiveEquity = {
  session_id: string;
  bridge_id?: string;
  equity: number;
  balance: number;
  open_positions: number;
  cycle: number;
  timestamp: string;
  /** Supplied by the backend as the account's first deposit or opening balance. */
  initial_capital?: number | null;
};

export type CapitalFlow = {
  timestamp: string;
  /** Signed amount: deposits are positive and withdrawals are negative. */
  amount: number;
};

export type ClientAccountSnapshot = {
  bridgeId: string;
  initialCapital: number | null;
  currency: string | null;
  equityPoints: LiveEquity[];
  positions: LiveTrade[];
  equity: number | null;
  balance: number | null;
  openPositions: number;
  updatedAt: string;
};

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function finiteOrNull(value: unknown): number | null {
  const parsed = Number(value);
  return value !== null && value !== undefined && Number.isFinite(parsed) ? parsed : null;
}

function mapMasterTrade(value: unknown): LiveTrade | null {
  if (!value || typeof value !== "object") return null;
  const row = value as Record<string, unknown>;
  const ticket = finiteOrNull(row.ticket);
  if (ticket === null || ticket <= 0) return null;

  const event = row.event === "close" ? "close" : row.event === "open" ? "open" : null;
  const status = row.status === "closed" || event === "close" ? "closed" : "open";
  const timestamp = typeof row.timestamp === "string" ? row.timestamp : null;

  return {
    ticket,
    session_id: String(row.session_id ?? row.session ?? "master"),
    strategy: String(row.strategy ?? ""),
    symbol: String(row.symbol ?? ""),
    action: String(row.action ?? "").toUpperCase(),
    entry_price: finiteOrNull(row.entry_price),
    exit_price: finiteOrNull(row.exit_price),
    lot: finiteOrNull(row.lot),
    sl: finiteOrNull(row.sl),
    tp: finiteOrNull(row.tp),
    pnl: finiteOrNull(row.pnl),
    status,
    entry_time:
      (typeof row.entry_time === "string" ? row.entry_time : null) ??
      (event === "open" ? timestamp : null),
    exit_time:
      (typeof row.exit_time === "string" ? row.exit_time : null) ??
      (status === "closed" ? timestamp : null),
    regime: typeof row.regime === "string" ? row.regime : undefined,
  };
}

function mergeTrades(
  current: LiveTrade[],
  incoming: LiveTrade[],
  limit: number
): LiveTrade[] {
  const byTicket = new Map(current.map((trade) => [trade.ticket, trade]));
  for (const trade of incoming) {
    const previous = byTicket.get(trade.ticket);
    if (!previous) {
      byTicket.set(trade.ticket, trade);
      continue;
    }

    byTicket.set(trade.ticket, {
      ...previous,
      ...trade,
      strategy: trade.strategy || previous.strategy,
      symbol: trade.symbol || previous.symbol,
      action: trade.action || previous.action,
      entry_price: trade.entry_price ?? previous.entry_price,
      exit_price: trade.exit_price ?? previous.exit_price,
      lot: trade.lot ?? previous.lot,
      sl: trade.sl ?? previous.sl,
      tp: trade.tp ?? previous.tp,
      pnl: trade.pnl ?? previous.pnl,
      entry_time: previous.entry_time ?? trade.entry_time,
      exit_time: trade.exit_time ?? previous.exit_time,
      status:
        previous.status === "closed" || trade.status === "closed" ? "closed" : "open",
    });
  }

  return [...byTicket.values()]
    .sort((left, right) => {
      const leftTime = Date.parse(left.exit_time ?? left.entry_time ?? "");
      const rightTime = Date.parse(right.exit_time ?? right.entry_time ?? "");
      return (Number.isFinite(rightTime) ? rightTime : 0) -
        (Number.isFinite(leftTime) ? leftTime : 0);
    })
    .slice(0, limit);
}

// The websocket API must provide initial_capital and forward capital_flow events with timestamp and signed amount.
export function useLiveTrades(maxTrades = 200, maxEquityPoints = 300, enabled = true) {
  const [trades, setTrades] = useState<LiveTrade[]>([]);
  const [equityPoints, setEquityPoints] = useState<LiveEquity[]>([]);
  const [initialCapital, setInitialCapital] = useState<number | null>(null);
  const [currency, setCurrency] = useState<string | null>(null);
  const [capitalFlows, setCapitalFlows] = useState<CapitalFlow[]>([]);
  const [clientAccounts, setClientAccounts] = useState<ClientAccountSnapshot[]>([]);
  const [clientAnalytics, setClientAnalytics] =
    useState<DesktopClientAnalytics | null>(null);
  const [connected, setConnected] = useState(false);
  const [connectionError, setConnectionError] = useState<string | null>(null);
  const socketRef = useRef<WebSocket | null>(null);
  const pendingEquityRef = useRef<LiveEquity[]>([]);

  useEffect(() => {
    if (typeof window === "undefined" || !enabled) return;

    const API_BASE =
      process.env.NEXT_PUBLIC_API_BASE_URL ||
      process.env.NEXT_PUBLIC_API_BASE ||
      window.location.origin;
    const token = getToken();
    const tokenSubject = token ? decodeToken(token)?.sub : null;
    const analyticsOwner =
      typeof tokenSubject === "string" ? tokenSubject.trim().toLowerCase() : null;
    const wsUrl = new URL(
      `${API_BASE.replace(/\/$/, "").replace(/^http/, "ws")}/ws/live`,
      window.location.origin
    );
    if (token) {
      wsUrl.searchParams.set("token", token);
    }

    let reconnectTimer: any;
    let equityFlushTimer: ReturnType<typeof setTimeout> | undefined;
    let shouldReconnect = true;
    const unsubscribeDesktopStatus = window.genxDesktop?.onBridgeStatus((event) => {
      if (
        event.event === "client_analytics" &&
        event.analytics &&
        event.analyticsOwner?.toLowerCase() === analyticsOwner
      ) {
        setClientAnalytics((previous) =>
          !previous ||
          Date.parse(event.analytics!.updated_at) >= Date.parse(previous.updated_at)
            ? event.analytics!
            : previous
        );
      }
    });

    async function loadClientAnalytics() {
      if (window.genxDesktop && analyticsOwner) {
        try {
          const local = await window.genxDesktop.getBridgeAnalytics(analyticsOwner);
          if (local) {
            setClientAnalytics((previous) =>
              !previous || Date.parse(local.updated_at) >= Date.parse(previous.updated_at)
                ? local
                : previous
            );
          }
        } catch (error) {
          console.warn("[client analytics] local history load failed:", error);
        }
      }
      if (!token) return;
      try {
        const response = await fetch(`${window.location.origin}/api/bridge/analytics`, {
          cache: "no-store",
          headers: { Authorization: `Bearer ${token}` },
        });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const payload = await response.json();
        if (
          payload?.available === true &&
          payload.source === "mt5_history_deals" &&
          Array.isArray(payload.equity_points) &&
          payload.metrics &&
          typeof payload.metrics === "object"
        ) {
          const analytics = payload as DesktopClientAnalytics;
          setClientAnalytics((previous) =>
            !previous ||
            Date.parse(analytics.updated_at) >= Date.parse(previous.updated_at)
              ? analytics
              : previous
          );
        }
      } catch (error) {
        console.warn("[client analytics] private history load failed:", error);
      }
    }

    void loadClientAnalytics();

    async function loadMasterTrades() {
      try {
        const response = await fetch(
          `${window.location.origin}/api/master/trades?limit=${maxTrades}`,
          { cache: "no-store" }
        );
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const payload = await response.json();
        if (!Array.isArray(payload.trades)) {
          throw new Error("Master trades response has no trades array");
        }
        const loaded = payload.trades
          .map(mapMasterTrade)
          .filter((trade: LiveTrade | null): trade is LiveTrade => trade !== null);
        setTrades((previous) => mergeTrades(previous, loaded, maxTrades));
      } catch (error) {
        console.warn("[trades] history load failed:", error);
      }
    }

    function addTrade(value: unknown) {
      const trade = mapMasterTrade(value);
      if (trade) {
        setTrades((previous) => mergeTrades(previous, [trade], maxTrades));
      }
    }

    function flushEquityPoints() {
      equityFlushTimer = undefined;
      const pending = pendingEquityRef.current;
      pendingEquityRef.current = [];
      if (pending.length === 0) return;

      setEquityPoints((previous) => [...previous, ...pending].slice(-maxEquityPoints));
    }

    function connect() {
      const ws = new WebSocket(wsUrl.toString());
      socketRef.current = ws;

      ws.onopen = () => {
        console.log("[ws] connected");
        setConnectionError(null);
        setConnected(true);
        void loadMasterTrades();
      };

      ws.onmessage = (event) => {
        try {
          const msg = JSON.parse(event.data);

          if (msg.type === "client_equity" && token) {
            const data =
              msg.data && typeof msg.data === "object"
                ? (msg.data as Record<string, unknown>)
                : {};
            const capital = data.initial_capital ?? data.initialCapital;
            const accountCurrency = data.currency ?? data.account_currency;
            const bridgeId = String(msg.bridge_id ?? data.bridge_id ?? "");
            if (!bridgeId) return;
            const timestamp =
              typeof msg.timestamp === "string"
                ? msg.timestamp
                : typeof data.updated_at === "string"
                  ? data.updated_at
                  : new Date().toISOString();
            const positions = Array.isArray(data.positions)
              ? data.positions.filter(
                  (position): position is Record<string, unknown> =>
                    Boolean(position) && typeof position === "object"
                )
              : [];
            const mappedPositions: LiveTrade[] = positions
              .slice(0, maxTrades)
              .map((position) => ({
                ticket: Number(position.ticket) || 0,
                session_id: bridgeId,
                strategy: "Client MT5",
                symbol: String(position.symbol ?? ""),
                action: String(position.action ?? ""),
                entry_price: null,
                exit_price: null,
                lot:
                  typeof position.volume === "number"
                    ? position.volume
                    : typeof position.lot === "number"
                      ? position.lot
                      : null,
                sl: null,
                tp: null,
                pnl:
                  typeof position.pnl === "number" && Number.isFinite(position.pnl)
                    ? position.pnl
                    : null,
                status: "open",
                entry_time: timestamp,
                exit_time: null,
              }));

            const equity = data.equity;
            const balance = data.balance;
            const validEquity = isFiniteNumber(equity) && isFiniteNumber(balance);
            const point: LiveEquity | null = validEquity
              ? {
                  session_id: bridgeId,
                  bridge_id: bridgeId,
                  equity,
                  balance,
                  open_positions: isFiniteNumber(data.open_positions)
                    ? data.open_positions
                    : positions.length,
                  cycle: isFiniteNumber(data.cycle) ? data.cycle : 0,
                  timestamp,
                  initial_capital: isFiniteNumber(capital) ? capital : undefined,
                }
              : null;
            setClientAccounts((previous) => {
              const existing = previous.find((account) => account.bridgeId === bridgeId);
              const nextAccount: ClientAccountSnapshot = {
                bridgeId,
                initialCapital:
                  typeof capital === "number" && Number.isFinite(capital) && capital > 0
                    ? capital
                    : existing?.initialCapital ?? null,
                currency:
                  typeof accountCurrency === "string" && accountCurrency.length > 0
                    ? accountCurrency
                    : existing?.currency ?? null,
                equityPoints: point
                  ? [...(existing?.equityPoints ?? []), point].slice(-maxEquityPoints)
                  : existing?.equityPoints ?? [],
                positions: mappedPositions,
                equity: validEquity ? equity : existing?.equity ?? null,
                balance: validEquity ? balance : existing?.balance ?? null,
                openPositions: isFiniteNumber(data.open_positions)
                  ? data.open_positions
                  : mappedPositions.length,
                updatedAt: timestamp,
              };

              return existing
                ? previous.map((account) =>
                    account.bridgeId === bridgeId ? nextAccount : account
                  )
                : [...previous, nextAccount];
            });
          } else if (msg.type === "master_trade") {
            addTrade(msg.data);
          } else if (msg.type === "trade_open") {
            const d = msg.data;
            addTrade({
              ticket: d.ticket,
              session_id: msg.session_id,
              strategy: d.strategy || "",
              symbol: d.symbol || "",
              action: d.action || "",
              entry_price: d.entry_price ?? null,
              exit_price: null,
              lot: d.lot ?? 0,
              sl: d.sl ?? null,
              tp: d.tp ?? null,
              pnl: null,
              status: "open",
              entry_time: msg.timestamp ?? null,
              exit_time: null,
              regime: d.regime,
            });
          } else if (msg.type === "trade_close") {
            const d = msg.data;
            addTrade({
              ...d,
              session_id: msg.session_id,
              event: "close",
              exit_time: msg.timestamp ?? null,
            });
          } else if (msg.type === "equity") {
            const d = msg.data;
            // The websocket API must include initial_capital here for a valid Overview baseline.
            const capital = d.initial_capital ?? d.initialCapital;
            const accountCurrency = d.account_currency ?? d.currency;
            if (typeof capital === "number" && Number.isFinite(capital)) {
              setInitialCapital(capital);
            }
            if (typeof accountCurrency === "string" && accountCurrency.length > 0) {
              setCurrency(accountCurrency);
            }
            const point: LiveEquity = {
              session_id: msg.session_id,
              equity: d.equity ?? 0,
              balance: d.balance ?? 0,
              open_positions: d.open_positions ?? 0,
              cycle: d.cycle ?? 0,
              timestamp: msg.timestamp ?? new Date().toISOString(),
              initial_capital:
                typeof capital === "number" && Number.isFinite(capital)
                  ? capital
                  : undefined,
            };
            pendingEquityRef.current.push(point);
            if (equityFlushTimer === undefined) {
              equityFlushTimer = setTimeout(flushEquityPoints, 250);
            }
          } else if (msg.type === "capital_flow") {
            // The backend watcher must forward capital_flow events with timestamp and signed amount.
            const flow = msg.data;
            const amount = Number(flow?.amount);
            const timestamp = msg.timestamp ?? flow?.timestamp;
            if (Number.isFinite(amount) && typeof timestamp === "string") {
              setCapitalFlows((previous) =>
                [...previous, { timestamp, amount }].slice(-maxEquityPoints)
              );
            }
          }
        } catch (e) {
          console.warn("[ws] parse error:", e);
        }
      };

      ws.onerror = () => console.warn("[ws] error");
      ws.onclose = (event) => {
        console.log("[ws] closed");
        setConnected(false);
        if (token && event.code === 1008) {
          shouldReconnect = false;
          setConnectionError("The live account feed rejected your session. Sign in again.");
          return;
        }
        if (shouldReconnect) {
          reconnectTimer = setTimeout(connect, 3000);
        }
      };
    }

    connect();

    return () => {
      shouldReconnect = false;
      clearTimeout(reconnectTimer);
      if (equityFlushTimer !== undefined) clearTimeout(equityFlushTimer);
      pendingEquityRef.current = [];
      unsubscribeDesktopStatus?.();
      socketRef.current?.close();
    };
  }, [maxTrades, maxEquityPoints, enabled]);

  return {
    trades,
    equityPoints,
    initialCapital,
    currency,
    capitalFlows,
    connected,
    connectionError,
    clientAccounts,
    clientAnalytics,
  };
}