"""Conservative local extraction of explicit user statements; no LLM/API keys."""
import json,re,sys
from extract_rules import make_ops,DOUBT
from memory_store import scope_key,metadata

SECRET=re.compile(r'(?:api[_-]?key|access[_-]?token|密码|密钥|secret)\s*(?:[:=：]|是|为)\s*\S+',re.I)
LONG=re.compile(r'以后|每次|始终|长期|一直|永远|所有项目|全局')
DECISION=re.compile(r'决定|确定|定了|最终|就按|选定|拍板|敲定')
UNCERTAIN=re.compile(r'可能|大概|听说|待核实|不是|并非|不一定|未必|如果|假如|除非|改为|改成|不再|更正|纠正')

def classify(request):
    text=str(request.get('text') or '').strip()
    if request.get('role')!='user' or request.get('source_kind')!='user':return {'items':[],'skipped':'not-user-evidence'}
    if not text or len(text)>800:return {'items':[],'skipped':'empty-or-long'}
    if SECRET.search(text):return {'items':[],'skipped':'credential-like-content'}
    text=re.sub(r'```[\s\S]*?```','',text).split('```')[0]
    if re.search(r'(?m)^\s*(?:以下|下面).*(?:文件|文档|示例|引用)|(?m:^\s*(?:文件内容|文档内容|AGENTS\.md|SKILL\.md))',text):return {'items':[],'skipped':'document-or-example'}
    if any(x in text[:400] for x in ['<self-memory-','Current runtime context.','<available-skills>','<openviking-context','This is an automatically generated checkpoint']):return {'items':[],'skipped':'injected-context'}
    scope=scope_key(request.get('scope'))
    known=bool(request.get('scope_known',request.get('scope')))
    source=f"session:{str(request.get('session') or 'manual')[:100]}#message:{str(request.get('message_id') or request.get('request_id') or '')[:100]}"
    items=[]
    for sentence in re.split(r'[\n。！？!?；;]',text):
        sentence=sentence.strip()
        if not re.match(r'^(?:我|以后|每次|始终|长期|一直|永远|所有项目|全局|记住|请记住|请记下|记录下来|决定|确定)',sentence):continue
        if not sentence or len(sentence)>300 or sentence.startswith(('>','```','用户说','他说','她说','助手说','示例','比如','引用')):continue
        # Quotes and conditionals may be useful to review, never auto-confirmed.
        quoted=bool(re.search(r'["“”‘’`]',sentence))
        if DOUBT.search(sentence):continue
        explicit=bool(LONG.search(sentence) or DECISION.search(sentence) or re.search(r'我(?:更)?(?:喜欢|偏好|讨厌|反感|不喜欢)|记住|记下|记录下来',sentence))
        if not explicit:continue
        for op in make_ops(sentence,source=source):
            if len(items)>=3:break
            is_preference=op['kind']=='preferences' and bool(LONG.search(sentence) or re.search(r'我(?:更)?(?:喜欢|偏好|讨厌|反感|不喜欢)',sentence))
            item_scope='global' if is_preference and request.get('allow_global',True) and not re.search(r'这个项目|本项目|这里|当前项目',sentence) else scope
            confirmed=bool(DECISION.search(sentence) or re.search(r'记住|记下|记录下来',sentence))
            ready=len(sentence)<=160 and not quoted and not UNCERTAIN.search(sentence) and (is_preference or (confirmed and known))
            op.update(summary=sentence[:160],body=sentence,memory_layer='core' if is_preference else 'project',
                      scope=item_scope,scope_known=int(item_scope=='global' and is_preference or known),source_ref=source)
            op.update(metadata(op,op['kind']))
            op.pop('op',None)
            items.append({'payload':op,'quote':sentence,'ready':bool(ready),
                          'reason':'明确用户表述' if ready else '转述、条件、修改或项目来源待核实'})
    return {'items':items,'skipped':None if items else 'no-explicit-lasting-fact'}

if __name__=='__main__':
    print(json.dumps(classify(json.load(sys.stdin)),ensure_ascii=False))
