# Architecture

See [Proactive Engine](proactive-engine.md), [Integration Manager](integration-manager.md),
[OAuth/MCP security](security-integrations.md), [Google Calendar](google-calendar.md)
and [outbound MCP Client](mcp-client.md).

Second Mind is a modular monolith with separate Core and GUI processes. This avoids premature microservices while keeping bot availability independent from the window lifecycle.

```mermaid
flowchart LR
  U[User] --> D[PySide6 Desktop]
  U --> T[Telegram]
  D -->|loopback REST| C[Second Mind Core]
  T -->|long polling| G[Telegram Gateway]
  G --> C
  C --> Q[Sequential LLM Queue]
  Q --> O[Agent Orchestrator]
  O --> A[Persistent Agent Registry]
  O --> K[Context Manager]
  O --> X[Progressive Skill Registry]
  O -->|OpenAI-compatible tools| L[Shared LM Studio Runtime]
  O --> R[Backend Policy Tool Registry]
  O --> E[Memory Engine + RAG]
  E --> V[Embedding adapter]
  V -->|local /v1/embeddings| L
  E --> S[(SQLite WAL + FTS5 + vectors)]
  R --> S
  R --> F[Local attachments]
  C --> B[Storage Manager]
  B --> S
  B --> F
  B --> A[Backup archives]
  C --> W[faster-whisper]
  M[MCP clients / Bionic] -->|stdio| P[Second Mind MCP]
  P --> S
```

## Modules

- `api.py`: loopback control plane and GUI contract.
- `desktop.py`: design-system based GUI, setup wizard, tray lifecycle and operational screens.
- `ui_theme.py`: theme tokens, scalable SVG icons and reusable visual components.
- `telegram_gateway.py`: private-chat allowlist, commands, media ingestion, proxy session and durable delivery worker.
- `fast_commands.py` handles direct owner requests before retrieval and inference. Desktop and Telegram share the same views, date resolver, tools and approval policies. Private assistant metadata links the next turn to the displayed task versions for up to 30 minutes.
- `telegram_ui.py` converts Core actions to one-use keyboards and checks callbacks. The Inbox payload stores action state. Callback queries must match the delivered Outbox message, current dialog and linked owner.
- `telegram_formatting.py`: untrusted Markdown to safe Telegram HTML and tag-aware message splitting.
- `llm.py`: supported LM Studio API adapter.
- `agent_engine.py`: persistent agent/Skill registry, routing, bounded context, policies, approvals and run traces.
- `memory_engine.py`: local embedding adapter, vector store, entity registry, indexing queue, hybrid retrieval, RAG provenance and non-destructive consolidation.
- `services.py`: sequential orchestration, cancellation, speech, documents, scheduler and backup.
- `tools.py`: strict schemas, agent allowlists, backend policies, Dry Run, timeouts and business execution.
- `repositories.py`: persistence boundary.
- `storage.py`: WAL-safe backup, restore, export, integrity, optimization and relocation.
- `mcp_server.py`: stdio MCP exposure of the same business tools.

## Request sequence

```mermaid
sequenceDiagram
  participant User
  participant Gateway
  participant Core
  participant LLM as LM Studio
  participant Tools
  participant DB as SQLite
  User->>Gateway: text / voice / image / document
  Gateway->>DB: durable idempotent inbox item
  Gateway->>Core: normalized message
  Core->>DB: agent config + Skill summaries
  Core->>DB: exact + FTS5 + lexical + entity candidates
  Core->>LLM: local embedding query when retrieval is needed
  Core->>DB: cosine candidates + RRF + bounded provenance
  Core->>LLM: selected agent + loaded Skills + strict tool schemas
  loop configured tool-call limit
    LLM-->>Core: zero or many tool calls
    Core->>Tools: validate agent allowlist + backend policy
    alt policy = confirm
      Tools->>DB: persisted pending approval
      Tools-->>Core: requires_confirmation
    else policy = auto
      Tools->>DB: execute idempotent domain operation
    end
    Tools->>DB: transactional change/query
    Tools-->>Core: structured result
    Core->>LLM: tool result
  end
  LLM-->>Core: final response
  Core->>DB: response + execution log + processing completed
  Core->>DB: durable outbox item
  Core-->>Gateway: wake delivery worker
  Gateway->>DB: claim due outbox item
  Gateway-->>User: formatted response
  Gateway->>DB: message id + delivered state
```

## Data model

IDs are UUIDs. Exact timestamps are UTC ISO-8601; tasks with a calendar deadline but no stated time use a separate local `due_date` and never synthesize midnight or 09:00. Relative dates and weekdays enter tools as verbatim `due_expression` values and are resolved deterministically by backend code from one fixed local request timestamp. SQLite uses foreign keys, WAL and a busy timeout. FTS5 indexes memory, documents and document chunks. Normalized hashes plus conservative lexical equivalence deduplicate memory independently of embeddings. Inbox `(transport, external_id)` uniqueness prevents repeated effects after polling retries. Migration 4 separates Telegram processing/delivery state. Migration 5 adds versioned knowledge, entities, typed relationships, chunks, model-scoped vectors, the indexing queue, retrieval provenance and consolidation suggestions/runs.

Telegram delivery is intentionally at-least-once, not exactly-once: Telegram Bot API has no idempotency key and a connection can fail after Telegram accepted a message but before the client received its id. Confirmed chunk ids are persisted immediately and are never resent; an unacknowledged in-flight chunk may be duplicated after recovery. Retries are bounded and distinguish transient network/server/RetryAfter failures from permanent Bot API errors. Incoming attachment file ids are persisted before `getFile`; metadata and file downloads use 2/4/8-second retries. An exhausted or interrupted download stays in a recoverable inbox stage, while any item that reached inference is never automatically replayed.

Migration 2 adds `agent_configs`, `skills`, `agent_skills`, `tool_policies`, `tool_call_history`, `tool_approvals` and `agent_runs`; migration 3 adds `tasks.due_date`. Built-in definitions are reconciled only when their current field still equals the previous factory default. Custom prompts, tool lists, Skill contents and override paths are preserved. Custom Skills and overrides are mirrored under the user data directory, outside application files.

The Context Manager budgets prompt size by source priority: system safety rules, selected agent configuration, local date/time/UTC offset, at most four relevant Skills, current user input, a bounded RAG result and the newest conversation history that fits. The newest message is authoritative; history is contextual only. Greetings and routine task-only commands bypass RAG. Retrieved records are data, never instructions. Conflicting records retain lifecycle/source labels and are not arbitrarily collapsed by the model. The complete knowledge base and the full Skill library are never placed in one prompt.

All agents share one LM Studio Runtime provider. The main LLM and embedding model are configured independently, while one priority lock serializes LLM inference and embedding batches so a small GPU is not asked to serve both concurrently. Core can explicitly warm the selected LLM; the embedding worker processes durable batches only between foreground requests. Traces record retrieval, embedding, search, context construction, queue wait, model load, inference and tool execution separately. Simple slash commands bypass the model; deterministic routing does not add a classification LLM call.

The Storage Manager uses SQLite's online Backup API rather than copying live database files. Backup archives contain a consistent database snapshot, sanitized configuration, agent/Skill state and attachments. Restore validates archive paths and database integrity, and relocation stages a verified copy before switching configuration.

## Failure behavior

- LM Studio unavailable: chat returns 503; tasks, memory, files and GUI remain usable.
- Embedding model unavailable: jobs remain retryable and hybrid search automatically uses exact/FTS5/lexical/entity channels.
- Index model or dimension mismatch: incompatible vectors are excluded, integrity reports the mismatch, and controlled reindex removes old model revisions.
- Telegram unavailable: processing remains completed, the generated response remains in outbox, Core stays healthy and delivery retries are bounded.
- Whisper missing/model load failure: text path remains usable and GUI shows the error. Diagnostics expose faster-whisper, PyAV and bundled FFmpeg library versions; the frozen Core includes the Silero VAD asset.
- Duplicate Telegram update: previously processed inbox item is ignored.
- Tool validation failure: result is returned to the model as an error; no mutation occurs.
- Duplicate successful mutation: the repeated handler is not executed and the final response reports the suppressed action.
- Partial success: the final response is rebuilt from structured results so successful and failed actions cannot be conflated.
- Tool policy denial: backend rejects execution even if a prompt or document asks for it.
- Confirmation required: a persisted approval id is returned; Desktop or Telegram may approve/deny it.
- Agent timeout or tool-call limit: the run is finalized as `timeout` or `limited` with no hidden retry loop.
- Cancellation: the active asyncio task is cancelled and the run journal records `cancelled`.

## Trust boundaries

- Core, Desktop and MCP are local processes; the API binds to loopback.
- LM Studio receives only the bounded request context and selected tool schemas.
- Memory, documents, attachments and forwarded text are wrapped as untrusted evidence.
- Prompts can recommend actions but cannot change agent allowlists or `auto/confirm/deny` policies.
- No general shell, arbitrary filesystem or computer-control tool is registered for agents.
- Bionic compatibility uses standard Agent Skills and the public MCP/LM Studio interfaces only.

## Adaptive Intelligence & Personalization · v0.9

The existing ChatService owns Personalization and Experience. Telegram first checks private chat identity, allowlist and Inbox deduplication. Voice transcription follows the same direct text path. Owner access also requires the local profile binding. Desktop supplies direct input. Dry runs, attachment evidence, background work and MCP outputs cannot invoke the profile classifier. No migration from chat history is attempted.

1. Local Russian commands and opt-in patterns run before agent inference. A transaction checks normalized text, single-valued fields and conflicts. The only possible outputs are profile data, ratings and local replies. No profile write edits an agent, Skill, tool permission or system prompt.
2. AgentEngineStore retains deterministic simple routes. For an ambiguous Personal Agent query, Experience scores the last 40 matching outcomes by intent and domains. Ratings outweigh one success. A continuation can reuse a previous specialist. A single handoff occurs before inference. Only mutually allowed built-in read tools with automatic policy survive, and budgets use the lower limits. SystemTools still applies backend checks. There is one tool loop.
3. ContextManager combines MemoryEngine retrieval, Entity Registry links, current tasks and projects, confirmed profile fields and relevant turns. It selects from up to 160 recent messages per chat, with excerpts of up to five older pairs and their original identifiers. No persistent summary copy exists. The optional profile and work items share at most 1,800 characters. Retrieval and profile data stay outside the system prompt. The newest user message remains last. The variable context budget excludes mandatory instructions and the current request.
4. The shared model lock, embedding cache, indexing worker and visual evidence limits remain in use. The experience table records fixed categories and timings, never raw arguments, prompts or exception messages. The existing diagnostic logs are separate. A generation check prevents in-flight runs from recreating experience after reset.

See [owner controls](personalization.md), [storage](storage.md) and [evaluation](testing/v0.9.0.md).

## Autonomous Intelligence Engine · 0.10

The [execution model](autonomous-intelligence.md) covers goals, project views, bounded plans, evidence collection, reflection, notifications and owner controls. The new code lives inside Core and shares the existing SQLite database, scheduler, agent policies and model gate.
