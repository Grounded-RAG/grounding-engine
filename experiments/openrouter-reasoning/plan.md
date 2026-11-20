# Free OpenRouter date and multi-hop check

This is a small, authored capability check, not LoCoMo. Eight fictional business
records include meeting minutes, a charter, a personnel register, a supplier
directory, a receipt, a staffing update, and a superseding change notice. They
contain distractor dates and require two or three documents for the multi-hop
answers. No private customer material is sent to model providers.

## Fixed acceptance criteria

Nine questions per model cover four date cases, two multi-hop cases, one direct
lookup, and two abstentions. Answer patterns and required source documents are
fixed in cases.json before inference. Record answer correctness separately from
complete source-chain coverage and quote validity. An answer is fully supported
only if all required documents are cited and quotes are literal source excerpts.
Abstentions must acknowledge missing precision/evidence and avoid invented values.

Compare two currently zero-priced :free models, pinned by identifier. Two paths:
(1) provider-only, given the complete source pack, bypassing retrieval and app
validators; (2) actual app API routes/services, real database, retrieval, generation,
verification, and saved traces. The API runs in-process using ASGI transport, not
an HTTP mock. Uploads go through the real Docker ingestion worker. Existing local
hash embeddings remain in use: no local neural models or paid embeddings run.
This permits attribution of context-selection/validation failures; it does not
establish neural retrieval quality. Date helper answers are reported as such and
must not be attributed to the remote language model.

Budget: at most 40 real provider HTTP attempts in the entire run, sequentially,
with at least four seconds between starts, 90-second request timeout, and 1536
maximum output tokens per attempt. Existing app validation/transport retries count
against the same cap. No paid models or model fallbacks. Enforce :free identifiers,
current zero catalog prices, and provider.max_price prompt/completion/request = 0
on every actual generation request. Stop on authorization/quota errors or missing
usage cost rather than making unbounded retries. Record actual returned model,
provider usage/cost when available, and timing. Credentials are never reported.

Both local models loaded during initial setup were unloaded after the user's
correction to OpenRouter. The tiny local readiness chat failed before inference
because that server rejected json_object; a local embedding readiness check had
succeeded. No local document QA run was performed.

## Availability adjustment before capability scoring

The initial pinned Gemma 4 31B free request returned HTTP 429 before any answer.
The runner stopped at one attempt. An account-status check succeeded, and one
bounded ERNIE Flash readiness request returned READY with usage.cost=0. No account
credits were purchased. The capability comparison therefore uses
`baidu/ernie-5.5-flash-preview:free` and `liquid/lfm-3-1.7b:free`, both verified
zero-price in the public catalog. This is an availability adjustment, not removal
of an incorrect model answer. Initial failures remain under results/initial.
The 40-attempt ceiling includes those initial and diagnostic requests.

## User-selected model

The user selected `nvidia/nemotron-3-ultra-550b-a55b:free` on OpenRouter through
`openai_compatible_v1`. ERNIE and LFM each answered one corpus question, then hit
explicit upstream shared-pool 429 limits; those are recorded, not scored as wrong
reasoning answers. For Nemotron, request low reasoning effort, exclude reasoning
text from output, and retain the same 1536-token output cap. A shared-pool 429 now
gets at most one four-second retry; account/unknown quota errors still stop the
run. All retries consume the same global 40-attempt budget. No model fallback.

## Final execution status

Nemotron completed six full-corpus and six app-path date/multi-hop checks. The
next direct-lookup request returned an account-wide daily free quota error (50
limit, 0 remaining). No more inference requests were sent. Across all stages: 22
HTTP attempts, 18 successful zero-cost responses, and four HTTP errors. The three
controls remain incomplete. See report.md; no production behavior was changed.

Primary routing references used for the request guard:
- https://openrouter.ai/docs/guides/routing/provider-selection (zero max_price)
- https://openrouter.ai/docs/guides/routing/routers/free-router (:free routing)
- https://openrouter.ai/docs/api_reference/limits (free limits and 429 behavior)
