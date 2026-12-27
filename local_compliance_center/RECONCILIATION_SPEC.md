# Reconciliation data contract

## Required customer-attributed usage ledger

Each completed provider call must produce an immutable record with at least:

- `event_id` (globally unique/idempotency key)
- `occurred_at` (UTC)
- `tenant_id`, `task_id`, `office_id`
- `provider`, `model`, `usage_unit`
- `input_units`, `output_units`, `cached_units`, `total_units`
- `provider_request_id` when supplied
- `estimated_cost` and `currency` when available
- `usage_source` = provider-reported or explicitly marked estimate
- `reconciled_month` / correction reference where applicable

Do not charge a task from an estimate as if it were provider-reported actual usage. Store corrections as compensating entries; never rewrite historical usage rows.

## Provider-side comparison input

Import the provider's official usage export/invoice for the same UTC period. Preserve source file hash, import timestamp, provider account/project identifier (non-secret), model and native usage unit. Keep provider/model groups separate unless the provider documents that the units are comparable.

## Reconciliation

For each month + provider + model + unit:

`customer_attributed_total = SUM(actual usage ledger rows)`

`provider_reported_total = official provider report total`

`unattributed_difference = provider_reported_total - customer_attributed_total`

`difference_percent = abs(unattributed_difference) / max(provider_reported_total, 1) * 100`

Missing provider reports, missing customer ledger data, mismatched periods, or incompatible units must produce `INCOMPLETE`, not a green pass. Positive differences are unexplained platform/system usage; negative differences may indicate duplicate attribution, late corrections, or a period/unit mismatch.

## Required monthly report

- customer totals by tenant, office, provider and model
- platform totals by provider/model
- unattributed difference in native units and percentage
- cost comparison where official cost data exists
- missing periods/data, duplicate IDs and invalid hash chains
- archive checksum and source-file checksums
- explicit PASS / WARNING / INCOMPLETE state

No aggregate token total across providers should be presented as an exact reconciliation unless units are demonstrably comparable.
