"use client";

import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { decodeToken, getToken } from "@/lib/auth";
import type {
  DesktopBridgeConfig,
  DesktopBridgeStatus,
  DesktopClientAnalytics,
} from "@/types/genx-desktop";

function messageOf(error: unknown) {
  return error instanceof Error ? error.message : "The bridge operation failed.";
}

function parseDailyLossStopOverride(value: string) {
  const trimmed = value.trim();
  if (!trimmed) return null;

  const percentage = Number(trimmed);
  if (!Number.isFinite(percentage) || percentage < 0 || percentage > 20) {
    throw new RangeError("Daily loss stop must be blank or between 0 and 20 percent.");
  }
  return percentage;
}

function describeDailyLossStop(value: number | null) {
  if (value === null) return "Daily loss stop will follow the license setting.";
  if (value === 0) return "Daily loss stop is off on this device.";
  return `Daily loss stop override set to ${value}%.`;
}

function describeStatus(status: DesktopBridgeStatus) {
  if (status.event === "connecting") return "Connecting to the GenX bridge…";
  if (status.event === "mt5_account") {
    return `MT5 account ${status.login ?? ""} at ${status.server ?? ""} detected. Detection is read-only.`;
  }
  if (status.event === "authenticated") return "License authenticated. Waiting for bridge configuration.";
  if (status.event === "configured") return "Bridge configuration received. Automation remains off.";
  if (status.event === "trade_executed") return "A demo order was submitted.";
  if (status.event === "signal_preview") return "A signal was received while automation was off; it was not executed.";
  if (status.event === "stopped") return status.message || "Bridge client stopped.";
  return status.message || status.event.replace(/_/g, " ");
}

export default function BridgeControls() {
  const [config, setConfig] = useState<DesktopBridgeConfig | null>(null);
  const [license, setLicense] = useState("");
  const [mt5Path, setMt5Path] = useState("");
  const [dailyLossStopOverridePct, setDailyLossStopOverridePct] = useState("");
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState("Bridge setup is available in GenX Desktop.");
  const desktop = typeof window !== "undefined" && Boolean(window.genxDesktop);
  const uploadedAnalyticsAt = useRef<string | null>(null);
  const analyticsOwnerRef = useRef<string | null>(null);

  function signedInOwner() {
    const token = getToken();
    const subject = token ? decodeToken(token)?.sub : null;
    return typeof subject === "string" ? subject.trim().toLowerCase() : null;
  }

  async function publishClientAnalytics(analytics: DesktopClientAnalytics) {
    if (
      !analyticsOwnerRef.current ||
      analyticsOwnerRef.current !== signedInOwner()
    ) {
      return;
    }
    if (uploadedAnalyticsAt.current === analytics.updated_at) return;
    uploadedAnalyticsAt.current = analytics.updated_at;
    try {
      await api.post("/api/bridge/analytics", analytics);
      setStatus("MT5 history reconciled and saved to your private dashboard.");
    } catch (error) {
      if (uploadedAnalyticsAt.current === analytics.updated_at) {
        uploadedAnalyticsAt.current = null;
      }
      setStatus(`Unable to save private MT5 analytics: ${messageOf(error)}`);
    }
  }

  useEffect(() => {
    if (!window.genxDesktop) return;
    let active = true;
    void api.get<{ email: string }>("/api/auth/me")
      .then(async ({ data }) => {
        const owner = data.email.trim().toLowerCase();
        analyticsOwnerRef.current = owner;
        const analytics = await window.genxDesktop?.getBridgeAnalytics(owner);
        if (active && analytics) void publishClientAnalytics(analytics);
      })
      .catch((error: unknown) => {
        if (active) setStatus(`Unable to verify the signed-in account for MT5 history: ${messageOf(error)}`);
      });
    void window.genxDesktop.getBridgeConfig()
      .then((value) => {
        if (!active) return;
        setConfig(value);
        setMt5Path(value.mt5Path);
        setDailyLossStopOverridePct(
          value.dailyLossStopOverridePct === null
            ? ""
            : String(value.dailyLossStopOverridePct),
        );
        setStatus(value.licenseConfigured ? "License key is saved securely on this device." : "Enter the license key issued to your verified GenX account.");
      })
      .catch((error: unknown) => {
        if (active) setStatus(messageOf(error));
      });

    const unsubscribe = window.genxDesktop.onBridgeStatus((event) => {
      if (!active) return;
      if (event.event === "client_analytics") {
        if (
          event.analytics &&
          event.analyticsOwner === analyticsOwnerRef.current &&
          event.analyticsOwner === signedInOwner()
        ) {
          void publishClientAnalytics(event.analytics);
        } else if (event.analyticsOwner && analyticsOwnerRef.current) {
          setStatus("MT5 history is linked to another GenX account. Reconnect while signed in to change its owner.");
        }
        return;
      }
      if (event.event === "client_analytics_error") {
        setStatus(`MT5 history reconciliation failed: ${event.message || "unknown error"}`);
        return;
      }
      setStatus(describeStatus(event));
      if (["setup_done", "setup_error", "probe_complete", "mt5_detection_error", "error", "auth_error", "connection_error", "authenticated", "disconnected", "stopped"].includes(event.event)) {
        setBusy(false);
      }
    });
    return () => {
      active = false;
      unsubscribe();
    };
  }, []);

  async function saveLicense() {
    if (!window.genxDesktop) return;
    setBusy(true);
    try {
      const dailyLossStopOverride = parseDailyLossStopOverride(dailyLossStopOverridePct);
      const saved = await window.genxDesktop.saveBridgeConfig({
        license,
        mt5Path,
        dailyLossStopOverridePct: dailyLossStopOverride,
      });
      setConfig((current) => ({
        licenseConfigured: saved.licenseConfigured,
        mt5Path,
        dailyLossStopOverridePct: saved.dailyLossStopOverridePct,
        bridgeUrl: current?.bridgeUrl ?? "wss://genx.vortech.markets/bridge/",
        executionMode: "demo only",
        maxPositions: 3,
      }));
      setLicense("");
      setStatus(`${describeDailyLossStop(saved.dailyLossStopOverridePct)} Reconnect the bridge to apply changes.`);
    } catch (error) {
      setStatus(messageOf(error));
    } finally {
      setBusy(false);
    }
  }

  async function installDependencies() {
    if (!window.genxDesktop) return;
    setBusy(true);
    setStatus("Verifying bundled MT5 runtime…");
    try {
      await window.genxDesktop.installBridgeDependencies();
    } catch (error) {
      setStatus(messageOf(error));
      setBusy(false);
    }
  }

  async function detectMt5() {
    if (!window.genxDesktop) return;
    setBusy(true);
    setStatus("Initializing the default MT5 terminal for a read-only account check…");
    try {
      await window.genxDesktop.detectMt5();
    } catch (error) {
      setStatus(messageOf(error));
      setBusy(false);
    }
  }

  async function connectBridge() {
    if (!window.genxDesktop) return;
    setBusy(true);
    setStatus("Connecting to the GenX bridge…");
    try {
      const { data: user } = await api.get<{ email: string }>("/api/auth/me");
      const owner = user.email.trim().toLowerCase();
      await window.genxDesktop.setBridgeAnalyticsOwner(owner);
      analyticsOwnerRef.current = owner;
      uploadedAnalyticsAt.current = null;
      const dailyLossStopOverride = parseDailyLossStopOverride(dailyLossStopOverridePct);
      const saved = await window.genxDesktop.saveBridgeConfig({
        license,
        mt5Path,
        dailyLossStopOverridePct: dailyLossStopOverride,
      });
      setConfig((current) => ({
        licenseConfigured: saved.licenseConfigured,
        mt5Path,
        dailyLossStopOverridePct: saved.dailyLossStopOverridePct,
        bridgeUrl: current?.bridgeUrl ?? "wss://genx.vortech.markets/bridge/",
        executionMode: "demo only",
        maxPositions: 3,
      }));
      setLicense("");
      await window.genxDesktop.startBridge();
    } catch (error) {
      setStatus(messageOf(error));
    } finally {
      setBusy(false);
    }
  }

  async function disconnectBridge() {
    if (!window.genxDesktop) return;
    setBusy(true);
    try {
      await window.genxDesktop.stopBridge();
      setStatus("Disconnecting bridge…");
    } catch (error) {
      setStatus(messageOf(error));
    } finally {
      setBusy(false);
    }
  }

  if (!desktop) return null;

  return (
    <div className="mt-5 rounded-xl border border-slate-700 bg-slate-900/70 p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="text-sm font-semibold text-slate-100">MT5 bridge controls</h3>
          <p className="mt-1 text-xs text-slate-400">
            Demo accounts only. Your license key is encrypted on this device and is never shown after saving.
          </p>
        </div>
      </div>

      <div className="mt-4 grid gap-3 md:grid-cols-2">
        <label className="text-xs text-slate-300">
          Bridge license key
          <input
            type="password"
            autoComplete="off"
            value={license}
            onChange={(event) => setLicense(event.target.value)}
            placeholder={config?.licenseConfigured ? "Saved securely; paste a new key to rotate" : "Paste the key provided by a GenX operator"}
            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 outline-none focus:border-emerald-500"
          />
        </label>
        <label className="text-xs text-slate-300">
          MT5 terminal path (optional)
          <input
            value={mt5Path}
            onChange={(event) => setMt5Path(event.target.value)}
            placeholder="Auto-detect the default terminal"
            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 outline-none focus:border-emerald-500"
          />
        </label>
        <label className="text-xs text-slate-300">
          Daily equity loss stop override (%)
          <input
            type="number"
            min="0"
            max="20"
            step="0.01"
            value={dailyLossStopOverridePct}
            onChange={(event) => setDailyLossStopOverridePct(event.target.value)}
            placeholder="Use license setting"
            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 outline-none focus:border-emerald-500"
          />
          <span className="mt-1 block text-slate-400">
            Blank follows the license setting; 0 turns off only this stop. Other risk and demo safeguards remain active. Changes apply after reconnect.
          </span>
        </label>
      </div>

      <div className="mt-3 flex flex-wrap gap-2">
        <button type="button" disabled={busy || (!license.trim() && !config?.licenseConfigured)} onClick={() => void saveLicense()} className="rounded-lg border border-slate-600 px-3 py-2 text-xs text-slate-200 hover:bg-slate-800 disabled:opacity-40">
          Save license
        </button>
        <button type="button" disabled={busy} onClick={() => void installDependencies()} className="rounded-lg border border-slate-600 px-3 py-2 text-xs text-slate-200 hover:bg-slate-800 disabled:opacity-40">
          Verify MT5 runtime
        </button>
        <button type="button" disabled={busy} onClick={() => void detectMt5()} className="rounded-lg border border-slate-600 px-3 py-2 text-xs text-slate-200 hover:bg-slate-800 disabled:opacity-40">
          Detect MT5
        </button>
        <button type="button" disabled={busy || (!config?.licenseConfigured && !license.trim())} onClick={() => void connectBridge()} className="rounded-lg bg-emerald-600 px-3 py-2 text-xs font-medium text-white hover:bg-emerald-500 disabled:opacity-40">
          Connect bridge
        </button>
        <button type="button" disabled={busy} onClick={() => void disconnectBridge()} className="rounded-lg border border-rose-900 px-3 py-2 text-xs text-rose-300 hover:bg-rose-950/50 disabled:opacity-40">
          Disconnect
        </button>
      </div>
      <p role="status" aria-live="polite" className="mt-3 text-xs text-slate-400">{status}</p>
    </div>
  );
}
