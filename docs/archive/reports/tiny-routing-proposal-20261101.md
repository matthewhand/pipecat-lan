# Proposal: refine LiteLLM tiny for low-latency, no-thinking voice

Date: 1 November 2026. Status: proposal only; not applied or tested as a live change. Do not assume provider availability, billing entitlement, or reasoning controls have been verified on the deployed route.

## Goal

Keep the existing `tiny` name and its existing `tiny-fallback` concept. The user wants useful answers, low latency, low cost, reliable fallback, and no thinking for tiny/Pipecat. Do not create a new live model group. `autocomplete` is currently an alias for `tiny`, so this would also change nonvoice traffic; inventory active consumers before rollout.

## Proposed candidate policy

1. Primary `tiny` deployment: `openai/gpt-6-luna`, relative weight 100 as the sole normal primary after gates pass. Use Chat Completions `reasoning_effort: "none"`; fail the route if the deployed gateway cannot pass and preserve this field. This is a proposed deployment entry, not a claim it is already in tiny. Reuse the existing configured OpenAI credential reference, without copying or printing the secret. The existing `gpt-6-luna` / `orchestration` deployments are evidence that the route is configured, not proof of today's account, its free-token eligibility, or the no-thinking setting.
2. First `tiny-fallback` candidate: `nvidia_nim/nvidia/nemotron-3.5-lightning-30b-a3b`, relative weight 100 as the sole first fallback only after separate quality and provider-control validation. NVIDIA's voice-agent documentation describes `chat_template_kwargs.enable_thinking: false` for its NIM route; verify the exact deployed hosted NIM accepts it and LiteLLM forwards it, otherwise leave this candidate out. This route already appears in the existing `small` group, but no quality, live route health, account entitlement, or no-thinking verification for tiny is implied. If its no-thinking quality or reliability is insufficient, prefer an explicitly tested alternative, not an unverified default.
3. Reserve `nvidia_nim/nvidia/nemotron-3.5-bolt-e4b` as a lower-cost/smaller fallback candidate only if it meets the user's answer-quality bar. NVIDIA's deployment documentation specifies `chat_template_kwargs: {enable_thinking: false}` for Bolt; the hosted endpoint and gateway path still need validation. Avoid marking this weaker candidate production-ready without quality tests.
4. Optional paid-only secondary candidate, if paid use is allowed and budgeted: Groq `qwen/qwen3.8-27b` with `reasoning_effort: "none"`. Groq explicitly supports none for that model. Verify the account, price, route availability, cost cap and parameter propagation before adding it. Note the existing alias `groq-qwen3.8-27b` points to `orchestration`; it is not evidence of a direct Groq deployment. Do not use that alias as a direct model reference.

Only a validated no-thinking deployment may participate. If no safe fallback exists, return a clear error instead of silently invoking a model with thinking enabled or switching to an unapproved provider. Current Gemini entries do not meet the user's quality preference and should not be voice defaults. Groq GPT-OSS 120B supports only low/medium/high reasoning effort according to Groq; `include_reasoning: false` hides content and does not disable reasoning. Do not use it as a no-thinking fallback. Cloudflare Qwen 3.8 documents low/medium/xhigh reasoning settings and an xhigh default; do not assume `none` works. Current global and many model entries have `drop_params: true`, so a failed/ignored no-thinking field is a material risk.

## Voice timing and fallback budget to evaluate

Proposed starting targets, not existing configuration or measured guarantees: a 3-second first-token budget for the primary, then at most one eligible fallback attempt within a total 7-second LLM-stage deadline. Separately cap total response completion at 12 seconds and stop/cancel the upstream request on timeout; capture both latency and cancellation outcomes. Keep a short spoken response cap in the Pipecat voice client, without imposing that cap on all tiny users. Tune only after benchmark results.

Try fallback before any answer audio has been delivered. Once partial text has entered speech generation or audio has played, do not silently restart a different model and repeat or contradict the answer; report a recoverable failure or use a tested application-level interruption strategy. A timeout is not a cost guarantee: requests already sent to a provider may still be billed. The configured router currently has global 8 retries, 630 seconds timeout, max 8 fallbacks; tiny also has `TimeoutErrorRetries: 0`, and deployment timeouts currently range from 15 to 120 seconds. Determine exact behavior with the deployed LiteLLM version, all error classes, group fallback and streaming before asserting that voice meets this budget. Do not shorten these global values for unrelated applications.

## Evidence and missing information

- User reports an entitlement of 10 million free GPT-6 Luna tokens/day. Verify that the exact API organization/project represented by the existing gateway credential is enrolled and that `gpt-6-luna`, this endpoint, current data-sharing settings and available daily quota qualify. Verify how to detect exhaustion before requests and actual billing/usage after a small authorised trial. Never print or copy keys. Current normal published pricing applies unless the user's entitlement covers the traffic. OpenAI's model page lists standard prices of $0.10 per million input tokens and $0.50 per million output tokens. Existing LiteLLM spend estimates are not provider invoices and cannot prove the effective paid/free classification. Respect the user's existing data-sharing selection; do not change it.
- Relevant short-call historical evidence, 30 days ending 1 November, successful responses with 1-80 output tokens and 1-1000 input tokens: NVIDIA Bolt n=55, median/p90 first response 0.75/1.59 s, completion 0.86/1.97 s. Groq GPT-OSS 120B n=143, 0.41/0.55 s first response and 0.45/0.62 s complete, but it is ineligible under the no-thinking requirement. Calls are observational, use different prompts, and prove neither quality nor current availability.
- GPT-6 Luna's `orchestration` history, 1188 successful calls, has median first response 1.38 s and median completed response 4.77 s, averaging 397 output tokens. This is mixed-purpose traffic, not a voice/no-thinking benchmark. Stored model-group failures and successes are not necessarily one-to-one independent requests and should not be presented as exact reliability rates without retry correlation.
- Existing Luna entries configure 10 rpm and 120-second model timeouts; some configure 1 million TPM. These are LiteLLM configuration values, not verified provider entitlement or daily quota. The alias `autocomplete -> tiny` makes a production change potentially broad.

## Validation and rollout

1. Preserve and compare the current exact live config, image version, model aliases, client consumers and active health without exposing credentials. Build an isolated scratch candidate; do not change shared global router settings. Keep a reviewed rollback file and identify actual restart/rollback procedure before any live change.
2. Use a local mock upstream to prove each no-thinking parameter survives the deployed adapter and that unsupported, stripped or overridden controls are rejected. Check default and caller override attempts. Verify retry behavior by failure type, total deadline, cancellation, and behavior both before and after first streamed content. The global `drop_params` setting means absence of an error is not evidence of no-thinking.
3. With account entitlement and billing verified, use a small bounded, pre-agreed set of representative text prompts to compare Luna without thinking and any fallback. Compare first token, complete response, rate-limit behavior, perceived answer quality, tool calling, and failures. No prompts or provider calls are part of this proposal.
4. Test in a separately addressed Pipecat canary with the real client and TTS, including end-of-user-speech to first audible response, interruption and reconnect. Keep the shared endpoint and `tiny` routing unchanged until behavior and rollback are reviewed. Expose explicit cloud data-routing and cost boundaries in client documentation.

## Primary references

- https://developers.openai.com/api/docs/models/gpt-6-luna
- https://console.groq.com/docs/api-reference
- https://github.com/NVIDIA-AI-Blueprints/nemotron-voice-agent/blob/main/docs/how-to/configure-llm.md
- https://docs.nvidia.com/nim/large-language-models/latest/get-started/advanced/model-specific-deployment-considerations.html
- https://developers.cloudflare.com/workers-ai/models/qwen3.8-27b/
- https://docs.litellm.ai/docs/routing

