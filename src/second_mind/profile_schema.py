"""v9. Profile data belongs to the local owner. No backfill from untrusted history."""

PROFILE = """
CREATE TABLE profile_settings (
    id INTEGER PRIMARY KEY CHECK(id=1),
    learning INTEGER NOT NULL DEFAULT 0,
    telegram_id TEXT,
    history_after TEXT NOT NULL DEFAULT '',
    generation INTEGER NOT NULL DEFAULT 0
);
INSERT INTO profile_settings(id) VALUES(1);
CREATE TABLE profile_entries (
    id TEXT PRIMARY KEY,
    category TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('fact','preference','rule','temporary')),
    slot TEXT NOT NULL,
    value TEXT NOT NULL,
    normalized TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL CHECK(status IN ('confirmed','proposed','conflict','expired','replaced')),
    source TEXT NOT NULL,
    message_id TEXT REFERENCES messages(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    expires_at TEXT
);
CREATE INDEX profile_expiry ON profile_entries(expires_at) WHERE expires_at IS NOT NULL;
CREATE INDEX profile_active ON profile_entries(status,category,updated_at DESC);
CREATE INDEX profile_slots ON profile_entries(slot,status);
CREATE TABLE profile_changes (
    id INTEGER PRIMARY KEY,
    entry_id TEXT NOT NULL REFERENCES profile_entries(id) ON DELETE CASCADE,
    value TEXT NOT NULL,
    status TEXT NOT NULL,
    source TEXT NOT NULL,
    message_id TEXT REFERENCES messages(id) ON DELETE SET NULL,
    changed_at TEXT NOT NULL
);
CREATE TRIGGER profile_created AFTER INSERT ON profile_entries BEGIN
    INSERT INTO profile_changes(entry_id,value,status,source,message_id,changed_at)
    VALUES(new.id,new.value,new.status,new.source,new.message_id,new.updated_at);
END;
CREATE TRIGGER profile_changed AFTER UPDATE OF value,status ON profile_entries BEGIN
    INSERT INTO profile_changes(entry_id,value,status,source,message_id,changed_at)
    VALUES(new.id,new.value,new.status,new.source,new.message_id,new.updated_at);
END;
CREATE TABLE task_experience (
    run_id TEXT PRIMARY KEY REFERENCES agent_runs(id) ON DELETE CASCADE,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    task_type TEXT NOT NULL,
    agent TEXT NOT NULL,
    tools TEXT NOT NULL,
    outcome TEXT NOT NULL,
    duration_ms INTEGER NOT NULL,
    llm_calls INTEGER NOT NULL,
    rating INTEGER CHECK(rating IN (-1,1)),
    created_at TEXT NOT NULL
);
CREATE INDEX experience_type ON task_experience(task_type,created_at DESC);
CREATE INDEX experience_chat ON task_experience(conversation_id,created_at DESC);

-- Keep transcripts readable. Invalidate prompt history (including paraphrases)
-- across chats on revocation. Summaries are generated from eligible rows only.
CREATE TRIGGER profile_removed AFTER DELETE ON profile_entries BEGIN
    UPDATE profile_settings SET history_after=coalesce((SELECT max(created_at) FROM messages),'');
    DELETE FROM retrieval_runs WHERE instr(unicode_fold(query),unicode_fold(old.value))>0;
END;
CREATE TRIGGER profile_revised AFTER UPDATE OF value,status ON profile_entries
WHEN old.value<>new.value OR new.status IN ('replaced','expired') BEGIN
    UPDATE profile_settings SET history_after=coalesce((SELECT max(created_at) FROM messages),'');
END;
CREATE TRIGGER memory_forgotten AFTER DELETE ON memories BEGIN
    UPDATE profile_settings SET history_after=coalesce((SELECT max(created_at) FROM messages),'');
    DELETE FROM retrieval_runs WHERE instr(results_json,old.id)>0 OR instr(query,old.content)>0;
    DELETE FROM consolidation_suggestions WHERE instr(subject_ids_json,old.id)>0;
    DELETE FROM profile_entries WHERE normalized=trim(old.normalized_content,' .!?');
END;
CREATE TRIGGER memory_revised AFTER UPDATE OF content,status ON memories
WHEN old.content<>new.content OR new.status<>'current' BEGIN
    UPDATE profile_settings SET history_after=coalesce((SELECT max(created_at) FROM messages),'');
    DELETE FROM retrieval_runs WHERE instr(results_json,old.id)>0;
END;
CREATE INDEX message_time ON messages(created_at);
"""
