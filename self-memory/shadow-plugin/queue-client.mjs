import {spawn} from 'node:child_process';
import {fileURLToPath} from 'node:url';
export function appendInbox(path,records){
  return new Promise((resolve,reject)=>{
    const p=spawn(process.env.SELF_MEMORY_PYTHON||"python",
      [fileURLToPath(new URL('../queue_io.py',import.meta.url)),'append','--path',path],
      {windowsHide:true,env:{...process.env,PYTHONUTF8:'1',PYTHONIOENCODING:'utf-8'}});
    let error='';const timer=setTimeout(()=>p.kill(),10000);
    p.stdout.resume();p.stderr.setEncoding('utf8');p.stderr.on('data',d=>error+=d);
    p.on('error',e=>{clearTimeout(timer);reject(e)});
    p.on('close',code=>{clearTimeout(timer);code===0?resolve(records.length):reject(new Error(error.slice(0,300)||'inbox-lock-timeout'))});
    p.stdin.on('error',()=>{});p.stdin.end(JSON.stringify(records));
  });
}
