# Local-first Finance Dashboard

A self-hosted 2026 trading dashboard with a **local SQLite source of truth** and a secure, online-editable phone dashboard. No paid synchronization provider and no cloud database.

## Requirements
- Mac with Python 3.9+ (standard library only for the server).
- Safari or Chrome on Mac and iPhone.
- For secure remote phone access, Tailscale on Mac and phone. Tailscale HTTPS serving is recommended so the phone can install the offline service worker.
- Internet connection for PDF importing: the existing Fidelity PDF importer dynamically loads PDF.js from a CDN. Previously imported data can be viewed offline.

## 1. Start on Mac

Open Terminal in this folder and run:

```bash
python3 server.py
```

On your Mac open **http://127.0.0.1:8765**. You can import Fidelity PDFs or CSV files and export backups. All saved transactions are persisted to `data/finance.sqlite3`. A public clone starts with an empty database. If a private, ignored `baseline.json` is present before the first run, it is used to seed the local database.

### CSV import format

CSV files remain local and are ignored by Git. Include a header row using these columns:

```csv
date,account,action,kind,symbol,expiry,strike,amount
2026-01-15,brokerage,buy,call,SPY,JAN 16 26,590,-125.50
2026-01-15,roth,sell,call,SPY,JAN 16 26,590,175.25
```

`account` accepts `brokerage`, `individual`, `i`, `roth`, `roth ira`, or `r`; `action` accepts buy/sell; and `kind` accepts call/put. Common aliases such as `ticker`, `side`, `type`, and `cash flow` are also accepted.

The dashboard also includes a fixed Webull historical balance of **-$1,037.00** dated August 18, 2026. It is server-enforced, included in combined totals and exports, and cannot be changed by imports or by clearing local transaction data.

## 2. Access from iPhone

The default server binds only to the Mac, not your network. For private access without opening your Mac to the public internet, use **Tailscale**:

1. Install Tailscale on both devices and sign into the same private tailnet.
2. Leave the server running on the Mac. It serves the **editable Mac dashboard on port 8765** and a separate authenticated phone dashboard on port 8766.
3. In a separate Mac Terminal, configure **Tailscale Serve HTTPS** to proxy your local service. Current Tailscale CLI typically supports:

   ```bash
   tailscale serve --bg http://127.0.0.1:8766
   tailscale serve status
   ```

   Check `tailscale serve --help` if your installed version uses different flags. Use the private `https://...ts.net` address printed by Tailscale Serve on the iPhone. Do **not** enable Tailscale Funnel, public port forwarding, or public hosting for financial data.
4. Open the HTTPS dashboard on iPhone while online, sign in with the owner password, wait until the status says **Local database · editable**, and choose **Share → Add to Home Screen**.
5. Open it once while connected, then try Airplane Mode. The service worker caches the website and localStorage caches the latest downloaded transactions. The phone continues displaying that last snapshot when offline.

### Set the phone owner password

Before opening the private phone dashboard, create its owner password locally on the Mac:

```bash
python3 server.py --set-owner-password
```

The command securely prompts for a password; it never places it in shell history or stores it as readable text. Use at least 14 characters. The phone's private Tailscale dashboard displays a sign-in page until that password is entered. After sign-in, it has the same online editing controls as the Mac dashboard. Changing the password signs out every phone session.

### Enable Face ID for offline dashboard unlock

On an iPhone running iOS 18 or later, open the private HTTPS dashboard in Safari and unlock with the existing offline password. The Face ID setup dialog appears automatically after unlock. Tap **Enable Face ID / passkey**, approve the native passkey prompt, then tap **Finish Face ID setup** and confirm again. Select **Lock dashboard and try Face ID** to verify that **Unlock with Face ID / passkey** works. On subsequent locked dashboard visits, Safari automatically starts the native passkey prompt. If Safari requires interaction or you cancel the prompt, tap **Unlock with Face ID / passkey** or enter your offline password. Open **Settings** in the dashboard tabs to enroll or replace your passkey, or turn automatic Face ID prompting on or off.

The passkey uses WebAuthn's PRF extension to encrypt the existing offline vault key. It can unlock the cached snapshot even without internet access after the dashboard has been cached. The existing offline password remains a recovery option if the passkey becomes unavailable. Use **Replace Face ID passkey** after unlocking with your password if you need to enroll a new passkey. The separate Tailscale owner sign-in still uses its password when the server session expires.

**Important:** iPhone offline support requires a secure HTTPS origin and successful initial load/service-worker installation. Safari may evict cached site data; offline storage is best-effort, not a guaranteed permanent backup. Keep the Mac SQLite database and encrypted backups as the authoritative copies.

## Data flow and permissions

```
Fidelity PDFs → Mac browser import → Mac HTTP API → Mac SQLite
                                                 ↓
                                      Tailscale HTTPS (private)
                                                 ↓
                                      signed-in iPhone browser (editable online)
                                                 ↓
                                      local cached snapshot (offline)
```

- The Mac administration service on port 8765 allows writes only from loopback. The separate phone service on port 8766 requires the owner sign-in and a per-session CSRF token before accepting writes. Never proxy port 8765 to Tailscale.
- Phone refreshes the latest saved data when opened, brought back into focus, or periodically while visible and connected.
- Offline phone view shows **last synchronized data**, not Mac changes made after disconnect; it cannot save edits until it reconnects.
- Primary data remains on Mac. A copy of transaction data is deliberately stored on your phone for offline viewing. Tailscale relays encrypted traffic when needed; it is not a finance cloud database.
- The public dashboard contains no financial baseline or account identifiers. It calculates account and combined totals from data imported into the local database.
- The PDF parser recognizes Brokerage and Roth IRA statements. It imports filled option orders from both the `Pending` and `History` sections, deduplicating rows that appear in both. Validate imported records against the source PDFs; the dashboard is not tax software.

## Backup

Stop the server and copy `data/finance.sqlite3` to an encrypted location, or use the dashboard's **Export backup** button to export transactions as JSON. For a consistent live SQLite backup, use:

```bash
python3 -c "import sqlite3; s=sqlite3.connect('data/finance.sqlite3'); d=sqlite3.connect('finance-backup.sqlite3'); s.backup(d); d.close(); s.close()"
```

Keep backups outside the project folder. Do not delete `data/finance.sqlite3` unless you intend to reset the database.

## Export Firebase Firestore data for migration

The `scripts/export-firestore.mjs` utility makes a **read-only** JSON copy of every document and subcollection in a Firestore database. It uses only Node.js built-ins; no Firebase package is installed and it does not write to Firestore.

1. In Firebase Project settings → **Service accounts**, create a private service-account key. Store it outside this repository (for example, in your Downloads folder). Never commit or share it.
2. From this project folder, run:

   ```bash
   node scripts/export-firestore.mjs --credentials /absolute/path/to/service-account.json
   ```

3. The result is saved at `data/firestore-export.json`, which is ignored by Git. Its final line reports the exported document count.

The exporter preserves collection names, document IDs, nested subcollections, and Firestore values. It does not yet import into SQLite: inspect the exported collection names and record fields first so the migration can map them safely to the dashboard's trading, income, spending, and subscription tables.

### Import the reviewed export

`scripts/import_firestore.py` merges the legacy `incomeData`, `spentHistory`, and `Subscriptions` collections into the income tracker. It first previews what it will add:

```bash
python3 scripts/import_firestore.py
```

To write the import, run:

```bash
python3 scripts/import_firestore.py --apply
```

The import preserves existing dashboard records, skips records it previously imported, converts legacy dates to `YYYY-MM-DD`, and creates a timestamped SQLite backup before writing. Legacy income labels not supported by the current UI (such as `Tutoring` and `CodeNinjas`) are saved as `Other` with their original label retained in the description.

## Limitations

- The Mac must be powered on and connected for the phone to receive **new** updates; offline phone viewing works from the most recent successful synchronization.
- Phone edits save directly to the Mac database while it is online. Offline edits are not queued or synchronized later.
- Offline cache can be cleared by the browser/OS; open online periodically to refresh.
- The local backend uses Python's standard library and SQLite, no external server packages. PDF.js is loaded from CDN on import only.
- The UI retains the original 2026-specific trading calendar and baseline data, not a multi-year trading ledger.
