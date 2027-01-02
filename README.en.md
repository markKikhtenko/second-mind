# <img src="src/second_mind/assets/app-icon.png" width="48" alt=""> Second Mind

Second Mind is a local-first personal AI assistant for Windows. It combines an independent Core service, a modern PySide6 desktop application, Telegram, durable memory, tasks, document processing, local speech recognition and an MCP server.

[Русская документация](README.md) · [Architecture](docs/architecture.md) · [Storage](docs/storage.md) · [Roadmap](ROADMAP.md) · [Security](SECURITY.md)

## Version 0.10.5

[Download for Windows](https://github.com/markKikhtenko/second-mind/releases/download/v0.10.5/Second-Mind-Setup-0.10.5.exe) · [Icon designs and sizes](docs/design/README.md)

Open **Monitoring** to check the system or create a local diagnostics ZIP. Filter the error journal by component, severity and time. Generation and Telegram getMe require separate actions. [Diagnostics and report privacy (Russian)](docs/diagnostics.md).

Desktop and Telegram now share a Russian fast command handler. Simple tasks, reminders and lists work offline. Undo is limited to the immediately preceding reschedule of an unchanged task. Set voice transcript visibility under Settings → Telegram. [Offline comparison](docs/testing/v0.10.4.md)

The [Telegram guide](docs/telegram.md) covers the 14 commands, task and goal cards, assignment controls, initiative feedback and optional voice transcripts. Link your allowed Telegram ID in Personalization to use personal lists and buttons. Try /today or /briefing even when the local model is offline.

| Dark theme | Light theme |
| --- | --- |
| [![Goals](docs/screenshots/v0.10.2/goals-dark.png)](docs/screenshots/v0.10.2/goals-dark.png) | [![Goals](docs/screenshots/v0.10.2/goals-light.png)](docs/screenshots/v0.10.2/goals-light.png) |
| [![Projects](docs/screenshots/v0.10.2/projects-dark.png)](docs/screenshots/v0.10.2/projects-dark.png) | [![Projects](docs/screenshots/v0.10.2/projects-light.png)](docs/screenshots/v0.10.2/projects-light.png) |
| [![Assistant](docs/screenshots/v0.10.2/assistant-dark.png)](docs/screenshots/v0.10.2/assistant-dark.png) | [![Assistant](docs/screenshots/v0.10.2/assistant-light.png)](docs/screenshots/v0.10.2/assistant-light.png) |

## Version 0.10.0 · Autonomous Personal Assistant

Open **Цели и поручения** to link goals to real tasks, review project milestones and proposals, compare alternatives, or approve a research plan. Results include sources and retrieval dates. Work can continue across restarts. An interrupted step needs owner review.

The upgrade starts in reactive mode. The **Фон** tab controls optional memory reflection, initiatives and bounded execution. Background plans read selected sources only. **Остановить фон** persists across restarts. Voice and text commands share the linked Telegram owner profile.

[Workspace guide (Russian)](docs/workspace.md) · [Execution model](docs/autonomous-intelligence.md) · [Evaluation](docs/testing/v0.10.0.md)

![An assignment with a persisted checkpoint](docs/screenshots/v0.10.0/assignment.png)

## Version 0.9.0 · Adaptive Intelligence & Personalization

Open **Персонализация** to enable optional local learning, review facts and response preferences, rate runs and link a single allowed Telegram ID. The owner profile starts empty. Review proposed and conflicting values before use. Local commands, topic selection and routing use no extra inference. Profile reset preserves original chats, ordinary knowledge, tasks and existing backups.

[User guide in Russian](docs/personalization.md) · [Evaluation](docs/testing/v0.9.0.md)

## Version 0.8.0

Paste or drop files into Assistant. The Windows installer includes Russian and English Tesseract OCR, PDFium and XLSX support. Use Settings → AI models to select and visually test an optional local VLM. Chat uploads stay temporary by default. Review original evidence in Documents → Attachments before adding it to the knowledge base.

[User guide](docs/vision-ocr.md) · [Architecture](docs/multimodal-engine.md) · [Test coverage](docs/testing/v0.8.0.md)

## Version 0.7.0

Schedule briefings, reminders, local checks and public-source monitoring in Automation Center. Review permissions before activation. Basic checks run without inference. The PC must be awake with Core running. Telegram uses the durable Outbox. See the [automation guide](docs/automations.md) and [execution model](docs/proactive-engine.md) in Russian.

![Automation Center](docs/screenshots/v0.7.0/center.png)

## Version 0.6.0

Version 0.6.0 adds Integration Center, secure desktop OAuth, Google Calendar, an outbound MCP client, calendar synchronization and backend-controlled external tools while keeping the intelligence core local.

| Integration Center | Calendar |
| --- | --- |
| ![Integration overview](docs/screenshots/v0.6.0/integrations-overview.png) | ![Calendar](docs/screenshots/v0.6.0/calendar.png) |
| ![MCP servers](docs/screenshots/v0.6.0/mcp-servers.png) | ![External tool permissions](docs/screenshots/v0.6.0/integration-permissions.png) |

| Dark | Light |
| --- | --- |
| ![Dashboard in dark theme](docs/screenshots/overview-dark.png) | ![Dashboard in light theme](docs/screenshots/overview-light.png) |
| ![Storage in dark theme](docs/screenshots/storage-dark.png) | ![Storage in light theme](docs/screenshots/storage-light.png) |
| ![Agents in dark theme](docs/screenshots/agents-dark.png) | ![Agents in light theme](docs/screenshots/agents-light.png) |
| ![Skills in dark theme](docs/screenshots/skills-dark.png) | ![Skills in light theme](docs/screenshots/skills-light.png) |
| ![Telegram in dark theme](docs/screenshots/telegram-dark.png) | ![Telegram in light theme](docs/screenshots/telegram-light.png) |
| ![Telegram settings in dark theme](docs/screenshots/telegram-settings-dark.png) | ![Telegram settings in light theme](docs/screenshots/telegram-settings-light.png) |

| Memory Center | Knowledge graph |
| --- | --- |
| ![Memory Center](docs/screenshots/v0.5.0/memory-center.png) | ![Knowledge graph](docs/screenshots/v0.5.0/knowledge-graph.png) |
| ![Entity card](docs/screenshots/v0.5.0/entity-card.png) | ![Embedding settings](docs/screenshots/v0.5.0/embedding-settings.png) |

## Highlights

- Grouped, collapsible navigation and a compact live Core indicator.
- Non-blocking Dashboard with real Core, LM Studio, model, Telegram, Whisper, MCP, CPU, RAM, GPU, VRAM, queue, request and error data.
- Assistant history, dynamically sized Markdown/code messages, full-copy actions, attachments, compact expandable traces, live stages and request cancellation.
- Sequential orchestrator with deterministic routing, bounded context, relevant Skills, retries, timeouts, action limits and cancellation.
- Personal, Memory, Task, Calendar, Document and Technical agents with persistent GUI configuration and import/export.
- Forty-two versioned standard `SKILL.md` files covering knowledge, calendar scheduling, free/busy, integration routing, MCP discovery, confirmations and external-data validation.
- Versioned knowledge records with provenance, lifecycle status, confidence, importance, temporal validity and reversible history.
- Entity aliases, typed relations, manual merge/split and an interactive local graph backed only by SQLite.
- Independent local embedding configuration over `/v1/embeddings`, Nomic query/document preprocessing and persistent incremental indexing.
- Reciprocal Rank Fusion across exact, FTS5, lexical, entity and cosine channels, with automatic lexical fallback while embeddings are unavailable.
- Bounded source-aware RAG context, retrieval provenance and local indexing for text PDF, DOCX, TXT, Markdown, JSON, YAML, CSV, logs and configuration files.
- Backend-enforced `auto`, `confirm` and `deny` policies, strict schemas, Dry Run, approvals and tool-call history shared by Desktop, Telegram and MCP.
- Agent Playground and run monitoring without exposing hidden model reasoning.
- Search, filtering, sorting, record views and CRUD for tasks, memory, projects, documents, inbox and reminders.
- LM Studio model discovery and connection testing against the unsaved address field, real model IDs/load status, optional startup/manual warmup, GPT-OSS Reasoning Effort, and separate LLM/embedding handling.
- A deterministic Date Resolver handles relative dates, weekdays and calendar boundaries from verbatim model-extracted expressions; the model never owns calendar arithmetic.
- Integration Center configures Google Calendar and third-party MCP servers without editing files or using PowerShell.
- Google OAuth uses the system browser, loopback callback, PKCE/state and Windows Credential Manager token storage.
- Day/week/month/list calendar views keep local reminders and external events distinct and display source and freshness.
- The outbound MCP client supports stdio and Streamable HTTP through the official 2.x SDK. Imported commands remain disabled until explicitly approved; external tools must be enabled and assigned to agents.
- `search_tasks` resolves human titles before updates; date-only task deadlines never invent a time.
- SQLite Backup API support that is safe with WAL, scheduled backups, retention, integrity checks, export, restore, optimization, cleanup and staged storage relocation.
- Windows Credential Manager secrets; plain-text backup and export files never include tokens.
- Ed25519/SHA-256 verified updates with application/database backup, health validation and rollback.

## Windows installation

Download `Second-Mind-Setup-0.10.5.exe` from [GitHub Releases](https://github.com/markKikhtenko/second-mind/releases). Python is not required. Setup bundles Core, Desktop, inbound/outbound MCP support, the Skill library, the detached updater and all HTTP, TLS and SOCKS runtime dependencies. Existing shortcuts and autostart state are left untouched during an update.

Program files are installed per user. Data remains under `%LOCALAPPDATA%\Second Mind\Second Mind`, so normal reinstall and uninstall preserve the database, attachments and settings.

## Development

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[desktop,speech,dev]"
second-mind-desktop
```

Bionic/LM Studio should listen on a loopback address such as `http://127.0.0.1:1235`. Select the main LLM and embedding model independently in Settings. The desktop starts Core as a detached process; closing the window keeps Core and Telegram available.

All knowledge, source documents and vectors remain local. Scanned PDF pages use bundled OCR. Check uncertain numbers against the original. See [Memory Engine](docs/memory-engine.md) for the data model and retrieval pipeline.

Run `ruff check .` and `pytest --cov=second_mind`. Build Windows artifacts with `packaging\build.ps1`. The release workflow additionally validates a clean installation, a real detached-updater transaction and an upgrade from the previous stable release while preserving data and settings.

Licensed under Apache-2.0.
