# GenX desktop and mobile releases

## 1.0.6 bridge status fix

The desktop dashboard no longer repeats the MT5 balance/equity already shown
in the performance overview, and bridge startup status distinguishes connecting
from disconnected. If the bridge worker exits, the controls show its exit code
and last reported error or disconnect reason. The Windows build is emitted to
`release-genx-v106/` to preserve earlier release artifacts.

## 1.0.4 local frontend candidate

This candidate packages the production-v3 Next.js frontend as a local
standalone server. It proxies HTTP API requests to `https://genx.vortech.markets`
and uses the production WebSocket feeds and bridge endpoint. It does not deploy
the frontend or backend to the VPS.

The side-by-side Windows test installer uses the distinct app ID
`com.vortech.genx.localtest` and product name `GenX Local Test`. It installs
separately from GenX and uses separate app data; it does not upgrade or remove
the legacy installation. The packaged candidate uses the isolated
`genx-desktop-localtest` user-data directory. Its unsigned installer is written to
`release-local-test/` so existing release artifacts are not overwritten.

## 1.0.2 candidate

The desktop shell now matches the production-v3 frontend branch and exposes the
local MT5 bridge account overview through the production Electron preload API.
Desktop bridge tests pass for the active runtime contract. The client remains
dry-run only until a separately authorized execution deployment is proven.

The Windows app uses Electron. Android and iOS use Capacitor and load the live
site at `https://genx.vortech.markets`; frontend changes therefore do not need
to be repackaged.

## Windows

Run `npm run dist:win` on Windows to build the adjacent production-v3 frontend
and create an unsigned NSIS installer under `release-local-test/`. The build
requires the `genx-website-production-v3` folder beside `genx-desktop`. Code
signing and store submission require the relevant certificate and account.

Windows builds bundle CPython 3.14.10 (64-bit), `MetaTrader5`, and `websockets`
inside the app resources. The CPython archive is downloaded from python.org
during the build and checked against its published SHA-256; bridge wheels are
staged for CPython 3.14 before packaging. The build machine needs the Windows
Python launcher and Python 3.14. At runtime, **Install bridge dependencies**
verifies the bundled interpreter and imports without requiring Python on the
customer's PATH or an internet connection. Development-only setup can still
select a local 64-bit Python 3.10-3.14 runtime.

The Windows app includes a local **GenX → MT5 Bridge…** panel. Press
**Install bridge dependencies** once to verify the bundled MetaTrader5 and
WebSocket packages. After successful verification,
the client initializes and detects the default logged-in MT5 terminal
automatically; **Detect current MT5 account** remains available to retry. This
probe is read-only and submits no orders. Then enter the GenX bridge username,
password, and license in the panel. The password is SHA-256 hashed in memory
and the resulting bridge credential is encrypted with Windows secure storage.

The client starts with automatic trading **off** on every app launch. Once the
bridge is authenticated and risk configuration is received, the signed-in
dashboard's explicit toggle enables the existing risk-checked MT5 execution
path for demo accounts. A live account additionally requires a visible
confirmation each time trading is enabled in that app session; the bridge
worker independently enforces this confirmation. Risk caps are 0.25% equity
per trade, at most 3 open positions, and a 1% daily equity-loss stop. The daily
stop is measured from the first local MT5 equity snapshot captured for each
calendar day; if the desktop client starts mid-day, that starting point is not
the broker's midnight equity. Turning automation off stops new entries while
close/stop-loss management for mirrored positions continues after live
confirmation for that session. Successful local packaging does not prove that
the deployed bridge endpoint is reachable or correctly configured. The
production WebSocket bridge and this candidate's startup path still need
end-to-end verification before connecting a live account.

The current 1.0.8 side-by-side candidate intentionally retains the
`com.vortech.genx.localtest` app ID and `genx-desktop-localtest` user-data path.
Do not change these to production identity until a release is explicitly
approved. A production identity change must also provide a reviewed migration
for encrypted credentials and local bridge state; changing `userData` without
one makes the existing local-test settings appear lost.

The signed-in dashboard also opens a read-only **Admin monitoring** window with
local bridge/account status, current MT5 positions, risk state, and recent
signals/acknowledgements/errors. Its activity history is held in memory for the
current app session and is not an authoritative server-side audit log.

Desktop startup diagnostics are written to `startup.log` in the app's
Electron user-data directory. Early bootstrap and uncaught startup failures
are also written to `genx-desktop-bootstrap.log` in the Windows temporary
directory. A failed frontend load or rejected Electron-ready startup is
reported in a visible error dialog instead of leaving the main window hidden.

## Android

1. Install Android Studio, its Android SDK, and a supported JDK.
2. Create the Android app in OneSignal, configure its Firebase credentials,
   and put the public OneSignal App ID in `mobile/onesignal.config.json`.
3. Run `npm run cap:add:android` once, then `npm run build:android`.
4. Configure Android release signing locally in Gradle; do not commit a
   keystore or signing passwords.

`build:android` creates an unsigned release APK. Use
`npm run build:android:bundle` to create an unsigned Play bundle. A signed APK
or Play bundle requires local signing configuration and Google Play account
setup.

## iOS

1. On a Mac, install Xcode and CocoaPods.
2. Create the iOS app in OneSignal, configure APNs, and use the same public
   OneSignal App ID in `mobile/onesignal.config.json`.
3. Run `npm run cap:add:ios` once, then `npm run cap:sync:ios`.
4. Open the generated `ios/App/App.xcodeproj` in Xcode, select the
   `com.vortech.genx` team, configure signing, archive, and upload.

The iOS project cannot be built or signed on Windows. Apple Developer program
membership and APNs credentials are required for distribution.

## Push notifications

The mobile bootstrap asks for permission only after the user selects
**Enable notifications**. If the OneSignal App ID is empty, the app goes
straight to the production site without enabling push. Android also requires
`google-services.json` from the configured Firebase project; keep that file and
all signing/provider secrets out of source control.

This client setup registers device subscriptions with OneSignal. Sending
account-specific notifications from GenX's backend still requires server-side
OneSignal credentials and a defined set of notification events/recipients.
