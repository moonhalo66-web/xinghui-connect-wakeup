#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""遗忘曲线执行器：按 Ebbinghaus 保留率，把「该忘了」的记忆归档。

和 decay.py 的分工：
  decay.py  纯函数，只算不退；可单测、可复算。
  forget.py 唯一会改数据的地方——而且只改 status，绝不物理删除。

保守设计（这是记忆库，宁可少忘不可错忘）：
  * 默认 dry-run：不带 --apply 只打印，不动一行数据；
  * core 层默认豁免（见 decay.DEFAULTS['protect_layers']）；
  * --min-age-days 保护期（默认 7 天），刚写入的记忆绝不参与归档；
  * --limit 单次上限（默认 200），避免一条坏配置一次清空半年记忆；
  * 归档可逆：--restore 把某条改回 active。

用法：
    python forget.py                      # 看看谁该忘（不动数据）
    python forget.py --apply              # 真的归档
    python forget.py --apply --limit 50   # 分批归档
    python forget.py --restore <id>       # 恢复某条
    python forget.py --json               # 机器可读
"""
import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import decay

ROOT = Path(__file__).resolve().parent
DEFAULT_DB = ROOT / 'selfmem.db'
CONFIG_PATH = ROOT / 'shadow-plugin' / 'config.json'


def load_decay_config(path=CONFIG_PATH):
    """读 shadow-plugin/config.json 的 decay 段，与 JS 侧共用同一份配置。"""
    try:
        raw = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return decay.from_config({})
    return decay.from_config(raw.get('decay') or {})


def load_legacy_grace(path=CONFIG_PATH, default=180.0):
    """legacy_grace_days 是 forget 的策略、不是曲线参数，所以单独读。

    decay.from_config 有白名单，会把它过滤掉，不能混在一起取。
    """
    try:
        raw = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default
    value = (raw.get('decay') or {}).get('legacy_grace_days', default)
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _is_legacy_untouched(verdict, grace_days):
    """从未被回忆过、且还没过宽限期的记忆，先不动。

    access_count 从 2026-11-23 才开始记录，此前的存量记忆一律是 0——
    这**不代表**它们没被用过，只代表当时还没有这个信号。
    给一段宽限期，让真实的回忆数据先积累起来，否则自动运行第一天
    就会把整批其实还在用的老记忆归档掉。
    """
    if grace_days is None or grace_days <= 0:
        return False
    doc = verdict['doc']
    if (doc.get('access_count') or 0) > 0:
        return False
    return verdict['age_days'] < grace_days


def evaluate(con, cfg, scope=None, now=None):
    """给每条 active 记忆算保留率，按「最该忘」到「最该留」排序。"""
    now_ts = now if now is not None else datetime.now(timezone.utc).timestamp()
    sql = ("SELECT id,kind,title,importance,memory_layer,scope,created_at,access_count,last_access_at "
           "FROM docs WHERE status='active'")
    args = []
    if scope:
        sql += " AND scope=?"
        args.append(scope)
    verdicts = []
    for row in con.execute(sql, args).fetchall():
        doc = dict(row)
        age = decay.age_days(doc.get('created_at'), doc.get('last_access_at'), now=now_ts)
        forget, retention, reason = decay.should_forget(doc, now=now_ts, cfg=cfg)
        verdicts.append({
            'doc': doc, 'age_days': round(age, 1),
            'retention': round(retention, 4),
            'forget': forget, 'reason': reason,
        })
    verdicts.sort(key=lambda v: v['retention'])
    return verdicts


def main():
    ap = argparse.ArgumentParser(description='按遗忘曲线归档记忆（默认 dry-run）')
    ap.add_argument('--db', default=str(DEFAULT_DB))
    ap.add_argument('--config', default=str(CONFIG_PATH))
    ap.add_argument('--apply', action='store_true', help='真正归档；不加则只预览')
    ap.add_argument('--restore', metavar='ID', default=None, help='把某条记忆改回 active')
    ap.add_argument('--scope', default=None, help='只处理某个 scope')
    ap.add_argument('--limit', type=int, default=200, help='单次最多归档多少条（默认 200）')
    ap.add_argument('--min-age-days', type=float, default=7.0, help='保护期，默认 7 天内不动')
    ap.add_argument('--legacy-grace-days', type=float, default=None,
                    help='从未被回忆过的记忆额外宽限期（默认读 config，180 天）')
    ap.add_argument('--at', default=None, metavar='YYYY-MM-DD',
                    help='把「现在」拨到指定日期做回测，不推荐用于生产')
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args()

    if args.json and hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    # 无条件兜底：Windows 中文控制台默认 GBK，遇到 U+2713 之类的符号会抛
    # UnicodeEncodeError 并让整个脚本以非 0 退出——即便数据早就提交了。
    if hasattr(sys.stdout, 'reconfigure'):
        try:
            sys.stdout.reconfigure(errors='replace')
        except (ValueError, OSError):
            pass

    now_ts = None
    if args.at:
        now_ts = decay.parse_time(args.at)
        if now_ts is None:
            print(f'无法解析 --at：{args.at}')
            return 2

    cfg = load_decay_config(args.config)
    con = sqlite3.connect(args.db, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA foreign_keys=ON')

    try:
        if args.restore:
            row = con.execute('SELECT id,title,status FROM docs WHERE id=?', (args.restore,)).fetchone()
            if row is None:
                print(f'没有这条记忆：{args.restore}')
                return 1
            if row['status'] == 'active':
                print(f'已经是 active：{row["title"]}')
                return 0
            con.execute("UPDATE docs SET status='active' WHERE id=?", (args.restore,))
            con.commit()
            print(f'OK 已恢复：{row["title"]}')
            return 0

        grace = args.legacy_grace_days
        if grace is None:
            grace = load_legacy_grace(args.config)

        verdicts = evaluate(con, cfg, scope=args.scope, now=now_ts)
        grace_skipped = sum(1 for v in verdicts if v['forget'] and _is_legacy_untouched(v, grace))
        eligible = [
            v for v in verdicts
            if v['forget'] and v['age_days'] >= args.min_age_days
            and not _is_legacy_untouched(v, grace)
        ]
        protected = sum(1 for v in verdicts if not v['forget'] and str(v['reason']).startswith('protected-layer'))
        targets = eligible[: max(1, args.limit)]

        # --apply 决定「写不写」，--json 只决定「怎么输出」，两者正交。
        # 之前 --json 分支抢在归档之前 return，导致 --apply --json 静默不写库。
        archived = 0
        if args.apply and targets:
            con.execute('BEGIN IMMEDIATE')
            for v in targets:
                archived += con.execute(
                    "UPDATE docs SET status='archived' WHERE id=? AND status='active'", (v['doc']['id'],)
                ).rowcount
            con.commit()

        if args.json:
            print(json.dumps({
                'scanned': len(verdicts),
                'forgettable': len(eligible),
                'protected_by_layer': protected,
                'selected': len(targets),
                'archived': archived,
                'threshold': cfg['forget_threshold'],
                'min_age_days': args.min_age_days,
                'legacy_grace_days': grace,
                'grace_skipped': grace_skipped,
                'applied': bool(args.apply),
                'items': [{
                    'id': v['doc']['id'], 'title': v['doc']['title'],
                    'kind': v['doc']['kind'], 'layer': v['doc']['memory_layer'],
                    'age_days': v['age_days'], 'access_count': v['doc']['access_count'] or 0,
                    'retention': v['retention'],
                } for v in targets],
            }, ensure_ascii=False, indent=2))
            return 0

        print(f'\n扫描 {len(verdicts)} 条 active 记忆｜遗忘阈值 R<{cfg["forget_threshold"]}'
              f'｜保护期 {args.min_age_days:g} 天｜core 层豁免 {protected} 条'
              f'｜从未回忆宽限 {grace:g} 天（暂缓 {grace_skipped} 条）')
        print(f'符合遗忘条件 {len(eligible)} 条，本次处理 {len(targets)} 条\n')

        if not targets:
            print('没有需要归档的记忆。\n')
            return 0

        print(f'{"保留率":>7}  {"年龄":>6}  {"回忆":>4}  {"层":<9}  标题')
        print('-' * 78)
        for v in targets:
            d = v['doc']
            print(f'{v["retention"]:>7.3f}  {v["age_days"]:>5.0f}d  {d["access_count"] or 0:>4}  '
                  f'{d["memory_layer"]:<9}  {str(d["title"])[:34]}')

        if not args.apply:
            print('\n（预览模式，未改动任何数据。加 --apply 才会真正归档。）')
            return 0

        print(f'\nOK 已归档 {archived} 条（status=archived，可随时 --restore 恢复）')
        if len(eligible) > len(targets):
            print(f'  还有 {len(eligible) - len(targets)} 条待处理，再跑一次或调大 --limit。')
        return 0
    finally:
        con.close()


if __name__ == '__main__':
    sys.exit(main())
