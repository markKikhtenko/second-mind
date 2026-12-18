from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any, TypeVar

from .attachment_schema import ATTACHMENTS
from .automation_schema import SCHEMA
from .profile_schema import PROFILE
from .workspace_schema import WORKSPACE

T = TypeVar("T")


MIGRATIONS: list[tuple[int, str]] = [
    (
        1,
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS projects (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL UNIQUE COLLATE NOCASE,
            description TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS tasks (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'open',
            priority INTEGER NOT NULL DEFAULT 0,
            project_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
            due_at TEXT,
            source TEXT NOT NULL DEFAULT 'user',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_tasks_status_due ON tasks(status, due_at);
        CREATE TABLE IF NOT EXISTS memories (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL DEFAULT 'fact',
            content TEXT NOT NULL,
            content_hash TEXT NOT NULL UNIQUE,
            source TEXT NOT NULL,
            source_ref TEXT,
            metadata_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
            content, kind, content='memories', content_rowid='rowid'
        );
        CREATE TRIGGER IF NOT EXISTS memory_ai AFTER INSERT ON memories BEGIN
            INSERT INTO memory_fts(rowid, content, kind) VALUES (new.rowid, new.content, new.kind);
        END;
        CREATE TRIGGER IF NOT EXISTS memory_ad AFTER DELETE ON memories BEGIN
            INSERT INTO memory_fts(memory_fts, rowid, content, kind)
            VALUES ('delete', old.rowid, old.content, old.kind);
        END;
        CREATE TRIGGER IF NOT EXISTS memory_au AFTER UPDATE ON memories BEGIN
            INSERT INTO memory_fts(memory_fts, rowid, content, kind)
            VALUES ('delete', old.rowid, old.content, old.kind);
            INSERT INTO memory_fts(rowid, content, kind) VALUES (new.rowid, new.content, new.kind);
        END;
        CREATE TABLE IF NOT EXISTS conversations (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL DEFAULT '',
            transport TEXT NOT NULL DEFAULT 'desktop',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS messages (
            id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            transport TEXT NOT NULL,
            external_id TEXT,
            metadata_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_external
            ON messages(transport, external_id) WHERE external_id IS NOT NULL;
        CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id, created_at);
        CREATE TABLE IF NOT EXISTS inbox (
            id TEXT PRIMARY KEY,
            transport TEXT NOT NULL,
            external_id TEXT NOT NULL,
            sender_id TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(transport, external_id)
        );
        CREATE INDEX IF NOT EXISTS idx_inbox_status ON inbox(status, created_at);
        CREATE TABLE IF NOT EXISTS reminders (
            id TEXT PRIMARY KEY,
            text TEXT NOT NULL,
            due_at TEXT NOT NULL,
            target_transport TEXT NOT NULL DEFAULT 'desktop',
            target_user_id TEXT,
            status TEXT NOT NULL DEFAULT 'scheduled',
            created_at TEXT NOT NULL,
            delivered_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders(status, due_at);
        CREATE TABLE IF NOT EXISTS documents (
            id TEXT PRIMARY KEY,
            filename TEXT NOT NULL,
            media_type TEXT NOT NULL,
            storage_path TEXT NOT NULL,
            sha256 TEXT NOT NULL UNIQUE,
            extracted_text TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'indexed',
            source TEXT NOT NULL DEFAULT 'upload',
            created_at TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS document_fts USING fts5(
            filename, extracted_text, content='documents', content_rowid='rowid'
        );
        CREATE TRIGGER IF NOT EXISTS document_ai AFTER INSERT ON documents BEGIN
            INSERT INTO document_fts(rowid, filename, extracted_text)
            VALUES (new.rowid, new.filename, new.extracted_text);
        END;
        CREATE TRIGGER IF NOT EXISTS document_ad AFTER DELETE ON documents BEGIN
            INSERT INTO document_fts(document_fts, rowid, filename, extracted_text)
            VALUES ('delete', old.rowid, old.filename, old.extracted_text);
        END;
        CREATE TABLE IF NOT EXISTS execution_log (
            id TEXT PRIMARY KEY,
            agent TEXT NOT NULL,
            action TEXT NOT NULL,
            status TEXT NOT NULL,
            duration_ms INTEGER,
            details_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        );
        """,
    ),
    (
        2,
        """
        CREATE TABLE IF NOT EXISTS agent_configs (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            system_prompt TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            model TEXT,
            inherit_global_model INTEGER NOT NULL DEFAULT 1,
            temperature REAL NOT NULL DEFAULT 0.2,
            reasoning_effort TEXT,
            context_limit INTEGER NOT NULL DEFAULT 16000,
            generation_limit INTEGER NOT NULL DEFAULT 2048,
            timeout_seconds INTEGER NOT NULL DEFAULT 180,
            max_tool_calls INTEGER NOT NULL DEFAULT 8,
            tools_json TEXT NOT NULL DEFAULT '[]',
            memory_policy TEXT NOT NULL DEFAULT 'relevant',
            confirmation_policy TEXT NOT NULL DEFAULT 'policy',
            is_builtin INTEGER NOT NULL DEFAULT 0,
            default_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS skills (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT NOT NULL,
            content TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            is_builtin INTEGER NOT NULL DEFAULT 0,
            version TEXT NOT NULL DEFAULT '1.0.0',
            source_path TEXT,
            default_content TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS agent_skills (
            agent_id TEXT NOT NULL REFERENCES agent_configs(id) ON DELETE CASCADE,
            skill_id TEXT NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
            PRIMARY KEY(agent_id, skill_id)
        );
        CREATE TABLE IF NOT EXISTS tool_policies (
            agent_id TEXT NOT NULL REFERENCES agent_configs(id) ON DELETE CASCADE,
            tool_name TEXT NOT NULL,
            policy TEXT NOT NULL CHECK(policy IN ('auto', 'confirm', 'deny')),
            timeout_seconds INTEGER NOT NULL DEFAULT 60,
            PRIMARY KEY(agent_id, tool_name)
        );
        CREATE TABLE IF NOT EXISTS tool_call_history (
            id TEXT PRIMARY KEY,
            run_id TEXT,
            agent_id TEXT NOT NULL,
            tool_name TEXT NOT NULL,
            policy TEXT NOT NULL,
            status TEXT NOT NULL,
            duration_ms INTEGER,
            arguments_json TEXT NOT NULL DEFAULT '{}',
            result_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_tool_history_created
            ON tool_call_history(created_at DESC);
        CREATE TABLE IF NOT EXISTS tool_approvals (
            id TEXT PRIMARY KEY,
            run_id TEXT,
            conversation_id TEXT,
            transport TEXT NOT NULL,
            user_id TEXT,
            agent_id TEXT NOT NULL,
            tool_name TEXT NOT NULL,
            arguments_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            result_json TEXT,
            created_at TEXT NOT NULL,
            resolved_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_tool_approvals_status
            ON tool_approvals(status, created_at DESC);
        CREATE TABLE IF NOT EXISTS agent_runs (
            id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL,
            transport TEXT NOT NULL,
            agent_id TEXT,
            model TEXT,
            skills_json TEXT NOT NULL DEFAULT '[]',
            stage TEXT NOT NULL,
            status TEXT NOT NULL,
            llm_calls INTEGER NOT NULL DEFAULT 0,
            tool_calls INTEGER NOT NULL DEFAULT 0,
            prompt_tokens INTEGER,
            completion_tokens INTEGER,
            trace_json TEXT NOT NULL DEFAULT '[]',
            error TEXT,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            duration_ms INTEGER
        );
        CREATE INDEX IF NOT EXISTS idx_agent_runs_started
            ON agent_runs(started_at DESC);
        """,
    ),
    (
        3,
        """
        ALTER TABLE tasks ADD COLUMN due_date TEXT;
        CREATE INDEX IF NOT EXISTS idx_tasks_status_due_date
            ON tasks(status, due_date, due_at);
        """,
    ),
    (
        4,
        """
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
        CREATE INDEX IF NOT EXISTS idx_inbox_processing_due
            ON inbox(transport,processing_status,next_processing_at,created_at);

        CREATE TABLE IF NOT EXISTS telegram_outbox (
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
        CREATE INDEX IF NOT EXISTS idx_telegram_outbox_due
            ON telegram_outbox(status, next_attempt_at, created_at);
        CREATE INDEX IF NOT EXISTS idx_telegram_outbox_inbox
            ON telegram_outbox(inbox_id);

        CREATE TABLE IF NOT EXISTS telegram_delivery_attempts (
            id TEXT PRIMARY KEY,
            outbox_id TEXT NOT NULL REFERENCES telegram_outbox(id) ON DELETE CASCADE,
            attempt INTEGER NOT NULL,
            status TEXT NOT NULL,
            error TEXT,
            telegram_message_ids_json TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_telegram_attempts_outbox
            ON telegram_delivery_attempts(outbox_id, created_at DESC);

        CREATE TABLE IF NOT EXISTS telegram_dialogs (
            chat_id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        5,
        """
        ALTER TABLE memories ADD COLUMN normalized_content TEXT NOT NULL DEFAULT '';
        ALTER TABLE memories ADD COLUMN category TEXT NOT NULL DEFAULT 'general';
        ALTER TABLE memories ADD COLUMN tags_json TEXT NOT NULL DEFAULT '[]';
        ALTER TABLE memories ADD COLUMN occurred_at TEXT;
        ALTER TABLE memories ADD COLUMN valid_from TEXT;
        ALTER TABLE memories ADD COLUMN valid_to TEXT;
        ALTER TABLE memories ADD COLUMN confidence REAL NOT NULL DEFAULT 1.0;
        ALTER TABLE memories ADD COLUMN importance REAL NOT NULL DEFAULT 0.5;
        ALTER TABLE memories ADD COLUMN status TEXT NOT NULL DEFAULT 'current';
        ALTER TABLE memories ADD COLUMN version INTEGER NOT NULL DEFAULT 1;
        ALTER TABLE memories ADD COLUMN superseded_by TEXT;
        UPDATE memories SET normalized_content=lower(trim(content))
            WHERE normalized_content='';
        CREATE INDEX IF NOT EXISTS idx_memories_status_kind
            ON memories(status, kind, updated_at DESC);
        CREATE INDEX IF NOT EXISTS idx_memories_category
            ON memories(category, status, updated_at DESC);

        CREATE TABLE IF NOT EXISTS memory_versions (
            id TEXT PRIMARY KEY,
            memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
            version INTEGER NOT NULL,
            kind TEXT NOT NULL,
            content TEXT NOT NULL,
            normalized_content TEXT NOT NULL,
            category TEXT NOT NULL,
            tags_json TEXT NOT NULL DEFAULT '[]',
            source TEXT NOT NULL,
            source_ref TEXT,
            metadata_json TEXT NOT NULL DEFAULT '{}',
            occurred_at TEXT,
            valid_from TEXT,
            valid_to TEXT,
            confidence REAL NOT NULL,
            importance REAL NOT NULL,
            status TEXT NOT NULL,
            superseded_by TEXT,
            changed_at TEXT NOT NULL,
            change_reason TEXT NOT NULL DEFAULT 'update'
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_memory_versions_number
            ON memory_versions(memory_id, version);

        CREATE TABLE IF NOT EXISTS entities (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            normalized_name TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            attributes_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'active',
            merged_into TEXT REFERENCES entities(id) ON DELETE SET NULL,
            confidence REAL NOT NULL DEFAULT 1.0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_entities_name_type
            ON entities(normalized_name, entity_type, status);
        CREATE TABLE IF NOT EXISTS entity_aliases (
            id TEXT PRIMARY KEY,
            entity_id TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
            alias TEXT NOT NULL,
            normalized_alias TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'user',
            confidence REAL NOT NULL DEFAULT 1.0,
            created_at TEXT NOT NULL,
            UNIQUE(entity_id, normalized_alias)
        );
        CREATE INDEX IF NOT EXISTS idx_entity_alias_lookup
            ON entity_aliases(normalized_alias);
        CREATE TABLE IF NOT EXISTS entity_versions (
            id TEXT PRIMARY KEY,
            entity_id TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
            version INTEGER NOT NULL,
            snapshot_json TEXT NOT NULL,
            changed_at TEXT NOT NULL,
            change_reason TEXT NOT NULL DEFAULT 'update'
        );
        CREATE INDEX IF NOT EXISTS idx_entity_versions_entity
            ON entity_versions(entity_id, version DESC);
        CREATE TABLE IF NOT EXISTS entity_relationships (
            id TEXT PRIMARY KEY,
            source_entity_id TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
            target_entity_id TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
            relationship_type TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            source_memory_id TEXT REFERENCES memories(id) ON DELETE SET NULL,
            confidence REAL NOT NULL DEFAULT 1.0,
            status TEXT NOT NULL DEFAULT 'current',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CHECK(source_entity_id <> target_entity_id),
            UNIQUE(source_entity_id, target_entity_id, relationship_type)
        );
        CREATE INDEX IF NOT EXISTS idx_entity_rel_source
            ON entity_relationships(source_entity_id, relationship_type, status);
        CREATE INDEX IF NOT EXISTS idx_entity_rel_target
            ON entity_relationships(target_entity_id, relationship_type, status);
        CREATE TABLE IF NOT EXISTS memory_entities (
            memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
            entity_id TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
            role TEXT NOT NULL DEFAULT 'subject',
            confidence REAL NOT NULL DEFAULT 1.0,
            PRIMARY KEY(memory_id, entity_id, role)
        );
        CREATE INDEX IF NOT EXISTS idx_memory_entities_entity
            ON memory_entities(entity_id, memory_id);
        CREATE TABLE IF NOT EXISTS memory_projects (
            memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
            project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            PRIMARY KEY(memory_id, project_id)
        );
        CREATE TABLE IF NOT EXISTS document_entities (
            document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            entity_id TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
            PRIMARY KEY(document_id, entity_id)
        );
        CREATE TABLE IF NOT EXISTS task_entities (
            task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            entity_id TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
            PRIMARY KEY(task_id, entity_id)
        );

        ALTER TABLE documents ADD COLUMN metadata_json TEXT NOT NULL DEFAULT '{}';
        ALTER TABLE documents ADD COLUMN updated_at TEXT;
        UPDATE documents SET updated_at=created_at WHERE updated_at IS NULL;
        CREATE TABLE IF NOT EXISTS document_chunks (
            id TEXT PRIMARY KEY,
            document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            chunk_index INTEGER NOT NULL,
            content TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            page_number INTEGER,
            section TEXT,
            token_estimate INTEGER NOT NULL DEFAULT 0,
            metadata_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(document_id, chunk_index)
        );
        CREATE INDEX IF NOT EXISTS idx_document_chunks_document
            ON document_chunks(document_id, chunk_index);
        CREATE VIRTUAL TABLE IF NOT EXISTS document_chunk_fts USING fts5(
            content, section, content='document_chunks', content_rowid='rowid'
        );
        CREATE TRIGGER IF NOT EXISTS document_chunk_ai AFTER INSERT ON document_chunks BEGIN
            INSERT INTO document_chunk_fts(rowid,content,section)
            VALUES(new.rowid,new.content,coalesce(new.section,''));
        END;
        CREATE TRIGGER IF NOT EXISTS document_chunk_ad AFTER DELETE ON document_chunks BEGIN
            INSERT INTO document_chunk_fts(document_chunk_fts,rowid,content,section)
            VALUES('delete',old.rowid,old.content,coalesce(old.section,''));
        END;
        CREATE TRIGGER IF NOT EXISTS document_chunk_au AFTER UPDATE ON document_chunks BEGIN
            INSERT INTO document_chunk_fts(document_chunk_fts,rowid,content,section)
            VALUES('delete',old.rowid,old.content,coalesce(old.section,''));
            INSERT INTO document_chunk_fts(rowid,content,section)
            VALUES(new.rowid,new.content,coalesce(new.section,''));
        END;

        CREATE TABLE IF NOT EXISTS embeddings (
            owner_type TEXT NOT NULL,
            owner_id TEXT NOT NULL,
            model TEXT NOT NULL,
            model_revision TEXT NOT NULL DEFAULT '',
            dimension INTEGER NOT NULL,
            preprocessing_version TEXT NOT NULL,
            text_hash TEXT NOT NULL,
            vector_blob BLOB NOT NULL,
            vector_norm REAL NOT NULL,
            indexed_at TEXT NOT NULL,
            metadata_json TEXT NOT NULL DEFAULT '{}',
            PRIMARY KEY(owner_type, owner_id, model, preprocessing_version)
        );
        CREATE INDEX IF NOT EXISTS idx_embeddings_model_owner
            ON embeddings(model, preprocessing_version, owner_type);
        CREATE TABLE IF NOT EXISTS embedding_jobs (
            owner_type TEXT NOT NULL,
            owner_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt_at TEXT NOT NULL,
            last_error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(owner_type, owner_id)
        );
        CREATE INDEX IF NOT EXISTS idx_embedding_jobs_due
            ON embedding_jobs(status, next_attempt_at, created_at);
        INSERT OR IGNORE INTO embedding_jobs(owner_type,owner_id,status,next_attempt_at,created_at,updated_at)
            SELECT 'memory',id,'pending',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP
            FROM memories WHERE status <> 'archived';
        CREATE TRIGGER IF NOT EXISTS memory_embedding_ai AFTER INSERT ON memories BEGIN
            INSERT INTO embedding_jobs(owner_type,owner_id,status,next_attempt_at,created_at,updated_at)
            VALUES('memory',new.id,'pending',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)
            ON CONFLICT(owner_type,owner_id) DO UPDATE SET
                status='pending',attempts=0,next_attempt_at=CURRENT_TIMESTAMP,last_error=NULL,
                updated_at=CURRENT_TIMESTAMP;
        END;
        CREATE TRIGGER IF NOT EXISTS memory_embedding_au AFTER UPDATE OF content,status ON memories BEGIN
            DELETE FROM embeddings WHERE owner_type='memory' AND owner_id=new.id;
            INSERT INTO embedding_jobs(owner_type,owner_id,status,next_attempt_at,created_at,updated_at)
            VALUES('memory',new.id,'pending',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)
            ON CONFLICT(owner_type,owner_id) DO UPDATE SET
                status='pending',attempts=0,next_attempt_at=CURRENT_TIMESTAMP,last_error=NULL,
                updated_at=CURRENT_TIMESTAMP;
        END;
        CREATE TRIGGER IF NOT EXISTS memory_embedding_ad AFTER DELETE ON memories BEGIN
            DELETE FROM embeddings WHERE owner_type='memory' AND owner_id=old.id;
            DELETE FROM embedding_jobs WHERE owner_type='memory' AND owner_id=old.id;
        END;
        CREATE TRIGGER IF NOT EXISTS chunk_embedding_ai AFTER INSERT ON document_chunks BEGIN
            INSERT INTO embedding_jobs(owner_type,owner_id,status,next_attempt_at,created_at,updated_at)
            VALUES('document_chunk',new.id,'pending',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)
            ON CONFLICT(owner_type,owner_id) DO UPDATE SET
                status='pending',attempts=0,next_attempt_at=CURRENT_TIMESTAMP,last_error=NULL,
                updated_at=CURRENT_TIMESTAMP;
        END;
        CREATE TRIGGER IF NOT EXISTS chunk_embedding_au AFTER UPDATE OF content ON document_chunks BEGIN
            DELETE FROM embeddings WHERE owner_type='document_chunk' AND owner_id=new.id;
            INSERT INTO embedding_jobs(owner_type,owner_id,status,next_attempt_at,created_at,updated_at)
            VALUES('document_chunk',new.id,'pending',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)
            ON CONFLICT(owner_type,owner_id) DO UPDATE SET
                status='pending',attempts=0,next_attempt_at=CURRENT_TIMESTAMP,last_error=NULL,
                updated_at=CURRENT_TIMESTAMP;
        END;
        CREATE TRIGGER IF NOT EXISTS chunk_embedding_ad AFTER DELETE ON document_chunks BEGIN
            DELETE FROM embeddings WHERE owner_type='document_chunk' AND owner_id=old.id;
            DELETE FROM embedding_jobs WHERE owner_type='document_chunk' AND owner_id=old.id;
        END;

        CREATE TABLE IF NOT EXISTS retrieval_runs (
            id TEXT PRIMARY KEY,
            conversation_id TEXT,
            query TEXT NOT NULL,
            mode TEXT NOT NULL,
            results_json TEXT NOT NULL DEFAULT '[]',
            context_text TEXT NOT NULL DEFAULT '',
            result_count INTEGER NOT NULL DEFAULT 0,
            used_count INTEGER NOT NULL DEFAULT 0,
            context_chars INTEGER NOT NULL DEFAULT 0,
            embedding_ms INTEGER NOT NULL DEFAULT 0,
            search_ms INTEGER NOT NULL DEFAULT 0,
            context_ms INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_retrieval_runs_conversation
            ON retrieval_runs(conversation_id, created_at DESC);
        CREATE TABLE IF NOT EXISTS consolidation_suggestions (
            id TEXT PRIMARY KEY,
            suggestion_type TEXT NOT NULL,
            subject_ids_json TEXT NOT NULL,
            payload_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            resolved_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_consolidation_status
            ON consolidation_suggestions(status, created_at DESC);
        CREATE TABLE IF NOT EXISTS memory_consolidation_runs (
            id TEXT PRIMARY KEY,
            processed_count INTEGER NOT NULL DEFAULT 0,
            suggestion_count INTEGER NOT NULL DEFAULT 0,
            duration_ms INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL,
            error TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_memory_consolidation_runs_created
            ON memory_consolidation_runs(created_at DESC);
        """,
    ),
    (
        6,
        """
        CREATE TABLE IF NOT EXISTS integrations (
            id TEXT PRIMARY KEY,
            provider TEXT NOT NULL,
            name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            integration_type TEXT NOT NULL,
            config_version INTEGER NOT NULL DEFAULT 1,
            state TEXT NOT NULL DEFAULT 'not_configured' CHECK(state IN (
                'not_configured','disabled','connecting','connected',
                'authorization_required','unavailable','limited','error'
            )),
            auth_method TEXT NOT NULL DEFAULT 'none',
            enabled INTEGER NOT NULL DEFAULT 0,
            config_json TEXT NOT NULL DEFAULT '{}',
            permissions_json TEXT NOT NULL DEFAULT '{}',
            timeouts_json TEXT NOT NULL DEFAULT '{}',
            retry_policy_json TEXT NOT NULL DEFAULT '{}',
            metrics_json TEXT NOT NULL DEFAULT '{}',
            last_error TEXT,
            last_connected_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_integrations_provider_state
            ON integrations(provider,state,updated_at DESC);

        CREATE TABLE IF NOT EXISTS oauth_clients (
            integration_id TEXT PRIMARY KEY REFERENCES integrations(id) ON DELETE CASCADE,
            provider TEXT NOT NULL,
            client_id TEXT NOT NULL,
            scopes_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'configured',
            expires_at TEXT,
            last_error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS integration_tools (
            id TEXT PRIMARY KEY,
            integration_id TEXT NOT NULL REFERENCES integrations(id) ON DELETE CASCADE,
            remote_name TEXT NOT NULL,
            display_name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            input_schema_json TEXT NOT NULL DEFAULT '{}',
            output_schema_json TEXT NOT NULL DEFAULT '{}',
            operation_type TEXT NOT NULL DEFAULT 'read',
            enabled INTEGER NOT NULL DEFAULT 0,
            available INTEGER NOT NULL DEFAULT 0,
            metadata_json TEXT NOT NULL DEFAULT '{}',
            last_error TEXT,
            updated_at TEXT NOT NULL,
            UNIQUE(integration_id,remote_name)
        );
        CREATE INDEX IF NOT EXISTS idx_integration_tools_source
            ON integration_tools(integration_id,enabled,available);

        CREATE TABLE IF NOT EXISTS integration_operations (
            id TEXT PRIMARY KEY,
            integration_id TEXT NOT NULL REFERENCES integrations(id) ON DELETE CASCADE,
            tool_id TEXT,
            action TEXT NOT NULL,
            status TEXT NOT NULL,
            duration_ms INTEGER,
            retry_count INTEGER NOT NULL DEFAULT 0,
            http_status INTEGER,
            idempotency_key TEXT,
            request_json TEXT NOT NULL DEFAULT '{}',
            result_json TEXT NOT NULL DEFAULT '{}',
            error TEXT,
            started_at TEXT NOT NULL,
            finished_at TEXT
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_integration_operation_idempotency
            ON integration_operations(integration_id,idempotency_key)
            WHERE idempotency_key IS NOT NULL;
        CREATE INDEX IF NOT EXISTS idx_integration_operations_started
            ON integration_operations(started_at DESC);

        CREATE TABLE IF NOT EXISTS mcp_servers (
            id TEXT PRIMARY KEY,
            integration_id TEXT NOT NULL UNIQUE REFERENCES integrations(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            transport TEXT NOT NULL CHECK(transport IN ('stdio','streamable_http')),
            url TEXT,
            command TEXT,
            args_json TEXT NOT NULL DEFAULT '[]',
            cwd TEXT,
            env_json TEXT NOT NULL DEFAULT '{}',
            auth_type TEXT NOT NULL DEFAULT 'none',
            executable_approved INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS integration_resources (
            id TEXT PRIMARY KEY,
            integration_id TEXT NOT NULL REFERENCES integrations(id) ON DELETE CASCADE,
            resource_type TEXT NOT NULL CHECK(resource_type IN ('resource','prompt')),
            remote_id TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            metadata_json TEXT NOT NULL DEFAULT '{}',
            updated_at TEXT NOT NULL,
            UNIQUE(integration_id,resource_type,remote_id)
        );

        CREATE TABLE IF NOT EXISTS calendar_sync_state (
            integration_id TEXT NOT NULL REFERENCES integrations(id) ON DELETE CASCADE,
            calendar_id TEXT NOT NULL,
            sync_token TEXT,
            status TEXT NOT NULL DEFAULT 'idle',
            last_full_sync_at TEXT,
            last_incremental_sync_at TEXT,
            last_error TEXT,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(integration_id,calendar_id)
        );

        CREATE TABLE IF NOT EXISTS calendar_event_cache (
            integration_id TEXT NOT NULL REFERENCES integrations(id) ON DELETE CASCADE,
            calendar_id TEXT NOT NULL,
            event_id TEXT NOT NULL,
            etag TEXT,
            status TEXT NOT NULL DEFAULT 'confirmed',
            summary TEXT NOT NULL DEFAULT '',
            start_at TEXT,
            end_at TEXT,
            all_day INTEGER NOT NULL DEFAULT 0,
            recurring_event_id TEXT,
            deleted INTEGER NOT NULL DEFAULT 0,
            payload_json TEXT NOT NULL DEFAULT '{}',
            synced_at TEXT NOT NULL,
            stale_after TEXT NOT NULL,
            PRIMARY KEY(integration_id,calendar_id,event_id)
        );
        CREATE INDEX IF NOT EXISTS idx_calendar_cache_range
            ON calendar_event_cache(integration_id,calendar_id,start_at,end_at,deleted);
        """,
    ),
    (7, SCHEMA),
    (8, ATTACHMENTS),
    (9, PROFILE),
    (10, WORKSPACE),
]


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.create_function("unicode_fold",1,lambda text: (text or "").casefold(),deterministic=True)
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA busy_timeout=5000")
        return connection

    def _initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations "
                "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )
            applied = {
                row[0] for row in connection.execute("SELECT version FROM schema_migrations")
            }
            upgrading_memory_engine = 5 not in applied
            for version, script in MIGRATIONS:
                if version not in applied:
                    connection.executescript("BEGIN IMMEDIATE;\n" + script)
                    connection.execute(
                        "INSERT INTO schema_migrations(version) VALUES (?)", (version,)
                    )
            if upgrading_memory_engine:
                # SQLite's built-in lower() only case-folds ASCII. Complete the one-time
                # migration in Python so Cyrillic and other Unicode knowledge is normalized
                # exactly like newly created records without adding startup work thereafter.
                for row in connection.execute("SELECT id,content FROM memories").fetchall():
                    normalized = " ".join(str(row["content"]).casefold().replace("ё", "е").split())
                    connection.execute(
                        "UPDATE memories SET normalized_content=? WHERE id=?",
                        (normalized, row["id"]),
                    )
            connection.commit()

    async def initialize(self) -> None:
        await asyncio.to_thread(self._initialize)

    def _run(self, operation: Callable[[sqlite3.Connection], T]) -> T:
        with closing(self._connect()) as connection:
            try:
                result = operation(connection)
                connection.commit()
                return result
            except Exception:
                connection.rollback()
                raise

    async def run(self, operation: Callable[[sqlite3.Connection], T]) -> T:
        return await asyncio.to_thread(self._run, operation)

    async def execute(self, sql: str, parameters: Sequence[Any] = ()) -> int:
        return await self.run(lambda conn: conn.execute(sql, parameters).rowcount)

    async def fetch_one(
        self, sql: str, parameters: Sequence[Any] = ()
    ) -> dict[str, Any] | None:
        def query(connection: sqlite3.Connection) -> dict[str, Any] | None:
            row = connection.execute(sql, parameters).fetchone()
            return dict(row) if row else None

        return await self.run(query)

    async def fetch_all(
        self, sql: str, parameters: Sequence[Any] = ()
    ) -> list[dict[str, Any]]:
        return await self.run(
            lambda conn: [dict(row) for row in conn.execute(sql, parameters).fetchall()]
        )
