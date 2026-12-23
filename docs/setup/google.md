# Google setup for Gmail import

Do this once, as the admin. At the end you have a Google OAuth client ID and secret in `.env`, and
the app can ask each user for permission to read their Gmail (emails and attachments, read-only).

Before you start, the app must already be reachable on its Cloudflare Tunnel hostname
([phone.md](phone.md), option b), for example `https://invoices.yourdomain.com`. Google sign-in
happens only there: there is no `localhost` redirect.

The steps below use the name `invoices.yourdomain.com`; use your own hostname everywhere.

## 1. Create a project and enable the Gmail API

1. Open <https://console.cloud.google.com/> and sign in with the Google account that will own the
   project (yours, not a work account).
2. Top bar → project picker → **New project**. Name: `invoice360`. No organization. **Create**,
   then select the new project in the picker.
3. Menu → **APIs & Services** → **Library**. Search for **Gmail API**, open it, click **Enable**.

## 2. Consent screen: External, Testing

1. Menu → **APIs & Services** → **OAuth consent screen** (it opens **Google Auth Platform**).
   Click **Get started**.
2. **App information:** app name `Invoice 360`, user support email: yours. **Next**.
3. **Audience:** **External**. **Next**.
4. **Contact information:** your email. **Next**, accept the policy, **Create**.
5. **Branding** → **Authorized domains** → **Add domain**: `yourdomain.com` (the domain, not the
   full hostname). **Save**.
6. **Audience** → check that the publishing status is **Testing**. Under **Test users**, click
   **Add users** and add the Gmail address of every person who will connect Gmail (up to 10).
   Only these addresses can connect while the app is in Testing.

In Testing, Google ends each user's access 7 days after they approve. The app then shows
"Reconnect Gmail". Section 6 removes this later.

## 3. Web OAuth client

1. **Google Auth Platform** → **Clients** → **Create client**.
2. **Application type:** Web application. **Name:** `invoice360-web`.
3. **Authorized JavaScript origins:** leave empty.
4. **Authorized redirect URIs** → **Add URI**, exactly one:

   ```
   https://invoices.yourdomain.com/api/oauth/google/callback
   ```

   Scheme `https`, your tunnel hostname, no port, no trailing slash. Google compares it
   character by character with the address the app sends.
5. **Create**. A dialog shows the **Client ID** and **Client secret**. Click **Download JSON** and
   keep the file somewhere private outside the repository, or copy both values now: the secret is
   shown in full only once.

## 4. One permission: gmail.readonly

1. **Google Auth Platform** → **Data access** → **Add or remove scopes**.
2. Filter for `gmail.readonly` and tick
   `https://www.googleapis.com/auth/gmail.readonly` ("View your email messages and settings").
   This covers message bodies and attachments, read-only. The app cannot send, delete or change
   anything.
3. **Update**, then **Save**. Add no other scope.

Google lists `gmail.readonly` as a restricted scope. That is fine for Testing and for the personal
use in section 6; it only matters for apps published to the public.

## 5. Put the client into `.env`

Add the values to `.env` (never commit it):

```
GOOGLE_CLIENT_ID=1234567890-abc.apps.googleusercontent.com
GOOGLE_CLIENT_SECRET=GOCSPX-...
GOOGLE_REDIRECT_URI=https://invoices.yourdomain.com/api/oauth/google/callback
```

- `GOOGLE_REDIRECT_URI` must be the same as the address in step 3.4, and its hostname must be
  `APP_BASE_URL`'s hostname.
- `APP_ENCRYPTION_KEY` must be set (`make gen-key`): the app encrypts every Google token with it.

Then restart the stack so the API reads the new values:

```
make up-tunnel
```

To check, open `https://invoices.yourdomain.com`, sign in, and go to **Settings** → **Connected
accounts** → **Connect Google**. Pick the Gmail account, allow "View your email messages and
settings", and you're back in Settings with "Connected as you@gmail.com". Each user connects their
own Gmail this way, one or more accounts each.

If Cloudflare Access protects the hostname, nothing extra is needed: Google sends the user's own
browser back to the callback, and that browser already passed Access.

## 6. Later: In production, without verification

Do this once Gmail import works and you want to stop the weekly reconnect.

1. **Google Auth Platform** → **Audience** → **Publish app** → **Confirm**. Don't submit the app
   for verification.
2. Users now see "Google hasn't verified this app" once, when they connect. They click
   **Advanced** → **Go to Invoice 360 (unsafe)** → **Continue**. Tell them in advance.
3. Access no longer ends after 7 days.

Keep the app private: give its address only to the people you know. An unverified app can be
used by at most 100 Google accounts, counted over the project's whole lifetime, and an account that
connected once still counts after it disconnects.

## Troubleshooting

| What you see | Fix |
|---|---|
| `Error 400: redirect_uri_mismatch` | `GOOGLE_REDIRECT_URI` and the URI in step 3.4 differ (scheme, hostname, path or trailing slash). Make them identical, then `make up-tunnel`. |
| `Error 403: access_denied`, "has not completed the Google verification process" | The Gmail address isn't a test user. Add it in step 2.6. |
| `invalid_client` | Client ID or secret wrong, or a space copied into `.env`. |
| Gmail asks to reconnect every week | The app is still in Testing. See section 6. |
| "Google isn't set up yet" in Settings | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` or `GOOGLE_REDIRECT_URI` is empty. Fill them in (section 5), then `make up-tunnel`. |
| "That Google sign-in expired" | More than 10 minutes passed on Google's screen, or the page was reloaded after coming back. Click **Connect Google** again. |
| "The Gmail API is off in the Google Cloud project" (API log: `PERMISSION_DENIED, SERVICE_DISABLED`) | The Gmail API isn't enabled in the project that owns the OAuth client. Do step 1.3 in that project, wait a minute, then connect again. |
| "Tick the Gmail permission" | The Gmail checkbox was left unticked on Google's screen. Connect again and tick it. |
