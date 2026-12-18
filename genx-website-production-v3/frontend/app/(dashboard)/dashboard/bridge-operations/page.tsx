"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";

type OperatorUser = {
  id: number;
  email: string;
  full_name: string;
  email_verified: boolean;
  is_active: boolean;
  license: {
    id: number;
    status: "active" | "suspended" | "revoked";
    symbols: string[];
    symbol_mappings: Record<string, string>;
    max_positions: number;
    risk_per_trade_pct: number;
    daily_loss_stop_pct: number;
    device_bound: boolean;
    account_bound: boolean;
    issued_at: string;
  } | null;
};

type ConnectedClient = {
  session_id: string;
  user_id: number | null;
  email: string;
  plan: string;
  tier: string;
  connected_at: string | null;
  last_heartbeat: string | null;
  mt5_connected: boolean;
  mt5_account: number | null;
  mt5_server: string | null;
  auto_trading: boolean | null;
};

type Delivery = {
  user_id: number;
  email: string;
  session_id: string;
  signal_id: string;
  symbol: string;
  status: string;
  created_at: string | null;
  sent_at: string | null;
  acknowledged_at: string | null;
  latency_ms: number | null;
};

type ActivityEvent = {
  id: number;
  event_type: string;
  status: string;
  publisher_id: string | null;
  message_id: string | null;
  session_id: string | null;
  user_id: number | null;
  email: string;
  signal_id: string;
  order_kind: string;
  symbol: string;
  action: string | null;
  details: Record<string, unknown>;
  created_at: string | null;
};

type ActivityPage = {
  events: ActivityEvent[];
  has_more: boolean;
  next_before_id: number | null;
};

type Overview = {
  engine_configured: boolean;
  engine_connected: boolean;
  sessions: ConnectedClient[];
  deliveries: Delivery[];
};

type RiskSettings = {
  risk_per_trade_pct: number;
  daily_loss_stop_pct: number;
};

function errorText(error: unknown) {
  if (typeof error === "object" && error !== null && "response" in error) {
    const response = (error as { response?: { data?: { detail?: string } } }).response;
    if (response?.data?.detail) return response.data.detail;
  }
  return error instanceof Error ? error.message : "The request failed.";
}

function dateTime(value: string | null) {
  if (!value) return "—";
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? "—" : parsed.toLocaleString();
}

function mergeActivityEvents(current: ActivityEvent[], incoming: ActivityEvent[]) {
  const cutoff = Date.now() - 30 * 24 * 60 * 60 * 1000;
  const byId = new Map<number, ActivityEvent>();
  for (const event of current) {
    if (event.created_at && new Date(event.created_at).getTime() >= cutoff) {
      byId.set(event.id, event);
    }
  }
  for (const event of incoming) byId.set(event.id, event);
  return [...byId.values()].sort((left, right) => right.id - left.id);
}

function parseSymbolMappings(input: string): Record<string, string> {
  const mappings: Record<string, string> = {};
  for (const entry of input.split(",").map((value) => value.trim()).filter(Boolean)) {
    const separator = entry.indexOf("=");
    if (separator <= 0 || separator === entry.length - 1 || entry.indexOf("=", separator + 1) !== -1) {
      throw new Error(`Invalid symbol mapping "${entry}". Use CANONICAL=BROKER.`);
    }
    const canonical = entry.slice(0, separator).trim().toUpperCase();
    const broker = entry.slice(separator + 1).trim();
    if (mappings[canonical]) {
      throw new Error(`Duplicate mapping for ${canonical}.`);
    }
    mappings[canonical] = broker;
  }
  return mappings;
}

export default function BridgeOperationsPage() {
  const [users, setUsers] = useState<OperatorUser[]>([]);
  const [overview, setOverview] = useState<Overview>({
    engine_configured: false,
    engine_connected: false,
    sessions: [],
    deliveries: [],
  });
  const [symbols, setSymbols] = useState("");
  const symbolsLoaded = useRef(false);
  const [symbolMappings, setSymbolMappings] = useState("");
  const [generatedKey, setGeneratedKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [activity, setActivity] = useState<ActivityEvent[]>([]);
  const [activityHasMore, setActivityHasMore] = useState(false);
  const [activityLoading, setActivityLoading] = useState(false);
  const [activityError, setActivityError] = useState("");
  const activityOlderExhausted = useRef(false);

  const refresh = useCallback(async () => {
    try {
      const [userResponse, overviewResponse, symbolResponse, activityResponse] = await Promise.all([
        api.get<OperatorUser[]>("/api/bridge/operator/users"),
        api.get<Overview>("/api/bridge/operator/overview"),
        api.get<string[]>("/api/bridge/operator/symbols"),
        api.get<ActivityPage>("/api/bridge/operator/events?limit=100"),
      ]);
      setUsers(userResponse.data);
      setOverview(overviewResponse.data);
      setActivity((current) => mergeActivityEvents(current, activityResponse.data.events));
      if (!activityOlderExhausted.current) {
        setActivityHasMore(activityResponse.data.has_more);
      }
      setActivityError("");
      if (!symbolsLoaded.current) {
        setSymbols(symbolResponse.data.join(","));
        symbolsLoaded.current = true;
      }
      setError("");
    } catch (reason) {
      setError(errorText(reason));
    }
  }, []);

  async function loadOlderActivity() {
    const oldestId = activity[activity.length - 1]?.id;
    if (oldestId === undefined || activityLoading) return;
    setActivityLoading(true);
    setActivityError("");
    try {
      const response = await api.get<ActivityPage>(
        `/api/bridge/operator/events?limit=100&before_id=${oldestId}`,
      );
      setActivity((current) => mergeActivityEvents(current, response.data.events));
      setActivityHasMore(response.data.has_more);
      if (!response.data.has_more) activityOlderExhausted.current = true;
    } catch (reason) {
      setActivityError(errorText(reason));
    } finally {
      setActivityLoading(false);
    }
  }

  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => void refresh(), 10000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  async function issueLicense(user: OperatorUser, rotate = false) {
    setBusy(true);
    setError("");
    setNotice("");
    setGeneratedKey("");
    try {
      const allowedSymbols = symbols.split(",").map((symbol) => symbol.trim()).filter(Boolean);
      const response = rotate
        ? await api.post<{ license_key: string; email_status: string }>(`/api/bridge/operator/licenses/${user.license?.id}/rotate`)
        : await api.post<{ license_key: string; email_status: string }>(`/api/bridge/operator/users/${user.id}/license`, {
            symbols: allowedSymbols,
            symbol_mappings: parseSymbolMappings(symbolMappings),
            max_positions: 3,
          });
      setGeneratedKey(response.data.license_key);
      const emailNotice = response.data.email_status === "sent"
        ? " The license details were emailed to the user."
        : response.data.email_status === "not_configured"
          ? " Resend is not configured, so copy the key and send it manually."
          : " The email could not be sent; copy the key and send it manually.";
      setNotice(`A new one-time license key was issued for ${user.email}.${emailNotice}`);
      await refresh();
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setBusy(false);
    }
  }

  async function changeLicenseStatus(user: OperatorUser, action: "revoke" | "suspend") {
    if (!user.license) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await api.post(`/api/bridge/operator/licenses/${user.license.id}/${action}`);
      setNotice(`License ${action}d for ${user.email}.`);
      await refresh();
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setBusy(false);
    }
  }

  async function disconnect(sessionId: string) {
    setBusy(true);
    setError("");
    try {
      await api.post(`/api/bridge/operator/clients/${encodeURIComponent(sessionId)}/disconnect`);
      await refresh();
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setBusy(false);
    }
  }

  async function saveRiskSettings(user: OperatorUser, settings: RiskSettings) {
    if (!user.license) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const response = await api.post<{
        disconnected_sessions: number;
      }>(`/api/bridge/operator/licenses/${user.license.id}/risk`, settings);
      setNotice(
        `Risk limits updated for ${user.email}. ${response.data.disconnected_sessions} bridge session(s) were disconnected to apply the limits; automatic trading remains off until the client enables it again.`
      );
      await refresh();
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setBusy(false);
    }
  }

  async function copyLicense() {
    try {
      await navigator.clipboard.writeText(generatedKey);
      setNotice("License key copied. Store it securely; it will be hidden when dismissed.");
    } catch {
      setError("Clipboard access was denied. Select and copy the key manually.");
    }
  }

  return (
    <main className="space-y-6 p-4 sm:p-6">
      <header>
        <p className="text-xs uppercase tracking-[0.16em] text-emerald-300">Operator access</p>
        <h1 className="mt-1 text-2xl font-semibold text-slate-100">Bridge operations</h1>
        <p className="mt-2 text-sm text-slate-400">
          Manage verified-user licenses, connected sessions, and signal delivery metadata. Signal payloads and license keys are not stored in this dashboard.
        </p>
      </header>

      <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
        <h2 className="font-semibold text-slate-100">Signal engine</h2>
        <p className="mt-2 text-sm text-slate-300">
          {overview.engine_connected
            ? "Connected and ready to distribute signals."
            : overview.engine_configured
              ? "Engine token is configured; waiting for the operator engine connection."
              : "Engine token is not configured. Signal delivery cannot be verified until the operator engine is connected."}
        </p>
        <p className="mt-2 text-xs leading-5 text-slate-400">
          The engine credential is separate from user bridge licenses. Configure
          GENX_ENGINE_TOKEN as a secret in both the VPS backend and the authorized
          engine process, then restart both. Never enter it in this dashboard;
          license actions below manage end-user bridge access only.
        </p>
      </section>

      {error && <p role="alert" className="rounded-lg border border-rose-900 bg-rose-950/40 p-3 text-sm text-rose-200">{error}</p>}
      {notice && <p role="status" className="rounded-lg border border-emerald-900 bg-emerald-950/40 p-3 text-sm text-emerald-200">{notice}</p>}

      {generatedKey && (
        <section className="rounded-xl border border-amber-700/70 bg-amber-950/20 p-4">
          <label className="block text-sm font-medium text-amber-100" htmlFor="one-time-license">
            One-time license key
          </label>
          <div className="mt-2 flex flex-wrap gap-2">
            <input id="one-time-license" readOnly value={generatedKey} className="min-w-0 flex-1 rounded-lg border border-amber-800 bg-slate-950 px-3 py-2 font-mono text-sm text-slate-100" />
            <button type="button" onClick={() => void copyLicense()} className="rounded-lg bg-amber-600 px-3 py-2 text-sm font-medium text-white hover:bg-amber-500">Copy</button>
            <button type="button" onClick={() => setGeneratedKey("")} className="rounded-lg border border-slate-600 px-3 py-2 text-sm text-slate-200 hover:bg-slate-800">Hide key</button>
          </div>
          <p className="mt-2 text-xs text-amber-200">The key is shown once and is not included in logs or later API responses.</p>
        </section>
      )}

      <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <h2 className="font-semibold text-slate-100">User licenses</h2>
            <p className="mt-1 text-xs text-slate-400">One active key per verified account; keys do not expire unless revoked.</p>
          </div>
          <label className="w-full max-w-xl text-xs text-slate-400">
            Engine-supported symbols (editable per license)
            <textarea value={symbols} onChange={(event) => setSymbols(event.target.value)} rows={3} className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100" />
          </label>
          <label className="w-full max-w-sm text-xs text-slate-400">
            Optional broker mappings (CANONICAL=BROKER)
            <input
              value={symbolMappings}
              onChange={(event) => setSymbolMappings(event.target.value)}
              placeholder="EURUSD=EURUSD.a, XAUUSD=GOLD"
              className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100"
            />
            <span className="mt-1 block text-[11px] text-slate-500">Unmapped allowlisted symbols use the exact same broker symbol name.</span>
          </label>
        </div>
        <div className="mt-4 overflow-x-auto">
          <table className="w-full min-w-[1120px] text-left text-sm">
            <thead className="text-xs uppercase text-slate-500">
              <tr><th className="py-2">User</th><th>Verification</th><th>License</th><th>Allowlist</th><th>Broker mappings</th><th>Risk limits</th><th>Binding</th><th>Actions</th></tr>
            </thead>
            <tbody className="divide-y divide-slate-800">
              {users.map((user) => (
                <tr key={user.id} className="text-slate-300">
                  <td className="py-3"><span className="font-medium text-slate-100">{user.full_name || user.email}</span><span className="block text-xs text-slate-500">{user.email}</span></td>
                  <td>{!user.is_active ? "Disabled" : user.email_verified ? "Verified" : "Unverified"}</td>
                  <td className="capitalize">{user.license?.status || "Not issued"}</td>
                  <td>{user.license?.symbols.join(", ") || "—"}</td>
                  <td>{Object.entries(user.license?.symbol_mappings || {}).map(([canonical, broker]) => `${canonical} -> ${broker}`).join(", ") || "Exact symbol names"}</td>
                  <td>
                    {user.license ? (
                      <RiskSettingsEditor
                        key={user.license.id}
                        initialRiskPerTradePct={user.license.risk_per_trade_pct}
                        initialDailyLossStopPct={user.license.daily_loss_stop_pct}
                        disabled={busy}
                        onSave={(settings) => void saveRiskSettings(user, settings)}
                      />
                    ) : "—"}
                  </td>
                  <td>{user.license ? `Device ${user.license.device_bound ? "bound" : "pending"} · MT5 ${user.license.account_bound ? "bound" : "pending"}` : "—"}</td>
                  <td>
                    <div className="flex flex-wrap gap-2">
                      {!user.license || user.license.status !== "active" ? (
                        <button type="button" disabled={busy || !user.is_active || !user.email_verified} onClick={() => void issueLicense(user)} className="rounded border border-emerald-800 px-2 py-1 text-xs text-emerald-300 disabled:opacity-40">Issue</button>
                      ) : (
                        <>
                          <button type="button" disabled={busy} onClick={() => void issueLicense(user, true)} className="rounded border border-slate-700 px-2 py-1 text-xs text-slate-200 disabled:opacity-40">Rotate</button>
                          <button type="button" disabled={busy} onClick={() => void changeLicenseStatus(user, "suspend")} className="rounded border border-amber-800 px-2 py-1 text-xs text-amber-300 disabled:opacity-40">Suspend</button>
                          <button type="button" disabled={busy} onClick={() => void changeLicenseStatus(user, "revoke")} className="rounded border border-rose-900 px-2 py-1 text-xs text-rose-300 disabled:opacity-40">Revoke</button>
                        </>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
              {users.length === 0 && <tr><td colSpan={8} className="py-6 text-center text-sm text-slate-500">No users returned. Confirm operator access and refresh.</td></tr>}
            </tbody>
          </table>
        </div>
      </section>

      <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
        <h2 className="font-semibold text-slate-100">Connected clients ({overview.sessions.length})</h2>
        <div className="mt-3 overflow-x-auto">
          <table className="w-full min-w-[800px] text-left text-sm">
            <thead className="text-xs uppercase text-slate-500"><tr><th className="py-2">User</th><th>Plan</th><th>Connected</th><th>Last heartbeat</th><th>MT5 account</th><th>Auto trading</th><th /></tr></thead>
            <tbody className="divide-y divide-slate-800">
              {overview.sessions.map((session) => (
                <tr key={session.session_id} className="text-slate-300">
                  <td className="py-3"><span className="text-slate-100">{session.email || `User ${session.user_id ?? "unknown"}`}</span><span className="block font-mono text-xs text-slate-500">{session.session_id}</span></td>
                  <td>{session.plan || session.tier}</td>
                  <td>{dateTime(session.connected_at)}</td>
                  <td>{dateTime(session.last_heartbeat)}</td>
                  <td>{session.mt5_connected
                    ? session.mt5_account
                      ? `${session.mt5_account}${session.mt5_server ? ` · ${session.mt5_server}` : ""}`
                      : "Connected"
                    : "Unknown"}</td>
                  <td>{session.auto_trading === null
                    ? "Unknown"
                    : session.auto_trading ? "On" : "Off"}</td>
                  <td><button type="button" disabled={busy} onClick={() => void disconnect(session.session_id)} className="rounded border border-rose-900 px-2 py-1 text-xs text-rose-300 disabled:opacity-40">Disconnect</button></td>
                </tr>
              ))}
              {overview.sessions.length === 0 && <tr><td colSpan={7} className="py-6 text-center text-sm text-slate-500">No authenticated bridge clients are connected.</td></tr>}
            </tbody>
          </table>
        </div>
      </section>

      <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
        <h2 className="font-semibold text-slate-100">Signal delivery history</h2>
        <p className="mt-1 text-xs text-slate-400">Metadata only: recipient, signal ID, symbol, status, timestamps, and acknowledgement latency.</p>
        <div className="mt-3 overflow-x-auto">
          <table className="w-full min-w-[780px] text-left text-sm">
            <thead className="text-xs uppercase text-slate-500"><tr><th className="py-2">User</th><th>Signal</th><th>Symbol</th><th>Status</th><th>Sent</th><th>Acknowledged</th><th>Latency</th></tr></thead>
            <tbody className="divide-y divide-slate-800">
              {overview.deliveries.map((delivery) => (
                <tr key={`${delivery.session_id}:${delivery.signal_id}`} className="text-slate-300">
                  <td className="py-3">{delivery.email}</td>
                  <td className="font-mono text-xs">{delivery.signal_id}</td>
                  <td>{delivery.symbol || "—"}</td>
                  <td className="capitalize">{delivery.status.replace(/_/g, " ")}</td>
                  <td>{dateTime(delivery.sent_at)}</td>
                  <td>{dateTime(delivery.acknowledged_at)}</td>
                  <td>{delivery.latency_ms == null ? "—" : `${delivery.latency_ms} ms`}</td>
                </tr>
              ))}
              {overview.deliveries.length === 0 && <tr><td colSpan={7} className="py-6 text-center text-sm text-slate-500">No signal delivery events yet.</td></tr>}
            </tbody>
          </table>
        </div>
      </section>

      <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
        <h2 className="font-semibold text-slate-100">Bridge activity (30-day history)</h2>
        <p className="mt-1 text-xs text-slate-400">
          Publisher receipt and replay, fanout results, client delivery, and MT5 execution acknowledgements.
          The dashboard shows structured metadata only; raw protocol payloads and credentials are never displayed.
        </p>
        {activityError && <p role="alert" className="mt-3 text-sm text-rose-300">{activityError}</p>}
        <div className="mt-3 overflow-x-auto">
          <table className="w-full min-w-[1100px] text-left text-sm">
            <thead className="text-xs uppercase text-slate-500">
              <tr>
                <th className="py-2">Time</th>
                <th>Event</th>
                <th>Client</th>
                <th>Signal / kind</th>
                <th>Trade</th>
                <th>Result</th>
                <th>Details</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800">
              {activity.map((event) => (
                <tr key={event.id} className="align-top text-slate-300">
                  <td className="py-3 whitespace-nowrap">{dateTime(event.created_at)}</td>
                  <td className="capitalize">{event.event_type.replace(/_/g, " ")}</td>
                  <td>
                    <span>{event.email || (event.publisher_id ? "Operator engine" : "—")}</span>
                    {event.session_id && <span className="block font-mono text-xs text-slate-500">{event.session_id}</span>}
                  </td>
                  <td>
                    <span className="block font-mono text-xs">{event.signal_id}</span>
                    <span className="text-xs text-slate-500">{event.order_kind || "—"}</span>
                  </td>
                  <td>{[event.action, event.symbol].filter(Boolean).join(" ") || "—"}</td>
                  <td className="capitalize">{event.status.replace(/_/g, " ")}</td>
                  <td className="max-w-[360px] whitespace-normal break-words text-xs text-slate-400">
                    {Object.entries(event.details).length
                      ? Object.entries(event.details)
                          .map(([key, value]) => `${key.replace(/_/g, " ")}: ${String(value)}`)
                          .join(" · ")
                      : "—"}
                  </td>
                </tr>
              ))}
              {activity.length === 0 && (
                <tr><td colSpan={7} className="py-6 text-center text-sm text-slate-500">No bridge activity has been recorded yet.</td></tr>
              )}
            </tbody>
          </table>
        </div>
        {activityHasMore && (
          <button
            type="button"
            disabled={activityLoading}
            onClick={() => void loadOlderActivity()}
            className="mt-3 rounded border border-slate-700 px-3 py-2 text-sm text-slate-200 disabled:opacity-40"
          >
            {activityLoading ? "Loading…" : "Load older activity"}
          </button>
        )}
      </section>
    </main>
  );
}

function RiskSettingsEditor({
  initialRiskPerTradePct,
  initialDailyLossStopPct,
  disabled,
  onSave,
}: {
  initialRiskPerTradePct: number;
  initialDailyLossStopPct: number;
  disabled: boolean;
  onSave: (settings: RiskSettings) => void;
}) {
  const [riskPerTradePct, setRiskPerTradePct] = useState(initialRiskPerTradePct);
  const [dailyLossStopPct, setDailyLossStopPct] = useState(initialDailyLossStopPct);

  useEffect(() => {
    setRiskPerTradePct(initialRiskPerTradePct);
    setDailyLossStopPct(initialDailyLossStopPct);
  }, [initialDailyLossStopPct, initialRiskPerTradePct]);

  return (
    <div className="min-w-[170px] space-y-1.5">
      <label className="flex items-center gap-2 text-[11px] text-slate-400">
        Risk/trade
        <input
          aria-label="Risk per trade percent"
          type="number"
          min="0.01"
          max="2"
          step="0.01"
          value={riskPerTradePct}
          onChange={(event) => setRiskPerTradePct(Number(event.target.value))}
          className="w-20 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
          disabled={disabled}
        />
        %
      </label>
      <label className="flex items-center gap-2 text-[11px] text-slate-400">
        Daily stop
        <input
          aria-label="Daily loss stop percent"
          type="number"
          min="0.01"
          max="20"
          step="0.1"
          value={dailyLossStopPct}
          onChange={(event) => setDailyLossStopPct(Number(event.target.value))}
          className="w-20 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
          disabled={disabled}
        />
        %
      </label>
      <button
        type="button"
        disabled={disabled}
        onClick={() => onSave({
          risk_per_trade_pct: riskPerTradePct,
          daily_loss_stop_pct: dailyLossStopPct,
        })}
        className="rounded border border-emerald-800 px-2 py-1 text-xs text-emerald-300 disabled:opacity-40"
      >
        Save limits
      </button>
    </div>
  );
}
