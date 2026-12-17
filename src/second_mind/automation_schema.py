"""Schema v7. Event subscriptions are evaluated in the producer's transaction."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS automation_settings(id INTEGER PRIMARY KEY CHECK(id=1), settings TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS automations(
 id TEXT PRIMARY KEY, config TEXT NOT NULL, fingerprint TEXT NOT NULL, status TEXT NOT NULL,
 event TEXT, next_at TEXT, resume_at TEXT, last_at TEXT, last_result TEXT,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL, successes INTEGER DEFAULT 0, failures INTEGER DEFAULT 0);
CREATE UNIQUE INDEX IF NOT EXISTS automation_unique ON automations(fingerprint)
 WHERE status NOT IN ('archived','draft','completed');
CREATE INDEX IF NOT EXISTS automation_due ON automations(status,next_at);
CREATE TABLE IF NOT EXISTS automation_state(
 automation_id TEXT PRIMARY KEY REFERENCES automations ON DELETE CASCADE,
 previous TEXT, current TEXT NOT NULL, measured_at TEXT NOT NULL, checksum TEXT NOT NULL,
 matched INTEGER NOT NULL, notified_at TEXT, ever_matched INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS automation_runs(
 id TEXT PRIMARY KEY, automation_id TEXT NOT NULL REFERENCES automations ON DELETE CASCADE,
 trigger TEXT NOT NULL, slot TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
 started_at TEXT, finished_at TEXT, result TEXT, details TEXT DEFAULT '{}', tokens INTEGER DEFAULT 0,
 calls INTEGER DEFAULT 0, duration_ms INTEGER DEFAULT 0, UNIQUE(automation_id,trigger,slot));
CREATE UNIQUE INDEX IF NOT EXISTS automation_running ON automation_runs(automation_id) WHERE status='running';
CREATE INDEX IF NOT EXISTS automation_pending ON automation_runs(status,created_at);
CREATE INDEX IF NOT EXISTS automation_recent ON automation_runs(finished_at);
CREATE TABLE IF NOT EXISTS automation_event_queue(
 id INTEGER PRIMARY KEY, automation_id TEXT NOT NULL REFERENCES automations ON DELETE CASCADE,
 event TEXT NOT NULL, object_id TEXT NOT NULL, UNIQUE(automation_id,event,object_id));
CREATE TABLE IF NOT EXISTS notifications(
 id TEXT PRIMARY KEY, automation_id TEXT REFERENCES automations ON DELETE CASCADE,
 run_id TEXT UNIQUE REFERENCES automation_runs ON DELETE SET NULL, category TEXT NOT NULL,
 importance INTEGER NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL, sent_at TEXT,
 is_read INTEGER DEFAULT 0, archived INTEGER DEFAULT 0, merged INTEGER DEFAULT 1,
 channels TEXT NOT NULL, recipient TEXT, desktop_pending INTEGER DEFAULT 0,
 outbox_id TEXT REFERENCES telegram_outbox ON DELETE SET NULL);
CREATE INDEX IF NOT EXISTS notifications_pending ON notifications(sent_at);
CREATE TABLE IF NOT EXISTS research_cache(
 url TEXT PRIMARY KEY, etag TEXT, value TEXT, checked_at TEXT, retry_at TEXT);
"""
for event, operation, table, guard in (
    ("task_created", "INSERT", "tasks", "NEW.source!='automation'"),
    ("task_updated", "UPDATE", "tasks", "1"),
    ("reminder_created", "INSERT", "reminders", "1"),
    ("incoming", "INSERT", "messages", "NEW.role='user'"),
    ("document_added", "INSERT", "documents", "1"),
    ("memory_updated", "UPDATE OF content,status", "memories", "1"),
    ("integration_changed", "UPDATE OF state", "integrations", "OLD.state!=NEW.state"),
):
    SCHEMA += f"""
    CREATE TRIGGER IF NOT EXISTS automation_{event} AFTER {operation} ON {table}
    WHEN {guard} BEGIN
      INSERT OR IGNORE INTO automation_event_queue(automation_id,event,object_id)
      SELECT id,event,NEW.id FROM automations WHERE status='active' AND event='{event}';
    END;
    """
