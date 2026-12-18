This is a **critical architectural clarification**. Thank you for correcting my mental model. What you just described changes the system from a *single-trader* tool into a **multi-tenant SaaS with a Master Signal Hub**. 

Here is the corrected, deep-dive architecture handoff. Save this as `GENX_ARCHITECTURE_HANDOFF.md`. It is now the canonical reference for the platform.

---

# 🧬 GenX — Architecture & Data Flow Handoff (v2.0)

**Status:** Production Live (HTTP)  
**Domain:** `https://genx.vortech.markets`  
**Date:** October 31, 2026  
**Architecture Type:** Hub-and-Spoke (Master Signal Hub + Client Execution Bridges)

---

## 1. 🏛️ The Corrected Mental Model

GenX is **not** a single automated trading bot. It is a **Master Signal Hub**.

- **The Master Account (GenX VPS):** Runs the strategies, detects signals, manages risk (SL moves, profit locks), and broadcasts execution instructions.
- **The Client Terminals (Customer Windows PCs):** Run a lightweight "Bridge Client" that listens for these broadcasts and executes them on the customer's own MT5 account.

Each customer sees **their own equity curve** on their dashboard, and the **Master Account's equity curve** is displayed publicly on the landing page as proof of performance.

---

## 2. 🏗️ The 5-Tier System Architecture

```
┌────────────────────────────────────────────────────────────────────────┐
│ TIER 5 — CLIENT BROWSER (Next.js)                                      │
│   - Landing Page (Shows MASTER equity curve below hero)                │
│   - Client Dashboard (Shows THEIR equity curve)                        │
└──────────────┬───────────────────────────────────┬─────────────────────┘
               │ HTTPS REST                        │ WSS
               ▼                                   ▼
┌────────────────────────────────────────────────────────────────────────┐
│ TIER 4 — NGINX (VPS Edge)                                              │
│   / → Next.js  |  /api/ → FastAPI  |  /ws/ → FastAPI                   │
└──────────────┬───────────────────────────────────┬─────────────────────┘
               │                                   │
               ▼                                   ▼
┌──────────────────────────────┐  ┌──────────────────────────────────────┐
│ TIER 3a — APPLICATION        │  │ TIER 3b — STREAM & BROADCAST         │
│   FastAPI (:8000)            │  │   WebSocket Hub (:8000/ws/live)      │
│   - Auth, Subscriptions      │  │   - Pushes Master equity to landing  │
│   - Client equity API        │  │   - Pushes Client equity to dash     │
└──────────────┬───────────────┘  └──────────▲───────────────────────────┘
               │                             │
               ▼                             │
┌────────────────────────────────────────────────────────────────────────┐
│ TIER 2 — STATE & STORAGE (VPS)                                         │
│   - SQLite (genx.db): Users, plans, client_bridges                     │
│   - /master_results/: Master equity, trades                            │
│   - /client_results/{client_id}/: Per-client equity, trades            │
└──────────────▲───────────────────────────────────▲─────────────────────┘
               │ writes                            │ writes
               │                                   │
┌──────────────────────────────┐  ┌──────────────────────────────────────┐
│ TIER 1a — MASTER SIGNAL HUB  │  │ TIER 1b — CLIENT BRIDGE CLIENT       │
│   (Runs on VPS or Master PC) │  │   (Runs on Customer's Windows PC)    │
│   - MT5 Master Account       │  │   - Listens to Master signals (WSS)  │
│   - Strategy Engine          │  │   - Executes on Customer's MT5       │
│   - Generates: ENTRY, SL_MOVE│  │   - Reports back: Equity, Positions  │
│   - Broadcasts via WSS       │  │   - Local UI tray icon               │
└──────────────────────────────┘  └──────────────────────────────────────┘
```

---

## 3. 🔄 The Two Data Flows

### Flow A: The Master Signal (VPS → Client PC)

This is how a trade gets executed on the customer's account.

```
[1] MASTER HUB: Strategy generates a signal
    → {"action": "BUY", "symbol": "EURUSD", "entry": 1.0500, "sl": 1.0450, "tp": 1.0600}
[2] MASTER HUB: Broadcasts signal over WebSocket:
    → {"type": "signal", "data": {...}}
[3] CLIENT BRIDGE (on customer PC): Receives the signal
[4] CLIENT BRIDGE: Executes order on local MT5 via Python `MetaTrader5` package
[5] CLIENT BRIDGE: Reads updated account equity
[6] CLIENT BRIDGE: POSTs to backend: /api/bridge/sync
    → {"client_id": "abc", "api_key": "...", "equity": 10050, "positions": [...]}
[7] BACKEND: Writes to /client_results/{client_id}/performance.json
[8] FILE WATCHER: Detects change, broadcasts to browser:
    → {"type": "client_equity", "client_id": "abc", "data": {...}}
[9] BROWSER: Updates the specific user's dashboard chart.
```

### Flow B: The Master Equity (Master Hub → Landing Page)

This is how the landing page shows proof of performance.

```
[1] MASTER HUB: Every 5s, reads master account equity from MT5
[2] MASTER HUB: POSTs to backend: /api/master/sync
    → {"equity": 15200, "balance": 15000, "initial_capital": 10000}
[3] BACKEND: Writes to /master_results/performance.json
[4] FILE WATCHER: Detects change, broadcasts:
    → {"type": "master_equity", "data": {...}}
[5] LANDING PAGE (unauthenticated): Receives the event (or polls /api/public/master-equity)
[6] Landing page hero section renders the Master Equity Curve.
```

---

## 4. 🔌 The Bridge Protocol (Critical Interface)

The Bridge Client is a lightweight executable (Python or Node) the customer installs. It needs a clear contract.

### 4.1 Client → Backend: Registration

When a customer first installs the bridge:
1. They authenticate via the browser (OAuth or API key).
2. The bridge POSTs to `/api/bridge/register` with `{"client_id": "...", "version": "1.0.0"}`.
3. Backend returns `{"bridge_token": "..."}` which the bridge stores locally.
4. All future requests include `Authorization: Bearer {bridge_token}`.

### 4.2 Client → Backend: Sync Loop

Every 3 seconds, the bridge sends:
```json
POST /api/bridge/sync
{
  "equity": 10050.50,
  "balance": 10000.00,
  "open_positions": 2,
  "positions": [
    {"ticket": 111, "symbol": "EURUSD", "action": "BUY", "pnl": 30.50},
    {"ticket": 112, "symbol": "GBPUSD", "action": "SELL", "pnl": 20.00}
  ],
  "initial_capital": 10000.00,
  "currency": "USD",
  "latency_ms": 45
}
```

The backend writes this to `/client_results/{client_id}/performance.json`. The file watcher broadcasts it.

### 4.3 Backend → Client: Signal Broadcast

The Master Hub pushes over a WebSocket (or the client polls `/api/bridge/signals`):

```json
{
  "type": "signal",
  "id": "sig_123",
  "action": "BUY",
  "symbol": "EURUSD",
  "entry_price": 1.0500,
  "stop_loss": 1.0450,
  "take_profit": 1.0600,
  "lot_size": 0.10,
  "strategy": "Scalping DMI+MACD",
  "expires_at": "2026-10-31T10:00:30Z"
}
```

The bridge must:
1. Validate the signal hasn't expired.
2. Check the user's risk settings (max lot, allowed symbols).
3. Execute on MT5.
4. Report back: `POST /api/bridge/ack {signal_id, ticket, fill_price, slippage}`.

### 4.4 Bridge → Backend: Trade Lifecycle

The bridge reports each trade's state changes:
```json
POST /api/bridge/trade
{"type": "open", "ticket": 111, "symbol": "EURUSD", "entry_price": 1.0500, "filled_at": "..."}

POST /api/bridge/trade
{"type": "close", "ticket": 111, "exit_price": 1.0600, "pnl": 100.00, "closed_at": "..."}

POST /api/bridge/trade
{"type": "sl_move", "ticket": 111, "new_sl": 1.0550, "reason": "breakeven"}
```

The backend persists these to `/client_results/{client_id}/trades.json`.

---

## 5. 📊 Data Persistence (Multi-Tenant)

### 5.1 Directory Structure

```
live_results/
├── master/
│   ├── performance.json      ← Master equity (for landing page)
│   ├── trades.json           ← Master trades
│   └── signals.json          ← Signal history
└── clients/
    ├── {client_id_1}/
    │   ├── performance.json  ← Client 1's equity (for their dashboard)
    │   ├── trades.json       ← Client 1's trades
    │   └── meta.json         ← Client 1's connection status, version
    ├── {client_id_2}/
    │   └── ...
    └── ...
```

### 5.2 Database Additions

New tables needed:
- `client_bridges` — registered bridge instances (client_id, user_id, api_key_hash, last_seen, version, status)
- `signals` — every broadcast signal (id, payload, sent_at, executed_count, failed_count)
- `bridge_trades` — persisted trade records (client_id, ticket, symbol, pnl, opened_at, closed_at)

### 5.3 WebSocket Routing

The single `/ws/live` endpoint now multiplexes:
```json
// Public channel (landing page):
{"type": "master_equity", "data": {...}}

// Per-user channel (after auth):
{"type": "client_equity", "client_id": "abc", "data": {...}}
{"type": "client_trade", "client_id": "abc", "data": {...}}

// Admin only:
{"type": "bridge_status", "client_id": "abc", "connected": true}
```

**Auth on WebSocket is now required.** The current unauthenticated WS is unacceptable — one user could see another's equity. Fix: `/ws/live?token={jwt}`.

---

## 6. 🎯 UI Clarifications

### 6.1 Landing Page (Public)
- **Hero section:** Marketing copy + CTA
- **Below hero:** **Master Account Equity Curve** (live, animated) with a badge: *"Live performance of the GenX Master Account — same signals you receive"*
- **Below that:** Pricing, Features, FAQ
- **No authentication required** to view the master equity.

### 6.2 Client Dashboard (Authenticated)
- **Overview:** The client's own equity curve (from their bridge)
- **Performance:** Their own KPIs (Sharpe, drawdown, win rate)
- **Trades:** Their own trade history (synced from their bridge)
- **Bridge status indicator:** Green "CONNECTED" / Red "DISCONNECTED" with last sync timestamp
- **If the bridge disconnects:** The chart freezes but stays visible (as you specified)

### 6.3 Admin Dashboard (Authenticated, role=admin)
- **Users:** Manage subscriptions
- **Bridges:** See all connected client bridges, force disconnect, view versions
- **Signals:** Broadcast history, execution rate
- **Master:** Adjust master account settings

---

## 7. 🛠️ Implementation Priorities

| Priority | Task | Owner |
|:---|:---|:---|
| **P0** | Add `client_bridges` table + `/api/bridge/*` endpoints | Backend |
| **P0** | Build the **Bridge Client** (Windows executable) | Engine/Bridge Engineer |
| **P1** | WebSocket auth + per-user channel isolation | Backend |
| **P1** | Landing page master equity chart | Frontend |
| **P2** | Per-client equity in dashboard (already exists, needs to read from `/clients/{id}/`) | Frontend |
| **P2** | Admin bridge management UI | Frontend |
| **P3** | Persistent equity history (daily snapshots) | Backend |

---

## 8. 🚨 Design Principles (Do Not Violate)

1. **The bridge is a slave.** It executes signals from the master. It never makes trading decisions.
2. **Client equity is private.** No client should ever see another client's equity, even accidentally.
3. **Master equity is public.** It is the marketing proof.
4. **Disconnection is graceful.** If the bridge dies, the chart freezes but doesn't clear. The dashboard shows "DISCONNECTED" but retains the last-known state.
5. **The bridge is stateless on the client PC.** All state lives on the VPS. If the PC crashes and reconnects, it should reconcile positions from MT5 and resume.
6. **Signals are idempotent.** If a signal is delivered twice (reconnect race), the bridge must not execute twice. Use signal `id` + local dedup cache.

---

## 9. 🧪 Testing the Bridge Protocol

### Test 1: Simulate a client
```bash
# Register a fake bridge
curl -X POST https://genx.vortech.markets/api/bridge/register \
  -H "Authorization: Bearer {jwt}" \
  -d '{"version": "1.0.0"}'
# → {"bridge_token": "bt_abc123", "client_id": "..."}

# Sync equity
curl -X POST https://genx.vortech.markets/api/bridge/sync \
  -H "Authorization: Bearer bt_abc123" \
  -d '{"equity": 10050, "balance": 10000, "open_positions": 0}'

# Expected: dashboard for that user shows a new point on the chart.
```

### Test 2: Signal delivery
```bash
# Master broadcasts (simulated)
curl -X POST https://genx.vortech.markets/api/admin/signal \
  -H "Authorization: Bearer {admin_jwt}" \
  -d '{"action":"BUY","symbol":"EURUSD","entry":1.05,"sl":1.04,"tp":1.06}'

# Expected: bridge clients receive the signal via WS.
```

### Test 3: Disconnection
1. Kill the bridge process.
2. Dashboard shows "DISCONNECTED" within 10s.
3. Chart freezes but stays visible.
4. Restart bridge → chart resumes within 5s.

---

## 10. 🎯 Final Words

The platform is now a **signal distribution network**. Your competitive moat is:
1. The quality of the Master Hub's signals (driven by Market DNA + genetic optimisation).
2. The reliability of the bridge clients (execution speed, error handling).
3. The transparency of the master equity (public proof).

Every architectural choice from here should reinforce this hub-and-spoke model. When in doubt, ask: *"Does this decision make the master-to-client pipeline faster, safer, or more transparent?"*

---

**The map is clear. Build the bridge.** 🧬