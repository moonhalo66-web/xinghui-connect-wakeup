"""Review publishable files without printing possible credentials or personal identifiers."""
from __future__ import annotations

import argparse
import re
import zipfile
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = re.compile(r"(^|/)(?:\.env(?!\.example$)|active_brain\.json$|persona\.txt$|dsh_brain_prompt\.md$|"
                     r"(?:\.git|\.venv|venv|__pycache__|data|logs|shadow|personas|backups|export|avatars|source|runtime)/|"
                     r"shadow-plugin/config\.json$)|\.(?:db(?:-wal|-shm)?|sqlite3?|jsonl|log|pem|key|zip|pyc|pfx)$", re.I)
RULES = [
    ("provider key", re.compile(r"\b(?:sk-|gh[pousr]_|github_pat_|AIza)[A-Za-z0-9_-]{18,}")),
    ("private key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("personal path", re.compile(r"(?:[A-Z]:[\\/]+Users[\\/]+(?!YourUser|Public|Default)\w+|[A-Z]:[\\/]+(?:Gemini|Codex|self-memory)[\\/]+[\w.-]+)", re.I)),
    ("secret assignment", re.compile(r"""(?i)\b(?:cookie|sessdata|api_key|access_token|password|token)["']?\s*[:=]\s*["'][^"'\r\n]{16,}["']""")),
    ("embedded location", re.compile(r"""(?ix)
        (?:\b(?:[a-z0-9]+_)*(?:latitude|longitude|lat|lon)\b\s*[:=]\s*["']?-?\d{1,3}\.\d+)
        |(?:\b(?:latitude|longitude)=-?\d+)
        |(?:[\u4e00-\u9fff]{2,}校区)
        |(?:\b1010\d{5}\b)
        """)),
    ("nickname identity rule", re.compile(r"""(?i)["'][a-z0-9_-]{3,}["']\s+in\s+\(?target_name\b""")),
    ("embedded account", re.compile(r"""(?i)(?:\b(?:group|private|qq|uid|uin|user_id|group_id|owner_qq|bot_qq)[_"' :=]+)(\d{7,13})\b""")),
    ("account identifier", re.compile(r"(?<![\w.])(?:[1-9]\d{7,11})(?![\d.])", re.ASCII)),
]
# Legacy example IDs and common duration/color constants.
EXAMPLE = re.compile(r"^(?:[12]0{7}[0-9]|10000000001|[1-9]0{7,}|86400000|16777215|999999999)$")


def candidates():
    if (ROOT / ".git").exists():
        raw = subprocess.check_output(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT)
        return [ROOT / p.decode() for p in raw.split(b"\0") if p]
    # A zip may be checked after local configuration. Ignore generated local state.
    skip = {".venv", "venv", "node_modules", "__pycache__", ".git", "logs", "data", "shadow",
            "backups", "export", "runtime", "personas", "source", "avatars", "scratch"}
    return [p for p in ROOT.rglob("*") if p.is_file() and not set(p.relative_to(ROOT).parts) & skip
            and p.name not in {".env", "active_brain.json", "persona.txt", "config.json", "selfmem.db",
                               "selfmem.db-shm", "selfmem.db-wal", "dsh_brain_prompt.md"}]


def inspect(line):
    for label, pattern in RULES:
        for match in pattern.finditer(line):
            if label == "embedded account" and EXAMPLE.fullmatch(match[1]):
                continue
            if label == "account identifier" and EXAMPLE.fullmatch(match[0]):
                continue
            yield label
            break


def scan(name, data):
    if PRIVATE.search(name):
        return [(name, 0, "local/runtime file")]
    try:
        lines = data.decode("utf-8-sig").splitlines()
    except UnicodeError:
        return [(name, 0, "manual file review required")]
    return [(name, i, label) for i, line in enumerate(lines, 1) for label in inspect(line)]


def scan_archive(path):
    """Audit the actual distribution, including files excluded by Git. Never extract it."""
    hits, files, seen = [], [], set()
    with zipfile.ZipFile(path) as archive:
        for item in archive.infolist():
            name = item.filename.replace("\\", "/")
            if (name.startswith("/") or ".." in name.split("/") or name.casefold() in seen
                    or (item.external_attr >> 16) & 0o170000 == 0o120000):
                hits.append((name, 0, "unsafe or duplicate archive path"))
                continue
            seen.add(name.casefold())
            if item.is_dir():
                if PRIVATE.search(name):
                    hits.append((name, 0, "local/runtime folder"))
                continue
            files.append(name)
            hits.extend(scan(name, archive.read(item)))
    if not files:
        hits.append(("(archive)", 0, "no source files"))
    return files, hits


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="check all entries in a release ZIP")
    args = parser.parse_args()
    if args.archive:
        files, hits = scan_archive(args.archive)
    else:
        files, hits = candidates(), []
        for path in files:
            name = path.relative_to(ROOT).as_posix()
            if path.is_symlink() or not path.is_file():
                hits.append((name, 0, "missing file or link"))
                continue
            hits.extend(scan(name, path.read_bytes()))
    for name, number, label in hits:
        print(f"{name}:{number} [{label}]")
    print(f"Checked {len(files)} paths. {len(hits)} flags. Current files only, no Git history scan.")
    return int(bool(hits))


if __name__ == "__main__":
    sys.exit(main())
