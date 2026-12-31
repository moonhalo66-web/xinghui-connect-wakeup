"""Read-only quality inventory. Reports candidates; never merges or edits facts."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import sqlite3


def audit(path):
    c=sqlite3.connect(f'{Path(path).resolve().as_uri()}?mode=ro',uri=True);c.row_factory=sqlite3.Row
    try:
        rows=c.execute('SELECT id,title,summary,kind,scope,scope_known,source_ref,revision,status FROM docs').fetchall()
        titles=defaultdict(list)
        for r in rows:titles[re.sub(r'[\W_]+','',r['title'] or '').casefold()].append(r['id'])
        missing=c.execute('SELECT COUNT(*) FROM chunks c LEFT JOIN vectors v ON v.chunk_rowid=c.rowid WHERE v.chunk_rowid IS NULL').fetchone()[0]
        return {'version':1,'docs':len(rows),'vectors_missing':missing,
            'duplicate_title_candidates':[v for k,v in titles.items() if k and len(v)>1],
            'unknown_scopes':[r['id'] for r in rows if not r['scope_known']],
            'missing_source_refs':[r['id'] for r in rows if not r['source_ref']],
            'state_claims_to_review':[dict(r) for r in rows if r['kind']!='events' and re.search(r'并行运行|尚未实现|不会自启|需要手动启动',r['summary'] or '')]}
    finally:c.close()


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--db',required=True);p.add_argument('--out')
    a=p.parse_args();text=json.dumps(audit(a.db),ensure_ascii=False,indent=2)
    if a.out:Path(a.out).write_text(text,encoding='utf-8')
    else:print(text)
