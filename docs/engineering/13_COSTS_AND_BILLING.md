# 13 — Cost accounting, budgets and commercial plans

No live billing implementation. Existing ai_model_runs and usage_ledger are basic records; extend via reviewed schema. Invoice workspace, record initiating actor. Meter A1–A5, embeddings/rerank, media frames/audio, tools, provider messaging, storage/transfer and compute as separately disclosed categories. Don't bill same provider call through agent and MCP twice.

## Model and price registry

Store provider/model/version, capability, mode, unit type, region if applicable, effective price/date/source/currency, verification date and active status. Verify official prices and account quotas at implementation; never embed guessed fixed model price in UI. Each call records provider request ID (batch child ID), logical job, stage, actual usage (uncached/cache input, output/reasoning if billed, images/frames/audio seconds/embedding/tool units), provider price version, status, actual vs estimated, charge currency, billable eligibility, correction/refund and reconciliation. Use Decimal/NUMERIC, no floats. Retry persistence same provider charge idempotent; separate genuinely billed attempts recorded; ambiguous timeout cost pending reconciliation.

```text
provider_cost = sum(billed_units_i * price_per_unit_i)
eligible_direct = sum(distinct billable provider cost events)
markup = eligible_direct * 0.30
subtotal = eligible_direct + markup + disclosed other charges
total_due = subtotal + applicable taxes/fees - credits
```
30% markup (not margin): $100 eligible direct -> $130 before other costs; gross margin on that revenue ~23.08% before overhead. Decide included categories with owner; no hidden double charge. Round at invoice currency boundary; FX source/time/rate if billing BDT; legal/tax/payment review. Correct immutable ledger using compensating entries.

## Cost and quota before execution

Estimate by missing comments, modality, sample frames/audio duration, context, escalation and retries, current prices; one estimate/range and authorization at Start Analysis (including continuous monitoring cap), not a confirmation per page/agent. Reserve budget for each stage inside the batch and fresh lane before paid work; pause run when cap is exhausted, present one actionable resume/budget control. Never release the next historical fetch when required analysis cannot proceed within approved cap. Atomic workspace reservation + hard spend cap before call; release unused, reconcile actual cost, stop/cancel on cap; track concurrent pending reservations. Per-tenant rate/volume/storage/day budgets, priority live vs historical. Batch mode if allowed and lower cost; cache eligible unchanged results. No unlimited auto-escalation or surprise charge. Meter reused/skipped/failed/partial separately. Provider statements reconcile daily/periodic; billable vs absorbed failures explicit. Budget reserve before provider call, not after.

## Capacity examples (not provider prices)

1M text × 200 effective input + 50 output tokens = 200M input + 50M output; cost = 200×input $/M + 50×output $/M, plus reasoning if separately billed, retries/escalation. Apply actual batch discount only where supported. Prior discussion's illustrative token-price assumptions are not a current verified quote. Mixed example 480K visual inputs and 2,500 minutes audio before dedup/extra sampling; charge per actual provider units not text-equivalent guesses. Storage example 150 GB binaries plus derivatives and egress. Add infrastructure/support and payment overhead; markup alone not guaranteed profitable. Measure prototype workloads before setting plans.

Billing UI: per-agent/per-job/per-period, direct cost, estimated/unreconciled vs final, eligible markup, other fees, total, remaining cap, invoice and credits. No real payment until ledger, pricing, refund, tax and compliance gates. Tests: concurrency cap, retries, batch children, provider discrepancy, Decimal/FX/rounding, invoice total, tenant isolation.

Run/batch totals aggregate distinct actual paid requests and independent comment outcomes; reused unchanged stage results are not new model charges. Edits may incur legitimate reanalysis cost for changed input; old-result replacement does not erase historical metered cost. SS-050 mocked stages never bill and cannot be described as real AI. Production one-click monitoring requires SS-013 cost gate.

SS-013 0019: immutable versioned USD price snapshots and actual usage events, exact Decimal per-unit calculations, eligible 30% markup, atomic workspace/run maximum-charge reservations, dispatch latch, stale/ambiguous request reconciliation and scoped actual-cost receipt for fresh model results. Reuse needs no new cost event. Actual usage can exceed the estimate and is recorded rather than suppressed; run budget gate blocks further work. No default provider rates, real charges or payment/approval UI; tests use synthetic rates only. Live provider reconciliation, correction ledger, external price verification and real authorization/launch integration remain required. CI pending.

SS-035: 0034 unifies actual events (A1/A2 allocations, A4/A5) and held reserves, compares execution counters, protects globally distinct provider receipt identities, adds owner step-up cap, bounded statement review and compensating commercial adjustments. Non-payable USD review statement rounds once, excludes unmetered costs and taxes; corrections never alter execution counters. Statement evidence is manually recorded, not provider-authenticated. Live pricing, reconciliation, tax/payment review and final invoice remain external. CI pending.

SS-036: protected owner billing screen consumes actual ledger only, preserves exact decimal display, shows held estimates separately, cap, non-payable period statement, paged usage events and owner-reviewed correction entries. No payment or actual invoice due. CI pending.
