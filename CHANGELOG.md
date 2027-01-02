# Changelog

All notable changes follow Keep a Changelog. Versions use Semantic Versioning.

## [Unreleased]

## [0.10.5] - 2027-01-02

### Diagnostics & Reliability

- Added asynchronous checks in Monitoring, a separate Runtime probe, an explicit generation test with timing and token metrics, and Telegram network and delivery diagnostics.
- Added a local ZIP with a Russian summary and a machine-readable allowlist of technical data. Desktop can create a limited report when Core is offline.
- Added a size-limited, rotating error journal with grouped counts, filters, recovery instructions and shortcuts to settings.
- Extended clean install and upgrade checks to inspect the installed diagnostics archive. No schema migration, new dependencies or automatic uploads. See the [diagnostics guide](docs/diagnostics.md).

## [0.10.4] - 2027-01-02

### Fast Commands & Everyday Experience

- Shared Russian fast commands across Desktop and Telegram for tasks, reminders, deadlines, lists and system status. Added conversational follow-ups, guarded number selection and undo for the most recent direct reschedule.
- Added a Desktop switch for Telegram voice transcripts, actionable service errors and safe retries for connection checks.
- Added route, generation, model calls, tools and results to the event log. Fast commands skip inference, embedding and retrieval.
- Extended upgrade tests for Telegram preferences and Google Calendar configuration. No database migration or new dependency. See the [offline comparison](docs/testing/v0.10.4.md).

## [0.10.3] - 2027-01-01

### Telegram UX Improvements

- Expanded the menu to 14 commands and added direct Russian queries for daily plans, overdue tasks, goals, projects and work in progress. Core can answer without model inference.
- Added paginated inline keyboards for tasks, goals, assignments, initiatives and approvals. The gateway edits the current message and retries delivery through Outbox.
- Bound single-use actions to the linked owner, conversation and delivered message. Core rechecks current data and tool permissions when handling actions and approvals. No database migration is required.
- Added an optional voice transcript, one editable progress message and a shared Whisper loading lock. System status now shows the version, Runtime, model, Telegram, assignments and delivery queue.
- Extended the Windows upgrade test to verify a disposable Telegram credential alongside existing settings, user data, autostart and desktop shortcut checks.

## [0.10.2] - 2027-01-01

### Workspace UX Improvements

- Goal and project cards show progress, next steps, related records and history. Task checkboxes save through Core. Manual estimates remain independent of task counts.
- Desktop restores the last section, tabs, resizable sidebar, workspace splitter and window geometry. Refreshes preserve the selected record and scroll position.
- Enter sends a chat message, Shift+Enter inserts a line and Ctrl+Enter still sends. Copy individual code blocks or the full reply, see response timing and jump to the latest message without losing your reading position.
- The tray opens a conversation, task or note in the running window and shows Core and Telegram status. It also offers background pause, settings and exit.
- The Windows upgrade check now verifies a confirmed profile entry and a goal linked to a task alongside shortcut identity, autostart and model and Telegram settings. The 0.10.1 icon and database schema are unchanged.

## [0.10.1] - 2027-01-01

### Changed

- Updated the [Second Mind icon](docs/design/README.md) across the Windows executables, Setup, uninstaller and Desktop. The 16, 20 and 24 px frames use a larger mark with simpler shading.
- Setup now requests a targeted Explorer refresh while preserving the existing desktop shortcut and its location.

### Fixed

- The sidebar keeps the logo, collapse button and Core status visible in small windows. Navigation icons follow theme changes, and the tray can restore a minimized window.
- Workspace actions use the correct icons. Goal and milestone dates use the local day-month-year format.
- Partial goal edits preserve omitted fields and links. Explicitly clearing fields still works.
- Scheduled runs skip missing local times during the spring clock change with APScheduler 3.11.4.

## [0.10.0] - 2026-12-18

### Added

- Personal Workspace for goals, tasks, milestones, initiatives, assignments, research and decision history.
- SQLite v10 with source invalidation, reviewable checkpoints, restorable stop state and structured exports.
- Owner commands in Desktop and Telegram, constrained Workspace tools, 15 targeted Skills and approved MCP reads.
- Four autonomy modes. New scheduled analysis and assignment execution are opt-in. Scheduled briefings can include selected workspace sections.

### Fixed

- Knowledge deduplication preserves different numeric measurements, dates and versions.
- Archive restore pauses queued workspace assignments before automation recovery.

See the [guide](docs/workspace.md) and [Windows test report](docs/testing/v0.10.0.md).

## [0.9.0] - 2026-12-17

### Added

- Opt-in owner profile, evidence and change history, temporary values, feedback, conflict review and JSON export in Desktop.
- Russian profile commands in Desktop and linked private Telegram text and voice conversations.
- Topic selection, extractive summaries with message references, bounded read-only delegation and local task statistics.
- SQLite v9, repeatable offline and live evaluation scripts, and packaged profile and upgrade checks.

### Changed

- Revoke prompt history when knowledge is removed or replaced. Apply validity dates before adding ordinary memories to prompts.
- Enforce selected tool lists during execution, preserve explicit denials and recheck Telegram recipients at delivery.

[Usage and privacy](docs/personalization.md) · [Testing](docs/testing/v0.9.0.md)

## [0.8.0] - 2026-12-17

### Added

- Desktop and Telegram attachment receipts, gallery, OCR overlays, per-page progress, cancellation, retry and SHA-256 deduplication.
- Local bilingual Tesseract 5, mixed PDF extraction, DOCX images and tables, read-only XLSX formulas and cached values, JSON table export.
- Runtime capability checks and a randomized image challenge for optional Vision. Independent OCR fallback, source-aware chat evidence, explicit indexing and entity links.
- SQLite v8 migration, file and directory automation sources, permission-checked attachment tools, MCP and 13 new Skills.
- Installed Core smoke tests for real OCR, scanned PDF and XLSX.

### Changed

- The text model receives bounded textual evidence. Document instructions cannot authorize attachment actions. Model discovery and inference use loopback without environment proxies.
- New document imports share the attachment pipeline. Chat files use a configurable retention policy.

## [0.7.0] - 2026-12-17

### Added

- Automation Center with a guided builder, inactive templates, calendar and event triggers, manual controls, execution history and notifications.
- SQLite v7 schedules, measured state, bounded catch-up, cancellation, failure recovery and transactionally queued Telegram delivery.
- Agent-assisted drafting, 15 automation Skills, backend-validated comparisons, morning and evening briefings, public JSON, GitHub, RSS, local metrics and scoped MCP reads.
- Automation tools for Desktop, Telegram, the loopback API and MCP. Background inference uses the shared runtime and yields to waiting interactive calls.

### Changed

- SchedulerService now checks automation work alongside existing backups and reminders. Interrupted actions and uncertain Telegram deliveries require review.
- Windows packages include the timezone database. Release smoke tests verify the packaged automation queue and MCP discovery.

## [0.6.0] - 2026-12-12

### Added

- Unified Integration Manager with persisted state, permissions, timeouts, retry policy, metrics, redacted operation history and migration 6.
- Functional Desktop Integration Center for overview, connected services, catalog, OAuth, MCP servers, permissions, history and diagnostics.
- Google Desktop OAuth through the system browser with loopback callback, PKCE, state verification, token refresh/revocation and Credential Manager storage.
- Google Calendar provider for calendar/event listing, search, create, update, move, delete, all-day/recurring events, reminders, free/busy and available-slot calculation.
- Day, week, month and event-list calendar views combining explicitly distinct local reminders and Google events with source, filters and freshness state.
- Incremental Calendar sync with external IDs, sync-token expiry recovery, deleted-event handling, ETag conflicts and stale-aware local caching.
- Outbound MCP Client for stdio and Streamable HTTP using the official MCP SDK 2.x, with tools/resources/prompts discovery, reconnect, cancellation and list-change refresh.
- Safe MCP JSON import/export, explicit local-command approval, Credential Manager secret references, per-tool enablement and agent assignment.
- Eleven calendar/integration/MCP Skills and Russian scenarios, bringing the built-in library to 42 Skills.
- Reproducible real-protocol MCP stdio/HTTP fixtures plus OAuth, calendar policy, idempotency and migration regressions.

### Changed

- Tool Registry now reports source metadata and supports namespaced integration/MCP tools without loading every external schema into every agent context.
- Calendar and Personal agents can route authorized Google Calendar requests through the same Core path used by Desktop and Telegram.
- Monitoring separates LLM inference, local-tool and external-tool time and exposes integration/MCP health in Core diagnostics.
- The incoming MCP Server was migrated from the v1 FastMCP API to MCPServer in SDK 2.x and now exposes calendar operations.

### Security

- OAuth access/refresh tokens, Google Client Secret and MCP credentials are never written to SQLite, JSON exports or diagnostic logs.
- Imported stdio commands are disabled and unapproved; Second Mind documents that process/environment control is not a full Windows sandbox.
- External MCP descriptions, schemas, resources, prompts and results are bounded and explicitly treated as untrusted data that cannot grant permissions or alter system policy.
- Calendar mutations use deterministic event IDs for ambiguous network outcomes, ETag conflict checks and `sendUpdates=none` by default.

### Testing

- Automated coverage distinguishes mocked Google/OAuth endpoints from real MCP protocol sessions.
- Local Bionic on `127.0.0.1:1235` was unavailable during the release run; GPT-OSS/Nomic real-runtime checks remain explicitly unverified rather than replaced by mocks.

## [0.5.0] - 2026-12-04

### Added

- Versioned local knowledge records with categories, tags, temporal validity, confidence, importance, lifecycle states, provenance and reversible history.
- SQLite Entity Registry with aliases, typed relationships, linked memories/documents/tasks, change history, manual merge/split and bounded graph traversal.
- Local OpenAI-compatible Embedding Engine with Nomic query/document prefixes, batching, retries, cache, model/dimension/preprocessing metadata and a persistent incremental queue.
- SQLite Vector Store abstraction with model-scoped float vectors, cosine search, integrity checks and deterministic cleanup on update or deletion.
- Reciprocal Rank Fusion across exact, FTS5, lexical, entity and vector channels with automatic lexical fallback.
- Source-aware, bounded RAG with retrieval-run provenance and untrusted-context boundaries shared by Desktop and Telegram conversations.
- Chunking and indexing for TXT, Markdown, text PDF, DOCX, JSON, YAML, CSV, log and configuration files.
- Memory Center overview, knowledge browser, entity catalog/cards, interactive filtered graph and asynchronous index controls.
- Twelve knowledge-focused Skills and matching REST, agent Tool Registry and MCP operations.
- Safe background consolidation suggestions, readable Markdown export and benchmark coverage at 1k/10k/50k records.

### Changed

- Main LLM and embedding model are independent settings but share one priority lock to avoid uncontrolled concurrent model use on limited VRAM.
- Existing memories are queued for gradual indexing during migration 5; Core startup and ordinary search remain available without embeddings.
- Storage backups include every new table, while JSON/Markdown exports exclude vectors and redact secret-like content.

### Security

- Embedding endpoints must use loopback; knowledge and vectors are never sent to an external embedding API.
- Retrieved memory and document chunks are explicitly delimited as untrusted evidence. Conflicting sources are surfaced rather than resolved arbitrarily.
- Physical deletion cascades through history, links, vectors and pending index work; older backup archives remain unchanged and may retain deleted data.

### Testing

- Added semantic retrieval, fallback, lifecycle/history, entity resolution/graph, document chunking and deletion regressions.
- Added a standalone SQLite retrieval benchmark; real local Runtime checks remain distinct from mocked embedding tests.

## [0.4.5] - 2026-12-03

### Added

- Durable SQLite Telegram outbox, per-attempt history, restart recovery, bounded exponential backoff with jitter, `RetryAfter` support and manual retry/cancel controls that never repeat inference.
- Safe Markdown-to-Telegram-HTML rendering for emphasis, lists, links, quotes and code, tag-safe message splitting and plain-text fallback.
- `/start`, `/help`, `/status`, `/cancel` and `/new` commands without mandatory LLM calls, command registration and a maintained typing indicator.
- Direct, HTTP and SOCKS5 Telegram connection modes with GUI testing; proxy credentials live in Windows Credential Manager.
- Real Telegram monitoring for polling, API connection, message counts, delivery queue, attempts, failures and network errors.
- Runtime dependency diagnostics and explicit packaged SOCKS/TLS dependencies.
- Audio runtime diagnostics for faster-whisper, PyAV and bundled FFmpeg libraries, plus real Russian OGG/Opus, WAV and MP3 fixtures.

### Changed

- Incoming processing and outgoing delivery now have independent persisted states. A completed tool mutation remains completed when Telegram delivery fails.
- Telegram attachment metadata/download uses verified TLS, bounded DNS caching, explicit session/connector limits and exact 2/4/8-second retries; interrupted downloads remain durable and resume without repeating inference.
- Telegram is private-chat-only in addition to the existing User ID allowlist, and user-facing failures no longer expose Python exceptions.
- Telegram conversations have a persistent current dialog id; `/new` changes only conversational history and preserves shared memory/tasks.
- The detached updater passes an empty installer task set. Inno Setup skips application shortcuts and autostart entries on an existing installation unless explicit repair mode is requested.

### Fixed

- Markdown markers such as `**bold**` are no longer displayed literally in Telegram.
- Temporary `api.telegram.org` connection failures no longer discard a generated response or make the incoming update eligible for repeated agent actions.
- SOCKS5 support, CA certificates and dynamically imported proxy modules are included in frozen Core/MCP builds; installed operation does not rely on `requests`, system Python or global packages.
- Desktop and Start menu shortcut filesystem objects are not deleted or recreated during normal updates, and manually removed shortcuts are not restored.
- `faster-whisper 1.2.1` is locked to the compatible, non-yanked `PyAV 18.1.1`; PyInstaller now includes its FFmpeg DLLs, package metadata and Silero VAD ONNX asset.

### Testing

- Added formatting, escaping, long-message, code-block, outbox recovery, duplicate-update, proxy credential, private-chat, system-command, delivery and installer-policy regressions.
- Added live Bot API metadata/download diagnostics, exact network-delay tests, three-format decoder tests and packaged-Core Russian transcription tests.
- Mock tests remain separate from real Telegram/Bionic checks; limitations are recorded in `docs/testing/v0.4.5.md`.

## [0.4.4] - 2026-12-03

### Fixed

- Telegram Start, Stop and Restart buttons now discard the `QPushButton.clicked(bool)` state instead of substituting it for the API action name.
- The shared GUI button adapter now prevents Qt checked-state arguments from overriding optional callback parameters.
- Desktop HTTP diagnostics now include the request method, API path and response status while redacting query strings, credentials and Telegram bot tokens.
- Telegram configured for automatic startup is covered as part of the Core startup lifecycle.

### Testing

- Added real Qt mouse-click regressions for all three Telegram controls and the shared button adapter.
- Added regressions for secret-safe HTTP diagnostics and Telegram automatic startup with Core.

## [0.4.3] - 2026-12-03

### Fixed

- Update discovery no longer calls the unauthenticated, rate-limited GitHub Releases API. It follows GitHub's public latest-release redirect and downloads the Ed25519-signed manifest and signature from deterministic release asset URLs.
- The updater still verifies repository, tag, version, installer name, size, Ed25519 signature and SHA-256 before download or installation.
- Warning and error message boxes now receive an explicit theme-local background, foreground and button style, preventing unreadable dark text on a black native dialog; standard buttons remain localized.

## [0.4.2] - 2026-12-03

### Added

- Deterministic backend Date Resolver for relative dates, weekdays, explicit dates and month/year boundaries; LLM tool calls now pass verbatim `due_expression` instead of performing calendar arithmetic.
- Explicit LM Studio model loading through the Runtime API, optional Core-start warmup, manual GUI warmup and global GPT-OSS Reasoning Effort settings.
- Per-request timing for queue wait, model resolution, Runtime-reported model loading, inference and tool execution, exposed in traces, logs and Desktop execution details.

### Changed

- Routine task moves load only relevant Skills and the `search_tasks`/`update_task` schemas, use a smaller history/context budget and no longer retrieve unrelated memory or project-classification instructions.
- A single verified task mutation can produce its final response directly from the tool result, avoiding an extra LLM call.
- Idempotent task updates return the existing task without issuing a database update when the requested deadline is already present.

### Fixed

- “Ближайший понедельник” from 2026-12-02 now resolves to 2026-12-07 rather than 2026-12-05.
- Dashboard and settings show the model's actual loaded/loading/available state instead of equating Runtime availability with a loaded model.
- Modal dialogs follow the active light/dark palette; standard Yes, No and Close buttons are localized as «Да», «Нет» and «Закрыть».

### Testing

- Added regressions for relative dates, weekdays, explicit times, month/year rollover, leap-day clamping, cold-load telemetry, warmup controls, minimal routing, idempotent updates, verified-result finalization and modal localization.

## [0.4.1] - 2026-12-02

### Added

- `search_tasks` across the repository, Tool Registry, agent profiles, REST API and MCP so agents resolve human task descriptions without asking for UUIDs.
- Date-only task deadlines (`due_date`) alongside timezone-aware exact deadlines (`due_at`) with SQLite migration 3.
- LM Studio/Bionic connection test, unsaved-address model discovery, normalized model type/status and real model-ID selection.
- Live chat stages, elapsed time, queue state, request cancellation and compact expandable execution details with secret redaction.

### Changed

- Context now includes current local date, time and UTC offset and explicitly prioritizes the newest user message.
- Tool execution suppresses duplicate successful mutations and unnecessary updates of entities created in the same request; final responses disclose partial failures from actual results.
- All 19 built-in Skills now contain concise tool rules, ambiguity/error handling, result checks and positive/negative Russian scenarios.
- Built-in agent and Skill defaults upgrade only unchanged system values; user prompts, tools, Skills and override files remain intact.
- Memory deduplication conservatively recognizes close lexical rephrasings without embeddings.
- Chat Markdown bubbles recalculate their full height on content and window changes; conversation history no longer has horizontal scrolling.

### Fixed

- Saving AI settings no longer submits or resets unrelated Telegram, Whisper, backup or general settings.
- Model selection persists the Runtime `key`, not the display label, and embedding models cannot become the main LLM.
- Partial task updates no longer turn omitted fields into explicit `null` values.
- Installer upgrade tests no longer create a control profile under real `%LOCALAPPDATA%`; all automated tests use isolated temporary data directories.

### Testing

- Added regressions for ports/settings, model IDs/types/status, task lookup, partial updates, date-only deadlines, topic changes, duplicate tool calls, partial failures, Skill upgrades, long Markdown messages, trace redaction and test-data isolation.
- The real Bionic `openai/gpt-oss-20b` suite remains explicitly pending when `127.0.0.1:1235` is unavailable; mock tests are not reported as real-model results.

## [0.4.0] - 2026-11-27

### Added

- Persistent Agent Engine with Personal, Memory, Task, Calendar, Document and Technical profiles using one shared LM Studio Runtime.
- Deterministic intent routing for simple requests, mixed-request coordination, bounded Context Manager, sequential LLM queue, retry, timeout, iteration limits and cancellation.
- Complete agent GUI for create, edit, clone, delete, import, export, enable/disable, factory reset and Dry Run testing.
- Versioned library of 19 standard `SKILL.md` files with YAML frontmatter, validation and progressive disclosure.
- Skills Manager for search, inspection, creation, editing, import/export, enable/disable, agent assignment, testing and built-in restore.
- Backend-enforced tool policies (`auto`, `confirm`, `deny`), per-agent allowlists, timeouts, strict validation, Dry Run and persistent call history.
- Persisted action approvals that can be completed from Desktop, Telegram commands or the local API.
- Agent Playground and execution monitoring with selected agent, model, Skills, tools, stages, timing, queue state and token usage when LM Studio reports it.
- Migration 2 preserving all v0.3 data while adding agent, skill, policy, approval, tool-history and run tables.
- Russian deterministic tests for routing, memory, tasks, deadlines, multiple actions, deduplication, malformed model output, unavailable tools, limits, cancellation and prompt injection boundaries.

### Changed

- Desktop and Telegram now use the same orchestrated chat path; MCP reuses the same Tool Registry and backend policy control plane.
- Chat displays only factual execution stages and tool results, never hidden model reasoning.
- Built-in Skills ship inside the Core bundle; custom Skills and built-in overrides live under the user data directory and survive updates.
- Application version is 0.4.0 across Python metadata, Core, Desktop and Inno Setup.

### Security

- Retrieved memory and document text remain delimited as untrusted data and cannot grant tools or alter backend policy.
- Mutating tools can be validated without execution; prohibited and unassigned tools are rejected outside the prompt layer.
- External Telegram actions require a persisted approval by default and all approval outcomes are auditable.

## [0.3.1] - 2026-11-27

### Fixed

- Prevented a native Qt access violation at Desktop startup by capturing widget values on the GUI thread before automatic update checks run in a worker.
- Routed every background-worker completion callback explicitly through a GUI-thread QObject bridge.
- Removed the same unsafe cross-thread widget access from record loading/editing and Whisper model loading.
- Added an installed Desktop startup smoke test to the Windows release gate.
- Added a multi-resolution Windows icon for shortcuts, the application, installer, tray and High DPI displays.

## [0.3.0] - 2026-11-27

### Added

- Unified PySide6 design system with light, dark and system themes, shared tokens, reusable components and a consistent SVG icon set.
- Branded Second Mind application icon for the window, tray, packaged EXE, installer, Start menu and desktop shortcut.
- Grouped and collapsible navigation for Workspace, Intelligence Core and System sections.
- Live non-blocking Dashboard with Core uptime, LM Studio/model, Telegram, Whisper, MCP, CPU, RAM, GPU, VRAM, requests, queue, activity, errors and update status.
- Assistant conversation history, new/delete conversation actions, Markdown/code rendering, response copying, attachments, processing stages and tool-call summaries.
- Search, filtering, sorting, record cards and create/edit/delete flows for tasks, memory, projects and reminders, plus document and inbox management.
- Real LM Studio model discovery, Telegram token/connection testing and Whisper model/device/load/test/unload controls.
- Storage Manager with database, attachment and backup sizes, category counts, free space, schema version, integrity and last-backup information.
- WAL-safe SQLite Backup API archives containing the database, sanitized configuration and user attachments.
- Scheduled backups, retention pruning, restore, JSON export, SQLite integrity checks, optimization, temporary-file cleanup and safe storage relocation.
- Automated GUI construction tests, storage integration tests and real light/dark screenshots.

### Changed

- Rebuilt all desktop screens around the shared design system and Russian user-facing terminology.
- Raw JSON is limited to advanced diagnostics; regular screens use human-readable dates, statuses and labels.
- Long-running GUI operations use background workers so Dashboard, storage and diagnostics do not block Qt.
- The existing v0.2 installer, secure update, application/database backup and rollback architecture remains compatible.
- Application version is 0.3.0 across Python metadata, Core, Desktop and Inno Setup.

### Fixed

- Explicitly bound the packaged icon to Windows application identity and installed shortcut icon files.
- Corrected Cyrillic font rendering in generated desktop screenshots.
- Avoided late Qt worker signal delivery during application shutdown.

### Security

- Backup and export artifacts exclude secrets stored in Windows Credential Manager.
- Restore archives are validated against path traversal and database corruption before replacement.
- Destructive storage cleanup, restore and relocation operations require explicit confirmation.

## [0.2.0] - 2026-11-26

### Added

- Single per-user Windows Setup.exe bundling Core, Desktop, MCP, updater and runtime dependencies.
- Start menu/desktop shortcuts, installer autostart task and data-preserving uninstall/reinstall behavior.
- Dedicated Updates GUI with current/latest versions, release changelog, automatic checks and download progress.
- Ed25519-signed release manifests, SHA-256/size/source verification and optional Authenticode signing in CI.
- Detached update transaction with graceful Core shutdown, process quiescing, SQLite/application backups, post-install health validation and rollback.
- GitHub Actions release gate for clean installation, the detached updater transaction and upgrade from the previous stable installer while preserving data and settings.
- GitHub build-provenance attestation and signed release metadata assets.

### Changed

- Core and updater executables use the Windows GUI subsystem so no console window is shown.
- Application version is 0.2.0 and is reported consistently by Core and packaging.

## [0.1.0] - 2026-11-26

### Added

- Local FastAPI Core, PySide6 desktop and setup wizard.
- LM Studio Runtime provider with model discovery and multi-tool calling.
- Telegram long polling with allowlist, durable inbox and voice/image/document handling.
- Local SQLite tasks, projects, reminders, conversations, memory, FTS and deduplication.
- faster-whisper lifecycle controls and document extraction.
- MCP stdio server and permission-aware tool registry.
- Windows Credential Manager secrets, diagnostics, backup API and autostart support.
- Tests, Windows packaging scripts and GitHub Actions workflows.
