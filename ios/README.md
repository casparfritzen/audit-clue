# Audit Clue Workbench — native iOS / iPadOS

SwiftUI port of the v7 web workbench (`../frontend/src/`). It calls the same FastAPI backend
and the same CONTRACT §4 routes as the web app. The app reads from the configured backend. The test bundle and Xcode previews use JSON fixtures excluded from the app bundle.

- iOS / iPadOS 18+, SwiftUI app lifecycle, Swift 6 strict concurrency, no third-party packages.
- iPad: three columns (scheme queue | case stage | exhibit viewer). iPhone: the same columns as a stack.
- Backend URL is a setting (gear icon). Default: `http://127.0.0.1:8010`. App Transport Security
  allows plain HTTP to local network hosts only (`NSAllowsLocalNetworking`).
- A Google sign-in gate comes first. The workbench, and every call to the backend, starts only
  after a valid session (see [Sign-in](#sign-in)).

## Build and run

The generated `AuditClue.xcodeproj` is committed, so a clean clone opens in Xcode directly.
After you add or remove Swift files, regenerate it from `project.yml`:

```bash
cd ios
xcodegen generate
```

From `ios/`, build, test, and run on a simulator:

```bash
xcodebuild -project AuditClue.xcodeproj -scheme AuditClue \
  -destination 'platform=iOS Simulator,name=iPhone 17 Pro' build
xcodebuild -project AuditClue.xcodeproj -scheme AuditClue \
  -destination 'platform=iOS Simulator,name=iPhone 17 Pro' test
xcrun simctl install booted <DerivedData>/Build/Products/Debug-iphonesimulator/AuditClue.app
xcrun simctl launch booted dev.auditclue.workbench
```

Start the backend from the public repository root. The native default is port 8010. If the web quick start is already running on port 8000, select that port in the gear sheet.

```bash
PYTHONPATH=. .venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8010
```

## Sign-in

The app signs in with Google through the team Cloud Run auth server
(`Config.Auth.origin`). The server holds the OAuth client and exchanges the code itself, so the
app contains no client id, no client secret and no password.

1. "Sign in with Google" opens `ASWebAuthenticationSession` (SwiftUI `webAuthenticationSession`,
   `preferredBrowserSession: .shared`, not ephemeral) on `<origin>/auth/google?client=ios`.
   iOS first asks "AuditClue Wants to Use … to Sign In"; then Google opens in the system sheet.
   Google never runs in a `WKWebView`.
2. For an allowlisted email the server redirects to `auditclue://auth?token=…&email=…`.
   `AuthCallback.parse` reads both with `URLComponents.queryItems` and checks the scheme and host.
   A non-allowlisted email gets a 403 page inside the sheet; closing the sheet returns to the gate
   with no alert. Outside the team allowlist, explore the [simulator gallery](screenshots/) or the [web workbench](../README.md).
3. The token goes into the Keychain (`kSecClassGenericPassword`,
   `kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly`). It is never written to `UserDefaults`,
   logged or printed. `AuthCallback` redacts it in its description.
4. On launch, a saved token is checked with `GET /api/auth/me`. 200: the workbench opens and
   Settings shows the email and name. 401: the token is deleted and the gate shows. No answer
   (offline, timeout, 5xx): the token is kept and the gate shows "Can't reach the sign-in server"
   with Retry.
5. Settings › Account › Sign out deletes the token and returns to the gate.

Token scope (`AuthScope`): `Authorization: Bearer` is attached only to HTTPS requests on
`Config.Auth.host`, port 443. The local Audit Clue backend never receives the token
(`APIClient` has no token at all), and a 401 from that backend (for example a wrong
`accuse/start-2fa` passphrase) never signs the user out. Only a 401 from the auth host does.
The app registers the `auditclue` URL scheme for the callback but has no `onOpenURL` handler, so
a link opened from outside the auth sheet cannot inject a token.

## Source map

| Folder | Contents |
|---|---|
| `AuditClue/Config.swift` | All tunables: default URL, timeouts, contract bounds, check order and labels, `Config.Auth` (auth origin, paths, callback scheme, Keychain names) |
| `AuditClue/Auth/` | `AuthCallback` (callback parser), `KeychainTokenStore` (`TokenStore` + Keychain), `WebAuthenticator` (seam over `ASWebAuthenticationSession`), `AuthScope` (token-to-auth-host rule, `HTTPTransport`), `AuthService` (gate state, restore, sign-in, sign-out), `SignInView` |
| `AuditClue/API/` | `Contract.swift` (Codable models from `frontend/src/types/contract.ts`), `APIClient.swift` (async URLSession, typed errors, delivery-unknown handling) |
| `AuditClue/State/` | `Loadable`, `WorkbenchStore` (useWorkbench), `TrayStore` (useTray), `WorkbenchUIState` |
| `AuditClue/Utils/` | Ports of `utils/`: semantics, format, lead lanes, highlight, draft rules, document helpers |
| `AuditClue/Views/` | One file per web component: queue, header, case header, reading panel, document viewer, text / table / image views, entries, drill-down, draft composer, sign-off tray, 3-step sign-off, standing claims, offline panel, toast, settings |
| `AuditClueTests/` | Swift Testing suites: decoding of every mock-adapter payload shape, client rules, auth callback parsing, auth state machine and token scope (stub transport, in-memory token store), and one real Keychain round trip |
| `AuditClue/Preview Content/` | `Fixtures/` JSON dumped from `frontend/src/api/mockAdapter.ts`, copied into the test bundle only (excluded from the app target), and `PreviewSupport.swift` (`#if DEBUG` previews that read the JSON from the source tree) |
| `scripts/` | `dump-mock-fixtures.ts` (regenerate fixtures), `mock-contract-server.ts` (dev-only HTTP mock) |

## Safety and honesty rules carried over from the web app

- Documents render only as plain `Text`, native grids, or raster pages from
  `/api/datasets/{ds}/pbc/documents/{doc_id}/image/{page}`. No web view renders supplied HTML.
- A timeout on a PBC pull or on `accuse/confirm` shows "Delivery unknown" and asks the operator to
  reconcile. No document, unit count or receipt is invented.
- `/api/health` locks (`final_pbc`, `final_accuse`) show in the header. The server enforces them;
  the app also disables Pull and Review-and-send while they are on.
- On Final, nothing reads "proven": a recorded claim reads "Filed (pending)" and an attributed
  actor reads "named".
- Loading, empty, offline (backend unreachable) and unknown values each render in plain words.

## Screenshots

`screenshots/` holds simulator captures. The file name says the data source:

- `*-live-*`: the v4 contract backend on `127.0.0.1:8010` (Practice, no PBC documents held on this
  machine, Cortea not configured).
- `*-mock-*`: the same app pointed at `scripts/mock-contract-server.ts` on `127.0.0.1:8020`, which
  serves the web dev mock adapter over HTTP. Used for document, reading and sign-off screens that
  the local backend cannot fill without PBC documents.
- `*-offline-*`: the app pointed at a closed port.
- `*-auth-*`: the sign-in gate, the iOS sign-in consent prompt that the non-ephemeral session
  shows, and the gate after Cancel (no alert).

Run the mock server (dev only, never bundled):

```bash
cd ios && bun scripts/mock-contract-server.ts 8020
```
