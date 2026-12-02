-- Human-readable mirror of migration 3 embedded in second_mind.db.MIGRATIONS.
ALTER TABLE tasks ADD COLUMN due_date TEXT;

CREATE INDEX IF NOT EXISTS idx_tasks_status_due_date
    ON tasks(status, due_date, due_at);
