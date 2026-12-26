# Free-Only Local Model Benchmark

This protocol replaces all hosted-provider smoke tests and paid model benchmarks.

## Free-only policy

- The only live benchmark provider is local Ollama (`ollama_local`).
- The only currently allowed model identifier is `qwen2.5:1.5b-instruct`.
- The upstream Qwen2.5-1.5B-Instruct model card and the Ollama model library identify the model as Apache-2.0 licensed: https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct and https://ollama.com/library/qwen2.5:1.5b-instruct.
- The model runs inside a local Ollama container on the GitHub Actions runner. The test calls only `http://127.0.0.1:11434`; it does not call Gemini, OpenAI, Anthropic, OpenRouter, OmniRoute, or any hosted inference API.
- No API key is required. The benchmark workflow does not read, map, or pass any GitHub Actions secret. In particular it contains no paid provider API-key secret references.
- The model's Ollama SHA-256 digest must be configured as the repository variable `MINTORA_FREE_LOCAL_MODEL_DIGEST`, in the exact format `sha256:` followed by 64 lowercase hexadecimal characters.
- The workflow pulls the fixed model tag and compares the installed model digest with the configured digest before enabling inference. Missing, malformed, unavailable, or mismatched digest evidence means the live benchmark is skipped; no inference request is sent.
- A local model has no provider-side Pay-as-you-go endpoint or billing key. The digest pin verifies the exact local artifact being executed; it is not a claim that GitHub Actions runner minutes are free.

## Hard execution limits

- Exactly three synthetic benchmark cases maximum, run sequentially.
- One localhost inference request per case; no retries and no parallel requests.
- Maximum 128 generated tokens per request.
- 45-second timeout per request.
- Temperature zero and JSON output mode.
- Only synthetic Mintora order, arithmetic, and meeting examples. No customer data, tenant records, attachments, wallet data, or production prompts.
- Native local prompt/evaluation token counters are required. Missing or malformed counters stop the suite immediately.
- The report labels the request reference as a local execution ID; it is not a hosted provider request ID or billing reference.

## Explicit activation

1. Verify the exact upstream model artifact and obtain its Ollama SHA-256 digest from a trusted source.
2. Add repository Actions variable `MINTORA_FREE_LOCAL_MODEL_DIGEST` with that exact digest. Do not add any API key or paid provider secret for this test.
3. Push a commit to `mintora-security-audit-hardening` with commit message marker `[free-local-model-benchmark]`.
4. The workflow starts the local Ollama container, pulls `qwen2.5:1.5b-instruct`, verifies the digest, and only then enables the three-case benchmark.

If the digest is absent or cannot be verified, the benchmark reports pytest Skip. It does not fall back to a hosted provider, use a paid key, or send a request.

## Scope and interpretation

This is a small local smoke benchmark against fixed golden outputs, not a general model-quality certification. A passing result demonstrates only that this pinned local model passed these three deterministic synthetic cases under the stated resource limits.
