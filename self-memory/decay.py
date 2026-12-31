"""时间衰减（recency decay）与遗忘曲线（Ebbinghaus forgetting curve）。

两条曲线刻意分开，因为它们回答两个不同的问题：

* ``age_weight``  —— 排序用。温和、有地板，只负责「同样相关时，新近的优先」；
* ``retention``   —— 遗忘用。Ebbinghaus 指数曲线，可以衰减到很低，负责
                    「这条记忆还值得留在活跃集合里吗」。

两者都只看年龄和记忆强度，不看查询，因此是纯函数、可单测、可复算。

记忆强度 ``strength_days`` 由两件事决定：
  - importance（1..5）：重要的记得久；
  - access_count（被回忆过的次数）：用得越多记得越久（间隔重复）。

这与 search-core.mjs 的实现必须保持逐位一致——README 要求 Python 与 JS
两条链路可 A/B 对比，公式漂移会让对比失去意义。
"""
import math
from datetime import datetime, timezone

# 默认参数集中在这里，config.json / 环境变量只做覆盖，不改变公式形状。
DEFAULTS = dict(
    half_life_days=14.0,        # 基础半衰期：14 天衰减一半
    age_floor=0.55,             # 衰减地板：旧记忆最低仍保留 55% 权重
    importance_span=2.0,        # importance 每差 2 级，半衰期差 2 倍
    base_strength_days=30.0,    # 遗忘曲线基础强度（天）
    strength_recall_gain=1.0,   # 每翻倍一次回忆，强度增加的比例
    forget_threshold=0.15,      # retention 低于此值才考虑归档
    protect_layers=('core',),   # 这些层永不自动归档
)

SECONDS_PER_DAY = 86400.0


def clamp(value, low, high):
    return low if value < low else high if value > high else value


def parse_time(value):
    """解析 created_at（YYYY-MM-DD）或 ISO8601 时间戳，返回 UTC 秒；失败返回 None。

    created_at 是纯日期，按当天 UTC 00:00 解释——与 search-core.mjs 的
    ``Date.parse(created + "T00:00:00Z")`` 保持一致。
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) == 10 and text[4] == '-' and text[7] == '-':
        text = text + 'T00:00:00+00:00'
    else:
        text = text.replace('Z', '+00:00')
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def age_days(created_at, last_access_at=None, now=None):
    """记忆年龄（天）：取「创建」与「最近回忆」中较晚的那个起点。

    被回忆过的记忆重新变「年轻」，这是间隔重复的核心。
    没有任何可用时间时返回 0.0（视为最新），而不是一个巨大的年龄——
    否则一次脏数据就会把记忆直接判死。
    """
    now_ts = now if now is not None else datetime.now(timezone.utc).timestamp()
    created_ts = parse_time(created_at)
    access_ts = parse_time(last_access_at)
    start = max([t for t in (created_ts, access_ts) if t is not None], default=None)
    if start is None:
        return 0.0
    return max(0.0, (now_ts - start) / SECONDS_PER_DAY)


def half_life(importance, half_life_days=None, importance_span=None):
    """按重要度伸缩的半衰期：importance 5 比 3 记得久一倍（span=2 时）。"""
    base = DEFAULTS['half_life_days'] if half_life_days is None else float(half_life_days)
    span = DEFAULTS['importance_span'] if importance_span is None else float(importance_span)
    level = clamp(float(importance if importance is not None else 3), 1.0, 5.0)
    return base * (2.0 ** ((level - 3.0) / span))


def age_weight(age, hl, floor=None):
    """排序用衰减权重：floor + (1-floor) * 0.5^(age/half_life)。

    有地板是关键设计：没有地板时，一条极其相关但半年前的记忆会被
    刚写入的弱相关记忆挤掉；有了地板，衰减只做「同等相关时的新近优先」。
    """
    f = DEFAULTS['age_floor'] if floor is None else float(floor)
    f = clamp(f, 0.0, 1.0)
    if hl is None or hl <= 0:
        return 1.0
    return f + (1.0 - f) * (0.5 ** (max(0.0, age) / float(hl)))


def strength_days(importance, access_count, base=None, importance_span=None, recall_gain=None):
    """遗忘曲线的记忆强度 S（天）：重要性和回忆次数都会拉长它。"""
    b = DEFAULTS['base_strength_days'] if base is None else float(base)
    span = DEFAULTS['importance_span'] if importance_span is None else float(importance_span)
    gain = DEFAULTS['strength_recall_gain'] if recall_gain is None else float(recall_gain)
    level = clamp(float(importance if importance is not None else 3), 1.0, 5.0)
    recalls = max(0, int(access_count or 0))
    imp_mult = 2.0 ** ((level - 3.0) / span)
    recall_mult = 1.0 + gain * math.log2(1.0 + recalls)
    return max(1e-6, b * imp_mult * recall_mult)


def retention(age, strength):
    """Ebbinghaus 保留率 R = exp(-t/S)，值域 (0, 1]，越接近 0 越快被遗忘。"""
    s = float(strength)
    if s <= 0:
        return 0.0
    return math.exp(-max(0.0, age) / s)


def from_config(cfg=None):
    """把 config.json 的 decay/forget 段合并进默认参数，未知键忽略。"""
    merged = dict(DEFAULTS)
    if not cfg:
        return merged
    for key, value in cfg.items():
        if key in merged and value is not None:
            if key == 'protect_layers':
                merged[key] = tuple(value) if isinstance(value, (list, tuple)) else merged[key]
            else:
                merged[key] = value
    return merged


def age_weight_of(doc, now=None, cfg=None, **overrides):
    """给定一条 docs 行（dict 或 sqlite3.Row），算出排序用衰减权重。"""
    params = from_config(cfg)
    params.update({k: v for k, v in overrides.items() if v is not None})
    age = age_days(_get(doc, 'created_at'), _get(doc, 'last_access_at'), now=now)
    hl = half_life(_get(doc, 'importance'), params['half_life_days'], params['importance_span'])
    return age_weight(age, hl, params['age_floor'])


def retention_of(doc, now=None, cfg=None, **overrides):
    """给定一条 docs 行，算出遗忘曲线保留率。"""
    params = from_config(cfg)
    params.update({k: v for k, v in overrides.items() if v is not None})
    age = age_days(_get(doc, 'created_at'), _get(doc, 'last_access_at'), now=now)
    strength = strength_days(
        _get(doc, 'importance'), _get(doc, 'access_count'),
        params['base_strength_days'], params['importance_span'], params['strength_recall_gain'],
    )
    return retention(age, strength)


def should_forget(doc, now=None, cfg=None):
    """是否应归档：保留率低于阈值，且该层不豁免。返回 (bool, retention, reason)。"""
    params = from_config(cfg)
    layer = _get(doc, 'memory_layer') or 'project'
    if layer in params['protect_layers']:
        return False, retention_of(doc, now=now, cfg=cfg), f'protected-layer:{layer}'
    r = retention_of(doc, now=now, cfg=cfg)
    threshold = float(params['forget_threshold'])
    if r < threshold:
        return True, r, 'retention-below-threshold'
    return False, r, 'retained'


def _get(doc, key):
    try:
        return doc[key]
    except (KeyError, IndexError, TypeError):
        return getattr(doc, key, None)


if __name__ == '__main__':
    # 自检：打印几条典型曲线的数值，便于人工核对
    print('half_life(1..5):', [round(half_life(i), 2) for i in range(1, 6)])
    print('age_weight @14d (imp3):',
          [round(age_weight(d, half_life(3)), 3) for d in (0, 7, 14, 30, 90, 365)])
    print('strength_days(imp3, access 0/1/5/20):',
          [round(strength_days(3, a), 2) for a in (0, 1, 5, 20)])
    print('retention imp3 never-recalled @30/90/180/365d:',
          [round(retention(d, strength_days(3, 0)), 3) for d in (30, 90, 180, 365)])
    print('retention imp3 recalled-5x @30/90/180/365d:',
          [round(retention(d, strength_days(3, 5)), 3) for d in (30, 90, 180, 365)])
