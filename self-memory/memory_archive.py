"""Portable complete SQLite archive, with manifest and non-overwriting restore.

SQLite is the operational source; Markdown export is a readable projection.
Includes revisions, candidates, receipts, vectors and change delivery cursors.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import uuid


def inspect(path):
    con=sqlite3.connect(f'{Path(path).resolve().as_uri()}?mode=ro',uri=True)
    try:
        if con.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('archive-integrity-failed')
        if con.execute('PRAGMA foreign_key_check').fetchall():raise ValueError('archive-foreign-keys-failed')
        names=[r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        return {name:con.execute('SELECT COUNT(*) FROM "'+name.replace('"','""')+'"').fetchone()[0] for name in names}
    finally:con.close()


def copy_database(source,target):
    src=sqlite3.connect(f'{Path(source).resolve().as_uri()}?mode=ro',uri=True,timeout=30)
    dst=sqlite3.connect(target)
    try:src.backup(dst)
    finally:dst.close();src.close()
    con=sqlite3.connect(target)
    try:con.execute('PRAGMA journal_mode=DELETE')
    finally:con.close()


def export_archive(source,target):
    target=Path(target)
    if target.exists() or Path(str(target)+'.json').exists():raise ValueError('archive-target-already-exists')
    temp=target.with_name(target.name+'.'+uuid.uuid4().hex+'.partial')
    try:
        copy_database(source,temp)
        counts=inspect(temp)
        manifest={'format':'self-memory-sqlite','version':1,'tables':counts,
                  'sha256':hashlib.sha256(temp.read_bytes()).hexdigest()}
        # Exclusive publish avoids replacing an existing user archive.
        os.link(temp,target)
        with open(str(target)+'.json','x',encoding='utf-8') as f:json.dump(manifest,f,ensure_ascii=False,indent=2)
        return manifest
    finally:
        if temp.exists():temp.unlink()


def restore_archive(archive,target):
    archive=Path(archive);target=Path(target)
    manifest=json.loads(Path(str(archive)+'.json').read_text(encoding='utf-8'))
    if manifest.get('format')!='self-memory-sqlite' or manifest.get('version')!=1:raise ValueError('unsupported-archive')
    if hashlib.sha256(archive.read_bytes()).hexdigest()!=manifest['sha256']:raise ValueError('archive-hash-mismatch')
    if inspect(archive)!=manifest['tables']:raise ValueError('archive-count-mismatch')
    if target.exists() or Path(str(target)+'-wal').exists() or Path(str(target)+'-shm').exists():raise ValueError('restore-target-must-be-new')
    temp=target.with_name(target.name+'.'+uuid.uuid4().hex+'.partial')
    try:
        copy_database(archive,temp)
        if inspect(temp)!=manifest['tables']:raise ValueError('restored-count-mismatch')
        os.link(temp,target)
    finally:
        if temp.exists():temp.unlink()
    return manifest


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['export','restore']);p.add_argument('source');p.add_argument('target')
    args=p.parse_args()
    print(json.dumps((export_archive if args.action=='export' else restore_archive)(args.source,args.target),ensure_ascii=False,indent=2))
