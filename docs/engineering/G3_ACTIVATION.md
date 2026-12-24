# G3 environment and activation checklist

## Credentials (server only)

Copy `backend/.env.example` to an ignored `backend/.env` for local use, or enter the same variables as secret environment settings on the backend and worker host. Never commit keys, put them into frontend variables, or paste them into logs.

```dotenv
AI_OPENAI_API_KEY=
AI_A1_ENABLED=false
AI_A1_DATA_TRANSFER_APPROVED=false
```

The standard `OPENAI_API_KEY` is also accepted if `AI_OPENAI_API_KEY` is absent. Use only one; the explicit application variable has precedence, including when blank. Restart the backend/worker after changing environment settings. Missing or placeholder keys disable A1; they do not break the saved-comment UI. There is no default paid model or price.

## Read-only verification

From the backend directory, with dependencies installed:

```sh
python -m app.a1_worker --check
```

This reports only booleans for key presence, flags, schema and local configuration. It makes no provider calls, changes no DB rows, and does not establish provider key validity. If the schema is not ready, review and apply the required migrations with a backup under the documented database procedure.

## Activation gates (not satisfied by a key alone)

1. Evaluate real candidate models on approved data; select a dated model snapshot, reviewed policy/prompt/extractor and verified current per-unit price. Record evidence of evaluation and approval. Do not copy the synthetic CI fixture rates/approvals into production.
2. Confirm provider privacy/retention terms and the selected Page owner's data-transfer approval. `store=false` is not proof of zero retention.
3. Approve finite workspace/run USD caps, with eligible 30% markup and current actual usage accounting.
4. Enable A1 flags on the server only after those checks. An existing authorized real run with its model configuration is required. The internal scoped consumer accepts `python -m app.a1_worker --workspace UUID --job UUID --once` (one claim) or without `--once` (foreground loop). It does not create a real run or fetch history. Public one-click launch and combined worker deployment remain pending.
5. Verify a small approved live sample, exact provider usage and privacy controls before broader use. No paid provider calls have been performed in CI. Ambiguous or already-paid attempts missing a result require reconciliation; do not automatically buy the same result again.
6. A2, fusion, provider Batch and full end-to-end activation remain under G3 development. Adding a key alone cannot make unfinished sections work.

No actual keys, prices, approvals or live credentials are included in the repository.

## Candidate evaluation with your future key (SS-015)

Copy `benchmarks/a1_evaluation_config.example.json` to the ignored `benchmarks/a1_evaluation_config.local.json`. Fill the actual provider model snapshot and revision, current official price source/date, USD **per-token** rates (not per million), reviewed token bounds, and your finite direct-cost cap. No prices are guessed. From backend:

```sh
python -m benchmarks.a1_live_eval --config benchmarks/a1_evaluation_config.local.json --split dev
```

This is a no-network plan. After reviewing the worst-case cost, explicitly opt into the paid synthetic evaluation with `--execute --run-name candidate-dev-01`. Use a new run name for every intentional run; no automatic retry/resume on ambiguity. Only the authored seed is sent. Local journal records dispatch, actual usage, validated predictions and any ambiguous reservation; output is ignored by Git. This is not representative model approval: independent adjudication, larger held-out corpus, approved thresholds and actual model comparison are still required. Do not rerun an ambiguous request without reconciling its provider usage.

## A2 visual adapter (partial)

The same OpenAI environment key is used by the A2 visual adapter. Leave `AI_A2_ENABLED`, `AI_A2_DATA_TRANSFER_APPROVED`, and `AI_A2_DECODER_ISOLATION_APPROVED` false until the reviewed media transfer, secure decoder deployment and model-specific visual evaluation/price and per-frame token bounds are approved. A key alone does not enable media analysis. A2 supports bounded image/frame requests, not native audio or video; independent OCR/ASR, fusion and worker activation remain incomplete. Never copy CI fixture approvals into production.

### Scoped A2 worker

`python -m app.a2_worker --check` checks local configuration only. After reviewed activation and real run setup, separate worker instances can run `python -m app.a2_worker --workspace UUID --job UUID --pool image` (or `gif`, `video`, `fusion`); `--once` claims at most one task. Fusion requires the registered internal versioned rule, uses real component receipts, and costs no additional provider tokens. No worker is enabled by a key alone; automatic run creation/monitoring remains pending.

### Internal approved real-run coordinator

`AI_REAL_RUNS_ENABLED=false` is the default. After all external approvals, current reviewed model revisions for text/image/GIF/video, owner transfer approval and workspace budget, the internal operator may use `python -m app.real_run start --workspace UUID --post UUID --owner UUID --text-model UUID --image-model UUID --gif-model UUID --video-model UUID --cap-usd AMOUNT --confirm 'START APPROVED REAL ANALYSIS'`. `--monitor` additionally requires an already-enabled webhook subscription. This queues one durable run, not a paid request. Run scoped separate consumers with `python -m app.real_run worker --workspace UUID --job UUID --pool history` (or fresh/text/image/gif/video/fusion). `--once` limits a worker to one iteration. This is not public activation, full decoder sandbox deployment or independent live model verification. Do not enable flags before those gates are met.

### Real launch and scheduler
After reviewed deployment, configure `AI_DEFAULT_TEXT_MODEL_REVISION`, `AI_DEFAULT_IMAGE_MODEL_REVISION`, `AI_DEFAULT_GIF_MODEL_REVISION`, `AI_DEFAULT_VIDEO_MODEL_REVISION` to approved registry UUIDs and explicitly enable `AI_REAL_SCHEDULER_ENABLED` and `AI_PUBLIC_LAUNCH_ENABLED`. Run separate `python -m app.real_scheduler --pool history` (fresh/text/image/gif/video/fusion) processes plus the existing private capture worker. Launch only through approved owner budget action. `--once` processes at most 25 scoped runs. No paid calls in CI or automatic deployment.

### A3 incident review
After applying reviewed 0022, enable `AI_INCIDENTS_ENABLED=true` and run `python -m app.ai_incidents` in a separate bounded worker (or `--once`). Projection is asynchronous; current evidence is revalidated on read. No additional provider charge and no automatic action or legal conclusion.


SS-019 independent media signals: bounded Tesseract English/Bengali OCR on verified sampled frames (dedup by frame hash), local whisper.cpp speech transcription of bounded extracted WAV with reviewed SHA-256 weights, timestamp/size validation, fail-closed partial coverage, independent unverified machine readings in prompt and persisted manifest. No new provider cost, no runtime weight downloads. Optional isolated deployment requires installed OCR/ASR and reviewed model weights; actual ASR quality/weight smoke remains external. New prompt/extractor revisions require fresh model approval. CI includes real generated-image OCR and mocked ASR contract. No production activation. CI pending.


SS-016 online microbatch: separately evaluated/approved same-history-context short text groups up to 25; fresh lane and incompatible/long inputs keep independent online calls. One durable dispatch latch for all group reservations, one actual provider receipt, exact integer per-unit allocation and explicit shared ledger provenance, independent validated output per comment/version, missing/duplicate output fails affected item without invented usage or automatic repeated paid call. Default size 1; new prompt revision requires approval. Asynchronous provider Batch and stronger-model escalation remain separate. CI pending.


SS-016 asynchronous historical Batch API: separately approved scoped transfer including provider file retention, current batch-mode price, bounded JSONL with per-reservation custom IDs, durable upload/create latches and exact remote identity, poll/restart and stopped-run reconciliation, actual per-item usage, expired non-executed item retry, ambiguous holds and explicit adopt of lost create receipt, short file expiry plus verified deletion. Optional disabled route; online fresh work remains independent. Official provider Batch/Files reference verified 2026-12-12. Missing/uncertain provider receipts are not silently resent. Offline tests; live provider smoke pending. CI pending.


SS-016 stronger-model escalation: separately reviewed primary/stronger route pinned in the real run configuration, one additional individually reserved and metered request for uncertain/serious/context-heavy results, both validated assessments and actual usage links persisted, conservative disagreement handling and explicit partial review if blocked/ambiguous. Default disabled; no guessed stronger model. Applied to individual, microbatch and asynchronous terminal results; bounded groups when escalation enabled. CI pending; actual model evaluation and approval remain external.
