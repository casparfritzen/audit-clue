# Audit Clue Workbench — native iOS / iPadOS

Audit Clue is a native SwiftUI workbench for iPhone and iPad running iOS 18 or later. Use the switcher in Schemes to choose the case shown across Schemes, Evidence and Sign-off. An iPhone pushes each selected scheme or file onto its navigation stack. In wide iPad windows the list stays beside the selected detail, with checks and exhibits visible together.

Practice and Final read the configured FastAPI backend. New cases store their evidence on the device under the signed-in account. The server contract currently supports scheme analysis for Practice and Final only.

## Build and run

The generated `AuditClue.xcodeproj` is committed, so a clean clone opens in Xcode directly.
After you add or remove Swift files, regenerate it from `project.yml`:

```bash
cd ios
xcodegen generate
```

Use a simulator dedicated to Audit Clue. Copy its UDID from the listing, then build and run the tests from `ios/`:

```bash
xcrun simctl list devices available
AUDIT_CLUE_SIMULATOR_ID="<Audit Clue simulator UDID>"
xcodebuild -project AuditClue.xcodeproj -scheme AuditClue \
  -destination "id=$AUDIT_CLUE_SIMULATOR_ID" -derivedDataPath build test
xcrun simctl install "$AUDIT_CLUE_SIMULATOR_ID" build/Build/Products/Debug-iphonesimulator/AuditClue.app
xcrun simctl launch "$AUDIT_CLUE_SIMULATOR_ID" dev.auditclue.workbench
```

Start the backend from the public repository root. The native default is port 8010. If the web quick start is already running on port 8000, open Account from the Schemes header and change the backend URL. On a physical device, use the address of the Mac running FastAPI.

```bash
PYTHONPATH=. .venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8010
```

## Sign-in

The app signs in with Google through the team Cloud Run auth server
(`Config.Auth.origin`). The server holds the OAuth client and exchanges the code itself, so the
app contains no client id, no client secret and no password.

1. "Continue with Google" opens `ASWebAuthenticationSession` (SwiftUI `webAuthenticationSession`,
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
5. An auditor with enrolled biometrics can opt in to Face ID or Touch ID. Returning to a locked workbench requires a successful system authentication. Account also controls appearance and Google sign-out. Signing out clears the Keychain session.

Token scope (`AuthScope`): `Authorization: Bearer` is attached only to HTTPS requests on
`Config.Auth.host`, port 443. The local Audit Clue backend never receives the token
(`APIClient` has no token at all), and a 401 from that backend (for example a wrong
`accuse/start-2fa` passphrase) never signs the user out. Only a 401 from the auth host does.
The app registers the `auditclue` URL scheme for the callback but has no `onOpenURL` handler, so
a link opened from outside the auth sheet cannot inject a token.

## Imported cases and evidence

Open the case switcher from Schemes and choose **New case**. Enter the client details, then add a ledger and supporting records using Files, Photos, or the document scanner. The scanner produces one PDF per scan session. The system camera requires a supported physical device.

The app checkpoints intake on this device. Reopen New case to resume after an interruption.

The app reads the selected files locally. It parses CSV, TSV, gzipped CSV and workbooks, reads PDF text with PDFKit and recognizes text in scans with Vision. Review shows counts from the imported files and asks you to confirm the source columns for Entry number and Posting date. The Evidence tab keeps source versions, extraction results and file history. A file that fails to parse remains available for inspection.

Geist, Geist Mono and Newsreader are bundled with their SIL Open Font Licenses in `AuditClue/Resources/Fonts/`. The app draws its views natively and uses SF Symbols for controls.

## Source map

| Folder | Contents |
|---|---|
| `AuditClue/Config.swift` | Backend URL, timeouts, contract bounds, check order and labels, `Config.Auth` (auth origin, paths, callback scheme, Keychain names) |
| `AuditClue/Auth/` | `AuthCallback` (callback parser), `KeychainTokenStore` (`TokenStore` + Keychain), `WebAuthenticator` (seam over `ASWebAuthenticationSession`), `AuthScope` (token-to-auth-host rule, `HTTPTransport`), `AuthService` (gate state, restore, sign-in, sign-out), `SignInView` |
| `AuditClue/API/` | `Contract.swift` (Codable models from `frontend/src/types/contract.ts`), `APIClient.swift` (async URLSession, typed errors, delivery-unknown handling) |
| `AuditClue/Evidence/` | Case intake, evidence storage and versioning, native pickers, local extraction, released records and held documents |
| `AuditClue/State/` | `Loadable`, `WorkbenchStore` (useWorkbench), `TrayStore` (useTray), `WorkbenchUIState` |
| `AuditClue/Utils/` | Ports of `utils/`: semantics, format, lead lanes, highlight, draft rules, document helpers |
| `AuditClue/Views/` | Adaptive navigation shell, scheme queue, checks and exhibits, entry drill-down, draft composer, batch sign-off, claims and account settings |
| `AuditClueTests/` | Swift Testing suites: decoding of every mock-adapter payload shape, client rules, auth callback parsing, auth state machine and token scope (stub transport, in-memory token store), and one real Keychain round trip |
| `AuditClue/Preview Content/` | `Fixtures/` JSON dumped from `frontend/src/api/mockAdapter.ts`, copied into the test bundle only (excluded from the app target), and `PreviewSupport.swift` (`#if DEBUG` previews that read the JSON from the source tree) |
| `scripts/` | `dump-mock-fixtures.ts` (regenerate fixtures), `mock-contract-server.ts` (dev-only HTTP mock) |

## Safety and honesty rules carried over from the web app

- Documents render only as plain `Text`, native grids, or raster pages from
  `/api/datasets/{ds}/pbc/documents/{doc_id}/image/{page}`. No web view renders supplied HTML.
- An uncertain PBC pull requires a meter refresh. An uncertain sign-off keeps its drafts for reconciliation. Receipt validation checks the frozen batch index and employee. A standing claim reconciles a submission only when the employee, entries and documents match.
- Final is read-only in this interface. Paid pulls and accusation submissions stay disabled. Practice keeps its server-backed PBC and sign-off controls.
- On Final, nothing reads "proven": a recorded claim reads "Filed (pending)" and an attributed
  actor reads "named".
- Loading, empty, offline (backend unreachable) and unknown values each render in plain words.

## Screenshots

The handover captures show [the iPhone scheme queue](screenshots/iphone-handoff-mock-schemes.png), [ledger-column confirmation after a local CSV import](screenshots/iphone-handoff-local-import-review.png) and [iPad checks beside the selected exhibit](screenshots/ipad-handoff-mock-checks-and-exhibits.png). The scheme and exhibit examples use the local contract mock.

`screenshots/` also contains captures from the earlier three-column interface. The file name identifies the data source:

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
