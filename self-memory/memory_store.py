"""Backward-compatible memory metadata, revisions and candidate schema."""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3

LAYERS={'core','project','temporary'}

def utcnow():return datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00','Z')

def scope_key(value):
    s=str(value or 'global').strip().replace('\\','/').rstrip('/')
    if not s or s=='global':return 'global'
    # Match shadow-plugin/metadata.mjs before stripping any explicit project prefix.
    if s.startswith('agent:'):
        if len(s)>240 or re.search(r'[\x00-\x1f]',s):raise ValueError('Invalid agent scope')
        return s.lower()
    if s.startswith('project:'):s=s[8:]
    if not s or len(s)>240 or re.search(r'[\x00-\x1f]',s):raise ValueError('Invalid project scope')
    if re.match(r'^[A-Za-z]:/',s):s=s.lower()
    return 'project:'+s

def metadata(raw, kind='events'):
    layer=str(raw.get('memory_layer') or ('core' if kind=='preferences' else 'project'))
    if layer not in LAYERS:raise ValueError('Invalid memory_layer')
    scope=scope_key(raw.get('scope'))
    expires=raw.get('expires_at') or None
    if layer=='temporary' and not expires:
        expires=(datetime.now(timezone.utc)+timedelta(days=7)).isoformat(timespec='seconds').replace('+00:00','Z')
    if layer!='temporary' and expires:raise ValueError('Only temporary memory can expire')
    if expires:
        dt=datetime.fromisoformat(str(expires).replace('Z','+00:00'))
        if dt.tzinfo is None:raise ValueError('Expiry requires an explicit timezone')
        expires=dt.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00','Z')
    status=str(raw.get('status') or 'active')
    if status not in {'active','archived'}:raise ValueError('Unconfirmed memories must use the candidates table')
    source_ref=str(raw.get('source_ref') or '')[:500]
    return dict(memory_layer=layer,scope=scope,scope_known=int(raw.get('scope_known',bool(raw.get('scope')))),
                status=status,expires_at=expires,source_ref=source_ref)

def migrate(con):
    columns={r[1] for r in con.execute('PRAGMA table_info(docs)')}
    added_layer='memory_layer' not in columns
    for name,decl in [('importance','INTEGER'),('tags','TEXT'),('provenance','TEXT'),
        ('memory_layer',"TEXT NOT NULL DEFAULT 'project'"),('scope',"TEXT NOT NULL DEFAULT 'global'"),
        ('scope_known','INTEGER NOT NULL DEFAULT 0'),('status',"TEXT NOT NULL DEFAULT 'active'"),
        ('expires_at','TEXT'),('source_ref',"TEXT NOT NULL DEFAULT ''"),('revision','INTEGER NOT NULL DEFAULT 1'),
        # 遗忘曲线需要「被回忆过几次 / 最近一次什么时候」两个信号；
        # 两者只增不减，供 decay.py 计算记忆强度，不参与原始相似度。
        ('access_count','INTEGER NOT NULL DEFAULT 0'),('last_access_at','TEXT')]:
        if name not in columns:con.execute(f'ALTER TABLE docs ADD COLUMN {name} {decl}')
    if added_layer:con.execute("UPDATE docs SET memory_layer='core' WHERE kind='preferences'")
    con.executescript('''
      CREATE INDEX IF NOT EXISTS idx_docs_scope_status ON docs(scope,status,memory_layer);
      CREATE INDEX IF NOT EXISTS idx_docs_status_access ON docs(status,last_access_at);
      CREATE TABLE IF NOT EXISTS doc_versions(
        doc_id TEXT NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
        revision INTEGER NOT NULL CHECK(revision>=1), snapshot TEXT NOT NULL,
        changed_at TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',
        PRIMARY KEY(doc_id,revision));
      CREATE TABLE IF NOT EXISTS memory_candidates(
        candidate_id TEXT PRIMARY KEY, request_id TEXT NOT NULL, payload TEXT NOT NULL,
        quote TEXT NOT NULL, reason TEXT NOT NULL, conflict_ids TEXT NOT NULL DEFAULT '[]', auto_ready INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN('pending','approved','rejected')),
        doc_id TEXT, created_at TEXT NOT NULL, resolved_at TEXT);
      CREATE TABLE IF NOT EXISTS auto_events(
        request_id TEXT PRIMARY KEY, payload_hash TEXT NOT NULL, result TEXT NOT NULL, created_at TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS http_requests(op_id TEXT PRIMARY KEY,request_hash TEXT NOT NULL);
      CREATE INDEX IF NOT EXISTS idx_candidates_doc ON memory_candidates(doc_id);
      CREATE TRIGGER IF NOT EXISTS docs_metadata_insert BEFORE INSERT ON docs
        WHEN NEW.memory_layer NOT IN('core','project','temporary') OR NEW.status NOT IN('active','archived')
          OR NEW.revision<1 OR NEW.scope_known NOT IN(0,1)
          OR (NEW.memory_layer='temporary' AND NEW.expires_at IS NULL)
          OR (NEW.memory_layer<>'temporary' AND NEW.expires_at IS NOT NULL)
        BEGIN SELECT RAISE(ABORT,'invalid memory metadata'); END;
      CREATE TRIGGER IF NOT EXISTS docs_metadata_update BEFORE UPDATE ON docs
        WHEN NEW.memory_layer NOT IN('core','project','temporary') OR NEW.status NOT IN('active','archived')
          OR NEW.revision<1 OR NEW.scope_known NOT IN(0,1)
          OR (NEW.memory_layer='temporary' AND NEW.expires_at IS NULL)
          OR (NEW.memory_layer<>'temporary' AND NEW.expires_at IS NOT NULL)
        BEGIN SELECT RAISE(ABORT,'invalid memory metadata'); END;
    ''')
    from memory_events import install
    install(con)
    con.commit()

def snapshot(con, doc_id, reason=''):
    cur=con.execute('SELECT * FROM docs WHERE id=?',(doc_id,));row=cur.fetchone()
    if row is None:return
    value=dict(zip([d[0] for d in cur.description],row))
    con.execute('INSERT OR IGNORE INTO doc_versions VALUES(?,?,?,?,?)',
                (doc_id,value['revision'],json.dumps(value,ensure_ascii=False),utcnow(),reason))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--db',required=True);args=p.parse_args()
    con=sqlite3.connect(args.db,timeout=10);con.execute('PRAGMA foreign_keys=ON');migrate(con);con.close()
    print('memory metadata schema ready')
