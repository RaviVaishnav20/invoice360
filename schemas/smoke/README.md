# smoke

Prompt, schema and sample image for `make smoke-llm` (S-4.4), which checks that each Foundry
deployment answers. Not used by the pipeline.

- `v1/system.md`, `v1/user.md`: the system prompt and the user message
- `v1/schema.json`: merchant, total (a decimal string) and currency
- `v1/receipt.png`: a made-up receipt (Sample Cafe, total AED 57.75); no real merchant or person
