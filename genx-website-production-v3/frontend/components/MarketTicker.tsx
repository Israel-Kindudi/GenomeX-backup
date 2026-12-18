"use client";

import { useEffect, useState } from "react";

type MarketQuote = {
  symbol: string;
  label: string;
  asset_class: "forex" | "index" | "commodity" | "crypto";
  price: number;
  change_percent_24h: number | null;
  price_decimals: number;
  as_of: string;
};

type MarketTickerResponse = {
  available: boolean;
  quotes: MarketQuote[] | null;
  as_of: string | null;
};

const REFRESH_INTERVAL_MS = 30_000;

function isMarketQuote(value: unknown): value is MarketQuote {
  if (!value || typeof value !== "object") return false;
  const quote = value as Record<string, unknown>;
  return (
    typeof quote.symbol === "string" &&
    typeof quote.label === "string" &&
    ["forex", "index", "commodity", "crypto"].includes(String(quote.asset_class)) &&
    typeof quote.price === "number" &&
    Number.isFinite(quote.price) &&
    (quote.change_percent_24h === null ||
      (typeof quote.change_percent_24h === "number" &&
        Number.isFinite(quote.change_percent_24h))) &&
    Number.isInteger(quote.price_decimals) &&
    Number(quote.price_decimals) >= 0 &&
    Number(quote.price_decimals) <= 10 &&
    typeof quote.as_of === "string" &&
    Number.isFinite(Date.parse(quote.as_of))
  );
}

function Quote({ quote }: { quote: MarketQuote }) {
  const price = new Intl.NumberFormat("en-US", {
    minimumFractionDigits: quote.price_decimals,
    maximumFractionDigits: quote.price_decimals,
  }).format(quote.price);
  const change = quote.change_percent_24h;
  const changeClass =
    change === null || change === 0
      ? "text-slate-400"
      : change > 0
        ? "text-emerald-400"
        : "text-rose-400";

  return (
    <span className="market-ticker-quote">
      <span className="market-ticker-asset">{quote.asset_class}</span>
      <span className="market-ticker-symbol">{quote.label}</span>
      <span className="market-ticker-price">{price}</span>
      {change !== null && (
        <span className={`market-ticker-change ${changeClass}`}>
          {change > 0 ? "+" : ""}
          {change.toFixed(2)}%
        </span>
      )}
    </span>
  );
}

export default function MarketTicker() {
  const [quotes, setQuotes] = useState<MarketQuote[]>([]);
  const [loading, setLoading] = useState(true);
  const [unavailable, setUnavailable] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    let active = true;

    const loadQuotes = async () => {
      try {
        const response = await fetch("/api/public/market-ticker", {
          cache: "no-store",
          signal: controller.signal,
        });
        if (!response.ok) {
          throw new Error(`Market ticker request failed with status ${response.status}`);
        }

        const result: MarketTickerResponse = await response.json();
        const nextQuotes =
          result.available && Array.isArray(result.quotes)
            ? result.quotes.filter(isMarketQuote)
            : [];
        if (!active) return;
        setQuotes(nextQuotes);
        setUnavailable(nextQuotes.length === 0);
      } catch (error) {
        if (!active || controller.signal.aborted) return;
        console.error("[MarketTicker] Failed to load public market quotes", error);
        setQuotes([]);
        setUnavailable(true);
      } finally {
        if (active) setLoading(false);
      }
    };

    void loadQuotes();
    const timer = window.setInterval(() => void loadQuotes(), REFRESH_INTERVAL_MS);
    return () => {
      active = false;
      controller.abort();
      window.clearInterval(timer);
    };
  }, []);

  const content = quotes.length > 0 ? (
    <>
      {quotes.map((quote, index) => (
        <Quote key={`${quote.symbol}-${quote.as_of}-${index}`} quote={quote} />
      ))}
    </>
  ) : (
    <span className="market-ticker-message">
      {loading ? "Connecting to live markets…" : unavailable ? "Live market data temporarily unavailable" : ""}
    </span>
  );

  return (
    <div
      className="market-ticker"
      role="region"
      aria-label="Live major forex, US indices, commodities, oil and cryptocurrency prices"
    >
      <span className="market-ticker-status">
        <span className={`market-ticker-status-dot ${quotes.length ? "is-live" : ""}`} aria-hidden="true" />
        <span>MARKETS</span>
      </span>
      <div className="market-ticker-viewport">
        {quotes.length > 0 ? (
          <div className="market-ticker-track">
            <div className="market-ticker-sequence">{content}</div>
            <div className="market-ticker-sequence" aria-hidden="true">{content}</div>
          </div>
        ) : (
          <div className="market-ticker-unavailable" role="status">{content}</div>
        )}
      </div>
    </div>
  );
}
