# Semantic model

The source of truth for what people can ask about: one YAML file per entity under its source,
plus `vocabulary.yaml`. Edit by hand or through the API (`ROUTE_SEMANTIC`); both are checked
against the catalog (see `harness/semantic/README.md`). `GET /semantic/issues` lists problems.

Starter model for the `dw_ch` warehouse (silver layer): `fulfilment_centres`, `trips`,
`vehicles`, `shipments` (domain `operations`) and `orders`, `customers` (domain `sales`), 18
metrics in all. Joins use `keys:` (never `on:`, which YAML reads as `true`).
