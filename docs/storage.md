# Storage Manager

Second Mind keeps its primary data in local SQLite. No PostgreSQL, MongoDB or external database service is required.

## Layout

The default data directory is `%LOCALAPPDATA%\Second Mind\Second Mind` and contains:

- `second-mind.db` — the SQLite database;
- `attachments` — user documents and media;
- `skills` — custom `SKILL.md` files and built-in overrides;
- `backups` — Storage Manager archives;
- `updates` and `update-backups` — secure updater state;
- `config.json` — non-secret application configuration.

Telegram tokens, proxy usernames/passwords and other secrets stay in Windows Credential Manager and are never written to backup manifests or JSON exports.

## Backup

Backups are ZIP archives created from a consistent SQLite snapshot through `sqlite3.Connection.backup()`. This remains safe while the working database uses WAL. The archive contains:

- the SQLite snapshot;
- sanitized application configuration;
- user attachments;
- custom Skills and built-in Skill overrides;
- a versioned manifest with creation time and file metadata.

Agent definitions, Skill bindings, tool policies, approvals, execution history, Telegram inbox/outbox, delivery attempts, dialog ids, memory versions, entities, aliases, relations, document chunks, embeddings, index jobs, retrieval provenance and consolidation suggestions live in SQLite and are therefore included in the same transactionally consistent snapshot. Migration 5 preserves existing records and queues them for gradual indexing without blocking Core startup.

Older backup archives are immutable. Physically deleting a knowledge record removes its current database row, versions, links, vectors and pending index job from the active storage, but copies may still exist in a backup created before deletion. Delete or expire those archives separately when that retention is not wanted.

Automatic backup can be enabled in Settings. The interval and retention period are configurable; expired archives are pruned after a successful backup.

## Restore and relocation

Restore requires an explicit GUI confirmation. The archive is extracted into a temporary staging directory, every path is checked against traversal, and SQLite integrity is verified before replacement. An emergency safety backup is created first.

Relocation also requires confirmation. Data is copied into a staging directory at the destination, the copied database is checked, and only then is the configured location switched. A failed copy leaves the current storage untouched.

## Maintenance

- **Integrity check** runs SQLite `PRAGMA integrity_check`.
- **Optimize database** checkpoints WAL and runs `VACUUM`.
- **Clean temporary files** removes only known temporary artifacts after confirmation.
- **Export data** writes the knowledge base either as versioned JSON or readable Markdown. Raw vectors and credentials are excluded; secret-looking field names and values are redacted.
- **Open folder** opens the active data directory in Windows Explorer.

All long-running operations are dispatched outside the GUI thread.
