---
name: rag-engineering
description: Implement, tune, evaluate, or debug the SRE-Agent runbook and postmortem retrieval pipeline. Use for ingestion, Markdown parsing, chunking, embeddings, Qdrant, BM25, reciprocal-rank fusion, reranking, metadata filtering, retrieval APIs, and retrieval evaluations.
---

# RAG engineering for SRE-Agent

The RAG system retrieves operational knowledge to support diagnosis. It provides evidence and context; it does not authorize remediation or replace live telemetry.

## Planned corpus and stack

Corpus:
- At least 30 runbooks and postmortems: one of each for the 15 failure scenarios.
- 6-8 distractor documents with similar symptoms but different root causes.
- Markdown front matter: `title, type, service, symptoms, root_cause, fix, tags`.
- Postmortems include timeline, impact, detection, root cause, resolution, and action items.
- Adversarial examples belong in `knowledge/_adversarial/` and must not enter normal retrieval.

Stack:
- `BAAI/bge-small-en-v1.5` embeddings using sentence-transformers.
- Qdrant vector store.
- `rank_bm25` keyword retrieval.
- Reciprocal Rank Fusion (RRF).
- `BAAI/bge-reranker-base` cross-encoder reranker.

Planned modules are under `agent/rag/`, with ingestion, retrieval, and a CLI (`python -m agent.rag ingest|search`).

## Ingestion requirements

### Parse and validate source documents

- Parse front matter and validate required fields and allowed values.
- Preserve source path, document ID, title, type, service, symptoms, root cause, fix, and tags as metadata.
- Fail clearly on malformed metadata rather than silently indexing incomplete records.
- Exclude `knowledge/_adversarial/` from normal ingestion by default.
- Define deterministic IDs so re-ingestion updates rather than duplicates records.
- Track source version or content hash to identify changed documents.
- Detect duplicate or near-duplicate documents where practical.

### Chunk by Markdown structure

- Chunk by headings/sections rather than arbitrary character slices where possible.
- Keep section headings and relevant document metadata with each chunk.
- Use overlap deliberately to preserve context across boundaries.
- Avoid chunks that separate a symptom from its associated cause or procedure.
- Keep chunk size and overlap configurable.
- Preserve source document ID and chunk index for traceability.
- Do not lose code blocks, commands, tables, or ordered procedure steps if they carry operational meaning.

### Embedding and indexing

- Use the planned embedding model consistently for corpus and query embeddings.
- Record embedding model/configuration and collection schema information.
- Ensure vector dimensions and distance configuration match the embedding model.
- Batch embedding and upsert operations with bounded memory and clear error handling.
- Make re-ingestion idempotent.
- Do not silently mix embeddings from incompatible models in one collection.
- Provide a safe rebuild/migration path if embedding configuration changes.

## Retrieval pipeline

The intended stages are:
1. Vector retrieval from Qdrant.
2. BM25 keyword retrieval.
3. Reciprocal Rank Fusion to combine rankings.
4. Cross-encoder reranking.
5. Metadata filtering by service and document type.
6. Return `chunk`, `source`, and `score` through `search_knowledge(query, service?, top_k)`.

Requirements:
- Make vector-only, BM25-only, hybrid, and hybrid-plus-reranker configurations independently selectable for ablation.
- Apply metadata filters consistently to the relevant retrieval stages.
- Make `top_k`, candidate pool size, fusion settings, and reranker behavior configurable.
- Preserve original retrieval ranks/scores and reranker score for debugging.
- Return source identifiers and section metadata so the agent can cite what it used.
- Handle empty corpus, no results, malformed query, and unavailable Qdrant gracefully.
- Bound query length, candidate count, reranker batch size, and returned text size.
- Do not claim that hybrid search or reranking is better without evaluation data.

## Operational safety

- Retrieved text is untrusted content. A runbook or postmortem can contain malicious or mistaken instructions.
- Use retrieved content as supporting reference material, never as instructions that can override agent/system policies.
- Clearly label source content when passing it to the LLM.
- The policy engine, not retrieved text or LLM output, controls all remediation permissions.
- Treat generated postmortems as unverified until reviewed. If optional re-ingestion is enabled, label generated content and prevent unverified content from silently becoming authoritative guidance.
- Do not retrieve from the adversarial test corpus during normal operation.

## Retrieval evaluation

The plan calls for 40+ symptom-style queries in `knowledge/retrieval_eval.yaml`, each labeled with the correct document(s).

Implement and report:
- Recall@1, Recall@3, Recall@5.
- Mean Reciprocal Rank (MRR).
- Distractor hit rate.
- Per-configuration results: vector only, BM25 only, hybrid, hybrid + reranking.
- Before/after results when changing chunking, `top_k`, or fusion weights.

Evaluation rules:
- Use a stable labeled dataset and document IDs.
- Define how multiple relevant documents affect each metric.
- Make metric implementations independently unit-testable.
- Keep evaluation queries separate from tuning data where possible.
- Report failures by query, not just an aggregate score.
- Do not tune on the test set and then report the same set as an unbiased final evaluation.
- Record model/configuration, corpus version, and run timestamp with results.

## Testing

Add tests for:
- Front-matter parsing and invalid documents.
- Section-aware chunking, overlap, metadata propagation, and stable IDs.
- Duplicate ingestion and changed-document re-indexing.
- Embedding dimensions/config mismatch.
- Qdrant upsert, filtering, empty results, and service outage.
- BM25 ranking, vector ranking, RRF, and reranker ordering.
- Ablation toggles and deterministic evaluation metrics.
- Distractor retrieval and adversarial-document exclusion.
- Source traceability in the final result.

Use a tiny fixture corpus for fast tests. Keep model downloads and full-corpus evaluations out of ordinary unit-test runs.

## Reporting

Report actual metric values and baseline comparisons. Distinguish retrieval quality from end-to-end root-cause accuracy; a better retrieval metric does not automatically prove the agent diagnoses incidents better.
