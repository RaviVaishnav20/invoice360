# Backups and restore

The app keeps **several backup files** in a folder you choose (`BACKUP_DIR`, default `./backups`
in the repo), each named for when it was made, in UTC: `invoice360-20270102T103000Z.backup`.
Each one holds:

- the whole database (every user, document, invoice, statement and setting), from `pg_dump`
- every stored file: uploads and page images

The files are encrypted with `BACKUP_KEY` (age). Without that key nobody can read them, and
neither can you.

**When it runs:**
- Every hour, the `maintenance` worker checks the newest file. If there is none, or it is at least
  1 day old (`BACKUP_INTERVAL_DAYS`), the worker makes a new one. If the laptop was off or asleep,
  the backup runs in the first hour the app is up again.
- `make backup` makes one straight away.

**How many are kept:** after each new backup, the newest of each of the last 7 days
(`BACKUP_KEEP_DAILY`) and the newest of each of the last 4 weeks (`BACKUP_KEEP_WEEKLY`) are kept.
Older ones are deleted. With a backup a day that is about 10 files, going back about a month. So if
bad data gets in, there is still a backup from before it.

A new file is written under a hidden name first and gets its real name only once it is complete,
so a failed backup leaves no half file.

**From before January 2027:** the app kept one file, `invoice360-latest.backup`. It is never
deleted and still counts as a backup. Once you have a dated backup, you can delete the old file
yourself.

## Set it up (once)

1. Make a backup key:

   ```
   make gen-backup-key
   ```

   It prints one line starting with `AGE-SECRET-KEY-1`.

2. Add it to `.env`:

   ```
   BACKUP_KEY=AGE-SECRET-KEY-1...
   ```

3. Optional: choose the folder in `.env`. Use an absolute path, with no `~`.

   ```
   BACKUP_DIR=/Users/you/Library/Mobile Documents/com~apple~CloudDocs/invoice360-backup
   ```

4. Restart so the worker reads the new settings:

   ```
   make up-tunnel
   ```

5. Make the first backup now, rather than waiting up to an hour:

   ```
   make backup
   ```

   It prints the file size and how many users, documents and files it holds.

## Where to keep the backup and the keys

A backup in `./backups` on the same laptop does not survive the laptop failing. Keep a copy
somewhere else. Either set `BACKUP_DIR` to a cloud-synced folder (iCloud Drive, Google Drive or
OneDrive), or copy the file to an external disk now and then. The file is encrypted, so a cloud
folder is fine.

A restore needs **two keys from `.env`**. Save both in a password manager, away from the backup file:

| Key | Why it is needed |
|---|---|
| `BACKUP_KEY` | Decrypts the backup file |
| `APP_ENCRYPTION_KEY` | Decrypts what the app itself encrypts: Gmail tokens and statement passwords. Restore refuses a backup made with another key |

If you lose `BACKUP_KEY`, the backup is useless. If you lose `APP_ENCRYPTION_KEY`, restore stops.
To restore anyway, put a new key in `.env`, then reconnect Gmail and re-enter statement passwords.
The backup folder is git-ignored. Never commit it.

## Restore

Restore **replaces everything** in the app with the backup: every user, document and file.

1. On a new laptop, set up the repo as in the README. Put the saved `BACKUP_KEY` and
   `APP_ENCRYPTION_KEY` in `.env`, with the same database passwords or new ones. Put the backup
   file in `BACKUP_DIR`.

2. Restore the newest backup in `BACKUP_DIR`:

   ```
   make restore
   ```

   Or restore a file somewhere else:

   ```
   make restore FILE=/Volumes/Backup/invoice360-20270102T103000Z.backup
   ```

   It stops the app, then asks you to type `restore`. Then it:
   - decrypts and unpacks the whole file
   - checks the file and the key
   - loads the dump into a new database beside the current one
   - checks every table's row count against the backup
   - migrates it to the current code and checks its version
   - only then swaps the new database and the files in for the current ones, and deletes the old
     ones

   If the key is wrong, the file is damaged, `APP_ENCRYPTION_KEY` differs, or any step fails (a
   full disk, for example), it stops and the current data stays as it was.

3. Start the app again:

   ```
   make up-tunnel
   ```

   Sign in with your usual email and password: users and passwords come back with the database.

Sessions, the job queue and the live status (Redis) are not in the backup. After a restore,
everyone signs in again. A document that was being processed while the backup ran comes back in
the state it was saved in.

## Test a restore

Try this once after setting up, so you know the backup works:

```
make backup
```

```
make reset
```

```
make restore
```

```
make up-tunnel
```

Sign in. Every user, document and file should be back. `make reset` deletes all data, so make
the backup first and check that `make backup` succeeded. `make reset` refuses without a backup
from the last hour, and asks you to type the project name.

Without `BACKUP_KEY` no backup is made: the admin page warns "Backups are off", and the worker
log says so every hour. The admin page also warns when the last backup is more than a day past
`BACKUP_INTERVAL_DAYS`.
