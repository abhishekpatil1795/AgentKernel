# Contributing

Use Python 3.12 and run `python -m unittest discover -s tests -v` before changing behavior. Add an adversarial test for every modified authorization/accounting/lease invariant. Keep tenant scopes on all resource queries. Do not add network or arbitrary execution tools without a reviewed threat model and external-effect contract. Changes to persistence require a migration and rollback procedure. Never represent mock credits as money or local benchmark results as production capacity.
