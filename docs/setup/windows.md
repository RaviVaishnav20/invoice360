# Run on Windows

The app runs on Windows inside **WSL2** (Ubuntu) with **Docker Desktop**. Inside WSL the
`Makefile`, `sed` and `sh` work as on macOS or Linux, so no code changes are needed.

This guide covers two cases:

- **Moving** a running install from another laptop (a Mac, for example) to Windows, with its data.
  Follow every part.
- **A fresh install** on Windows. Skip part A and the restore in part E.

Before you start:

- **Run the tunnel on one machine at a time.** Both laptops use the same
  `CLOUDFLARE_TUNNEL_TOKEN`. If both are up, Cloudflare splits phone traffic between two different
  databases.
- **Data is not in git.** Users, documents, files and Gmail connections move with a backup and a
  restore ([backup.md](backup.md)).
- **Only pushed code reaches Windows.** Commit and push any work on the old laptop first, or it
  stays there.

## A. On the old laptop: back up the data

1. If `.env` has no `BACKUP_KEY` yet, make one. It prints a line starting with `AGE-SECRET-KEY-1`;
   add it to `.env` as `BACKUP_KEY=...`.

   ```
   make gen-backup-key
   ```

2. Restart so the worker reads the key:

   ```
   make up-tunnel
   ```

3. Make the backup:

   ```
   make backup
   ```

4. Stop the app, so its tunnel goes offline:

   ```
   make down
   ```

5. Copy these to the Windows laptop with a USB drive or a cloud folder, never by email or chat
   (`.env` holds every secret):
   - `.env`
   - the newest backup file, `invoice360-<date and time>.backup` in `BACKUP_DIR` (default
     `./backups`)
   - optional: `evals/private/`, if you run evals on Windows

6. Save `BACKUP_KEY` and `APP_ENCRYPTION_KEY` in a password manager. A restore refuses a backup
   made with a different `APP_ENCRYPTION_KEY`.

## B. Set up Windows (once)

1. In **PowerShell as Administrator**, install WSL2 with Ubuntu, then restart Windows:

   ```
   wsl --install -d Ubuntu
   ```

2. Install [Docker Desktop](https://www.docker.com/products/docker-desktop/). In its settings:
   - General: turn on **Use the WSL 2 based engine** and **Start Docker Desktop when you sign in**.
   - Resources → WSL integration: turn on **Ubuntu**.

3. Recommended: give WSL more memory. Postgres, Redis, Chromium, the API, the web app and four
   Celery processes run together. With 16 GB of RAM use `8GB`; with 24 GB, `12GB` leaves room for
   Claude Code and Windows. In PowerShell:

   ```
   notepad $env:USERPROFILE\.wslconfig
   ```

   Paste this, save, then run `wsl --shutdown` in PowerShell:

   ```
   [wsl2]
   memory=12GB
   ```

4. Open the **Ubuntu** app. Every command from here on runs there. Install the tools:

   ```
   sudo apt update && sudo apt install -y make git
   ```

5. Check that Docker works from Ubuntu:

   ```
   docker compose version
   ```

## C. Get the code

Clone into the Linux home folder, **not** under `/mnt/c/...`. On the Windows drive, file watching
(the API's `--reload`, the workers' `watchfiles`, the Next.js dev server) breaks and builds are very
slow. Cloning from inside Ubuntu also keeps Unix line endings.

```
cd ~ && git clone https://github.com/RaviVaishnav20/invoice360.git
```

```
cd ~/invoice360
```

The repository is private. When git asks for a password, use a GitHub personal access token, or
sign in with the GitHub CLI first:

```
sudo apt install -y gh && gh auth login
```

## D. Bring over `.env` and the backup

From Ubuntu, the Windows drive is at `/mnt/c`. If the files are in your Windows `Downloads` folder
(replace `<you>` with your Windows user name):

```
cp /mnt/c/Users/<you>/Downloads/.env ~/invoice360/.env
```

```
mkdir -p ~/invoice360/backups && cp /mnt/c/Users/<you>/Downloads/invoice360-*.backup ~/invoice360/backups/
```

Then check `.env`:

- `BACKUP_DIR`: if it is set to a path on the old laptop (for example `/Users/...`), remove the line
  to use the default `./backups`, or set an absolute Linux path.
- `APP_BASE_URL`, `GOOGLE_REDIRECT_URI` and `CLOUDFLARE_TUNNEL_TOKEN`: keep them. The hostname
  stays the same, so Google sign-in and Cloudflare Access keep working.

**Fresh install instead:** `cp .env.example .env` and follow the README quick start and
[phone.md](phone.md) (option b) to fill it in.

## E. Restore and start with the tunnel

1. Check `.env`. The first run builds the images and takes a few minutes.

   ```
   make check-config
   ```

2. Restore the backup. Type `restore` when it asks.

   ```
   make restore
   ```

3. Start every service, including `cloudflared`:

   ```
   make up-tunnel
   ```

4. Check that the tunnel connected. Look for `Registered tunnel connection`.

   ```
   docker compose --profile tunnel logs -f cloudflared
   ```

5. Open `APP_BASE_URL` (`https://<hostname>`) and sign in with your usual account.

**Fresh install instead:** skip step 2. After `make up-tunnel`, load the invoice types and create
the first admin:

```
make seed-types
```

```
make create-admin EMAIL=you@example.com NAME="Your name"
```

## F. Keep it running, lid closed

Every service has `restart: unless-stopped`: it comes back by itself after a crash, when Docker
Desktop is quit by mistake and opened again, and when Docker Desktop starts after a reboot. Closing
the Ubuntu window doesn't stop it. Only `make down` stops it for good.

1. **Lid closed, never asleep (plugged in).** In **PowerShell as Administrator**:

   ```
   powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0
   ```

   ```
   powercfg /change standby-timeout-ac 0
   ```

   ```
   powercfg /change hibernate-timeout-ac 0
   ```

   ```
   powercfg /setactive SCHEME_CURRENT
   ```

   The first says "do nothing" when the lid closes on power; the next two turn off sleep and
   hibernation on power. The screen may still turn off, which is fine. Close the lid, wait a few
   minutes, and open `APP_BASE_URL` on your phone to check.

2. **Power and network.** Keep it plugged in. In Acer Care Center (or the Acer battery settings),
   turn on the battery charge limit (80%), so the battery isn't held at 100% all the time. Prefer a
   network cable. On Wi-Fi: Device Manager → Network adapters → your Wi-Fi adapter → Properties →
   Power Management → untick "Allow the computer to turn off this device to save power".

3. **Windows Update restarts.** Settings → Windows Update → Advanced options → Active hours: set
   them to "Manually", the widest window allowed. After any restart, someone has to sign in to
   Windows (at the laptop, or remotely). Docker Desktop then starts and the app comes back by
   itself; nothing to run. Check it from Ubuntu with `docker compose ps`.

4. **Once after setting up:** start it the first time with `make up-tunnel`. From then on the
   restart policy keeps it up.

- **Lint and tests:** `make lint` and `make test` work as on macOS. `make e2e` also needs Node 24
  and pnpm inside Ubuntu, then `make e2e-install` once.
- **Phones can't connect:** check `docker compose --profile tunnel logs cloudflared` first, then
  make sure the app is stopped on the other laptop (`make down` there): with the restart policy, a
  stack left running on the Mac comes back whenever Docker starts there.

## Move back to the other laptop

On Windows:

```
make backup
```

```
make down
```

Copy the backup file to the other laptop, then there:

```
make restore
```

```
make up-tunnel
```
