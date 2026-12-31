import {resolvePersona} from './persona-store.mjs';

export const CONTEXT_NAME='self-memory-model-family-persona';
export function installPersonaRuntime(ctx,{onApplied=()=>{},onError=()=>{}}={}){
  const accepted=new WeakMap();
  function text(context){
    try{
      const agent=context?.agent;
      const model=agent&&accepted.has(agent)?accepted.get(agent):agent?.options?.model;
      return resolvePersona({model}).text;
    }catch(e){onError(e);return ''}
  }
  ctx.inject(['systemPrompt'],child=>{
    child.systemPrompt.context({name:CONTEXT_NAME,order:910,required:true,interpolate:false,text});
  });
  // Runs outside model-selection's waterfall so the returned assembly's selected
  // model, not provider or stale previous request header, owns the personality.
  ctx.on('system-prompt/assemble',async (_assembly,context,next)=>{
    const assembly=await next();
    try{
      if(context?.agent)accepted.set(context.agent,assembly.variables?.model||context.agent.options?.model);
      const result=resolvePersona({model:assembly.variables?.model||context?.agent?.options?.model});
      const item={name:CONTEXT_NAME,text:result.text,interpolate:false};
      onApplied({...result,model:assembly.variables?.model,session:context?.agent?.session?.header?.id});
      return {...assembly,contexts:[...(assembly.contexts||[]).filter(x=>x.name!==CONTEXT_NAME),item]};
    }catch(e){onError(e);return assembly}
  },{prepend:true});
}
