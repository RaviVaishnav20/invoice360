# Production stack

`make up-tunnel` (and `make up-phone`) run the production stack (S-36.8). Plain `make up` runs the
development stack, for coding.

| | Development (`make up`) | Production (`make up-tunnel`, `make up-phone`) |
|---|---|---|
| Code | the checkout, mounted; reloads on every change | copied into the images at `make up-tunnel` |
| Web app | `next dev` | `next build`, then `node server.js` |
| API docs (`/api/docs`) | on | off (404) |
| Compose files | `docker-compose.yml` | `docker-compose.yml` + `docker-compose.prod.yml` |

Changing a branch or editing a file changes nothing in production until you run `make up-tunnel`
again, which rebuilds the images. `make logs`, `make backup`, `make shell-api` and `make down` use
whichever stack you started last (recorded in `.run/stack`). `make lint` and `make test` always run
on the checkout.

## What each service holds

The app containers run as the normal user `app` (uid 10001), never as root. None of them reads
`.env` whole. Each reads `.run/settings.env`, which is `.env` without its secrets. `make` writes
that file again before every command. Each service also gets only the secrets it needs:

| Service | Secrets |
|---|---|
| `migrate` (runs once at each start: database roles and migrations) | `POSTGRES_PASSWORD`, `DATABASE_URL`, `DATABASE_OWNER_URL` |
| `api`, `worker`, `worker-llm` | `DATABASE_URL`, `REDIS_URL`, `APP_ENCRYPTION_KEY`, the Foundry keys, `GOOGLE_CLIENT_SECRET` |
| `worker-maintenance` (backups, scheduled jobs) | the same, plus `POSTGRES_PASSWORD`, `DATABASE_OWNER_URL` and `BACKUP_KEY` |
| `beat` | `REDIS_URL` |
| `renderer`, `web`, `volume-init` | none |
| `cloudflared` / `caddy` | their own Cloudflare token |
| `cli` (one-off `make` commands) | every app secret, no Cloudflare token |

When you add a secret to `.env`, also add its name to `infra/secret-names.txt` and to the services
that need it in `docker-compose.yml`. `make test` fails if you forget the list.

**Email rendering.** Emails with no attachment are printed to PDF by the `renderer` service. It runs
Chromium with its sandbox on, with no secrets, no volumes and a read-only disk. Its only network
reaches the workers, not the internet. The sandbox needs the seccomp profile
`infra/chromium-seccomp.json`: Docker's default profile, plus user namespaces and `chroot`, which
the sandbox uses inside one. At start, the renderer prints a test email with the sandbox on. If the
sandbox can't start, the renderer stops with `Renderer check failed` in
`docker compose logs renderer`. It never renders without the sandbox. A worker that can't reach it
tries again for about 15 seconds, for a renderer that is still starting. After that, the email is
marked as one that couldn't be rendered. Uploads and emails with attachments don't need the
renderer.

**Files written before S-36.8.** The containers used to run as root. At each start, the
`volume-init` service gives the `app` user any file it doesn't own yet, in the file-data volume and
in `BACKUP_DIR`. The first start after the update can take a minute on a large volume. After that,
`BACKUP_DIR` belongs to uid 10001. You can still read and copy the backups in it. To delete one by
hand, use `sudo`.

## Once after the update (Windows)

Do these in Ubuntu (WSL), in the repo folder.

1. **Keep `.env` private to you.** Other users on the machine must not be able to read it:

   ```sh
   chmod 600 .env
   ```

2. **Change the Postgres superuser password.** It is still the `.env.example` placeholder. The
   database keeps the password it had when its volume was created, so change it in both places.
   With the stack running:

   ```sh
   NEW="$(openssl rand -hex 24)"
   ```

   ```sh
   docker compose exec db psql -U invoice360 -d postgres -c "ALTER ROLE invoice360 PASSWORD '$NEW'"
   ```

   ```sh
   sed -i "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=$NEW/" .env && unset NEW
   ```

   If `POSTGRES_USER` in `.env` isn't `invoice360`, use that name in the `ALTER ROLE` line.
   `DATABASE_URL` and `DATABASE_OWNER_URL` use the app roles' own passwords, not this one, so they
   stay as they are.

3. **Start the production stack:**

   ```sh
   make up-tunnel
   ```

4. **Check it:**

   ```sh
   docker compose -f docker-compose.yml -f docker-compose.prod.yml ps
   ```

   Every service should be `running` (`healthy` for db and redis). `migrate` and `volume-init`
   should be `exited (0)`. Then:

   ```sh
   docker compose logs renderer | grep "Renderer check"
   ```

   It should say `Renderer check OK`.

## Updating `cloudflared`

The image is pinned to a release and its digest in `docker-compose.yml`, so it never changes by
itself. To update it, take the new release's tag and digest from Docker Hub
(`cloudflare/cloudflared`, Tags), change both in `docker-compose.yml`, and run `make up-tunnel`.
