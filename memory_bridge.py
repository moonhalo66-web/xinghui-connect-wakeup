# -*- coding: utf-8 -*-
"""Compatibility facade and explicit local CLI for the shared memory service."""
import argparse
import json
import sys
import uuid
from shared_memory import bridge, SECRET


def contains_sensitive(text):return bool(SECRET.search(text))


def search_memory(query,limit=3,scope='global'):
    try:
        hits=bridge.request('/search',dict(query=query,k=min(limit,3),scope=scope),timeout=1).get('hits',[])
        return '\n'.join(f"- {h['title']}: {h['snippet']}" for h in hits)
    except Exception:return ''


def save_memory(title,summary,body,kind='events',importance=3,source_ref='local:memory_bridge',tags=None,scope='project:qq/private_local'):
    if any(contains_sensitive(x) for x in (title,summary,body)):return False
    payload=dict(op_id=str(uuid.uuid4()),kind=kind,title=title[:40],summary=summary[:160],body=body,
        importance=importance,source_ref=source_ref,tags=tags or [],scope=scope,scope_known=True)
    try:return bridge.request('/remember',payload,timeout=5).get('ingested') is True
    except Exception:return False


def analyze_and_auto_remember(source,user_id,sender_name,message,is_owner):
    if not is_owner or contains_sensitive(message):return None
    payload=dict(text=message,role='user',source_kind='user',session=source,message_id=str(uuid.uuid4()),
        scope='project:'+source,scope_known=True,allow_global=False)
    try:return bridge.request('/observe',payload,timeout=1)
    except Exception:return None


if __name__=='__main__':
    if sys.platform=='win32':sys.stdout.reconfigure(encoding='utf-8')
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='command',required=True)
    status=sub.add_parser('status');status.add_argument('op_id')
    remember=sub.add_parser('remember');remember.add_argument('text');remember.add_argument('--scope',required=True)
    remember.add_argument('--op-id');remember.add_argument('--source',default='local:memory_bridge')
    args=parser.parse_args()
    if args.command=='status':
        print(json.dumps(bridge.request('/operations?id='+args.op_id,timeout=2),ensure_ascii=False))
    else:
        if SECRET.search(args.text):parser.error('credential-like-content')
        payload=dict(op_id=args.op_id or str(uuid.uuid4()),kind='entities',title=args.text[:40],summary=args.text[:160],body=args.text,
            importance=5,scope=args.scope,scope_known=True,memory_layer='project',source_ref=args.source,
            tags=['explicit-command']+(['shared:public'] if args.scope=='global' else []))
        print(json.dumps(bridge.request('/remember',payload,timeout=30),ensure_ascii=False))
