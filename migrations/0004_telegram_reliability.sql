-- Human-readable mirror of migration 4 embedded in second_mind.db.MIGRATIONS.
-- The executable migration is authoritative; this file documents the schema.

ALTER TABLE inbox ADD COLUMN processing_status TEXT NOT NULL DEFAULT 'pending';
ALTER TABLE inbox ADD COLUMN delivery_status TEXT NOT NULL DEFAULT 'not_applicable';
ALTER TABLE inbox ADD COLUMN processed_at TEXT;
ALTER TABLE inbox ADD COLUMN processing_stage TEXT NOT NULL DEFAULT 'received';
ALTER TABLE inbox ADD COLUMN next_processing_at TEXT;

UPDATE inbox SET
    processing_status=CASE
        WHEN status='processed' THEN 'completed'
        WHEN status='failed' THEN 'failed'
        ELSE 'pending'
    END,
    delivery_status=CASE
        WHEN status='processed' THEN 'delivered'
        ELSE 'not_applicable'
    END;

UPDATE inbox SET next_processing_at=created_at
    WHERE processing_status='pending';

CREATE INDEX idx_inbox_processing_due
    ON inbox(transport, processing_status, next_processing_at, created_at);

CREATE TABLE telegram_outbox (
    id TEXT PRIMARY KEY,
    inbox_id TEXT REFERENCES inbox(id) ON DELETE SET NULL,
    chat_id TEXT NOT NULL,
    recipient_id TEXT NOT NULL,
    markdown_text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT NOT NULL,
    last_error TEXT,
    telegram_message_ids_json TEXT NOT NULL DEFAULT '[]',
    delivered_chunks INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    delivered_at TEXT,
    cancelled_at TEXT
);

CREATE TABLE telegram_delivery_attempts (
    id TEXT PRIMARY KEY,
    outbox_id TEXT NOT NULL REFERENCES telegram_outbox(id) ON DELETE CASCADE,
    attempt INTEGER NOT NULL,
    status TEXT NOT NULL,
    error TEXT,
    telegram_message_ids_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);

CREATE INDEX idx_telegram_attempts_outbox
    ON telegram_delivery_attempts(outbox_id, created_at DESC);

CREATE TABLE telegram_dialogs (
    chat_id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX idx_telegram_outbox_due
    ON telegram_outbox(status, next_attempt_at, created_at);

CREATE INDEX idx_telegram_outbox_inbox
    ON telegram_outbox(inbox_id);
