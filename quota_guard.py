# -*- coding: utf-8 -*-
r"""
星辉动态额度熔断与模型级联守卫 (quota_guard.py · Stage 11 FinOps Guardrails)
=========================================================================
防止单个 QQ 群异常刷屏、死循环或高频触发烧穿云端模型额度：
1. 10 分钟滑动窗口突刺熔断：单群 10 分钟唤醒 >= burst_limit (默认 18 次) 时自动进入 10 分钟冷却熔断
   （熔断期间仅主人或显式 @星辉 放行，随机插话与追聊 0-Token 跳过）；
2. 单日软上限自动省电 & 模型级联降级：单群当日唤醒 >= daily_soft_limit (默认 80 次) 时自动切入省电模式
   （关闭随机插话，且下次会话轮换自动级联降级至 cascade_fallback_model）；
3. 单日硬上限熔断：单群当日唤醒 >= daily_hard_limit (默认 150 次) 时仅放行主人呼叫，彻底锁死成本天花板；
4. 主人私聊 (private_<owner_qq>) 与 master 会话永久豁免，绝不影响主人体验；跨日自动清零恢复。

CLI:
  python quota_guard.py --status
  python quota_guard.py --reset [route_key]
"""
from __future__ import annotations

import xh_config as xc

import argparse
import json
import os
import sys
import threading
import time

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BASE_DIR = str(xc.ROOT)
STATE_FILE = os.path.join(BASE_DIR, "data", "quota_guard_state.json")
_LOCK = threading.Lock()

DEFAULT_CFG = {
    "burst_window_sec": 600,
    "burst_limit": 18,
    "burst_cooldown_sec": 600,
    "daily_soft_limit": 80,
    "daily_hard_limit": 150,
    "cascade_fallback_model": "",
}


def _today_str() -> str:
    return time.strftime("%Y-%m-%d", time.localtime())


def _get_limits(cfg: dict | None = None) -> dict:
    merged = dict(DEFAULT_CFG)
    if isinstance(cfg, dict):
        if cfg.get("cascade_fallback_model"):
            merged["cascade_fallback_model"] = str(cfg["cascade_fallback_model"]).strip()
        qg = cfg.get("quota_guard")
        if isinstance(qg, dict):
            for k in DEFAULT_CFG:
                if k in qg and qg[k] is not None:
                    merged[k] = qg[k]
    return merged


def _load_state() -> dict:
    today = _today_str()
    try:
        if os.path.exists(STATE_FILE):
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and data.get("date") == today:
                data.setdefault("routes", {})
                return data
    except Exception:
        pass
    return {"date": today, "routes": {}}


def _save_state(state: dict) -> None:
    tmp = f"{STATE_FILE}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp, STATE_FILE)
    except Exception:
        pass
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def is_route_exempt(route_key: str, owner_qq: int | str = 0, owner_bili: int | str = "") -> bool:
    rk = (route_key or "").strip()
    if not rk or rk in ("master", "ide", f"private_{owner_qq}") or (owner_bili and rk == f"bilibili_private_{owner_bili}"):
        return True
    return False


def check_and_record(
    route_key: str,
    *,
    is_owner: bool = False,
    is_direct_call: bool = False,
    cfg: dict | None = None,
    record: bool = True,
) -> dict:
    """
    在唤醒大脑前做动态额度熔断判定，并按需记录本次唤醒。
    返回:
      {
        "allow": bool,
        "degraded": bool,       # 是否已进入当日软上限省电/级联降级态
        "reason": str,
        "daily_count": int,
        "burst_count": int,
      }
    """
    owner_qq = (cfg or {}).get("owner_qq", 0)
    if is_route_exempt(route_key, owner_qq, (cfg or {}).get("owner_bilibili_id")):
        return {"allow": True, "degraded": False, "reason": "exempt", "daily_count": 0, "burst_count": 0}

    limits = _get_limits(cfg)
    now = time.time()
    burst_win = float(limits["burst_window_sec"])
    burst_lim = int(limits["burst_limit"])
    burst_cd = float(limits["burst_cooldown_sec"])
    soft_lim = int(limits["daily_soft_limit"])
    hard_lim = int(limits["daily_hard_limit"])

    with _LOCK:
        state = _load_state()
        entry = state["routes"].setdefault(route_key, {
            "daily_count": 0,
            "recent_ts": [],
            "cooldown_until": 0.0,
            "degraded": False,
        })
        recent = [float(t) for t in (entry.get("recent_ts") or []) if now - float(t) <= burst_win]
        entry["recent_ts"] = recent
        daily_cnt = int(entry.get("daily_count") or 0)
        cd_until = float(entry.get("cooldown_until") or 0.0)
        degraded = bool(entry.get("degraded")) or (daily_cnt >= soft_lim)

        # 1. 当日硬上限：仅放行主人呼叫
        if daily_cnt >= hard_lim and not is_owner:
            entry["degraded"] = True
            _save_state(state)
            return {
                "allow": False,
                "degraded": True,
                "reason": f"daily_hard_limit({daily_cnt}/{hard_lim})",
                "daily_count": daily_cnt,
                "burst_count": len(recent),
            }

        # 2. 10 分钟突刺熔断冷却中：仅放行主人或显式 @/直呼星辉
        if cd_until > now and not is_owner and not is_direct_call:
            _save_state(state)
            left = int(cd_until - now)
            return {
                "allow": False,
                "degraded": degraded,
                "reason": f"burst_cooldown({left}s_left)",
                "daily_count": daily_cnt,
                "burst_count": len(recent),
            }

        # 3. 省电降级态：自动屏蔽随机插话/非显式呼叫（主人和显式呼叫仍正常响应）
        if degraded and not is_owner and not is_direct_call:
            entry["degraded"] = True
            _save_state(state)
            return {
                "allow": False,
                "degraded": True,
                "reason": f"daily_soft_degraded({daily_cnt}/{soft_lim})",
                "daily_count": daily_cnt,
                "burst_count": len(recent),
            }

        # 4. 放行并记账（主人发言永久豁免记账，避免主人在群里聊嗨把群友配额顶满）；触发突刺上限则拉起冷却
        if record and not is_owner:
            daily_cnt += 1
            recent.append(now)
            entry["daily_count"] = daily_cnt
            entry["recent_ts"] = recent[-60:]
            if daily_cnt >= soft_lim:
                entry["degraded"] = True
                degraded = True
            if len(recent) >= burst_lim and cd_until <= now:
                entry["cooldown_until"] = now + burst_cd
            _save_state(state)

        return {
            "allow": True,
            "degraded": degraded,
            "reason": "ok",
            "daily_count": daily_cnt,
            "burst_count": len(recent),
        }


def is_route_degraded(route_key: str, cfg: dict | None = None) -> bool:
    """查询该路由当日是否已进入软上限省电/级联降级态（只读）。"""
    owner_qq = (cfg or {}).get("owner_qq", 0)
    if is_route_exempt(route_key, owner_qq, (cfg or {}).get("owner_bilibili_id")):
        return False
    limits = _get_limits(cfg)
    state = _load_state()
    entry = state["routes"].get(route_key) or {}
    return bool(entry.get("degraded")) or (int(entry.get("daily_count") or 0) >= int(limits["daily_soft_limit"]))


def select_model_for_route(route_key: str, cfg: dict | None = None) -> str:
    """
    模型级联选择器：
    - 正常按 group_models / video_model / daily_routine_model / default_group_model 选择；
    - 若某群聊或非主人私聊当日已触达软上限进入降级态，自动级联降级到 cascade_fallback_model。
    """
    cfg = cfg or {}
    group_models = cfg.get("group_models") if isinstance(cfg.get("group_models"), dict) else {}
    if route_key in group_models and str(group_models.get(route_key) or "").strip():
        base_model = str(group_models.get(route_key)).strip()
    elif str(route_key).startswith("video_"):
        base_model = str(cfg.get("video_model") or "").strip()
    elif route_key == "daily_routine":
        base_model = str(cfg.get("daily_routine_model") or "").strip()
    else:
        base_model = str(cfg.get("default_group_model") or "").strip()

    if is_route_degraded(route_key, cfg):
        fallback = _get_limits(cfg)["cascade_fallback_model"]
        if fallback and fallback != base_model:
            print(f"[额度级联降级] 路由 {route_key} 今日已达省电软上限，新会话自动降级模型: {base_model} -> {fallback}")
            return fallback
    return base_model


def main():
    parser = argparse.ArgumentParser(description="星辉动态额度熔断与模型级联管理")
    parser.add_argument("--status", action="store_true", help="查看当日各路由唤醒计数与熔断状态")
    parser.add_argument("--reset", nargs="?", const="__ALL__", default=None, help="重置指定路由或全部路由状态")
    args = parser.parse_args()

    if args.reset is not None:
        with _LOCK:
            state = _load_state()
            if args.reset == "__ALL__":
                state["routes"] = {}
                _save_state(state)
                print("[quota_guard] 已重置全部路由的当日计数与熔断状态")
            else:
                existed = state["routes"].pop(args.reset, None) is not None
                _save_state(state)
                print(f"[quota_guard] 路由 {args.reset} -> {'已重置' if existed else '无记录'}")
        return

    state = _load_state()
    now = time.time()
    print(f"=== 星辉动态额度熔断状态 ({state.get('date')}) ===")
    routes = state.get("routes") or {}
    if not routes:
        print("  (今日暂无非主人路由唤醒记录)")
        return
    for rk, ent in sorted(routes.items()):
        recent = [t for t in (ent.get("recent_ts") or []) if now - float(t) <= 600]
        cd_left = max(0, int(float(ent.get("cooldown_until") or 0) - now))
        deg = "省电降级" if ent.get("degraded") else "正常"
        cd_str = f" | 熔断冷却余 {cd_left}s" if cd_left > 0 else ""
        print(f"  - {rk}: 今日 {ent.get('daily_count', 0)} 次 | 近10分 {len(recent)} 次 | 状态={deg}{cd_str}")


if __name__ == "__main__":
    main()
