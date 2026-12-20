# infra

- `caddy/`: Caddy with the Cloudflare DNS plugin and its `Caddyfile`. It serves `APP_BASE_URL` over
  HTTPS to phones on the home network (`make up-phone`, compose profile `phone`). Setup:
  [docs/setup/phone.md](../docs/setup/phone.md).
- `scripts/make_icons.py`: draws the installable app's icons into `web/public/icons/`
  (`uv run --project api python infra/scripts/make_icons.py`).
