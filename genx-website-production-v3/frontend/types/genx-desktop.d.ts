export {};

declare global {
  interface Window {
    genxDesktop?: {
      getBridgeOverview(): Promise<DesktopBridgeOverview>;
      getBridgeAnalytics(owner: string): Promise<DesktopClientAnalytics | null>;
      setBridgeAnalyticsOwner(owner: string): Promise<{ linked: boolean }>;
      getBridgeConfig(): Promise<DesktopBridgeConfig>;
      saveBridgeConfig(config: {
        license: string;
        mt5Path?: string;
        dailyLossStopOverridePct?: number | null;
      }): Promise<{
        saved: boolean;
        licenseConfigured: boolean;
        dailyLossStopOverridePct: number | null;
      }>;
      detectMt5(): Promise<{ started: boolean }>;
      installBridgeDependencies(): Promise<{ started: boolean }>;
      startBridge(): Promise<{ started: boolean; executionMode: string }>;
      stopBridge(): Promise<{ stopping: boolean }>;
      setAutoTrading(enabled: boolean): Promise<DesktopBridgeOverview>;
      onBridgeOverview(
        callback: (overview: DesktopBridgeOverview) => void
      ): () => void;
      onBridgeStatus(callback: (status: DesktopBridgeStatus) => void): () => void;
    };
  }
}

export type DesktopBridgeConfig = {
  licenseConfigured: boolean;
  mt5Path: string;
  dailyLossStopOverridePct: number | null;
  bridgeUrl: string;
  executionMode: string;
  maxPositions: number;
};

export type DesktopBridgeStatus = {
  event: string;
  message?: string;
  analytics?: DesktopClientAnalytics;
  analyticsOwner?: string;
  success?: boolean;
  login?: number;
  server?: string;
  currency?: string;
  balance?: number;
  equity?: number;
  connected?: boolean;
  tradeAllowed?: boolean;
  code?: number | null;
  signal?: string | null;
  lastEvent?: string | null;
};

export type DesktopClientAnalytics = {
  source: "mt5_history_deals";
  currency: string;
  history_start: string | null;
  updated_at: string;
  initial_capital: number;
  equity_points: {
    timestamp: string;
    equity: number;
    balance: number | null;
  }[];
  metrics: {
    realized_pnl: number;
    win_rate: number | null;
    max_drawdown: number | null;
    profit_factor: number | null;
    sharpe: number | null;
    annualized_return: number | null;
    calmar: number | null;
    realized_rr: number | null;
    expectancy: number | null;
    closed_trades: number;
    open_trades: number;
    daily_observations: number;
  };
};

export type DesktopBridgeOverview = {
  available: boolean;
  connected: boolean;
  authenticated: boolean;
  configured: boolean;
  autoTrading: boolean;
  autoTradingBlocked: string | null;
  account: {
    login: number;
    server: string;
    currency: string;
    balance: number;
    equity: number;
    marginFree: number;
    marginLevel: number;
    openPositions: number;
    connected: boolean;
    tradeAllowed: boolean;
    isDemo: boolean | null;
    positions: {
      ticket: number;
      symbol: string;
      side: string;
      volume: number;
      priceOpen: number;
      priceCurrent: number;
      stopLoss: number;
      takeProfit: number;
      profit: number;
    }[];
    updatedAt: string;
  } | null;
  risk: {
    riskPerTradeCapPct: number;
    maxOpenPositions: number;
    dailyLossStopPct: number;
    symbolPolicy: string;
  };
};
