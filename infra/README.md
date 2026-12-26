# infra

- `caddy/`: Caddy with the Cloudflare DNS plugin and its `Caddyfile`. It serves `APP_BASE_URL` over
  HTTPS to phones on the home network (`make up-phone`, compose profile `phone`). Setup:
  [docs/setup/phone.md](../docs/setup/phone.md).
- `scripts/make_icons.py`: draws the installable app's icons into `web/public/icons/`
  (`uv run --project api python infra/scripts/make_icons.py`).
- `scripts/build_airports.py`: rebuilds `api/app/trips/airports.json` (city, country and
  coordinates of every airport with scheduled flights) from the public-domain OurAirports
  `airports.csv`, keeping the hand-picked city names (S-34.20). Usage is in its docstring.
