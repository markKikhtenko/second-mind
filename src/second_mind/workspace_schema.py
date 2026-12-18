"""v10. Domain links stay in the owner database. Results never feed prompt history."""

WORKSPACE = """
CREATE TABLE goals(
 id TEXT PRIMARY KEY, title TEXT NOT NULL, original TEXT NOT NULL,
 project_id TEXT REFERENCES projects ON DELETE SET NULL, status TEXT NOT NULL,
 details TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE goal_links(
 goal_id TEXT NOT NULL REFERENCES goals ON DELETE CASCADE,
 kind TEXT NOT NULL, target TEXT NOT NULL, PRIMARY KEY(goal_id,kind,target));
CREATE INDEX goal_target ON goal_links(kind,target);
CREATE TABLE goal_history(
 goal_id TEXT NOT NULL REFERENCES goals ON DELETE CASCADE, snapshot TEXT NOT NULL, changed_at TEXT NOT NULL);
CREATE TABLE project_milestones(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects ON DELETE CASCADE,
 title TEXT NOT NULL, kind TEXT NOT NULL, done INTEGER NOT NULL, due TEXT, updated_at TEXT NOT NULL);
CREATE TABLE project_history(
 project_id TEXT NOT NULL REFERENCES projects ON DELETE CASCADE, event TEXT NOT NULL, changed_at TEXT NOT NULL);
CREATE TABLE assignments(
 id TEXT PRIMARY KEY, request TEXT NOT NULL, kind TEXT NOT NULL,
 project_id TEXT REFERENCES projects ON DELETE SET NULL, goal_id TEXT REFERENCES goals ON DELETE SET NULL,
 plan TEXT NOT NULL, status TEXT NOT NULL, background INTEGER NOT NULL, elapsed REAL DEFAULT 0,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX assignment_ready ON assignments(background,status,updated_at);
CREATE TABLE execution_steps(
 assignment_id TEXT NOT NULL REFERENCES assignments ON DELETE CASCADE, position INTEGER NOT NULL,
 spec TEXT NOT NULL, status TEXT NOT NULL, result TEXT, error TEXT, started_at TEXT, finished_at TEXT,
 PRIMARY KEY(assignment_id,position));
CREATE TABLE assignment_runs(
 assignment_id TEXT NOT NULL REFERENCES assignments ON DELETE CASCADE, position INTEGER,
 event TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE initiatives(
 id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, source TEXT NOT NULL,
 reason TEXT NOT NULL, action TEXT NOT NULL, benefit TEXT NOT NULL, priority INTEGER NOT NULL,
 expires TEXT NOT NULL, status TEXT NOT NULL, until_at TEXT, created_at TEXT NOT NULL);
CREATE TABLE initiative_feedback(
 initiative_id TEXT NOT NULL REFERENCES initiatives ON DELETE CASCADE, event TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE decisions(
 id TEXT PRIMARY KEY, project_id TEXT REFERENCES projects ON DELETE SET NULL, question TEXT NOT NULL,
 data TEXT NOT NULL, previous TEXT REFERENCES decisions ON DELETE SET NULL, created_at TEXT NOT NULL);
CREATE TABLE derived_summaries(
 id TEXT PRIMARY KEY, topic TEXT UNIQUE NOT NULL, sources TEXT NOT NULL,
 body TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE autonomy_settings(
 id INTEGER PRIMARY KEY CHECK(id=1), settings TEXT NOT NULL DEFAULT '{}',
 stopped INTEGER NOT NULL DEFAULT 0, last_scan TEXT DEFAULT '',last_reflection TEXT DEFAULT '',
 cursor TEXT DEFAULT '', last_error TEXT DEFAULT '');
INSERT INTO autonomy_settings(id) VALUES(1);
CREATE TRIGGER project_log AFTER UPDATE OF name,status,description ON projects BEGIN
 INSERT INTO project_history VALUES(new.id,new.name||' · '||new.status,new.updated_at);
END;
"""
for kind, table in (
    ("task", "tasks"),
    ("entity", "entities"),
    ("memory", "memories"),
    ("document", "documents"),
    ("dependency", "goals"),
    ("automation", "automations"),
):
    WORKSPACE += f"""
    CREATE TRIGGER unlink_{kind} AFTER DELETE ON {table} BEGIN
      DELETE FROM goal_links WHERE kind='{kind}' AND target=old.id;
      DELETE FROM initiatives WHERE source=old.id;
    END;
    """
# Invalidate the whole output chain in the same commit as the source change.
for table, operation, guard in (
    ("memories", "DELETE", "1"),
    ("memories", "UPDATE OF content,status", "old.content<>new.content OR new.status<>'current'"),
    ("documents", "DELETE", "1"),
    ("documents", "UPDATE OF extracted_text", "old.extracted_text<>new.extracted_text"),
):
    WORKSPACE += f"""
    CREATE TRIGGER invalidate_{table}_{operation.split()[0]} AFTER {operation} ON {table} WHEN {guard} BEGIN
        DELETE FROM derived_summaries WHERE instr(sources,old.id)>0;
        DELETE FROM initiatives WHERE source=old.id;
        UPDATE assignments SET status='stale',background=0
        WHERE id IN (SELECT assignment_id FROM execution_steps WHERE instr(result,old.id)>0);
        UPDATE execution_steps SET result=NULL,error='Источник изменён или удалён',status='cancelled'
        WHERE assignment_id IN (SELECT id FROM assignments WHERE status='stale');
        UPDATE profile_settings SET history_after=coalesce((SELECT max(created_at) FROM messages),'');
    END;
    """
