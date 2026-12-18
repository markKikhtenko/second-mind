# Autonomous Intelligence Engine

The workspace is part of the existing Core. It has no additional daemon, broker, model runtime or knowledge store. See the [owner guide](workspace.md) and [verification report](testing/v0.10.0.md).

## Data flow

1. Desktop submits a typed operation through the loopback API. Desktop and Telegram chat use the same direct-message interpreter after the Personalization owner check. Forwarded messages, attachments, dry runs and explicit agent simulations cannot enter that interpreter.
2. The Workspace agent supplies the allowed tool names and existing per-tool policies. Models cannot set the trusted action flag, change settings, or execute a write by declaring it approved. Agent writes require an existing approval. The local owner can always stop activity even if the agent has been disabled.
3. SQLite serializes state transitions with BEGIN IMMEDIATE. External reads occur outside transactions. The completion update compares assignment, position, state and the start timestamp. A late reply cannot overwrite a cancellation.
4. ProactiveEngine calls the workspace from its existing tick after the hours, CPU, RAM and network checks. It tracks at most one workspace worker. No separate inference loop runs. Existing interactive Runtime requests use ModelGate ahead of queued background inference.

## Goal Engine and projects

[Workspace records](../src/second_mind/workspace_records.py) stores original wording separately from editable fields. Goal links are typed references. Deletion triggers remove links and recursive SQL rejects dependency cycles. Project views combine the existing task board and memory links with goal links, dates, open questions, decisions and research. A completed task contributes to the numerator and denominator. Open and in-progress tasks contribute only to the denominator. Cancelled tasks are excluded. Explicit owner estimates are labelled. The absence of observations gives no percentage.

The first open dependency takes precedence over an owner-selected action, then tasks ordered by priority, deadline and creation time. Completion remains an owner decision. Ambiguous mentions can create proposals only through supported direct phrases.

## Planning Engine and Agent Workspace

[Plan compiler and executor](../src/second_mind/workspace_plan.py) accepts a question, input hints, optional project or goal, selected source IDs, completion criteria, permission for background work and hard budgets. The backend generates independent read steps followed by a report depending on every read. Suggested project tasks are displayed separately and are never executable instructions. The graph has depth two. One-shot owner commands use one tool. Caller-supplied steps, code and arbitrary tool names fail schema validation.

| Condition | Transition |
| --- | --- |
| Owner creates work | Ready reads, planned report |
| Claim | One ready step becomes running and consumes one operation |
| Success | Persist dated evidence, enable the report once dependencies finish |
| No matching records or source failure | Waiting for data or error, assignment awaits review |
| Interrupted claim | Waiting for confirmation. Owner can explicitly authorize a repeat or skip |
| Pause between steps | Preserve outputs. Resume returns to ready |
| Revision | Cancel pending work in the old record and create a fresh plan atomically |
| Exhausted budget | Stop in limited state. A revision needs owner approval |
| Memory or document revision or deletion | Remove derived summaries, clear affected outputs and stop stale work |
| Completion | Store the report and notification intent in the same commit |

A skipped source is listed as missing. Restart recovery never replays running reads. An archive restore stops new launches, pauses ready background plans and recovers interrupted work. Copies previously exported or delivered cannot be recalled.

## Initiative Engine and Dreaming Engine

[Reflection](../src/second_mind/reflection.py) extends MemoryEngine.consolidate. It retains existing entity-merge suggestions and indexes derived text by topic with source IDs, timestamps and versions. Matching uses project names, explicit memory links and lexical overlap in bounded batches. It flags questions, near duplicates and conflicting key-value lines. It cannot resolve truth or infer intent. A cursor tracks updated records. Modes include manual, interval, application idle and accumulation threshold. No summary is promoted into memory or a personal rule.

Initiatives cite a source and reason. Rules include approaching or missed task deadlines, goals without actions, project inactivity, open questions, unresolved decisions, calendar collisions, integration and automation issues. A fingerprint covers the event class, source and reason. Feedback survives scans. Postponement hides a suggestion until its return date, and muting suppresses the event class. Acceptance records feedback only.

## Research and decision support

Research reuses Sources.read and ProactiveEngine.validate. Supported external sources are active report automations for GitHub releases, RSS/Atom titles, HTTP availability, JSON and price fields, and approved MCP reads. The plan pins the automation configuration digest. No question, profile or local excerpt is appended to external requests. The existing pinned address, TLS, timeout, response size, MCP annotation and agent policy checks still apply. The GitHub provider may return its short-lived cache. No general search or browser is assumed.

Local search ranks lexical overlap in up to 500 current memories or 100 indexed documents, using a bounded prefix and up to five excerpts per source class. Selected document IDs narrow retrieval. Comparison uses numeric fields with matching units, cites source numbers and flags textual differences for review. Reports are extractive. No cross-unit conversion or independent factual verification is claimed.

Decision records hold the owner's criteria, options, evidence and uncertainties. Scores use a 0–10 scale. The backend divides the sum of weighted scores by the sum of positive weights. A ranking requires a score for every weighted criterion on every option. Choice and rationale are separate. A later decision can reference an earlier record.

## Authority and boundaries

Reactive mode is the migration default. Observer enables opted-in reflection. Advisor adds proposals. Limited executor also runs explicitly marked assignments. Work has a fixed workspace agent, at most 10 steps including retries, at most 4 external reads, up to 180 seconds, a report limit of 24,000 characters, and zero LLM calls. The agent tool timeout can be tighter. No new background code execution, purchases, mass edits, file traversal or third-party messaging tools are registered. Notifications use the existing manager and optional owner Outbox route. Stopping prevents further scheduled automation launches and cancels tracked workers. Previously queued deliveries, backups and normal reminders retain their independent lifecycle.

## API and implementation map

- GET /api/workspace returns the Desktop view. POST /api/workspace/{operation} validates the JSON body with the corresponding [registry schema](../src/second_mind/workspace_models.py). PUT /api/workspace/settings accepts owner settings. An explicit restart=true clears the stop.
- MCP tools accept a payload object. Changes go to Desktop approvals. For a read, request approval then call workspace_result with the approval ID in the same stdio process within five minutes. The permission is single use and is rechecked. The full Desktop view is excluded. No result body is written to the workspace tool log.
- [Controller](../src/second_mind/workspace.py), [migration](../src/second_mind/workspace_schema.py), [direct commands](../src/second_mind/workspace_chat.py), [Desktop](../src/second_mind/workspace_ui.py).
