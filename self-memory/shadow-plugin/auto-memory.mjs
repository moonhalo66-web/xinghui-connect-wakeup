import {DatabaseSync} from 'node:sqlite';
import {spawn} from 'node:child_process';
import {createHash} from 'node:crypto';
import {readdir,stat,open,readFile,writeFile,rename,mkdir} from 'node:fs/promises';
import {createReadStream} from 'node:fs';
import * as zlib from 'node:zlib';
import {join} from 'node:path';
import {fileURLToPath} from 'node:url';
import {scopeKey} from './metadata.mjs';

export function stableId(text){
  const b=createHash('sha256').update(text).digest().subarray(0,16);
  b[6]=(b[6]&15)|80;b[8]=(b[8]&63)|128;
  const s=b.toString('hex');return `${s.slice(0,8)}-${s.slice(8,12)}-${s.slice(12,16)}-${s.slice(16,20)}-${s.slice(20)}`;
}
const digest=x=>createHash('sha256').update(JSON.stringify(x)).digest('hex');
const textOf=c=>Array.isArray(c)?c.filter(p=>p?.type==='text').map(p=>p.text||'').join('\n'):typeof c==='string'?c:'';

export function createAutoMemory({root,dbPath,api,token,loadConfig}){
  let applying=false,observing=0,polling=false;
  const offsets=new Map(),headers=new Map();
  const identity=info=>`${info.dev}:${info.ino}:${info.birthtimeMs}`;
  const statePath=join(root,'shadow','auto-offsets.json');
  const enabled=()=>loadConfig().auto_memory?.enabled===true;
  const connect=()=>new DatabaseSync(dbPath);
  async function call(path,body){
    const r=await fetch(api+path,{method:'POST',headers:{'Content-Type':'application/json',...(token?{Authorization:'Bearer '+token}:{})},body:JSON.stringify(body),signal:AbortSignal.timeout(185000)});
    const data=await r.json();return {http:r.status,...data};
  }
  function classify(request){
    return new Promise((resolve,reject)=>{
      const p=spawn(process.env.SELF_MEMORY_PYTHON||"python",[fileURLToPath(new URL('../auto_memory.py',import.meta.url))],{windowsHide:true,env:{...process.env,PYTHONUTF8:'1',PYTHONIOENCODING:'utf-8'}});
      let out='',err='';const timer=setTimeout(()=>p.kill(),4000);
      p.stdout.setEncoding('utf8');p.stderr.setEncoding('utf8');
      p.stdout.on('data',d=>out+=d);p.stderr.on('data',d=>err+=d);
      p.on('error',e=>{clearTimeout(timer);reject(e)});
      p.on('close',code=>{clearTimeout(timer);try{if(code!==0)throw new Error(err.slice(0,200)||'local-extractor-timeout');resolve(JSON.parse(out));}catch(e){reject(e)}});
      p.stdin.on('error',()=>{});p.stdin.end(JSON.stringify(request));
    });
  }
  async function pump(){
    if(applying||!enabled())return;applying=true;
    try{
      // Own automatic candidates only; never run the shared inbox consumer.
      const db=connect();let rows;
      try{rows=db.prepare("SELECT candidate_id,payload FROM memory_candidates WHERE status='pending' AND auto_ready=1 ORDER BY created_at LIMIT 3").all();}finally{db.close()}
      for(const row of rows){
        const payload=JSON.parse(row.payload);
        try{
          const result=await call('/remember',{...payload,candidate_id:row.candidate_id,op_id:row.candidate_id});
          if(!['created','duplicate','updated'].includes(result.status)){
            const db=connect();try{db.prepare("UPDATE memory_candidates SET auto_ready=0,reason=? WHERE candidate_id=? AND status='pending'").run('自动写入暂未完成，可在待核实中重试',row.candidate_id)}finally{db.close()}
          }
        }catch{
          const db=connect();try{db.prepare("UPDATE memory_candidates SET auto_ready=0,reason=? WHERE candidate_id=? AND status='pending'").run('本地服务暂不可用，候选已保留',row.candidate_id)}finally{db.close()}
        }
      }
    }finally{applying=false}
  }
  async function observe(input){
    if(!enabled())return {disabled:true};
    if(observing>=2)throw new Error('auto-observation-busy');
    const request={request_id:String(input.request_id||stableId(JSON.stringify([input.session||'manual',input.message_id||'',String(input.text||''),scopeKey(input.scope)]))),text:String(input.text||''),
      role:input.role,source_kind:input.source_kind,session:String(input.session||'manual').slice(0,100),
      message_id:String(input.message_id||'').slice(0,100),scope:scopeKey(input.scope),scope_known:Boolean(input.scope_known??input.scope),...(input.allow_global===false?{allow_global:false}:{})};
    if(!/^[a-f0-9-]{36}$/i.test(request.request_id))throw new Error('invalid-request-id');
    if(request.text.length>800)return {skipped:'long-message'};
    const hash=digest(request);
    let db=connect();let prior;
    try{prior=db.prepare('SELECT payload_hash,result FROM auto_events WHERE request_id=?').get(request.request_id)}finally{db.close()}
    if(prior){if(prior.payload_hash!==hash)throw new Error('auto-request-conflict');return {...JSON.parse(prior.result),replayed:true}}
    observing++;
    try{
      const parsed=await classify(request);
      const candidates=[];
      for(let i=0;i<parsed.items.length;i++){
        const item=parsed.items[i],id=stableId(request.request_id+':'+i);
        const payload=item.payload;let conflicts=[];
        // A near match can be a correction, not a duplicate. Never overwrite it automatically.
        try{
          const result=await call('/search',{query:payload.summary,k:3,scope:payload.scope,kind:payload.kind});
          conflicts=(result.hits||[]).filter(h=>h.vec>=.88).map(h=>h.id);
        }catch{item.ready=false;item.reason='相似记忆核对未完成'}
        if(conflicts.length){item.ready=false;item.reason='可能重复或与已有记忆冲突，请核实'}
        candidates.push({id,payload,quote:item.quote,reason:item.reason,ready:item.ready,conflicts});
      }
      const result={request_id:request.request_id,candidates:candidates.map(c=>c.id),automatic:candidates.filter(c=>c.ready).length,skipped:parsed.skipped};
      db=connect();
      try{
        db.exec('BEGIN IMMEDIATE');
        // Serialize concurrent replays, including ones from a second service process.
        const committed=db.prepare('SELECT payload_hash,result FROM auto_events WHERE request_id=?').get(request.request_id);
        if(committed){db.exec('ROLLBACK');if(committed.payload_hash!==hash)throw new Error('auto-request-conflict');return {...JSON.parse(committed.result),replayed:true}}
        for(const c of candidates)db.prepare('INSERT INTO memory_candidates(candidate_id,request_id,payload,quote,reason,conflict_ids,auto_ready,created_at) VALUES(?,?,?,?,?,?,?,?)')
          .run(c.id,request.request_id,JSON.stringify(c.payload),c.quote,c.reason,JSON.stringify(c.conflicts),Number(c.ready),new Date().toISOString());
        db.prepare('INSERT INTO auto_events VALUES(?,?,?,?)').run(request.request_id,hash,JSON.stringify(result),new Date().toISOString());
        db.exec('COMMIT');
      }catch(e){try{db.exec('ROLLBACK')}catch{}throw e}finally{db.close()}
      setImmediate(()=>pump().catch(()=>{}));return result;
    }finally{observing--}
  }
  async function firstHeader(file){
    const input=createReadStream(file,{highWaterMark:1024});
    const stream=file.endsWith('.zstd')&&zlib.createZstdDecompress?input.pipe(zlib.createZstdDecompress()):input;
    let text='';
    try{for await(const chunk of stream){text+=chunk.toString('utf8');if(text.includes('\n'))return JSON.parse(text.split('\n')[0]);if(text.length>16384)return null;}}
    catch{return null}finally{stream.destroy();input.destroy()}
    return null;
  }
  async function headerFor(sid){
    if(headers.has(sid))return headers.get(sid);
    if(!/^[A-Za-z0-9._-]{1,100}$/.test(sid))return null;
    const sessions=process.env.SELF_MEMORY_DSH_SESSIONS||(!process.env.SELF_MEMORY_ROOT?join(process.env.USERPROFILE||'',' .dsh'.trim(),'sessions'):null);
    if(!sessions)return null;
    try{
      for(const project of (await readdir(sessions,{withFileTypes:true})).filter(x=>x.isDirectory()).slice(0,250)){
        const folder=join(sessions,project.name,sid);
        let files;try{files=await readdir(folder)}catch{continue}
        const versions=files.filter(f=>/^session\.v\d+\.jsonl(\.zstd)?$/.test(f)).sort((a,b)=>Number(b.match(/v(\d+)/)[1])-Number(a.match(/v(\d+)/)[1]));
        if(!versions.length)continue;
        const h=await firstHeader(join(folder,versions[0]));
        if(h?.id===sid){headers.set(sid,h);return h}
      }
    }catch{}
    return null;
  }
  async function files(){
    const folder=join(root,'shadow','sessions');
    try{return await readdir(folder).then(names=>Promise.all(names.filter(n=>n.endsWith('.jsonl')).slice(0,2000).map(async name=>({name,path:join(folder,name),info:await stat(join(folder,name))}))))}catch{return []}
  }
  async function poll(){
    if(polling||!enabled())return;polling=true;
    try{
      const list=(await files()).sort((a,b)=>b.info.mtimeMs-a.info.mtimeMs).slice(0,30);
      for(const file of list){
        const f=await open(file.path,'r');let buffer,offset,cursor,info;
        try{
          info=await f.stat();cursor=offsets.get(file.name)||{offset:0,identity:identity(info)};
          if(typeof cursor==='number')cursor={offset:cursor,identity:identity(info)};
          if(cursor.identity!==identity(info)||cursor.offset>info.size)cursor={offset:0,identity:identity(info)};
          offset=cursor.offset;
          if(offset===info.size){offsets.set(file.name,cursor);continue;}
          buffer=Buffer.alloc(Math.min(65536,info.size-offset));const r=await f.read(buffer,0,buffer.length,offset);buffer=buffer.subarray(0,r.bytesRead);
        }finally{await f.close()}
        const end=buffer.lastIndexOf(10);
        if(end<0){if(buffer.length===65536)offsets.set(file.name,{...cursor,offset:offset+buffer.length,discarding:true});continue}
        const start=cursor.discarding?buffer.indexOf(10)+1:0;
        for(const line of buffer.subarray(start,end).toString('utf8').split('\n')){
          let wrapper;try{wrapper=JSON.parse(line)}catch{continue}
          const ev=wrapper.event;if(ev?.type!=='user/message')continue;
          const data=ev.data?.message||ev.data||{},source=data.source?.kind||data.source;
          if(source!=='user')continue;
          const text=textOf(data.content),sid=file.name.slice(0,-6),h=await headerFor(sid);
          if(h?.origin==='subagent')continue;
          const messageId=String(data.id||ev.id||wrapper.ts||'');
          await observe({request_id:stableId(sid+':'+messageId+':'+text),session:sid,message_id:messageId,
            text,role:'user',source_kind:'user',scope:wrapper.scope||(h?.cwd?scopeKey(h.cwd):'global'),scope_known:Boolean(wrapper.scope||h?.cwd)});
        }
        offsets.set(file.name,{offset:offset+end+1,identity:identity(info)});
      }
      await mkdir(join(root,'shadow'),{recursive:true});
      const temp=statePath+'.tmp';await writeFile(temp,JSON.stringify(Object.fromEntries(offsets)),'utf8');await rename(temp,statePath);
      await pump();
    }catch(e){console.error('[auto-memory]',e.message)}finally{polling=false}
  }
  async function start(){
    try{for(const [key,value] of Object.entries(JSON.parse(await readFile(statePath,'utf8'))))offsets.set(key,typeof value==='number'?value:value||0)}catch{
      // First activation starts at the current tail; never retroactively ingest old chats.
      for(const file of await files())offsets.set(file.name,{offset:file.info.size,identity:identity(file.info)});
    }
    const timer=setInterval(()=>poll(),2000);timer.unref();
  }
  return {observe,start,pump};
}
