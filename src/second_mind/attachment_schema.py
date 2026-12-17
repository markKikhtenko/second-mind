"""v8. A receipt is independent of the content-addressed file and of its runs."""

ATTACHMENTS = """
CREATE TABLE attachments(
 id TEXT PRIMARY KEY, sha256 TEXT NOT NULL, filename TEXT NOT NULL,
 kind TEXT NOT NULL, mime TEXT NOT NULL, size INTEGER NOT NULL,
 source TEXT NOT NULL, external_id TEXT, conversation_id TEXT, received TEXT NOT NULL,
 retention TEXT NOT NULL, original INTEGER DEFAULT 1, archived INTEGER DEFAULT 0,
 document_id TEXT REFERENCES documents(id) ON DELETE SET NULL,
 status TEXT NOT NULL DEFAULT 'received', index_status TEXT NOT NULL DEFAULT 'none',
 error TEXT, current_run TEXT);
CREATE INDEX attachment_hash ON attachments(sha256);
CREATE INDEX attachment_dialog ON attachments(conversation_id);
CREATE UNIQUE INDEX attachment_delivery ON attachments(source,external_id,sha256) WHERE external_id IS NOT NULL;
CREATE TABLE attachment_links(
 attachment_id TEXT REFERENCES attachments(id) ON DELETE CASCADE,
 kind TEXT NOT NULL, target TEXT NOT NULL, PRIMARY KEY(attachment_id,kind,target));
CREATE TABLE attachment_analysis(
 id TEXT PRIMARY KEY, attachment_id TEXT REFERENCES attachments(id) ON DELETE CASCADE,
 cache_key TEXT NOT NULL, mode TEXT NOT NULL, question TEXT NOT NULL, started TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'queued', total INTEGER DEFAULT 0, done INTEGER DEFAULT 0,
 region TEXT, timings TEXT DEFAULT '{}', error TEXT, vision TEXT, model TEXT);
CREATE INDEX analysis_cache ON attachment_analysis(cache_key,status);
CREATE TABLE document_pages(
 run TEXT REFERENCES attachment_analysis(id) ON DELETE CASCADE,
 number INTEGER NOT NULL, engine TEXT NOT NULL, content TEXT NOT NULL,
 details TEXT NOT NULL, preview BLOB, PRIMARY KEY(run,number));
CREATE TRIGGER attachment_entity_removed AFTER DELETE ON entities BEGIN
 DELETE FROM attachment_links WHERE kind='entity' AND target=old.id;
 END;
CREATE TRIGGER attachment_project_removed AFTER DELETE ON projects BEGIN
 DELETE FROM attachment_links WHERE kind='project' AND target=old.id;
 END;
CREATE TRIGGER attachment_task_removed AFTER DELETE ON tasks BEGIN
 DELETE FROM attachment_links WHERE kind='task' AND target=old.id;
 END;
CREATE TABLE model_capabilities(
 runtime TEXT, model TEXT, checked TEXT, verified INTEGER, multiple INTEGER, timing TEXT, error TEXT,
 PRIMARY KEY(runtime,model));
CREATE TRIGGER attachment_unindex AFTER UPDATE OF document_id ON attachments
 WHEN new.document_id IS NULL BEGIN
 UPDATE attachments SET index_status='none' WHERE id=new.id;
 END;
"""
