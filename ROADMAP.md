# Roadmap

## 0.1 — Working local MVP

- [x] Independent Core and tray desktop lifecycle
- [x] LM Studio Runtime adapter and multi-tool orchestration
- [x] Telegram text, voice, images and documents
- [x] Tasks, projects, notes, durable memory and reminders
- [x] stdio MCP server with strict schemas
- [x] faster-whisper model controls
- [x] SQLite migrations, FTS, queue and action log
- [x] PyInstaller/Inno Setup and Windows CI workflow

## 0.2 — Safe distribution and updates

- [x] Single per-user Windows Setup.exe with bundled runtimes and shortcuts
- [x] Configurable Windows autostart and data-preserving reinstall/uninstall
- [x] Updates GUI with automatic/manual checks, changelog and progress
- [x] Ed25519-signed manifest and SHA-256 verification
- [x] Detached shutdown, database/application backup and automatic rollback
- [x] CI clean-install, detached-updater and previous-version preservation tests

## 0.3 — UI/UX and Storage Management

- [x] Unified light, dark and system design system with SVG icons and High DPI support
- [x] Grouped collapsible navigation and honest status labels for future features
- [x] Live Dashboard without blocking the GUI or displaying raw JSON
- [x] Redesigned assistant with history, Markdown, files, stages and tool-call visibility
- [x] Searchable and editable tasks, memory, projects, documents, inbox and reminders
- [x] Real LM Studio, Telegram and Whisper diagnostics and controls
- [x] Complete SQLite Storage Manager with backup, restore, export and integrity checks
- [x] Scheduled backups, retention, optimization, cleanup and safe data relocation
- [x] Branded application, installer, tray and shortcut icon
- [x] Russian localization, release documentation and real theme screenshots
- [x] Preservation of the v0.2 installation, update and rollback mechanism

## 0.4 — Agent Engine and Skills

- [x] Sequential local Agent Orchestrator with routing, bounded context, retries, limits and cancellation
- [x] Personal, Memory, Task, Calendar, Document and Technical agents
- [x] Persistent GUI configurator with create, edit, clone, import, export, reset and test
- [x] Standard SKILL.md parser and versioned 19-skill built-in library
- [x] Skills Manager with validation, import/export, binding, enable/disable and restore
- [x] Progressive disclosure for agent instructions and Skills
- [x] Backend tool policies, approvals, history, strict schemas and Dry Run
- [x] Agent Playground, execution traces and queue/run monitoring
- [x] One shared LM Studio Runtime for all agent profiles
- [x] Desktop, Telegram and MCP reuse the same tools and policy layer

## 0.4.1 — Stabilization and agent quality

- [x] GUI-applied LM Studio/Bionic address, unsaved-address model discovery and connection test
- [x] Real model IDs, LLM/embedding separation and visible availability/load status
- [x] Human task search in Tool Registry, MCP and agent profiles without user-facing UUIDs
- [x] Date-only task deadlines, local time context and backward-compatible SQLite migration
- [x] Current-message priority, duplicate mutation suppression and partial-failure disclosure
- [x] Revised 19-Skill library with user override preservation
- [x] Dynamic chat message sizing, compact traces, live stages and cancellation controls
- [x] Installer/pytest data isolation from the real user profile

## 0.4.2 — Deterministic dates and cold-start diagnostics

- [x] Backend Date Resolver for relative dates, weekdays and calendar boundaries
- [x] Startup/manual model warmup with GUI toggle and GPT-OSS Reasoning Effort
- [x] Runtime load state plus separate load, inference, queue and tool timings
- [x] Minimal Skills/tool schemas and bounded context for routine task changes
- [x] Idempotent task updates and verified tool-result final responses
- [x] Themed modal dialogs with localized standard buttons

## 0.4.5 — Telegram and update reliability

- [x] Durable Telegram outbox with independent processing/delivery state
- [x] Safe Telegram HTML formatting and long-response splitting
- [x] Durable Telegram attachment recovery with verified TLS and 2/4/8-second retries
- [x] Locked and packaged Faster Whisper/PyAV/FFmpeg runtime with real audio regressions
- [x] Bounded retry, RetryAfter, restart recovery and no-inference manual redelivery
- [x] HTTP/SOCKS5 settings with Credential Manager authentication
- [x] System commands, typing state, private-chat policy and persistent dialog reset
- [x] Real gateway metrics and outbox inspection in Desktop
- [x] Frozen proxy/TLS runtime audit and dependency diagnostics
- [x] Shortcut/autostart preservation across installer and detached-updater upgrades

## 0.5 — Retrieval and knowledge

- [x] Local embedding adapter and hybrid semantic/lexical/entity ranking
- [x] Source-aware RAG with bounded context and retrieval provenance
- [x] Versioned knowledge lifecycle, entities, aliases and typed relations
- [x] Document chunks with page/section provenance and background indexing
- [x] Memory Center, entity cards, filtered local graph and index controls
- [x] Large-library benchmarks at 1,000, 10,000 and 50,000 records
- [ ] Optional OCR for screenshots and scanned PDFs after a local component is selected

## 0.6 — Extensibility and integrations

- [x] Integration Manager, state machine, operation history, metrics and SQLite migration 6
- [x] Integration Center with overview, catalog, OAuth, permissions, history and diagnostics
- [x] Google Desktop OAuth with loopback, PKCE/state, refresh/revoke and Credential Manager storage
- [x] Google Calendar read/write, search, free/busy, slots, recurrence and timezone-aware Desktop views
- [x] Incremental calendar synchronization, external IDs, ETag conflicts and stale-aware cache
- [x] Outbound MCP client for stdio and Streamable HTTP through the official SDK 2.x
- [x] Safe MCP JSON import/export, explicit stdio approval and per-tool agent assignment
- [x] Namespaced built-in/integration/MCP Tool Registry with backend policies and untrusted-data boundaries
- [x] Calendar/integration/MCP Skills and shared Desktop/Telegram agent path
- [ ] Full Windows AppContainer/VM isolation for untrusted local MCP executables (process control only in 0.6)
- [ ] CalDAV/Outlook adapters behind explicit consent
- [x] Optional research provider with source capture

## 0.7 — Proactive Assistant & Automations

- [x] Local SQLite v7 schedules, event queue, deterministic conditions, recovery and run history
- [x] Automation Center, guided setup, natural-language proposals and Telegram controls
- [x] Personal briefings, read-only monitoring, bounded agents and per-action permissions
- [x] Desktop notifications and durable Telegram Outbox handoff with quiet hours
- [ ] Hardware-specific GPU admission controls and expanded live-provider test coverage

## 0.8 — Multimodal Intelligence

- [x] Local attachment storage, page checkpoints, Desktop and Telegram input
- [x] Bundled Russian and English OCR, mixed PDFs, DOCX, XLSX and approximate table extraction
- [x] Vision adapter with image challenge, serial inference, OCR fallback, text-based multimodal RAG
- [x] Review, explicit promotion to knowledge, source links, file automations and MCP approvals
- [ ] Live compatibility matrix for Qwen3-VL quants, GPT-OSS and Nomic on 8 GiB GPUs
- [ ] Reading order in complex layouts and handwritten text benchmarks
- [ ] Fine-grained GPU model residency controls when instance ownership can be established

## 0.9 — Adaptive Intelligence & Personalization

- [x] Local owner profile, evidence, revisions, expiry, manual conflict review and feedback
- [x] Opt-in learning from Desktop and a linked private Telegram account
- [x] Topic-aware context, summaries with references, read-only delegation and outcome ranking
- [x] SQLite v9 upgrade, archive restore and comparative evaluation
- [ ] Broader multilingual phrasing and long-term quality studies on consented interactions

## 0.10 — Autonomous Personal Assistant

- [x] Linked goals, project stages, Kanban, decisions and owner feedback
- [x] Bounded read plans, source attribution, persistent checkpoints and review after interruption
- [x] Opt-in reflection, initiatives, personal briefing sections and durable stop
- [x] Desktop, linked Telegram owner commands, REST and approval-gated MCP
- [ ] Broader language coverage, deeper comparisons across long documents and live search adapters
- [ ] Longer-term evaluation of relevance and user feedback on real opt-in profiles

## 1.0

- [ ] Full accessibility audit and additional localizations
- [x] Signed update metadata and GitHub build provenance
- [ ] Reproducible Authenticode-signed installer
- [ ] Threat-model review and migration compatibility guarantee
- [ ] Recovery testing for large production knowledge bases
