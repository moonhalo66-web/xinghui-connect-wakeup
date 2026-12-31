"""Shared JSONL publication/rotation locks. Kernel locks die with their owner."""
import argparse
from contextlib import AbstractContextManager
import json
import os
from pathlib import Path
import sys
import time


class FileLock(AbstractContextManager):
    def __init__(self, path, timeout=5):
        self.path, self.timeout, self.file = Path(path), timeout, None
    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = self.path.open('a+b')
        self.file.seek(0, 2)
        if self.file.tell() == 0:
            self.file.write(b'\0'); self.file.flush()
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                self.file.seek(0)
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except (OSError, BlockingIOError):
                if time.monotonic() >= deadline:
                    self.file.close(); self.file = None
                    raise TimeoutError(f'Lock is busy: {self.path.name}')
                time.sleep(.02)
    def __exit__(self, *_):
        if self.file:
            try:
                self.file.seek(0)
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.file.fileno(), fcntl.LOCK_UN)
            finally:
                self.file.close(); self.file = None


def append_records(path, records):
    path = Path(path)
    lines = ''.join(json.dumps(r, ensure_ascii=False, separators=(',', ':'))+'\n' for r in records)
    with FileLock(path.parent/'.queue.lock'):
        with path.open('a', encoding='utf-8', newline='\n') as f:
            f.write(lines); f.flush(); os.fsync(f.fileno())


if __name__ == '__main__':
    p=argparse.ArgumentParser();p.add_argument('action',choices=['append']);p.add_argument('--path',required=True)
    args=p.parse_args(); records=json.load(sys.stdin)
    if not isinstance(records,list):raise ValueError('Expected records array')
    append_records(args.path,records)
    print(json.dumps({'appended':len(records)}))
