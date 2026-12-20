# Phone access: an HTTPS hostname

Phones need HTTPS to use the camera and to install the app, so the app gets a real hostname with a
real certificate, for example `invoices.yourdomain.com`. The same hostname becomes the Google
redirect address in M7.

There are two ways. Pick one.

| | (a) Caddy on your network | (b) Cloudflare Tunnel |
|---|---|---|
| Traffic | Stays on your Wi-Fi | Goes through Cloudflare |
| Works away from home | No | Yes |
| Exposed to the internet | No | Yes: the sign-in page is reachable by anyone |
| Needs | A domain on Cloudflare DNS, ports 80 and 443 free on the laptop | A domain on Cloudflare |
| Start with | `make up-phone` | `make up-tunnel` |

Both need a domain whose DNS is managed by Cloudflare (the free plan is enough).

## Before you start

1. Pick the hostname, e.g. `invoices.yourdomain.com`.
2. In `.env`, set the address users will open: scheme and hostname only, no port or path:

   ```
   APP_BASE_URL=https://invoices.yourdomain.com
   ```

   With `https`, the session cookie is marked `Secure`. From then on, open the app by its hostname on
   the laptop too. Chrome and Firefox still accept the cookie on `http://localhost:3000`; Safari
   doesn't.

## (a) Caddy with a certificate from a DNS challenge

Caddy runs next to the app and serves `https://<hostname>` on the laptop's network address. It gets a
Let's Encrypt certificate by writing a TXT record at Cloudflare, so nothing has to reach the laptop
from the internet.

1. **Give the laptop a fixed address.** In the router, reserve its current IP for it (DHCP
   reservation). Find the IP:

   ```
   ipconfig getifaddr en0
   ```

2. **Point the hostname at it.** In Cloudflare DNS, add an `A` record: name `invoices`, value the
   laptop's IP (e.g. `192.168.1.20`), proxy status **DNS only** (grey cloud). A private address can't
   be proxied.

   Some routers and Pi-hole block public names that answer with a private address (DNS rebinding
   protection). If the phone can't find the hostname, allow the domain there, or add the hostname as
   a local DNS entry in the router instead.

3. **Create an API token.** In Cloudflare: My Profile → API Tokens → Create Token → "Edit zone DNS"
   template. Permissions: Zone · DNS · Edit. Zone resources: Include · Specific zone · your domain.
   Copy the token.

4. **Fill in `.env`:**

   ```
   ACME_EMAIL=you@yourdomain.com
   CLOUDFLARE_API_TOKEN=<the token>
   ```

5. **Start:**

   ```
   make up-phone
   ```

   Then watch Caddy get the certificate (takes up to a minute the first time; look for
   `certificate obtained successfully`):

   ```
   docker compose logs -f caddy
   ```

6. **Allow incoming connections.** On macOS, if the firewall is on, allow Docker when it asks, or in
   System Settings → Network → Firewall → Options.

The certificate is kept in the `caddy-data` volume and renewed by Caddy. `make reset` deletes it;
Caddy then gets a new one on the next start.

## (b) Cloudflare Tunnel

`cloudflared` runs next to the app and opens an outgoing connection to Cloudflare. Cloudflare serves
`https://<hostname>` and sends the requests down the tunnel to the web app. This also works on mobile
data, but it puts the sign-in page on the internet. To keep strangers away from it, add a Cloudflare
Access policy (Zero Trust → Access → Applications, e.g. a one-time code sent to your family's emails).

1. **Create the tunnel.** In Cloudflare: Zero Trust → Networks → Tunnels → Create a tunnel →
   Cloudflared. Name it, e.g. `invoice360`. Copy the token from the install command (the long value
   after `--token`).
2. **Add the public hostname.** In the tunnel: Public Hostname → Add: subdomain `invoices`, your
   domain, service type `HTTP`, URL `web:3000`. Cloudflare creates the DNS record.
3. **Fill in `.env`:**

   ```
   CLOUDFLARE_TUNNEL_TOKEN=<the token>
   ```

4. **Start:**

   ```
   make up-tunnel
   ```

   The tunnel shows **Healthy** in the Cloudflare dashboard after a few seconds. Logs:

   ```
   docker compose logs -f cloudflared
   ```

Cloudflare's free plan accepts request bodies up to 100 MB, which matches the app's upload limit.

## Check it

1. On the laptop, open `https://<hostname>`: the padlock shows a valid certificate and the sign-in
   page loads.
2. On the phone, on the same Wi-Fi (or anywhere, with the tunnel), open `https://<hostname>`. There
   is no certificate warning. Sign in: the Overview opens.

If it doesn't work:

| Symptom | Fix |
|---|---|
| Phone: "server can't be found" | (a) DNS record missing, still proxied (orange cloud), or blocked by rebinding protection; see step 2 |
| Phone: times out | (a) Laptop firewall, or the laptop's IP changed; check step 1 and 6 |
| Certificate warning | (a) Caddy has no certificate yet; read `docker compose logs caddy` (a wrong token says so) |
| Page loads, then stays blank | `APP_BASE_URL` doesn't match the hostname; the dev server only serves its scripts to that hostname. Fix `.env` and run the `make up-…` command again |
| Signs in, then back to sign-in | Opened by another address than `APP_BASE_URL` (e.g. `http://` in Safari); use `https://<hostname>` |

## Install the app

The web app is installable (S-16.2). Installed, it opens straight on **Scan**.

- **Android (Chrome):** open `https://<hostname>`, sign in, and tap **Install app** on the Scan
  page, or use the browser menu → **Install app** / **Add to Home screen**.
- **iPhone (Safari):** open `https://<hostname>`, sign in, tap **Share**, then **Add to Home
  Screen**.

Installing needs the HTTPS hostname: browsers refuse to install from a plain `http://` address other
than `localhost`. The service worker (`web/public/sw.js`) caches only the app's scripts, styles and
icons; pages and anything under `/api/` always come from the server.

## Why there are no CORS settings

The browser only talks to the web app at `https://<hostname>`. The web app passes `/api/*` on to the
API inside Docker, so every request is same-origin and the session cookie is first-party. No other
site should call the API from a browser, so no CORS headers are sent.

## Stop

`make down` stops everything, including Caddy and the tunnel. Plain `make up` starts the app
without them.
