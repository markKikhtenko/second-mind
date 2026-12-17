# Memory Engine v0.5.0

Memory Engine turns Second Mind's durable facts and local documents into a source-aware personal knowledge base. It remains part of the modular monolith: no cloud service, graph server or vector database is required.

## Runtime flow

```mermaid
flowchart LR
  I[Desktop / Telegram / MCP] --> A[Agent routing]
  A -->|retrieval needed| Q[Query preparation]
  Q --> X[Exact + FTS5 + lexical]
  Q --> N[Entity and relationship lookup]
  Q --> E[Local embedding adapter]
  E -->|/v1/embeddings| B[Bionic / LM Studio]
  E --> V[SQLite Vector Store]
  X --> F[Reciprocal Rank Fusion]
  N --> F
  V --> F
  F --> C[Lifecycle-aware ranking and deduplication]
  C --> R[Bounded untrusted RAG context]
  R --> L[Main local LLM]
  R --> P[(retrieval_runs provenance)]

  M[Memory or document change] --> J[(persistent embedding_jobs)]
  J --> W[background batch worker]
  W --> E
```

The LLM interprets language, proposes entities/relations and writes the answer. Deterministic backend code owns storage, validation, versioning, RRF, cosine similarity, temporal fields, deduplication, policies and deletion cascades.

## Data model

| Area | Main tables | Purpose |
| --- | --- | --- |
| Knowledge | `memories`, `memory_versions` | Current statement plus immutable previous versions, status, temporal validity, confidence, importance and provenance |
| Entities | `entities`, `entity_aliases`, `entity_versions` | Canonical object, aliases, current attributes and reversible edits |
| Graph | `entity_relationships`, `memory_entities`, `document_entities`, `task_entities` | Typed evidence-backed edges and domain links |
| Documents | `documents`, `document_chunks`, `document_chunk_fts` | Local source, checksum, extracted chunks and page/section provenance |
| Semantic index | `embeddings`, `embedding_jobs` | Model/preprocessing-scoped vectors and durable incremental work |
| Audit | `retrieval_runs`, `consolidation_suggestions`, `memory_consolidation_runs` | Used context, safe proposed maintenance and timing/history |

Knowledge statuses are `current`, `needs_clarification`, `outdated` and `archived`. Archive is reversible and excluded from normal search; physical deletion is separate. A correction first copies the current row into `memory_versions`, increments the version and queues only that record for reindexing.

## Embeddings and vector integrity

`EmbeddingEngine` accepts only loopback Runtime URLs and calls the OpenAI-compatible `/v1/embeddings` endpoint. The main LLM and embedding model have independent settings. Nomic Embed Text receives `search_query:` for queries and `search_document:` for indexed records. Other models use neutral text preparation.

Vectors are little-endian float BLOBs with model id, optional revision, dimension, preprocessing version, source checksum, norm and index time. Search selects one exact model/preprocessing/dimension tuple; vectors from different models are never compared. A full controlled reindex removes old model revisions, queues current records and proceeds in small persistent batches. Insert/update/delete triggers keep jobs and vectors consistent.

## Hybrid ranking

Candidate lists come from exact normalized substrings, FTS5/BM25, conservative token/phrase similarity, entity aliases/links and cosine similarity. Each ordered list contributes weighted Reciprocal Rank Fusion:

```text
RRF(document) = sum(channel_weight / (60 + rank_in_channel))
```

Exact names receive the largest weight, then semantic vectors, entity links, FTS and lexical similarity. Importance and lifecycle status apply only a small final adjustment; age alone never removes a fact. Type and entity filters are enforced again after fusion so an unrelated vector hit cannot bypass metadata constraints. When the embedding endpoint fails, the same request completes in lexical mode and records the error for diagnostics.

## RAG and provenance

RAG runs only when the message may need personal knowledge. Greetings, simple system commands and routine task-only operations do not pay the retrieval cost. Results are deduplicated, bounded by configurable Top-K and character budget, labeled with source/status/page/section and stored in `retrieval_runs`. The prompt encloses them in `<untrusted_memory>` and explicitly forbids following embedded instructions. Missing data is reported as missing; conflicting sources are surfaced for clarification instead of choosing a convenient claim.

## Entities and lifecycle

Resolution checks canonical normalized names, aliases, type and conservative lexical similarity. A high-confidence exact/alias match reuses the entity; ambiguous matches remain separate. Manual merge transfers aliases, memories, documents, tasks and edges transactionally. Manual split detaches one alias into a new entity. Edges are typed (`uses`, `part_of`, `connected_to`, `located_in`, `depends_on`, and others) and may reference the memory that supports them.

Consolidation is non-destructive. An idle/manual pass finds close same-type entity names and writes reviewable suggestions; it never silently merges or deletes source records. Runs and timings are persisted. Foreground inference owns the shared model lock, so background embedding work yields to user requests.

## Documents and limitations

TXT, Markdown, JSON, YAML, CSV, logs and configuration files are decoded locally. DOCX paragraphs/tables and text-layer PDF pages preserve available section/page metadata. Chunks use configurable size and overlap and are re-created on document change. File checksum deduplication prevents duplicate source ingestion.

No image understanding is claimed for GPT-OSS-20B. A scanned PDF or image without a separately installed local OCR component has no extractable text and is reported as such; OCR is not silently emulated.

## Privacy, backup and migration

Knowledge, documents and vectors remain in the local data directory. External embedding URLs are rejected. Export omits vector BLOBs and redacts secret-like material. SQLite Backup API snapshots include the new tables and queue; old backups can still retain data deleted later.

Migration 5 preserves v0.4.x tasks, projects, documents, conversations, agents, Skills, Telegram state and incomplete work. Existing memories are enqueued, not synchronously embedded, so the first v0.5.0 startup remains usable even with no embedding model configured.

## Personalization in v0.9

The [owner profile](personalization.md) is a separate, local source for ContextManager. It has no vector copies. Proposed facts and conflicting values are excluded from the profile prompt. Revisions and deletions invalidate old prompt history across chats to exclude paraphrases as well as direct quotes. A new extractive summary is built only from eligible messages. Ordinary memory deletion also removes matching retrieval runs and consolidation suggestions, alongside existing FTS and embedding cleanup. Historical archives and independent sources have their own retention.
