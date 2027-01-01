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

1. **Create the tunnel.** In Cloudflare: Networking → Tunnels → Create Tunnel (older dashboards:
   Zero Trust → Networks → Tunnels → Create a tunnel → Cloudflared). Name it, e.g. `invoice360`.
   Copy the token from the install command (the long value after `install` or `--token`). Don't run
   the command: Docker runs `cloudflared` for you.
2. **Add the public hostname.** On the Tunnels page, open the tunnel's **⋯** menu → **Configure** →
   **Routes** tab → **Add route**, which opens **Add published application** (older dashboards:
   Public Hostname → Add a public hostname). Fill in:

   | Field | Value |
   |---|---|
   | Subdomain | `invoices` |
   | Domain | your domain |
   | Path | empty |
   | Service URL | `http://web:3000` |

   - The URL needs the `http://`: the newer form has no separate type field. Use `http`, not
     `https`. Cloudflare serves HTTPS to the phone; inside Docker the web app speaks plain HTTP.
   - Leave **Additional application settings** on their defaults.

   Cloudflare creates the DNS record (a `CNAME` to `….cfargotunnel.com`). Afterwards the tunnel's
   **Routes** column shows the hostname instead of "No routes".

   **Not Networking → Routes → Create route.** A hostname route made there is a *private* route.
   It works only for devices running Cloudflare's WARP app, creates no public DNS record, and a
   browser reports "site can't be reached".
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

   Once the route is saved, the log shows `Updated to new configuration` with your hostname and
   `http://web:3000`.

5. **Keep strangers out (recommended).** Zero Trust → Access → Applications → Add an application →
   Self-hosted:
   - Subdomain `invoices` and your domain, with the path empty.
   - Leave **browser-based RDP, SSH, or VNC** off.
   - Keep the **One-time PIN** login method.
   - Add a policy: action **Allow**, include **Emails**, listing each family member's email. Don't use
     "Everyone" or a whole email domain such as `gmail.com`.

   Visitors then get a code by email before they see the sign-in page.

From then on, start the app with `make up-tunnel`; plain `make up` leaves the tunnel stopped.
`make up-tunnel` and `make up-phone` run the production stack: built images, with no live reload
([production.md](production.md)). Run the command again after changing the code or `.env`.

Cloudflare's free plan accepts request bodies up to 100 MB, which matches the app's upload limit.

## Check it

1. On the laptop, open `https://<hostname>`: the padlock shows a valid certificate and the sign-in
   page loads.
2. On the phone, on the same Wi-Fi (or anywhere, with the tunnel), open `https://<hostname>`. There
   is no certificate warning. With a Cloudflare Access policy (b), enter your email and the code it
   sends first. Sign in: the Overview opens.

If it doesn't work:

| Symptom | Fix |
|---|---|
| Phone: "server can't be found" | (a) DNS record missing, still proxied (orange cloud), or blocked by rebinding protection; see step 2 |
| "Site can't be reached" (b) | No public hostname yet: the tunnel's **Routes** column says "No routes", or the route was made under Networking → Routes (private). Add a published application route; see (b) step 2 |
| "Site can't be reached" (b), but mobile data works | The home router (or the computer) cached "doesn't exist" from before the route was added, for up to about 30 minutes. Wait, restart the router, or set the device's DNS to `1.1.1.1` and `1.0.0.1` |
| Cloudflare error 502 (b) | The route's Service URL isn't `http://web:3000`, or the app isn't running; run `make up-tunnel` |
| Tunnel shows Down (b) | `CLOUDFLARE_TUNNEL_TOKEN` is missing or copied wrong; copy it again from the tunnel |
| Phone: times out | (a) Laptop firewall, or the laptop's IP changed; check step 1 and 6 |
| Certificate warning | (a) Caddy has no certificate yet; read `docker compose logs caddy` (a wrong token says so) |
| Page loads, then stays blank | `APP_BASE_URL` doesn't match the hostname; it is built into the web app's image. Fix `.env` and run the `make up-…` command again |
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

## Share into the app

- **Android:** once the app is installed (above), **Invoice 360** is in the share menu of other apps
  (S-16.4). Share a PDF or screenshot from WhatsApp, Gmail or Files: the app opens on **Upload**
  with a note of how many documents were added. The share posts the files to `/share`, which the
  web app passes on to the API. If you are signed out, sign in and share again.
- **iPhone:** iOS doesn't let web apps receive shares. Use the Shortcut:
  [ios-shortcut.md](ios-shortcut.md).

## Why there are no CORS settings

The browser only talks to the web app at `https://<hostname>`. The web app passes `/api/*` on to the
API inside Docker, so every request is same-origin and the session cookie is first-party. No other
site should call the API from a browser, so no CORS headers are sent.

## Stop

`make down` stops everything, including Caddy and the tunnel. Plain `make up` starts the app
without them.
