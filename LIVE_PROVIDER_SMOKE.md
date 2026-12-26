# Live AI Provider Smoke Test

This test is opt-in and performs one bounded request per provider explicitly selected in GitHub Actions.

Configure these repository Actions variables:
- `MINTORA_LIVE_PROVIDER_TESTS=true`
- `MINTORA_LIVE_PROVIDERS`: comma-separated subset of `gemini,openai,claude`
- `MINTORA_LIVE_MODEL_GEMINI`, `MINTORA_LIVE_MODEL_OPENAI`, and/or `MINTORA_LIVE_MODEL_CLAUDE` for each selected provider.

Configure the matching Actions secrets:
- `GEMINI_API_KEY`
- `OPENAI_API_KEY`
- `ANTHROPIC_API_KEY`

Only selected providers are called. The test requires a valid JSON response and native provider usage metadata (provider, model, input/output units, request ID). Each call is limited to 64 output tokens. Missing selected-provider configuration fails the smoke test rather than silently skipping it.

The workflow runs the live test only on a push to `mintora-security-audit-hardening` when the commit message contains `[live-provider-smoke]` and `MINTORA_LIVE_PROVIDER_TESTS=true`. The provider list must be explicitly set; there is no implicit Gemini default. Only secrets for providers named in that list are passed to the test step. Ordinary pushes on other branches and pull-request runs never make live provider calls.

Never commit API keys or paste them into chat. Configure them only as GitHub Actions secrets. Set provider-side spending limits before enabling this test.

## Bounded live model benchmark against sandbox goldens

The separate benchmark is intentionally opt-in and does not run during ordinary CI or pull-request checks.

### Fixed test set
1. Structured extraction from a synthetic Mintora order record.
2. Deterministic arithmetic with a known discount and shipping calculation.
3. Meeting decision/action extraction from a synthetic Arabic meeting note.

The expected JSON values are the deterministic sandbox golden baseline. The evaluator checks required fields directly; it does not ask another model to judge the result. This measures structured correctness on a small controlled set, not general intelligence or broad office quality.

### Hard limits
- Exactly three sequential calls per selected provider/model when all calls return attributable native usage.
- One call per case, no retries and no parallel calls.
- Stop immediately after the first provider error or missing/malformed/mismatched native usage metadata; never continue spending when the prior request cannot be attributed. The report records actual calls, planned calls, suite completeness, and stop reason.
- Duplicate provider names in `MINTORA_LIVE_PROVIDERS` are rejected before any paid request so configuration cannot accidentally multiply the planned call count.
- Maximum 128 output tokens per call.
- Synthetic data only; no customer prompts, attachments, tenant records, or production wallet path.
- The report contains model/provider IDs, per-case field checks, latency, provider-native input/output units, request IDs, and aggregate quality score. It does not record credentials. In benchmark mode, the OpenAI and Anthropic SDK retries are disabled, Gemini is configured for one SDK attempt, and the OpenRouter/OmniRoute adapters make a single direct HTTP attempt. The benchmark uses deterministic sampling settings where supported.
- Default minimum aggregate score is 80/100; override with MINTORA_BENCHMARK_MIN_SCORE only for a documented experiment.
- Native usage metadata is mandatory. Missing or malformed usage makes the benchmark fail even if the output looks correct.
- Provider billing remains external. Set a strict provider-side spend limit before opting in; this benchmark does not deduct from or reconcile a Mintora wallet.

### Explicit activation
1. Add GitHub repository variable MINTORA_LIVE_BENCHMARK_CONFIRM with the exact value I_ACCEPT_PROVIDER_COSTS.
2. Set MINTORA_LIVE_PROVIDERS to the exact comma-separated provider list and configure only the corresponding server-side Actions secrets and model variables described above. OmniRoute also requires OMNIROUTE_BASE_URL.
3. Set an optional MINTORA_BENCHMARK_MIN_SCORE (default 80).
4. Push a commit to `mintora-security-audit-hardening` whose commit message includes `[live-model-benchmark]`. The workflow additionally checks that exact branch ref and will not run the paid benchmark from another branch or a pull request.

If the marker is present but the confirmation variable, provider secret, or model variable is missing, the test fails before sending a provider request. Do not paste API keys into chat or commit them to the repository.

### Interpretation
Compare each live provider's score and latency with the fixed 100/100 sandbox golden baseline, while treating the sandbox mock as a contract fixture rather than a competing AI model. Three cases are only a smoke benchmark; repeat with a larger reviewed dataset and multiple independent runs before selecting production models.
