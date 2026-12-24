# OpenRouter catalog and wallet commercial-policy workflow

## Current implementation boundary

- `GET /api/openrouter/models` reads the public OpenRouter model catalog and exposes text-output models with separate prompt/completion prices and a five-minute in-process cache.
- Provider prices are reference data in USD per token / per million tokens. They are not Mintora tariffs and do not authorize wallet deductions.
- OpenRouter task execution remains disabled in the task model selector until a complete, manager-approved Mintora tariff and the corresponding customer-consent enforcement are connected to the task reservation and settlement path. No automatic provider fallback or model switching is introduced.
- The internal starting allocation is one free OpenRouter request per tenant per day, subject to the real shared provider-account quota. The actual shared-pool scheduler is not enabled yet; this value is policy metadata only and must not be treated as an available provider entitlement.

## External policy files

Configure these paths outside the repository:

- `MINTORA_OPENROUTER_POLICY_PATH=/etc/mintora/openrouter_policy.json`
- `MINTORA_WALLET_POLICY_DB_PATH=/var/lib/mintora/wallet_policy.sqlite3`

The active JSON file is created only after a general manager explicitly approves a pending proposal. It contains the policy version, approver, approval time, affected models, service-margin setting (left null unless explicitly proposed), and timestamped OpenRouter prompt/completion price snapshots. The workflow database stores proposals and per-tenant acceptance records. Both files should be owned by the application service account and protected with restrictive filesystem permissions; the active JSON is written atomically with mode 0600.

Do not place API keys or other secrets in either file. Provider credentials belong in the host secret manager/environment only.

## Approval flow

1. A tenant owner/admin may submit a tariff-review proposal. The proposal is only a request; only the general manager can approve or reject it. The request records the title, explanation, affected models, optional service margin, and proposed effective date.
2. For OpenRouter model IDs, the server verifies each ID against the live model catalog and snapshots the current input/output prices, plus the previous approved snapshot when available.
3. Creating a proposal does not change the active policy, prices, or wallet ledger.
4. Only an explicit general-manager approval writes the next policy version to the external JSON file. Rejection leaves the active policy unchanged.
5. The affected customer account owner/admin must explicitly accept the exact active version. Acceptance is recorded per tenant and version.
6. Wallet preflight blocks new tasks for an affected model until the customer accepts the current version. This acceptance does not deduct funds and is separate from the customer's per-task cost confirmation.
7. The wallet office remains advisory-only. No price, margin, plan, balance, or ledger mutation is performed by recommendations.

## Not yet enabled

The shared OpenRouter free-request allocator, provider call adapter, approved Mintora USD-to-unit tariff, model-specific wallet reservation/settlement, and complete end-to-end customer task confirmation remain follow-up work. Do not infer these capabilities from the presence of the catalog or policy approval screen.
