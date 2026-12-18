# GENX_HANDOFF.md

**Snapshot:** 2026-12-02 (runtime blocker verified and local candidate rebuilt)  
**Release status:** Not approved for customer release.  
**Scope:** Operator publisher, FastAPI bridge hub, Electron/Python MT5 client.

## 1. Executive Summary

GenX distributes confirmed operator-side trade events to licensed client terminals:
  
- **Operator / publisher:** Runs the GenX engine against an MT5 terminal and publishes confirmed entry, close, and stop-loss events.
- **Client:** Runs GenX Desktop (Electron) and its Python bridge against a client's MT5 terminal. It authenticates a license, receives mapped signals, applies client-side risk checks, and reports execution acknowledgements.

The goal is reliable, auditable, duplicate-safe fanout from operator execution to eligible client terminals, with an explicit client opt-in and demo-only execution safeguards. Publisher ACK is not proof of client receipt or a filled MT5 order; verify each stage independently.

### Source map

- Website/backend: `C:\Users\PC\GenomeX\genx-website-production-v3`
- Rebuild/operator: `C:\Users\PC\GenomeX\genx`
- Desktop: `C:\Users\PC\GenomeX\genx-desktop-recovery-20261119`
- Deprecated legacy tree: `C:\Users\PC\GenomeX\genx-website-production-v3\production`

Key files include `backend\app\main.py`, `backend\app\bridge_ops.py`, `operator_pc\run_operator.py`, `operator_pc\publisher_outbox.py`, `operator_pc\engine_uploader.py`, `bridge\bus_consumer.py`, Desktop `main.js`, `preload.js`, and `bridge-runtime\bridge_client.py`.

## 2. System Architecture

```text
Operator MT5 / GenX engine
  -> genx.signal_bus (process-local queue)
  -> SQLite PublisherOutbox (durable message_id + serialized payload)
  -> wss://genx.vortech.markets/ws/engine (GENX_ENGINE_TOKEN)
  -> FastAPI bridge runtime (one worker; process-local BUS and client registry)
  -> per-license symbol mapping and allowlist
  -> wss://genx.vortech.markets/bridge/ (client license/device/account auth)
  -> Electron main process
  -> Python bridge worker
  -> client MT5 terminal
  -> client ACK / exit event
  -> backend delivery and activity records
  -> Bridge Operations dashboard
```

### Exact WebSocket paths

- **Publisher:** `wss://genx.vortech.markets/ws/engine`
- **Client:** `wss://genx.vortech.markets/bridge/`

**Correction:** The current FastAPI route and Desktop `BRIDGE_URL` use `/bridge/`; the client path is **not** `/ws/bridge`. Do not configure clients against `/ws/bridge` unless a separately verified proxy rewrite is introduced.

### Delivery semantics

1. The operator adapter observes a successful MT5 operation and writes the order to the durable publisher outbox.
2. The uploader sends an `EngineOrderMsg` with a stable `message_id`.
3. FastAPI deduplicates publisher messages, fans out to currently connected and eligible clients, commits delivery state, then ACKs the publisher. A retryable failure returns NACK.
4. `BusConsumer` applies each client's allowlist and canonical-to-broker symbol mapping before sending.
5. The client independently checks opt-in, demo-account status, trade permission, risk limits, position limits, and local position correlation before execution.
6. Client ACK/exit messages update the backend event ledger and the operator dashboard.

An ACK from `/ws/engine` means the backend completed its fanout attempt and committed the publisher message. It does **not** mean any client was connected, accepted the signal, or filled an MT5 order. A zero-recipient fanout can be ACKed and recorded as `no_recipients`.

The API router is prefixed `/api/bridge/operator`; it includes license issue/rotate/revoke/suspend, risk settings, client management, overview, and paginated `/events`. Symbol mappings are stored per license in `bridge_license_symbol_mappings`.

## 3. Security & Constraints (CRITICAL)

### Single-worker VPS constraint

The broadcast bus, client registry, consumer, and publisher lock are process-local. The current VPS deployment is expected to run **one FastAPI/Gunicorn worker**. With multiple workers, the publisher can land on worker A while the client is connected to worker B; A's in-memory bus cannot see B's client. An HTTP success or publisher ACK would not prove client delivery.

- Keep `genx-backend.service` at one worker.
- Verify the actual `ExecStart` after every deployment.
- Do not scale workers until the bus, registry, and coordination are moved to shared infrastructure (for example Redis pub/sub) and multi-worker tests pass. Sticky sessions alone are not an equivalent fix.

### Electron boundary

Current `main.js` sets `contextIsolation: true`, `nodeIntegration: false`, `sandbox: true`, and `webSecurity: true`. Preserve these settings. Renderer code must use the narrow methods exposed through `preload.js`/`contextBridge`; never expose `ipcRenderer`, Node APIs, tokens, or arbitrary filesystem access to the page.

### Trading and credentials

- This software can submit orders and modify/close MT5 positions. Test only with a dedicated **demo** terminal/account.
- Client execution remains demo-only and requires the user to explicitly enable automatic trading. Connecting the bridge must not be treated as trading consent.
- `run_operator.py --live` selects operator/publisher live mode; it does not override the client's demo-only execution guard.
- Licenses are bound to account/device information. A different MT5 login/server requires an appropriately issued license; account mismatch is an authentication rejection.
- `GENX_ENGINE_TOKEN` is read by the backend from its service environment and supplied to the operator through its process environment. Never put token values in source, shell transcripts, tickets, or this handoff.
- Desktop license settings are encrypted in Electron `safeStorage` under the app's user-data directory. `live_config_interactive.json` is not the Desktop bridge credential store; do not copy credentials from it into documentation.
- Do not disable daily/per-trade/position/symbol/demo checks to make an E2E pass. Current Desktop allows a local daily-stop override, including Off; Off bypasses only that one daily equity stop.

### Multiple-client limitation

One Desktop process has one bridge worker, one saved license/terminal path, and one shared SQLite bridge state. The packaged app also uses a fixed `genx-desktop-localtest` user-data path. Multiple app copies on one Windows account would therefore not be isolated. Do not use parallel app launches as a multi-client simulator. Use distinct isolated profiles/VMs or implement worker-per-profile isolation, including separate config, database, terminal data directory, and license.

## 4. Current State & Recent Changes

### Components

| Component | Current state |
|---|---|
| Website/backend | `genx-website-production-v3` is the current web/backend tree. The user reports the site is live. In the last recorded production check, `genx-backend.service` was active and unauthenticated `/api/bridge/operator/events` returned 401 rather than 404, confirming the protected route was registered. This snapshot did not re-probe production. |
| VPS runtime | Single-worker operation is a hard requirement. The service uses `/home/administrator/genx_website/backend/.env`; do not print or copy its secrets into logs. Re-check worker count and active timestamp after deployment. |
| Rebuild/operator | Source is under `C:\Users\PC\GenomeX\genx`. `run_operator.py` wires a durable `PublisherOutbox`, uses wildcard tier `*` for the approved all-tier fanout, and passes configured risk to the publisher. Outbox rows remain pending until matching ACK; retry uses the same message ID. |
| Backend audit/fanout | Source has license mapping, publisher idempotency, delivery summaries, structured `BridgeSignalEvent` events, and authenticated paginated `/api/bridge/operator/events`. Event/delivery history retention is 30 days; publisher idempotency rows are not removed by that pruning function. The dashboard refreshes activity periodically and supports loading older events. |
| Desktop | `package.json` currently says **1.0.8**, not 1.0.6. The current local unpacked candidate is `C:\Users\PC\GenomeX\genx-desktop-recovery-20261119\release-python-runtime-verify\win-unpacked\GenX.exe`. It bundles CPython 3.14.10 and verified MT5 wheels, is unsigned, retains the local-test identity, and has not been deployed. |

### Corrections to the supplied status

- **Version:** 1.0.6 is stale relative to the current Desktop source. Freeze and identify the intended release artifact before signing; do not sign an old `release-genx-v106` directory just because its name looks correct.
- **Historical crash:** The current `main.js` close handlers declare `(code, signal)` before using `signal`. The historical `ReferenceError: signal is not defined` is addressed in current source; line numbers have moved.
- **Bridge URL:** The actual client path is `/bridge/`, not `/ws/bridge`.
- **Signing/app identity:** `forceCodeSigning` is true in `package.json`, but no Azure Trusted Signing integration was found in the Electron package/scripts inspected. Local verification used an explicit command-line override to disable signing. The current package also carries `appId: com.vortech.genx.localtest`, a local-test user-data directory, and a production `BRIDGE_URL`; verify these identities/configuration before producing a customer release.
- **MT5 Python runtime:** The pinned `MetaTrader5==5.0.6180` package provides Windows x64 wheels through CPython 3.14, not 3.15. The selected customer-release approach bundles CPython 3.14.10 and `MetaTrader5`/`websockets` dependencies. `scripts/prepare-bridge-python.ps1` downloads the official x64 embeddable distribution, checks its published SHA-256, stages CPython 3.14 wheels, and verifies imports before packaging. The packaged app always uses this runtime and the UI button verifies it offline; it does not depend on the customer's Python PATH or an old per-user venv. The packaged runtime passed import/self-checks locally; MT5 terminal detection and the full package remain to be verified on a clean VM.
- **User-data identity:** `com.vortech.genx.localtest` and `genx-desktop-localtest` are intentional for the current side-by-side candidate. Do not change to production identity without an approved migration for encrypted credentials and local bridge state.
- **Local simulation:** The prior local Bridge Operations preview used synthetic API data. The Electron executable itself was not launched for that preview. The frontend build's local API-origin override does not change `main.js`'s bridge WebSocket URL; do not assume an Electron launch is isolated from production.
- **Worktree provenance:** `genx-website-production-v3` has many modified and untracked files, including bridge backend/UI files. The `genx` and Desktop paths did not report as Git roots in this environment. No clean release commit/hash was established. Do not blanket-stage, reset, or deploy these worktrees.

### Outbox, ACK/NACK, mapping, and audit details

- `genx/operator_pc/publisher_outbox.py` persists messages in SQLite. `engine_uploader.py` requires this durable outbox for production transport, replays pending frames with their original message IDs, marks matching ACKs complete, and retains/retries retriable NACKs with backoff.
- Backend `bridge_publisher_messages` uniquely identifies `(publisher_id, message_id)` and supports replay ACKs without re-fanout after a completed publisher message.
- License mappings translate canonical engine symbols to actual client broker symbols (for example `EURUSD=EURUSD.m` or `EURUSD=EURUSD.raw`). The mapped symbol must exist in the target MT5 terminal and remain within that license's allowlist.
- The event ledger records publisher receipt/replay/errors, fanout result/counts, per-client delivery, client ACK, and client exit. Audit details should remain structured and allowlisted; do not persist raw credentials or full protocol secrets.
- The Desktop client persists signal deduplication and position correlation locally and reports fill/reject details. `master_ticket` is required for correlating publisher positions with client-side close/SL operations.
- The operator configuration has been reported at 2.5% entry risk, while the backend license cap is 2.0% and the Desktop also caps applied risk. Reconcile this mismatch before E2E; do not silently raise client caps.

### Validation snapshot

These are targeted local results, not the three production E2E proofs:

- Backend: `tests/test_bridge_ops.py` - **18 passed** with `PYTHONPATH` set to the GenomeX parent. There are SQLAlchemy `datetime.utcnow()` deprecation warnings.
- Operator/bridge: **237 passed** (`python -m pytest -q tests`). Reverse-entry coverage now verifies the MM wrapper does not duplicate publication and the engine adapter publishes exactly one confirmed reverse DEAL. The stale auth helper default was fixed by requiring the positive MT5 account ID and reading it from `mt5.account_info()` in the standalone client.
- Desktop bridge client: **24 passed** (`npm run test:bridge`).
- Desktop frontend/dashboard tests: **8 passed** (`npm run test:dashboard`); Next.js production build/type validation succeeded.
- MT5 runtime and packaging: official CPython **3.14.10** x64 archive hash verified; bundled `MetaTrader5 5.0.6180`, `websockets 16.1.1`, and NumPy imports verified. The unpacked 1.0.8 candidate contains the runtime; its offline verification script succeeds without creating a per-user venv, and packaged frontend contains the “Verify MT5 runtime” label. Packaged startup now errors rather than falling back to an old per-user Python environment. The candidate is unsigned and has not been tested on a clean VM; this does not prove MT5 terminal detection.
- Frontend: Next.js production build/type validation succeeded.
- No three-way VPS/operator/MT5 E2E proof has been completed in this snapshot.

## 5. Immediate Next Steps (The Gate)

Do not skip or reorder these gates.

### Gate 0 - Freeze the release candidate

1. Reconcile the requested 1.0.6 release with current Desktop source version 1.0.8.
2. Establish the canonical Git checkouts/branches for `genx` and Desktop, review all dirty website/backend/frontend changes, and create an immutable release commit/artifact.
3. Reverse mirroring and the Python runtime blocker are addressed in local source. Freeze the tested sources and rerun suites from that frozen release candidate; then verify MT5 detection on a clean VM with no Python installed.
4. Confirm the production app ID, user-data directory, bridge URL, API origin, and version metadata. No `localtest` identity or unintended production endpoint should leak into the release.

### Gate 1 - Sign the selected Windows release

1. Configure Azure Trusted Signing in an approved CI/release environment; keep credentials out of the repo and command history.
2. Build the exact frozen release version with `forceCodeSigning: true`.
3. Verify `Get-AuthenticodeSignature` reports `Status: Valid` and the expected signer. Check the signed installer and installed executable.
4. Unsigned binaries trigger SmartScreen warnings and are not release candidates.

### Gate 2 - Verify MT5 detection on a clean Windows VM

Use a VM with no inherited GenX/Python/MT5 state. Test at least:

1. App first launch and offline dependency import verification on a clean machine with no Python installed; also confirm an existing Python 3.15 install does not override the bundled 3.14 runtime.
2. MT5 absent, then MT5 installed but not logged in.
3. Logged-in demo terminal auto-detection and explicit terminal-path selection.
4. Account details detected read-only; no order is submitted by detection.
5. Restart/reconnect preserves encrypted license/path settings, but automation remains off until the user explicitly enables it.

### Gate 3 - Run the three E2E proofs

Run only with dedicated demo accounts, a controlled symbol mapping, low configured risk, and an operator watching both terminals.

1. **Happy path:** Publish one confirmed operator entry. Verify publisher receipt, fanout recipient count, mapped client symbol, client MT5 fill/reject, client ACK details, source-ticket correlation, and the corresponding UI events. A publisher ACK alone does not pass this proof.
2. **Lost-ACK retry:** Drop the publisher connection after the backend commits fanout but before the operator receives ACK. Reconnect and verify the same `message_id` is replayed, the backend re-ACKs idempotently, and the client does not execute a duplicate.
3. **Offline replay:** Define the offline side explicitly. The current durable outbox supports **publisher offline/unacknowledged replay** after reconnect. The backend ACKs a completed fanout even if it had zero recipients; a durable server queue for a client that was offline during fanout has not been established here. Do not claim client-offline replay unless that behavior is implemented and proved separately.

For each proof, preserve timestamped operator logs, backend event rows, client logs, and sanitized MT5 screenshots/position history. Never include license keys, tokens, or account passwords in the evidence bundle.

## 6. Known Landmines & Pitfalls

- **Multi-worker FastAPI breaks in-memory fanout.** Keep one worker until shared bus/registry infrastructure exists.
- **`/bridge/` is the client path.** `/ws/bridge` is not the route in current source.
- **Operator ACK is not client execution.** Check per-client delivery and client ACK/fill.
- **Offline client is not durable delivery.** The publisher outbox protects publisher-to-VPS messages; it is not a VPS queue for disconnected client terminals.
- **Broker suffixes matter.** Map each canonical symbol to the actual broker symbol (`.m`, `.raw`, etc.); validate using the connected demo terminal, not assumptions.
- **Unsigned SmartScreen warnings are expected.** Do not distribute unsigned verification artifacts.
- **`forceCodeSigning: true` is intentional.** The local build override is for verification only; never commit or use it for production signing.
- **Do not run multiple Desktop copies as multiple clients.** They currently share configuration/state paths.
- **Do not interpret `--live` as permission for client real-money execution.** Client execution remains demo-only.
- **`production/` is deprecated.** Use the current `genx` rebuild and `genx-website-production-v3` backend/frontend trees.
- **Avoid stale build folders.** There are several historical `release-*` directories. Verify package version, app ID, API origin, bridge URL, signature, and build timestamp from the artifact itself.
- **Dirty source tree is not a release artifact.** No blanket `git add`, `git reset`, or full-tree copy to production.

## 7. Runbooks (How-To)

Commands below assume Windows PowerShell locally, Bash on the VPS, and the paths listed at the top. They do not contain or set secret values.

### 7.1 Backend tests

The backend tests import the sibling `genx` package; set `PYTHONPATH` explicitly:

```powershell
$env:PYTHONPATH = 'C:\Users\PC\GenomeX'
Set-Location 'C:\Users\PC\GenomeX\genx-website-production-v3\backend'
python -m pytest -q tests\test_bridge_ops.py
```

Run the backend suite before release:

```powershell
$env:PYTHONPATH = 'C:\Users\PC\GenomeX'
Set-Location 'C:\Users\PC\GenomeX\genx-website-production-v3\backend'
python -m pytest -q tests
```

### 7.2 Operator/bridge tests

```powershell
Set-Location 'C:\Users\PC\GenomeX\genx'
python -m pytest -q tests
```

The targeted operator/bridge suite was included in the passing full test run for this snapshot:

```powershell
Set-Location 'C:\Users\PC\GenomeX\genx'
python -m pytest -q tests\test_publisher_outbox.py tests\test_engine_uploader.py tests\test_engine_adapter.py tests\test_mm_bus_adapter.py tests\test_bus_consumer.py tests\test_client_registry.py tests\test_bridge_server.py tests\test_bridge_transport.py tests\test_engine_endpoint.py tests\test_protocol_engine.py
```

### 7.3 Desktop tests and local unsigned build

```powershell
Set-Location 'C:\Users\PC\GenomeX\genx-desktop-recovery-20261119'
npm ci
npm run test:bridge

Set-Location 'C:\Users\PC\GenomeX\genx-website-production-v3\frontend'
npm ci

Set-Location 'C:\Users\PC\GenomeX\genx-desktop-recovery-20261119'
npm run pack:win:verify
```

The verification command prepares the bundled CPython 3.14.10 runtime and MT5 wheels, builds the frontend, and deliberately creates an **unsigned local verification build**. The build host must have Python 3.14 and the Windows Python launcher. It is not a release command. `npm run pack:win` uses the package's enforced signing configuration and fails when no signing identity is configured.

For a frontend-only local API build, set the origin before `npm run build:frontend`:

```powershell
$env:GENX_API_ORIGIN = 'http://127.0.0.1:8000'
npm run build:frontend
Remove-Item Env:GENX_API_ORIGIN
```

This override affects the frontend API origin only. `main.js` still has the production bridge URL; do not use the packaged Electron app as an isolated local bridge simulator until that URL is safely configurable.

To inspect an artifact signature:

```powershell
Get-AuthenticodeSignature 'C:\Users\PC\GenomeX\genx-desktop-recovery-20261119\release-handoff-verification\win-unpacked\GenX.exe' |
  Format-List Status,StatusMessage,SignerCertificate
```

### 7.4 Backend deployment and verification

There is no verified one-command full-tree deploy script in the checked workspace, and the website/backend worktree is dirty. Deploy only an approved release artifact using the team's reviewed file-transfer/release procedure; do not `git pull` or copy the current worktree wholesale.

For a reviewed **single-file `bridge_ops.py` hotfix only**, this is a bounded manual transfer example, not a verified full-release deployment system. First place the approved file in an immutable release directory; do not point the command at the current dirty worktree. This does not deploy other backend or `genx` files.

```powershell
$source = '<absolute path to approved release copy of bridge_ops.py>'
Get-FileHash $source -Algorithm SHA256
scp $source genx-vps:/tmp/bridge_ops.py
ssh -t genx-vps
```

In the VPS SSH shell:

```bash
set -eu
TARGET=/home/administrator/genx_website/backend/app/bridge_ops.py
STAMP=$(date +%Y%m%dT%H%M%S)
BACKUP="${TARGET}.backup-${STAMP}"
sudo cp -p "$TARGET" "$BACKUP"
sha256sum /tmp/bridge_ops.py
# Compare this SHA-256 with the local Get-FileHash result before proceeding.
sudo cp /tmp/bridge_ops.py "$TARGET"
sudo chown --reference="$BACKUP" "$TARGET"
sudo chmod --reference="$BACKUP" "$TARGET"
sudo systemctl restart genx-backend.service
sudo systemctl is-active genx-backend.service
systemctl show genx-backend.service -p ActiveEnterTimestamp -p MainPID -p ExecStart --no-pager
```

For a multi-file release, use an approved immutable release artifact and a complete deployment procedure; do not extend the single-file example by copying arbitrary directories.

After approved backend files are staged on the VPS, the route check is:

```powershell
curl.exe -i https://genx.vortech.markets/api/bridge/operator/events
```

Expected: service reports `active`; inspect `ExecStart` and confirm exactly one worker; the unauthenticated events request should return 401 (not 404). A 401 proves route registration only, not authorized event-feed correctness or fanout.

### 7.5 Operator launch

From the GenomeX parent directory, after securely provisioning `GENX_ENGINE_TOKEN` in the process environment:

```powershell
Set-Location 'C:\Users\PC\GenomeX'
python -m genx.operator_pc.run_operator --live
```

The runner requires an authenticated `/ws/engine` connection and durable publisher outbox. Confirm its database path and pending/ACKed rows from local diagnostics; never print the token.

### 7.6 Azure signing

Azure Trusted Signing is a release gate, not configured by the local unsigned-build override. Wire signing in the approved CI/release pipeline, retain `forceCodeSigning: true`, sign the exact frozen version, and verify the signature before distributing. Do not add signing secrets or certificate material to this document or the repository.
