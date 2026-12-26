# OpenRouter catalog and wallet commercial-policy workflow

## Current implementation boundary

- `GET /api/openrouter/models` reads the public OpenRouter model catalog and exposes text-output models with separate prompt/completion prices and a five-minute in-process cache.
- Provider prices are reference data in USD per token / per million tokens. They are not Mintora tariffs and do not authorize wallet deductions.
- OpenRouter and OmniRoute adapters are connected to the task execution path, but execution fails closed unless an active General-Manager-approved Mintora tariff is enabled and the tenant has accepted that exact policy version. Positive-unit wallet spends also require a separate per-task General Manager approval, wallet reservation, and settlement. No automatic provider fallback or model switching is introduced.
- The shared free-tier allocator enforces at most one OpenRouter free request per tenant per UTC day. It is implemented but operationally disabled while `OPENROUTER_SHARED_FREE_DAILY_CAPACITY=0`; the operator must set a verified current provider-account capacity before any free-tier request can be allocated.

## External policy files

Configure these paths outside the repository:

- `MINTORA_OPENROUTER_POLICY_PATH=/etc/mintora/openrouter_policy.json`
- `MINTORA_WALLET_POLICY_DB_PATH=/var/lib/mintora/wallet_policy.sqlite3`

The active JSON file is created only after a general manager explicitly approves a pending proposal. It contains the policy version, approver, approval time, affected models, service-margin setting (left null unless explicitly proposed), and timestamped OpenRouter prompt/completion price snapshots. The workflow database stores proposals and per-tenant acceptance records. Both files should be owned by the application service account and protected with restrictive filesystem permissions; the active JSON is written atomically with mode 0600. The SQLite database also stores a durable `wallet_policy_publication_journal`. A sibling `.publication.lock` file serializes policy readers, recovery, and approvals. Publication first commits the prior file bytes and mode to the journal, then atomically replaces and fsyncs the JSON file, and finally commits the proposal decision, audit event, and journal deletion in one SQLite transaction. If the process stops before that final transaction commits, the next policy read restores the prior file and leaves the proposal pending. If recovery itself fails, policy reads fail closed.

Do not place API keys or other secrets in either file. Provider credentials belong in the host secret manager/environment only.

## Approval flow

1. A tenant owner/admin may submit a tariff-review proposal. The proposal is only a request; only the general manager can approve or reject it. The request records the title, explanation, affected models, optional service margin, and proposed effective date.
2. For OpenRouter model IDs, the server verifies each ID against the live model catalog and snapshots the current input/output prices, plus the previous approved snapshot when available.
3. Creating a proposal does not change the active policy, prices, or wallet ledger.
4. Only an explicit general-manager approval writes the next policy version to the external JSON file. Rejection leaves the active policy unchanged.
5. The affected customer account owner/admin must explicitly accept the exact active version. Acceptance is recorded per tenant and version.
6. Wallet preflight blocks new tasks for an affected model until the customer accepts the current version. This acceptance does not deduct funds and is separate from the customer's per-task cost confirmation.
7. The wallet office remains advisory-only. No price, margin, plan, balance, or ledger mutation is performed by recommendations.

## Operational activation gates

- The OpenRouter free-tier allocator and provider adapters are implemented, but free-tier allocation remains disabled until the operator configures a verified positive shared-account capacity.
- Paid OpenRouter and OmniRoute calls remain blocked until the applicable model has a verified rate, the General Manager explicitly approves the conversion rate and service margin, the tenant accepts the active policy, and the task passes the separate per-task spend approval and wallet reservation/settlement flow.
- OmniRoute additionally requires an explicit model allowlist, `OMNIROUTE_BASE_URL`, and `OMNIROUTE_API_KEY`. The latest verified live smoke test covers OpenRouter only; OmniRoute has not been live-tested because its endpoint and credentials are not configured.
- No live payment gateway or approved EGP/USD-to-Mintora conversion is assumed. Do not invent conversion rates or enable financial execution without the required approvals.


## Provider adapter and execution gate

- Gemini remains the existing direct provider adapter.
- OpenRouter is available in the task provider picker; its live text-model catalog is loaded into the model picker. Provider USD prices are labeled as reference-only and are not Mintora customer tariffs.
- OmniRoute uses an OpenAI-compatible `/chat/completions` endpoint configured with `OMNIROUTE_BASE_URL`, `OMNIROUTE_API_KEY`, and an explicit `OMNIROUTE_MODELS` allowlist. The adapter does not assume a hosted endpoint.
- Both new adapters have injected-transport tests; no provider request is made by those tests.
- OpenRouter and OmniRoute live task execution remain fail-closed until the General Manager approves a Mintora tariff, the rate card contains an applicable model rate, the billing/settlement integration is enabled, and the tenant has accepted that policy. A provider catalog price alone never enables execution.
- Every confirmed task pins an immutable policy version identifier and a copy of the Mintora rate-card version in the tenant task database. Wallet reservations and provider usage events retain that policy version identifier.
- Provider API keys are never written to the policy JSON or the wallet policy SQLite database.


## Commercial inputs awaiting owner approval

The policy schema can record `usd_to_mintora_units_rate` and `service_margin_percent`, but both default to null. No conversion rate, margin, customer tariff, or wallet deduction is inferred from OpenRouter's provider prices. Approving a proposal writes an immutable policy version, but `pricing_application_enabled` remains false until the pricing engine and settlement path have been validated against that exact version.


## Shared free-request allocation

The shared pool uses the external wallet-policy state database and enforces at most one free-tier API request per tenant per UTC day. The operator must set `OPENROUTER_SHARED_FREE_DAILY_CAPACITY` to a verified current account capacity; the default is zero, which disables free-tier calls. Requests are serialized with SQLite `BEGIN IMMEDIATE`, queued FIFO, and rotated toward tenants with an older last-served day. An allocation becomes submitted before network I/O, so retries cannot accidentally double-spend a request. Unused allocations expire at the UTC day boundary; explicit release returns a reserved slot to the waiting queue. Paid OpenRouter models do not use this free pool.


## Approval separation

The per-task General Manager spend-approval request/decision/claim/submit/complete workflow is implemented and audited separately from tenant acceptance of a tariff. Customer tariff acceptance is not spend approval, and neither approval silently starts or retries a task. Keep provider execution fail-closed unless the applicable tariff, customer acceptance, spend approval, and settlement path are all available and verified.


## Per-task General Manager spend approval

For tenants whose Mintora wallet ledger is enforced, each positive-unit provider call is tied to a separate spend-approval request in the external wallet-policy database. The request records the tenant and task, agent role, selected provider/model, estimated input/output tokens, conservative estimated Mintora units, policy and rate-card versions, requester, and a SHA-256 quote fingerprint over the exact prompt/files metadata and quote inputs.

- A missing decision is fail-closed: the provider is not called and no wallet reservation is created.
- Only the platform General Manager can approve or reject a pending request. This decision is separate from customer acceptance of the tariff and from the customer's task preflight confirmation.
- An approval is atomically claimed once, changed to executing, marked submitted immediately before network I/O, and completed after a provider response. A consumed or rejected approval cannot be replayed.
- If a request was submitted but the provider response is uncertain, the approval remains submitted and cannot authorize a retry. This deliberately prefers a manual review/new task over accidental duplicate spend.
- After approval, the customer/account owner must re-run the stopped task from the task workflow. The GM decision does not silently execute or switch providers.
- Zero-unit calls do not create wallet spend approvals; existing shared free-quota controls still apply.
- Append-only events record request, decision, execution claim, provider submission, and completion. The list endpoint omits internal execution tokens.


## Approved Mintora tariff calculation and settlement

For an affected model, the tariff engine uses the provider's input/output USD-per-million prices (from the timestamped OpenRouter catalog snapshot when applicable, otherwise the maintained provider rate card) and the explicit values approved in the active policy:

`Mintora units = ceil(provider USD cost × usd_to_mintora_units_rate × (1 + service_margin_percent / 100))`

Input and output are rounded up separately before being summed. The conversion value means **Mintora units per USD**. A zero-percent margin is valid only when the General Manager explicitly enters and approves zero; omitted conversion or margin is not treated as zero and does not activate the tariff.

- A policy is marked `pricing_application_enabled=true` only after GM approval with both conversion and margin supplied, and with a provider-price snapshot for every affected slash-qualified catalog model.
- The approved policy and provider rate card are copied into an immutable per-task snapshot. Estimates, GM spend approvals, provider-reported usage, and final settlement all use that pinned snapshot.
- The estimate reserves a conservative amount; provider-reported native input/output usage is priced again against the same pinned versions at settlement. The unused reservation is released by the ledger.
- If the provider returns a model without a verified rate, or a tariff is incomplete, the provider call is blocked before submission or the submitted wallet hold remains pending for manual reconciliation. The system does not substitute a guessed rate or silently settle at a different tariff.
- Existing non-affected models continue using the existing project-token rate card. New OpenRouter models require their own approved price snapshot plus explicit conversion and margin. OmniRoute stays blocked until its model has a verified rate and the same approved tariff inputs.

## Opt-in live provider smoke tests

The quality workflow supports `gemini`, `openai`, `claude`, `openrouter`, and `omniroute`. Live tests run only when a push commit message includes `[live-provider-smoke]`; set repository variable `MINTORA_LIVE_PROVIDERS` to a comma-separated selection and configure the matching server-side API secrets and model variables. OmniRoute additionally requires `OMNIROUTE_BASE_URL`. Each selected provider receives one bounded request with a maximum of 64 output tokens and must return native usage metadata and a provider request ID.

Mock adapter and shared-pool tests run in ordinary CI without credentials. The OpenRouter shared free capacity remains disabled at zero until an operator verifies the provider account's real current daily capacity and sets `OPENROUTER_SHARED_FREE_DAILY_CAPACITY`; the application does not infer or invent that account limit.
