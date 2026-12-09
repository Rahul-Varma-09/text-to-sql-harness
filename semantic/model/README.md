# Semantic model

The source of truth for what people can ask about: one YAML file per entity under its source,
plus `vocabulary.yaml`. Edit by hand or through the API (`ROUTE_SEMANTIC`); both are checked
against the catalog (see `harness/semantic/README.md`). `GET /semantic/issues` lists problems.

Starter model for the `dw_ch` warehouse (silver layer): `fulfilment_centres`, `trips`,
`vehicles`, `shipments` (domain `operations`) and `orders`, `customers` (domain `sales`), 18
metrics in all. Joins use `keys:` (never `on:`, which YAML reads as `true`).

## Dev store

Dev answers from a much larger model: one entity for nearly every silver object (77 of 85, at
least 90% of each one's columns), generated from the catalog by
[`scripts/dev_semantic_model.py`](../../scripts/dev_semantic_model.py) into the gitignored
`.data/semantic_model`, with its plan (entity names, domains, skipped copies, join hubs, filtered
counts) in [`scripts/dev_semantic_model.yaml`](../../scripts/dev_semantic_model.yaml). It stays
out of this folder because the tests, the golden set and their recordings read this one.

    ENV_FILE=.env uv run python scripts/dev_semantic_model.py --out .data/semantic_model

Set `SEMANTIC_STORE_DIR=.data/semantic_model` in `.env` and restart the API (it regenerates the
Cube model). Re-running keeps every existing member, certification and edit and adds only
columns nothing covers yet (the one exception: a sum or average of a date or time stored as a
number, such as `trips.i_created_date` = 20240131, is removed and its column made a dimension); the plan's `abbreviations` (`hd` = home delivery, `da` = delivery
associate, …) are spelled out in the descriptions it writes, and descriptions still exactly as
an earlier run wrote them are re-worded the same way, so it is safe after new columns are ingested; a new table must be
named in the plan first. To bring a reviewed entity into the starter model, copy its file here
on purpose and re-record what changes (`make record`, `make eval-record`).
