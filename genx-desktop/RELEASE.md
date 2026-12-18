# GenX desktop and mobile releases

## 1.0.4 local frontend candidate

This candidate packages the production-v3 Next.js frontend as a local
standalone server. It proxies HTTP API requests to `https://genx.vortech.markets`
and uses the production WebSocket feeds and bridge endpoint. It does not deploy
the frontend or backend to the VPS.

The side-by-side Windows test installer uses the distinct app ID
`com.vortech.genx.localtest` and product name `GenX Local Test`. It installs
separately from GenX and uses separate app data; it does not upgrade or remove
the legacy installation. Its unsigned installer is written to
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

The Windows app includes a local **GenX → MT5 Bridge…** panel. Press
**Install bridge dependencies** once to create a private Python environment
with the MetaTrader5 and WebSocket packages. Detect the logged-in terminal
account, then enter the GenX bridge username, password, and license in the
panel. The password is SHA-256 hashed in memory and the resulting bridge
credential is encrypted with Windows secure storage.

The client starts with automatic trading **off**. Enabling it allows the
existing risk-checked MT5 execution path to place and manage trades; live
accounts require an additional desktop confirmation. Use a demo account for
validation. Successful local packaging does not prove that the deployed bridge
endpoint is reachable or correctly configured.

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
