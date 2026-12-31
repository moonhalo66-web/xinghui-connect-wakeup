import {DatabaseSync} from 'node:sqlite';
import {scopeKey} from './metadata.mjs';

export function subscription(options={}) {
  return {scope:options.scope==='*'?'*':scopeKey(options.scope),
    include_global:options.include_global!==false,
    public_only:options.public_only===true,
    include_unknown:options.include_unknown!==false};
}

// Materialize current facts inside a single snapshot. Historical changes never
// replay stale text; scope moves and revoked visibility produce invalidations.
export function readEvents(db, after, options={}, limit=100) {
  const sub=subscription(options);
  const matches=scope=>sub.scope==='*'||scope===sub.scope||(sub.include_global&&scope==='global');
  const rows=db.prepare('SELECT * FROM memory_events WHERE seq>? ORDER BY seq LIMIT ?').all(after,limit);
  const items=[];
  for(const e of rows){
    const d=db.prepare('SELECT id,title,summary,revision,scope,scope_known,status,expires_at,source_ref,tags FROM docs WHERE id=?').get(e.doc_id);
    const visible=d&&matches(d.scope)&&d.status==='active'&&(!d.expires_at||Date.parse(d.expires_at)>Date.now())
      &&(sub.include_unknown||d.scope_known)
      &&(!sub.public_only||d.scope!=='global'||String(d.tags||'').includes('shared:public'));
    const previous=matches(e.old_scope||e.scope)&&(!sub.public_only||(e.old_scope||e.scope)!=='global'||e.public);
    if(!visible&&!previous)continue;
    // Never publish content from an unknown global source into a public chat.
    if(!visible&&d&&!sub.include_unknown&&!d.scope_known)continue;
    items.push({seq:e.seq,event_id:e.event_id,id:e.doc_id,
      revision:d?.revision??e.revision,operation:visible?'upsert':'invalidate',
      scope:visible?d.scope:(e.old_scope||e.scope),changed_at:e.changed_at,
      ...(visible?{title:d.title,summary:d.summary,source_ref:d.source_ref}:{})});
  }
  return {items,next_cursor:rows.at(-1)?.seq??after,has_more:rows.length===limit};
}

export function handleFeed(dbPath, options, consumer, ack) {
  if(!/^[A-Za-z0-9._:-]{1,180}$/.test(consumer||''))throw new Error('invalid-consumer');
  const sub=subscription(options), key=JSON.stringify(sub);
  const db=new DatabaseSync(dbPath);
  db.exec('PRAGMA busy_timeout=3000; BEGIN IMMEDIATE');
  try {
    const now=new Date().toISOString();
    db.prepare('INSERT OR IGNORE INTO memory_consumers(consumer,subscription,updated_at) VALUES(?,?,?)').run(consumer,key,now);
    const row=db.prepare('SELECT * FROM memory_consumers WHERE consumer=?').get(consumer);
    if(row.subscription!==key)throw new Error('consumer-subscription-conflict');
    let result;
    if(ack!==undefined){
      if(!Number.isSafeInteger(ack)||ack<row.cursor||ack>row.offered)throw new Error('invalid-ack-cursor');
      db.prepare('UPDATE memory_consumers SET cursor=?,updated_at=? WHERE consumer=?').run(ack,now,consumer);
      result={consumer,cursor:ack};
    } else {
      result={consumer,...readEvents(db,row.cursor,sub)};
      db.prepare('UPDATE memory_consumers SET offered=max(offered,?),updated_at=? WHERE consumer=?').run(result.next_cursor,now,consumer);
    }
    db.exec('COMMIT');return result;
  } catch(e){db.exec('ROLLBACK');throw e} finally{db.close()}
}
