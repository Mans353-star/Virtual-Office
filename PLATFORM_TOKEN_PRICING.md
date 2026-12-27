# Mintora provider pricing and project-token conversion

All provider rates are USD per 1,000,000 tokens and are date-effective. The rate card is configuration, not a claim that every listed model is enabled in the customer's account.

## Separate ledgers

- Provider cost is the estimated USD amount charged by the AI provider.
- Mintora units are the customer-facing consumption units calculated from provider cost.
- Input and output are converted separately using the configured Mintora tariffs.
- Default Mintora tariffs: USD 1.00 per million input units and USD 5.00 per million output units. Change `project_tokens.output_usd_per_million` to `6.00` if the business tariff is set to six dollars.
- A missing provider/model rate is marked `unpriced_model`; it is never treated as zero-cost or silently charged at a guessed rate.

## Formula

`provider_input_cost = (uncached_input × input_rate + cached_input × cached_input_rate) / 1,000,000`

`provider_output_cost = output_tokens × output_rate / 1,000,000`

`Mintora input units = ceil(provider_input_cost / Mintora_input_USD_per_million × 1,000,000)`

`Mintora output units = ceil(provider_output_cost / Mintora_output_USD_per_million × 1,000,000)`

## Initial rate-card coverage

- OpenAI gpt-4o-mini (officially marked deprecated; rate retained for existing calls).
- Claude Haiku 5.5, including its 100K prompt-size pricing threshold.
- Gemini 3.5 Flash-Lite (the current application default).
- Gemini 3.1 Flash-Lite, plus Gemini 3.6 and 3.8 Flash (including the announced rate increase on January 1, 2027). The fallback chain is limited to these verified rate-card models; older or undocumented model IDs are excluded.

The current capture path records native input/output usage and cached input where the SDK exposes it. It does not yet represent every non-token charge (for example search grounding/tool calls, audio-specific modality pricing, cache writes, or negotiated account discounts). Reconcile estimated cost against provider invoices before treating it as an invoice.

Sources:
- OpenAI: https://developers.openai.com/api/docs/models/gpt-4o-mini
- Anthropic: https://platform.claude.com/docs/en/models/haiku-5-5/overview
- Gemini: https://ai.google.dev/gemini-api/docs/pricing
