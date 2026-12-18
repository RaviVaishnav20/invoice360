"""`make eval`: run the real pipeline on hand-labelled samples and score it (S-9.1, §17).

- `samples`: finds sample folders under `evals/private/<set>/<sample>/`
- `tempdb`: a throwaway, migrated database for one run
- `runner`: stores each sample as a document and runs the stages on it
- `metrics`: scores a run against `expected.json`
- `report`: per-set tables, written as scores only (never values from documents)
- `drafts`: `expected.draft.json` from a run, to save typing when labelling

Entry point: `python -m app.evaluation run|draft-labels …` (see `__main__`).
"""
