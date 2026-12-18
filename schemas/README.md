# schemas

Versioned prompts and JSON schemas (`base/`, `categories/`, `regions/`, `types/`, `triage/`,
`generator/`, `statements/`, `email/`, `smoke/`). Later stories add them; see
`docs/architecture.md`.

docker compose mounts this folder read-only in the api container at `SCHEMAS_PATH` (`/schemas`).
Each prompt set sits in a version folder (`<name>/v<n>/`); its prompt version is `<name>/v<n>`,
which is logged with every AI call. Never change a version that has been used: add `v<n+1>`.

- `triage/v1/`: the triage stage (S-6.2): `prompt.md` (system), `user.md` and `document_text.md`
  (the user message; `{page_count}` and `{pages}` are filled in by code) and `schema.json`.
