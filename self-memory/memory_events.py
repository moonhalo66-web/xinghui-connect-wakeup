"""Transactional change feed. Stores references, never a second copy of memory text."""


def install(con):
    con.executescript('''
      CREATE TABLE IF NOT EXISTS memory_events(
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id TEXT NOT NULL UNIQUE DEFAULT(lower(hex(randomblob(16)))),
        doc_id TEXT NOT NULL, revision INTEGER NOT NULL,
        operation TEXT NOT NULL, old_scope TEXT, scope TEXT NOT NULL,
        public INTEGER NOT NULL DEFAULT 0,
        changed_at TEXT NOT NULL DEFAULT(strftime('%Y-%m-%dT%H:%M:%fZ','now')));
      CREATE INDEX IF NOT EXISTS idx_memory_events_doc ON memory_events(doc_id,seq);
      CREATE TABLE IF NOT EXISTS memory_consumers(
        consumer TEXT PRIMARY KEY, subscription TEXT NOT NULL,
        cursor INTEGER NOT NULL DEFAULT 0, offered INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL);
      CREATE TRIGGER IF NOT EXISTS memory_event_insert AFTER INSERT ON docs BEGIN
        INSERT INTO memory_events(doc_id,revision,operation,scope,public)
        VALUES(NEW.id,NEW.revision,'upsert',NEW.scope,instr(COALESCE(NEW.tags,''),'shared:public')>0);
      END;
      CREATE TRIGGER IF NOT EXISTS memory_event_update AFTER UPDATE ON docs
      WHEN OLD.body IS NOT NEW.body OR OLD.summary IS NOT NEW.summary
        OR OLD.title IS NOT NEW.title OR OLD.revision IS NOT NEW.revision
        OR OLD.scope IS NOT NEW.scope OR OLD.status IS NOT NEW.status
        OR OLD.scope_known IS NOT NEW.scope_known OR OLD.expires_at IS NOT NEW.expires_at
        OR OLD.tags IS NOT NEW.tags OR OLD.source_ref IS NOT NEW.source_ref
      BEGIN
        INSERT INTO memory_events(doc_id,revision,operation,old_scope,scope,public)
        VALUES(NEW.id,NEW.revision,'upsert',OLD.scope,NEW.scope,
          instr(COALESCE(OLD.tags,''),'shared:public')>0 OR instr(COALESCE(NEW.tags,''),'shared:public')>0);
      END;
      CREATE TRIGGER IF NOT EXISTS memory_event_delete AFTER DELETE ON docs BEGIN
        INSERT INTO memory_events(doc_id,revision,operation,old_scope,scope,public)
        VALUES(OLD.id,OLD.revision,'delete',OLD.scope,OLD.scope,instr(COALESCE(OLD.tags,''),'shared:public')>0);
      END;
    ''')
