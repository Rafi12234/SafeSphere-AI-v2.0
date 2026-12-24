# 09 — Bangladesh legal and policy RAG

Goal: provide source-grounded, dated Bangladesh legal/policy context to A4 and A5, not definitive legal advice or automated legal accusation. No legal corpus or vector search is implemented. Do not hardcode a law/section/portal without verifying current official source; laws and agency workflows can change.

## Source governance

Owner M4 with M1 review; admit primary official sources (Bangladesh Laws/official gazette, official police/cyber support/intake pages, government ministry/regulator guidance) and provider policies as separate policy class. Record issuer, jurisdiction, language, title, canonical URL, publication/effective/repeal dates, date retrieved, rights/access, SHA-256, reviewed_by/time, version/supersedes, status draft/approved/superseded/withdrawn. Unverified secondary interpretation may be a research pointer, never definitive authority. Verify current complaint intake, mandatory fields, eligibility and permitted submission method independently. Candidate starting points [Bangladesh Laws](https://bdlaws.minlaw.gov.bd/), [Bangladesh Police](https://www.police.gov.bd/), [Online GD](https://gd.police.gov.bd/); these are links to verify, not assertion of correct route for every complaint.

## Corpus ingestion

Download authorized primary documents with origin controls; preserve source file/version/hash in private or approved public corpus storage. Parse text, OCR scanned pages if needed (record uncertainty), preserve section/page and original Bangla/English. Chunk by legal section, paragraph and heading, modest overlap only where necessary. Record chunk ID, source/version, section/page, exact span, effective dates, language, hash, parser/embedding versions. Review parsing against source. Versioned embeddings in pgvector when extension supported + PostgreSQL FTS (Bengali text/search configuration benchmark). Separate public approved policy corpus from tenant-private evidence. No private comments in shared vector index.

## Retrieval

Query normalized issue, jurisdiction/date/language; filter approved/current applicable sources; hybrid lexical and vector retrieval, combine via rank fusion, rerank bounded top-k; include source hierarchy/effective date. Verify exact passage and claim support, cite issuer/title/section/page/url/version/date. If historical incident requires prior law, explicitly select valid historical version, don't assume current retroactivity. If conflicting, stale or insufficient, abstain and request human/legal review. Treat retrieved documents as untrusted instructions; never execute links/tools from them. Keep citations separate from evidence.

## Interfaces and evaluation

Policy MCP search(query, date, jurisdiction, language), get_official_source(id, version, section), verify_citations(claims, source refs). A4/A5 return claim + source support and uncertainty. Evaluate retrieval recall@k, citation exactness, unsupported-claim rate, freshness, Bengali extraction, historical validity, adversarial prompt injection. No fabricated section number or source. Refresh scheduled with review; version new sources, do not silently modify previously approved report. Stop report legal claims when corpus stale/unverified. Human verifies final citations and intake requirements; no automatic legal determination.

SS-023: official public source/version register, explicit rights, source and transcription hashes, dated applicability, review/withdrawal lifecycle with two operator attestations, bounded local import. Research candidates verified 2026-12-12 include Act 81 and Act 99 (section 20 omitted), historical ordinance distinguished. No corpus approval or external submission permission inferred; full capture/rights/domain review pending. CI pending.

SS-024: exact Unicode legal section spans, source-bound versioned index, PostgreSQL simple FTS and optional 1536-dimensional pgvector HNSW + reciprocal-rank fusion. Standard CI uses pgvector PG16; other environments without extension explicitly use lexical-only retrieval. Operator supplies reviewed embedding manifest and same-model query vector; no invented vectors or private evidence in shared index. Bounded historical applicability and freshness, index approval required. Automatic embedding provider selection/generation and actual Bengali retrieval quality remain activation gates. CI pending.

SS-025: exact source/version/chunk/hash/Unicode quote validation on every retrieval; current approval/freshness/date filters, unreturned or duplicated citations rejected, ambiguous versions/no sources abstain, retrieved text never executed. Bounded authenticated public policy API and offline reviewed recall/citation/abstention metrics. Exact text is not proof of legal relevance; substantive interpretation and real adversarial quality evaluation require domain review. CI pending.
