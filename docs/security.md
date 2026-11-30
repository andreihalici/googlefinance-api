# Security

This app is designed to be safe to set up from a personal Google account.
This page explains what it can and can't access, and the few settings that
keep it that way.

## What the app can access

The app never signs in as you. It uses a **service account**: a separate
Google identity that belongs to your Google Cloud project, signed in with a
key file.

| | Can the app access it? |
|---|---|
| Your Gmail, Contacts, Calendar, Photos | **No.** A service account has no access to any of your Google data. |
| Your Google Drive | **No**, except a folder you explicitly share with it (only if you use `GOOGLE_DRIVE_FOLDER_ID`). |
| The `googlefinance-api` folder | Yes. The service account owns it and shares it with the emails in `GOOGLE_DRIVE_SHARE_WITH` as Editor. It is never shared publicly or by link. |
| Your Google Cloud project | Only the APIs you enabled (Sheets, Drive), and only as far as the service account's roles allow. Give it **no roles**. |

Personal Gmail accounts can't grant a service account "domain-wide
delegation" (acting as a user); that only exists in Google Workspace. So even
a stolen key can't reach your account's data.

The spreadsheets contain only public market data: tickers and
`GOOGLEFINANCE()` results.

## The key file is what to protect

Whoever has `service-account.json` can act as the service account: read and
change the app's folder, and use your project's Sheets and Drive quota. Code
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

### If the key may have leaked

1. In the Google Cloud console, open *IAM & Admin → Service Accounts →* your
   service account *→ Keys*, and **delete the key**. No new access can be
   obtained with it; access tokens already issued from it expire within an
   hour.
2. Create a new key, save it as before, and restart the containers.

Nothing else needs to change: the folder and data stay as they are.

## Google Cloud project settings

- **No billing account.** The Sheets and Drive APIs are free and don't need one. Without billing, a leaked key can't run up costs.
- **No roles for the service account.** When creating it, skip *Grant this service account access to project*. It needs no IAM role to use Sheets and Drive.
- **Only enable the Sheets and Drive APIs.**
- **2-Step Verification on your Google account**, since the project belongs to it: <https://myaccount.google.com/signinoptions/twosv>.

## The shared folder

- The app only ever *adds* the emails in `GOOGLE_DRIVE_SHARE_WITH`. Removing an email from the setting doesn't remove that person's access; do that in Drive (*Share* → change their access to *Remove access*).
- Email addresses are never written to the logs.
- To leave, open the folder in *Shared with me* and choose *Remove*. The app keeps working; it just isn't visible to you anymore.

## Network

- The API has no login. Compose therefore publishes it on `127.0.0.1` only, so only your own machine can reach it. Docker's published ports bypass host firewalls such as firewalld, so this matters.
- In production, put the API behind an HTTPS reverse proxy with authentication, and only then set `API_BIND=0.0.0.0`.
- The development database is published on `127.0.0.1` only, and its password is only for local use. For production, use a strong password in `DATABASE_URL` and `sslmode=verify-full` if your provider supports it (or at least `require`).

## Repository

- `.env`, key files and any JSON file in the project root are git-ignored.
- `scripts/check-secrets.sh` blocks commits that contain credentials, after `git config core.hooksPath .githooks`, and the same check runs on GitHub for every push.
- In GitHub, turn on **Settings → Advanced Security → Secret Protection** and **Push protection**. GitHub then rejects pushes that contain known key formats, including Google service account keys.
