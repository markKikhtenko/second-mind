# Architecture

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
  R --> S[(SQLite WAL + FTS5)]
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
- `telegram_formatting.py`: untrusted Markdown to safe Telegram HTML and tag-aware message splitting.
- `llm.py`: supported LM Studio API adapter.
- `agent_engine.py`: persistent agent/Skill registry, routing, bounded context, policies, approvals and run traces.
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
  Core->>DB: bounded history + relevant FTS5 memory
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

IDs are UUIDs. Exact timestamps are UTC ISO-8601; tasks with a calendar deadline but no stated time use a separate local `due_date` and never synthesize midnight or 09:00. Relative dates and weekdays enter tools as verbatim `due_expression` values and are resolved deterministically by backend code from one fixed local request timestamp. SQLite uses foreign keys, WAL and a busy timeout. FTS5 indexes memory and extracted document text. Normalized hashes plus conservative lexical equivalence deduplicate memory without embeddings. Inbox `(transport, external_id)` uniqueness prevents repeated effects after polling retries. Migration 4 separates `processing_status` from `delivery_status` and adds `telegram_outbox`, delivery-attempt history and persistent dialog ids.

Telegram delivery is intentionally at-least-once, not exactly-once: Telegram Bot API has no idempotency key and a connection can fail after Telegram accepted a message but before the client received its id. Confirmed chunk ids are persisted immediately and are never resent; an unacknowledged in-flight chunk may be duplicated after recovery. Retries are bounded and distinguish transient network/server/RetryAfter failures from permanent Bot API errors. Incoming attachment file ids are persisted before `getFile`; metadata and file downloads use 2/4/8-second retries. An exhausted or interrupted download stays in a recoverable inbox stage, while any item that reached inference is never automatically replayed.

Migration 2 adds `agent_configs`, `skills`, `agent_skills`, `tool_policies`, `tool_call_history`, `tool_approvals` and `agent_runs`; migration 3 adds `tasks.due_date`. Built-in definitions are reconciled only when their current field still equals the previous factory default. Custom prompts, tool lists, Skill contents and override paths are preserved. Custom Skills and overrides are mirrored under the user data directory, outside application files.

The Context Manager budgets prompt size by source priority: system safety rules, selected agent configuration, local date/time/UTC offset, at most four relevant Skills, current user input, relevant FTS5 memory and the newest conversation history that fits. The newest message is marked as authoritative; history is contextual only. It never sends the complete knowledge base or all agent prompts/Skills. Embeddings and vector retrieval remain deferred to v0.5.

All agents share one LM Studio Runtime provider. The default `asyncio.Lock` serializes inference so configuring more agents does not load more model instances. Core can explicitly load the selected model at startup through the supported Runtime endpoint; this is configurable and can also be triggered from Desktop. Traces record queue wait, model resolution, Runtime load, inference and tool execution separately. Simple slash commands bypass the model; deterministic routing does not add a classification LLM call.

The Storage Manager uses SQLite's online Backup API rather than copying live database files. Backup archives contain a consistent database snapshot, sanitized configuration, agent/Skill state and attachments. Restore validates archive paths and database integrity, and relocation stages a verified copy before switching configuration.

## Failure behavior

- LM Studio unavailable: chat returns 503; tasks, memory, files and GUI remain usable.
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
