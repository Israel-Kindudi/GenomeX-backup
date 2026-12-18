export {};

declare global {
  interface Window {
    genxDesktop?: {
      getVersion(): Promise<string>;
      getBridgeOverview(): Promise<DesktopBridgeOverview>;
      setAutoTrading(enabled: boolean): Promise<DesktopBridgeOverview>;
      onBridgeOverview(
        callback: (overview: DesktopBridgeOverview) => void
      ): () => void;
    };
  }
}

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
    isDemo: boolean;
  } | null;
  risk: {
    riskPerTradeCapPct: number;
    maxOpenPositions: number;
    dailyLossStopPct: number;
    symbolPolicy: string;
  };
};
