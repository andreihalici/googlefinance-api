# Security

This app is designed to be safe to set up from a personal Google account.
This page explains what it can and can't access, and the few settings that
keep it that way.

## What the app can access

The app never signs in as you. It uses a **service account**: a separate
Google identity that belongs to your Google Cloud project, signed in with a
key file. It asks Google only for **Sheets** access, with no Drive access.

| | Can the app access it? |
|---|---|
| Your Gmail, Contacts, Calendar, Photos | **No.** A service account has no access to any of your Google data. |
| Your Google Drive and other spreadsheets | **No.** It can only open files explicitly shared with it. |
| The one spreadsheet you share with it | Yes, as Editor. It adds and removes its own `worker-…` and `history-…` tabs, and never touches your other tabs. |
| Your Google Cloud project | Only the Sheets API, and only as far as the service account's roles allow. Give it **no roles**. |

Personal Gmail accounts can't grant a service account "domain-wide
delegation" (acting as a user); that only exists in Google Workspace. So even
a stolen key can't reach your account's data, only that one spreadsheet.

The spreadsheet contains only public market data: tickers and
`GOOGLEFINANCE()` results. Keep anything private out of it, since the service
account can read every tab.

## The key file is what to protect

Whoever has `service-account.json` can act as the service account: read and
change the shared spreadsheet, and use your project's Sheets quota. Code
can't narrow this, because a key holder can request any access scope. So:

- **Never commit it.** It's git-ignored, kept out of Docker images, and blocked by the pre-commit check and the GitHub Actions check (see the README).
- **Make it readable only by you:** `chmod 600 service-account.json`.
- **Optionally keep it outside the project**, so it can't end up in a zip, a backup of the project folder or a screen share:
  ```bash
  mkdir -p ~/.config/googlefinance-api
  mv service-account.json ~/.config/googlefinance-api/
  chmod 600 ~/.config/googlefinance-api/service-account.json
  ```
  Then in `.env`, use the absolute path (Compose doesn't expand `~`):
  ```bash
  GOOGLE_SERVICE_ACCOUNT_FILE=/home/<you>/.config/googlefinance-api/service-account.json
  GOOGLE_APPLICATION_CREDENTIALS=/home/<you>/.config/googlefinance-api/service-account.json
  ```
- **Only the API and worker containers get the key.** The scheduler doesn't call Google and doesn't have it.
- **The containers run as your own user, not root** (`APP_UID`/`APP_GID`, default 1000; check yours with `id -u`). That's also the only account that can read the key after `chmod 600`.

### If the key may have leaked

1. In the Google Cloud console, open *IAM & Admin → Service Accounts →* your
   service account *→ Keys*, and **delete the key**. No new access can be
   obtained with it; access tokens already issued from it expire within an
   hour.
2. For immediate effect, also remove the service account from the
   spreadsheet's *Share* dialog. You can add it back once you have a new key.
3. Create a new key, save it as before, and restart the containers.

## Google Cloud project settings

- **No billing account.** The Sheets API is free and doesn't need one. Without billing, a leaked key can't run up costs.
- **No roles for the service account.** When creating it, skip *Grant this service account access to project*. It needs no IAM role to use a spreadsheet shared with it.
- **Only enable the Sheets API.** The app doesn't use the Drive API.
- **2-Step Verification on your Google account**, since the project belongs to it: <https://myaccount.google.com/signinoptions/twosv>.

## The shared spreadsheet

- You own it; the service account is only an Editor. You can see everything it does in the spreadsheet's *Version history*.
- Share it with the service account only, not by link and not publicly.
- To cut the app off completely, remove the service account in the *Share* dialog.

## Network

- The API has no login. Compose therefore publishes it on `127.0.0.1` only, so only your own machine can reach it. Docker's published ports bypass host firewalls such as firewalld, so this matters.
- In production, put the API behind an HTTPS reverse proxy with authentication, and only then set `API_BIND=0.0.0.0`.
- The development database is published on `127.0.0.1` only, and its password is only for local use. For production, use a strong password in `DATABASE_URL` and `sslmode=verify-full` if your provider supports it (or at least `require`).

## Repository

- `.env`, key files and any JSON file in the project root are git-ignored. Make `.env` private too: `chmod 600 .env`.
- `scripts/check-secrets.sh` blocks commits that contain credentials, after `git config core.hooksPath .githooks`, and the same check runs on GitHub for every push.
- The GitHub Action is pinned to an exact commit of `actions/checkout`, has read-only access, and doesn't keep the checkout's GitHub token.
- Every commit records its author's name and email, and GitHub shows them publicly. To keep your email private in future commits, use your GitHub "noreply" address (*GitHub → Settings → Emails*) with `git config user.email`.
- In GitHub, turn on **Settings → Advanced Security → Secret Protection** and **Push protection**. GitHub then rejects pushes that contain known key formats, including Google service account keys.
