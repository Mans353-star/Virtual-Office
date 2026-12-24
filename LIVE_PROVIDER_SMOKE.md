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

The workflow runs the live test only on a push to this security-hardening branch when the commit message contains `[live-provider-smoke]` and `MINTORA_LIVE_PROVIDER_TESTS=true`. Ordinary pushes and pull-request runs never make live provider calls.

Never commit API keys or paste them into chat. Configure them only as GitHub Actions secrets. Set provider-side spending limits before enabling this test.
