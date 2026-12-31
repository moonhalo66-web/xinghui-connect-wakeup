export function scopeKey(value) {
  let s=String(value || 'global').trim().replace(/\\/g,'/').replace(/\/+$/,'');
  if(!s||s==='global')return 'global';
  if(s.startsWith('agent:')){
    if(s.length>240||/[\x00-\x1f]/.test(s))throw new Error('invalid-agent-scope');
    return s.toLowerCase();
  }
  if(s.startsWith('project:'))s=s.slice(8);
  if(!s||s.length>240||/[\x00-\x1f]/.test(s))throw new Error('invalid-project-scope');
  if(/^[A-Za-z]:\//.test(s))s=s.toLowerCase();
  return 'project:'+s;
}
export function normalizeMetadata(value, kind='events') {
  const layer=value.memory_layer|| (kind==='preferences'?'core':'project');
  if(!['core','project','temporary'].includes(layer))throw new Error('invalid-memory-layer');
  let expiry=value.expires_at||null;
  if(layer==='temporary'&&!expiry)expiry=new Date(Date.now()+7*86400000).toISOString();
  if(layer!=='temporary'&&expiry)throw new Error('only-temporary-memories-expire');
  if(expiry){if(!/(Z|[+-]\d\d:\d\d)$/.test(expiry)||!Number.isFinite(Date.parse(expiry)))throw new Error('invalid-expiry');expiry=new Date(expiry).toISOString().replace('.000Z','Z');}
  const status=value.status||'active';
  if(!['active','archived'].includes(status))throw new Error('unconfirmed-memory-requires-candidate');
  return {memory_layer:layer,scope:scopeKey(value.scope),scope_known:value.scope_known===undefined?Number(Boolean(value.scope)):Number(Boolean(value.scope_known)),status,expires_at:expiry,source_ref:String(value.source_ref||'').slice(0,500)};
}
export function visibility(options={}, alias='d') {
  const sql=[],args=[];
  sql.push(`${alias}.status=?`);args.push(options.status==='archived'?'archived':'active');
  if(!options.include_expired){sql.push(`(${alias}.expires_at IS NULL OR ${alias}.expires_at>?)`);args.push(new Date().toISOString().replace('.000Z','Z'));}
  if(options.scope!=='*'){
    const scope=scopeKey(options.scope);
    sql.push(scope!=='global'&&options.include_global!==false?`(${alias}.scope=? OR ${alias}.scope='global')`:`${alias}.scope=?`);args.push(scope);
  }
  if(options.public_only)sql.push(`(${alias}.scope<>'global' OR instr(COALESCE(${alias}.tags,''),'shared:public')>0)`);
  if(options.kind){sql.push(`${alias}.kind=?`);args.push(options.kind);}
  if(options.memory_layer){sql.push(`${alias}.memory_layer=?`);args.push(options.memory_layer);}
  if(options.include_unknown===false)sql.push(`${alias}.scope_known=1`);
  return {sql:sql.join(' AND '),args};
}
