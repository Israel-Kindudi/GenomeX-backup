"use client";

import { useEffect, useMemo, useState } from "react";
import {
  createSnapshotAccountProvider,
  type AccountDataProvider,
  type DemoBannerComponent,
  type DemoControlsComponent,
} from "@/lib/accountDataProvider";
import { createAccountDataProvider } from "@/lib/accountDataProviderFactory";
import { useLiveTrades } from "@/lib/useLiveTrades";
import type { DesktopBridgeOverview } from "@/types/genx-desktop";
import type { LiveEquity, LiveTrade } from "@/lib/useLiveTrades";

export function useAccountDataProvider() {
  const demoEnabled =
    process.env.NODE_ENV === "development" &&
    process.env.NEXT_PUBLIC_ACCOUNT_DATA_PROVIDER !== "live";
  const live = useLiveTrades(5000, 10000, !demoEnabled);
  const [demoProvider, setDemoProvider] = useState<AccountDataProvider | null>(null);
  const [selectedClientBridgeId, setSelectedClientBridgeId] = useState<string | null>(null);
  const [DemoAccountControls, setDemoAccountControls] =
    useState<DemoControlsComponent | null>(null);
  const [DemoAccountBanner, setDemoAccountBanner] =
    useState<DemoBannerComponent | null>(null);
  const [, setProviderRevision] = useState(0);
  const [desktopAccount, setDesktopAccount] =
    useState<NonNullable<DesktopBridgeOverview["account"]> | null>(null);

  useEffect(() => {
    if (!window.genxDesktop) return;
    let active = true;
    void window.genxDesktop.getBridgeOverview()
      .then((overview) => {
        if (active) setDesktopAccount(overview.account);
      })
      .catch((error: unknown) => {
        console.error("Unable to load the local MT5 account snapshot.", error);
      });
    const unsubscribe = window.genxDesktop.onBridgeOverview((overview) => {
      if (active) setDesktopAccount(overview.account);
    });
    return () => {
      active = false;
      unsubscribe();
    };
  }, []);

  const clientHistoryPoints = useMemo<LiveEquity[]>(
    () =>
      live.clientAnalytics?.equity_points.map((point) => ({
        session_id: "mt5-client-history",
        equity: point.equity,
        balance: point.balance ?? point.equity,
        open_positions: 0,
        cycle: 0,
        timestamp: point.timestamp,
        initial_capital: live.clientAnalytics?.initial_capital,
      })) ?? [],
    [live.clientAnalytics],
  );
  const desktopEquityPoints = useMemo<LiveEquity[]>(() => {
    if (!desktopAccount) return clientHistoryPoints;
    const latest: LiveEquity = {
      session_id: `mt5:${desktopAccount.login}@${desktopAccount.server}`,
      equity: desktopAccount.equity,
      balance: desktopAccount.balance,
      open_positions: desktopAccount.openPositions,
      cycle: 0,
      timestamp: desktopAccount.updatedAt,
      initial_capital: live.clientAnalytics?.initial_capital,
    };
    const prior = [...clientHistoryPoints];
    const last = prior[prior.length - 1];
    if (last && last.timestamp.slice(0, 10) === latest.timestamp.slice(0, 10)) {
      prior[prior.length - 1] = latest;
    } else {
      prior.push(latest);
    }
    return prior;
  }, [desktopAccount, clientHistoryPoints, live.clientAnalytics?.initial_capital]);
  const desktopPositions = useMemo<LiveTrade[]>(
    () => desktopAccount?.positions.map((position) => ({
      ticket: position.ticket,
      session_id: `mt5:${desktopAccount.login}@${desktopAccount.server}`,
      strategy: "Client MT5",
      symbol: position.symbol,
      action: position.side,
      entry_price: position.priceOpen,
      exit_price: null,
      lot: position.volume,
      sl: position.stopLoss,
      tp: position.takeProfit,
      pnl: position.profit,
      status: "open",
      entry_time: desktopAccount.updatedAt,
      exit_time: null,
    })) ?? [],
    [desktopAccount],
  );
  const selectedClientAccount =
    live.clientAccounts.find(
      (account) => account.bridgeId === selectedClientBridgeId
    ) ??
    [...live.clientAccounts].sort(
      (left, right) => Date.parse(right.updatedAt) - Date.parse(left.updatedAt)
    )[0] ??
    null;
  const liveProvider = useMemo(
    () =>
      createSnapshotAccountProvider({
        initialCapital:
          live.clientAnalytics?.initial_capital ??
          (desktopAccount ? null : selectedClientAccount?.initialCapital ?? null),
        currency:
          desktopAccount?.currency ??
          live.clientAnalytics?.currency ??
          selectedClientAccount?.currency ??
          null,
        equityPoints:
          desktopAccount
            ? desktopEquityPoints
            : live.clientAnalytics
              ? [
                  ...clientHistoryPoints,
                  ...(selectedClientAccount?.equityPoints ?? []).slice(-1),
                ]
              : selectedClientAccount?.equityPoints ?? [],
        trades:
          desktopAccount ? desktopPositions : selectedClientAccount?.positions ?? [],
        capitalFlows: [],
        connected:
          desktopAccount
            ? desktopAccount.connected
            : Boolean(selectedClientAccount && live.connected),
        isDemonstration: false,
      }),
    [
      selectedClientAccount,
      live.clientAnalytics,
      live.connected,
      desktopAccount,
      desktopEquityPoints,
      desktopPositions,
      clientHistoryPoints,
    ]
  );

  useEffect(() => {
    if (typeof window !== "undefined" && window.genxDesktop) {
      setDemoProvider(null);
      setDemoAccountControls(null);
      setDemoAccountBanner(null);
      return;
    }
    if (
      process.env.NODE_ENV !== "development" ||
      process.env.NEXT_PUBLIC_ACCOUNT_DATA_PROVIDER === "live"
    ) {
      return;
    }
    if (desktopAccount) {
      setDemoProvider(null);
      setDemoAccountControls(null);
      setDemoAccountBanner(null);
      return;
    }

    let active = true;
    let unsubscribe = () => {};
    let createdProvider: AccountDataProvider | null = null;
    createAccountDataProvider(liveProvider.getSnapshot())
      .then(({ provider, DemoAccountControls: Controls, DemoAccountBanner: Banner }) => {
        if (!active) {
          provider.dispose?.();
          return;
        }
        createdProvider = provider;
        unsubscribe = provider.subscribe(() => {
          setProviderRevision((revision) => revision + 1);
        });
        setDemoProvider(provider);
        setDemoAccountControls(() => Controls);
        setDemoAccountBanner(() => Banner);
      })
      .catch((error: unknown) => {
        console.error("Unable to initialize the development account provider.", error);
      });

    return () => {
      active = false;
      unsubscribe();
      createdProvider?.dispose?.();
    };
  }, [desktopAccount]);

  const provider = demoProvider ?? liveProvider;
  return {
    provider,
    snapshot: provider.getSnapshot(),
    accountSnapshotAvailable:
      selectedClientAccount !== null ||
      desktopAccount !== null ||
      live.clientAnalytics !== null,
    hasDesktopAccount: desktopAccount !== null,
    connectionError: live.connectionError,
    clientAccounts: live.clientAccounts,
    clientAnalytics: live.clientAnalytics,
    selectedClientBridgeId: selectedClientAccount?.bridgeId ?? null,
    setSelectedClientBridgeId,
    DemoAccountControls,
    DemoAccountBanner,
  };
}
