import {resolvePersona} from './persona-store.mjs';
// OpenCode passes the actual selected Model on every request, across providers.
export default async function SelfMemoryPersona(){
  return {'experimental.chat.system.transform':async(input,output)=>{
    const model=input.model?.id||input.model?.api?.id;
    const result=resolvePersona({model});
    output.system=output.system.filter(x=>!String(x).startsWith('<self-memory-ai-persona '));
    if(result.text)output.system.push(result.text);
  }};
}
