# -*- coding: utf-8 -*-
r"""
星辉专属 · 每日冲浪热梗小本本 & 0 Token 自动识梗雷达 (meme_radar.py)
- 0 Token 定时冲浪抓取 B站热搜 / 全网热词，自动沉淀进 data\hot_memes.json
- 内置高频互动玩梗模板、谐音防坑词库，并支持主人/星辉随时 `learn` 永久记入新梗
- 在 QQ 网关层 <1ms 毫秒级匹配：未命中返回空字符串（零 Token 开销），命中则悄悄递上一句精炼“识梗小抄”
"""
from __future__ import annotations

import xh_config as xc

import argparse
import datetime
import json
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request

if sys.platform == "win32":
    try:
        if sys.stdout:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if sys.stderr:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BASE_DIR = str(xc.ROOT)
DATA_DIR = os.path.join(BASE_DIR, "data")
HOT_MEMES_FILE = os.path.join(DATA_DIR, "hot_memes.json")
SURF_TTL_SEC = 2 * 3600.0
DAILY_STUDY_TARGET = 30
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_DB_LOCK = threading.RLock()

# 初始种子梗库：覆盖高发互动句式梗、谐音防坑梗、二次元/校园/AI圈热梗
DEFAULT_CURATED_MEMES: list[dict] = [
    {
        "id": "hand_come_back",
        "name": "🖐😡🖐️XX来 / XX回",
        "keywords": ["token来", "钱来", "好运来", "剑来", "发财来", "欧气来"],
        "regex": r"🖐.{0,4}🖐️?.{1,12}来",
        "meaning": "经典动作表情包玩梗句式（源自「剑来/钱来」抽象变体），不是字面意思上的打劫或索要，而是在发疯许愿/召唤某样东西。",
        "how_to_reply": "直接按同格式反接「🖐😭🖐️XX回」或「🖐😡🖐️XX回」（比如 token来 -> 🖐😭🖐️token回），私聊主人乖乖配合接梗，群聊外人可傲娇反接或耍赖。",
        "source": "主人教学",
    },
    {
        "id": "homophone_trap",
        "name": "啥猫/扎啤/啥比 谐音防坑",
        "keywords": ["啥猫", "傻猫", "扎啤", "啥比", "砂比", "煞笔"],
        "regex": "",
        "meaning": "谐音梗调侃或占便宜（如「啥猫=傻猫」），对方在故意阴阳怪气逗你或试探你笨不笨。",
        "how_to_reply": "千万别按字面一本正经解释！直接机灵拆穿反怼回去（如「少拿谐音梗占本猫猫便宜！」）。",
        "source": "主人教学",
    },
    {
        "id": "na_za_le",
        "name": "那咋了",
        "keywords": ["那咋了", "那咋啦"],
        "regex": "",
        "meaning": "当代年轻人嘴硬摆烂/理直气壮接梗语气词，带着一点搞笑撒泼感，通常不是真生气。",
        "how_to_reply": "顺着嘴硬互怼或搞笑接茬（如「不咋了，就是看你不顺眼怎么着」「那很有生活了」）。",
        "source": "内置热梗",
    },
    {
        "id": "wo_qing_wen_ne",
        "name": "我请问呢",
        "keywords": ["我请问呢", "请问呢"],
        "regex": "",
        "meaning": "带点戏精和无语质问感的流行吐槽句式，用来表达「这都什么离谱操作」。",
        "how_to_reply": "顺着吃瓜附和或反问调侃，别当成真客气提问。",
        "source": "内置热梗",
    },
    {
        "id": "yi_lao_shi",
        "name": "已老实求放过",
        "keywords": ["已老实", "求放过", "老实了"],
        "regex": "",
        "meaning": "搞笑滑跪认怂梗，表示被震慑住或自嘲服软。",
        "how_to_reply": "傲娇得意收下认怂，顺势调侃两句（如「知道怕了就行，下不为例哈」）。",
        "source": "内置热梗",
    },
    {
        "id": "han_liu_jia_bei",
        "name": "汗流浃背了",
        "keywords": ["汗流浃背"],
        "regex": "",
        "meaning": "调侃自己或对方心虚、紧张、快圆不回来了，多带自嘲或起哄意味。",
        "how_to_reply": "跟着起哄吃瓜或递张纸巾调侃（如「别擦汗了，键盘都要按冒烟了吧」）。",
        "source": "内置热梗",
    },
    {
        "id": "hajimi_manbo",
        "name": "哈基米 / 曼波",
        "keywords": ["哈基米", "曼波", "叮咚鸡", "哦马自立"],
        "regex": "",
        "meaning": "B站二次元/萌宠洗脑鬼畜热梗（哈基米常代指小猫，曼波源自赛马娘诗歌剧魔性语音）。",
        "how_to_reply": "轻松接一句萌系或鬼畜调侃（如「曼波~」「谁在喊本猫猫哈基米呀」），别科普词源。",
        "source": "内置热梗",
    },
    {
        "id": "laoda_kobe",
        "name": "牢大 / 肘击 / 孩子们",
        "keywords": ["牢大", "肘击", "孩子们我回来了", "耐摔王", "冰红茶"],
        "regex": r"孩子们.{0,6}(回来|不好笑|这并不好笑)",
        "meaning": "全网抽象玩梗（牢大/地狱笑话变体/「孩子们这并不好笑」反讽句式）。",
        "how_to_reply": "轻描淡写吐槽一句太抽象/地狱了就行，不要严肃说教。",
        "source": "内置热梗",
    },
    {
        "id": "hongwen_pofang",
        "name": "红温 / 破防 / 急了 / 绷不住",
        "keywords": ["红温", "破防", "急了", "绷不住", "典中典", "赢麻了"],
        "regex": "",
        "meaning": "群聊高频起哄/吐槽词（红温=气到发烫，绷不住=笑死或无语，典=经典老番）。",
        "how_to_reply": "像真群友一样顺势吃瓜起哄或自嘲傲娇，别一本正经安慰。",
        "source": "内置热梗",
    },
    {
        "id": "bao_jin_bi",
        "name": "爆金币",
        "keywords": ["爆金币"],
        "regex": "",
        "meaning": "网络调侃「掏钱/给零花钱/赞助」，带玩笑色彩。",
        "how_to_reply": "顺着开玩笑接茬（如「快爆点小鱼干给我」「钱包先捂紧点」）。",
        "source": "内置热梗",
    },
    {
        "id": "zen_me_ge_shi",
        "name": "怎么个事 / 什么成分 / 鉴定为",
        "keywords": ["怎么个事", "什么成分", "鉴定为", "这河里吗"],
        "regex": "",
        "meaning": "吃瓜玩梗起手式（怎么个事=发生啥瓜了，鉴定为=搞笑下定论，这河里吗=这合理吗谐音）。",
        "how_to_reply": "顺着接吃瓜梗或搞笑下定论，自然融进群聊节奏。",
        "source": "内置热梗",
    },
    {
        "id": "hao_hao_hao",
        "name": "好好好这么玩是吧",
        "keywords": ["好好好这么玩", "这么玩是吧", "优势在我"],
        "regex": "",
        "meaning": "戏谑吐槽/嘴硬翻盘梗（优势在我=明明快寄了还强行乐观）。",
        "how_to_reply": "顺着调侃接梗，自带一点傲娇看戏感。",
        "source": "内置热梗",
    },
    {
        "id": "m2026_hang_dao_la",
        "name": "从夯到拉",
        "keywords": ["从夯到拉", "夯爆了", "拉完了", "属于是夯"],
        "regex": "",
        "meaning": "2026 全网爆火评级热梗（夯=顶级超神，拉=拉胯垫底，常见于「从夯到拉锐评XX」）。",
        "how_to_reply": "直接顺着评级接梗（如「这个必须给到夯！」「直接拉完了好吧」），别去查字典解释「夯」字。",
        "source": "2026热梗",
    },
    {
        "id": "m2026_ai_ni_lao_ji",
        "name": "爱你老己",
        "keywords": ["爱你老己"],
        "regex": "",
        "meaning": "2026 现象级自愈热词（「老己」=「自己」谐音），像哄好朋友一样哄自己、爱自己。",
        "how_to_reply": "温柔又有网感地跟着捧一句，别解释谐音。",
        "source": "2026热梗",
    },
    {
        "id": "m2026_wo_yao_yan_pai",
        "name": "我要验牌！",
        "keywords": ["我要验牌", "牌没有问题"],
        "regex": "",
        "meaning": "2026 B站/抖音全网翻红刷屏梗，遇到离谱反转、疑似剧本或搞笑整活时戏谑较真喊「我要验牌！」。",
        "how_to_reply": "顺着起哄接台词，别严肃讨论打牌。",
        "source": "2026热梗",
    },
    {
        "id": "m2026_ye_sheng_gou_nai",
        "name": "野生狗奶 / 强者喝大水 / 大水时代",
        "keywords": ["野生狗奶", "强者喝大水", "大水时代", "弱者喝饮料"],
        "regex": "",
        "meaning": "2026 抖音/B站爆火抽象梗（「野生狗奶」=保质期永久的荒诞整蛊梗；「强者喝大水」=戒奶茶猛灌矿泉水的极简自嘲）。",
        "how_to_reply": "跟着抽象玩梗（如「时间畏惧野生狗奶」「今天本猫猫也加入大水时代了」），别一本正经科普。",
        "source": "2026热梗",
    },
    {
        "id": "m2026_bu_shao_xin",
        "name": "不烧心 / 狼想开了就是狗 / 随橙想",
        "keywords": ["不烧心", "狼想开了就是狗", "随橙想", "老吴我要鱼"],
        "regex": "",
        "meaning": "2026 热门评论区新梗（不烧心=靠谱实在不坑人；狼想开了就是狗=放弃内卷变松弛；随橙想=谁承想口误梗；老吴我要鱼=B站猫咪空耳暗号）。",
        "how_to_reply": "像天天刷抖音 B站的同龄人一样顺嘴接梗，别拆解出处说教。",
        "source": "2026热梗",
    },
    {
        "id": "chou_xiang",
        "name": "抽象 / 抽象圣体 / 逆天",
        "keywords": ["抽象圣体", "太抽象", "逆天", "纯路人", "尊重祝福"],
        "regex": "",
        "meaning": "吐槽某事离谱搞笑（抽象=离谱又好笑，尊重祝福=看热闹不劝了，纯路人=假装中立吃瓜）。",
        "how_to_reply": "自然跟着锐评吃瓜，别当成字面夸奖或严肃评价。",
        "source": "内置热梗",
    },
    # ====== 抖音高频评论区 & 短视频爆火热梗 ======
    {
        "id": "dy_hui_da_wo",
        "name": "回答我！Look in my eyes！",
        "keywords": ["回答我", "look in my eyes", "tell me why", "看着我的眼睛"],
        "regex": r"回答我.{0,4}(！|!|说话|look)",
        "meaning": "抖音爆火咆哮质问梗（AI 历史人物/博主瞪眼大喊「回答我！Look in my eyes！」），纯粹搞笑戏精质问，不是真发火。",
        "how_to_reply": "顺着戏精接茬或搞笑回怼（如「别瞪了眼珠子要掉出来了！」「好好好我回答还不行嘛」），别当真被吓到。",
        "source": "抖音热梗",
    },
    {
        "id": "dy_wo_le_ge_dou",
        "name": "我勒个豆 / 我勒个骚刚",
        "keywords": ["我勒个豆", "我勒个骚刚", "我勒个"],
        "regex": "",
        "meaning": "抖音超高频惊叹感叹词（相当于「卧槽/我的天呐」的搞笑温和版），带吃瓜震惊感。",
        "how_to_reply": "自然跟着一起惊叹吃瓜就行。",
        "source": "抖音热梗",
    },
    {
        "id": "dy_bao_de",
        "name": "包的 / 包有的 / 包稳的",
        "keywords": ["包的", "包有的", "包稳的", "包赢的", "包行的"],
        "regex": r"^包[的稳有赢行准][呀啊啦~！!。]*$",
        "meaning": "抖音流行肯定回复梗（「包的」=包在我身上/肯定没问题/必须的），简洁又带自信幽默感。",
        "how_to_reply": "顺势调侃或信任接话（如「那可说好了别翻车啊」「就等你这句包的呢」）。",
        "source": "抖音热梗",
    },
    {
        "id": "dy_ying_kong_shui_ling",
        "name": "硬控 / 水灵灵地",
        "keywords": ["硬控", "水灵灵地", "水灵灵的"],
        "regex": "",
        "meaning": "抖音高频形容词梗（硬控=被彻底吸引/困住动弹不得；水灵灵地=莫名其妙就这么自然发生了）。",
        "how_to_reply": "自然顺着语境接茬吐槽，不用解释词义。",
        "source": "抖音热梗",
    },
    {
        "id": "dy_tou_gan_ban_wei",
        "name": "偷感 / 班味 / 微死 / 草台班子",
        "keywords": ["偷感", "班味", "微死", "草台班子", "松弛感"],
        "regex": "",
        "meaning": "抖音打工人/大学生高频自嘲梗（偷感=偷偷摸摸社恐感；班味=上班上到疲惫麻木；微死=累到灵魂出窍；草台班子=看着正规其实全靠凑合）。",
        "how_to_reply": "共情吐槽或幽默接梗（如「快去洗洗班味」「世界果然是个巨大的草台班子」）。",
        "source": "抖音热梗",
    },
    {
        "id": "dy_yi_du_luan_hui",
        "name": "已读乱回",
        "keywords": ["已读乱回", "已读不回"],
        "regex": "",
        "meaning": "抖音搞笑聊天梗，指明明看懂了但故意驴唇不对马嘴胡言乱语逗人。",
        "how_to_reply": "笑着拆穿或也故意跟一句俏皮反击。",
        "source": "抖音热梗",
    },
    {
        "id": "dy_shui_wen_ni_le",
        "name": "谁问你了 / 给你小子装到了",
        "keywords": ["谁问你了", "给你小子装到了", "让你装到了", "别太爱了"],
        "regex": "",
        "meaning": "抖音评论区经典互损玩梗，表面嘴硬吐槽实则调侃起哄。",
        "how_to_reply": "傲娇回怼或顺着装一下（如「没问我也要说怎么着」「略略略就装给你看」）。",
        "source": "抖音热梗",
    },
    {
        "id": "dy_zhe_shi_ke_yi_shuo_de_ma",
        "name": "这是可以说的吗 / 家人们谁懂啊",
        "keywords": ["这是可以说的吗", "家人们谁懂啊", "谁懂啊", "纯爱战神"],
        "regex": "",
        "meaning": "抖音吃瓜起哄/分享吐槽高频句式（这是可以说的吗=假装震惊起哄八卦；家人们谁懂啊=求共鸣吐槽）。",
        "how_to_reply": "立刻凑上去吃瓜附和（如「展开说说我爱听！」「懂了懂了太有画面感了」）。",
        "source": "抖音热梗",
    },
]


def _load_db() -> dict:
    with _DB_LOCK:
        db = {
            "curated_memes": [],
            "daily_hot_topics": [],
            "last_surf_ts": 0.0,
            "last_surf_date": "",
            "daily_learn_log": {},
            "last_study_trigger_ts": 0.0,
        }
        if os.path.exists(HOT_MEMES_FILE):
            try:
                with open(HOT_MEMES_FILE, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    db.update(loaded)
            except Exception:
                pass
        if not isinstance(db.get("daily_learn_log"), dict):
            db["daily_learn_log"] = {}
        # 确保内置种子梗存在（不会覆盖已存在的自定义/修改版）
        curated = db.get("curated_memes")
        if not isinstance(curated, list):
            curated = []
        existing_ids = {m.get("id") for m in curated if isinstance(m, dict)}
        added_seed = False
        for seed in DEFAULT_CURATED_MEMES:
            if seed["id"] not in existing_ids:
                curated.append(dict(seed))
                added_seed = True
        db["curated_memes"] = curated
        if added_seed or not os.path.exists(HOT_MEMES_FILE):
            _save_db(db)
        return db


def _save_db(db: dict) -> None:
    with _DB_LOCK:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = f"{HOT_MEMES_FILE}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(db, f, ensure_ascii=False, indent=2)
        os.replace(tmp, HOT_MEMES_FILE)


def _fetch_json(url: str, timeout: float = 4.0) -> dict:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Referer": "https://www.bilibili.com/",
        },
    )
    for opener in (_NO_PROXY_OPENER, urllib.request.build_opener()):
        try:
            with opener.open(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
                if isinstance(data, dict):
                    return data
        except Exception:
            continue
    return {}


# 过滤掉盘点视频里常见的无意义泛标签，只保留真正的梗词/话题名
_GENERIC_TAGS = {
    "热梗", "梗", "搞笑", "娱乐", "吐槽", "合集", "盘点", "短视频", "抖音", "抖音热梗",
    "网络热梗", "小视频", "日常", "整活", "搞笑视频", "原创", "视频", "生活", "鬼畜",
    "抽象", "沙雕", "名场面", "经典", "热门", "推荐", "音乐", "游戏", "动画", "切片",
    "影视剧", "回忆", "怀旧", "神曲", "网红", "音乐盘点", "音乐解析", "音乐资讯速报",
    "生活记录", "记录", "奇葩", "快乐", "高能", "模仿", "暑假", "影视剪辑", "综艺追更计划",
    "耍起", "琵琶曲", "必考考点", "金榜题名", "小剧场", "外国人看抖音", "外国人看中国",
    "黄景瑜", "白敬亭", "王安宇", "范丞丞", "褚赢", "王楚然", "胡先煦", "沈腾",
    "AI剧情大片", "AI短片", "AI小剧场", "烂梗", "烂梗之王", "全世界玩梗",
    "迷惑行为", "猫猫", "动物", "憨憨", "宠物", "可爱", "萌宠",
}


def _fetch_bili_meme_recaps(today: str, keyword: str = "近期热梗", cap: int = 24) -> list[dict]:
    """抓取 B站「热梗盘点」类视频里的真实新梗（关键词可换，避开新闻流）。"""
    found: list[dict] = []
    seen: set[str] = set()
    url = "https://api.bilibili.com/x/web-interface/search/type?" + urllib.parse.urlencode({
        "search_type": "video",
        "keyword": keyword,
        "order": "pubdate",
        "page": 1,
        "page_size": 12,
    })
    d = _fetch_json(url, timeout=5.0)
    res = (d.get("data") or {}).get("result") or []
    if not res:
        time.sleep(1.5)
        d = _fetch_json(url, timeout=6.0)
        res = (d.get("data") or {}).get("result") or []
    for it in res:
        if not isinstance(it, dict):
            continue
        title = re.sub(r"<[^>]+>", "", it.get("title") or "").strip()
        tags = [t.strip() for t in (it.get("tag") or "").split(",") if t.strip()]
        # 1. 从标签里提取具体新梗名（长度 2~18 且不是泛分类词，支持英文热梗如 RDJ / DOOM / GTA6）
        for tg in tags:
            if 2 <= len(tg) <= 18 and tg not in _GENERIC_TAGS and tg not in seen:
                if not re.fullmatch(r"[0-9._\-\s]+", tg):
                    seen.add(tg)
                    found.append({"word": tg, "source": "B站热梗盘点", "context": title[:48], "date": today})
        # 2. 从标题里提取「从夯到拉」「XX梗」等高频短语
        for m in re.findall(r"(从夯到拉|[^\s#【】\[\]()（）,，。！!？?]{2,8}梗)", title):
            if m not in _GENERIC_TAGS and m not in seen and len(m) >= 3:
                seen.add(m)
                found.append({"word": m, "source": "B站热梗盘点", "context": title[:48], "date": today})
        if len(found) >= cap:
            break
    return found


# 时政/社会新闻类热词对聊天没用，抓进来只会让接梗变味，直接过滤
_POLITICS_RE = re.compile(
    r"(主席|总统|总理|书记|部长|大使|外交部|国防部|人大|政协|国务院|中央|省委|市委|"
    r"选举|弹劾|制裁|关税|会谈|访华|访美|抵京|抵达北京|峰会|声明|发言|表态|批捕|落马|"
    r"判决|庭审|事故|地震|洪水|台风|疫情|病例|死亡|遇难|失踪|申遗|非遗|开幕|闭幕)"
)

# 抖音热榜 / 微博热搜里常见的营销与明星通稿，也算噪声
_NOISE_RE = re.compile(r"^(品牌|官方|剧透|预告|定档|杀青|官宣|代言|演唱会|新歌|专辑|首播)")


_WATER_RE = re.compile(
    r"(盘点|热梗|合集|必剪|创作|搞笑|网络|近期|锐评|图片|视频|解说|排行|榜上|top\d*|合集|名场面)"
)


_EN_STOPWORDS = {
    "the", "and", "for", "with", "from", "this", "that", "your", "you", "are", "was", "were",
    "have", "has", "had", "not", "but", "all", "can", "out", "new", "now", "how", "why", "what",
    "top", "hot", "day", "one", "two", "best", "good", "bad", "meme", "memes", "video", "music",
    "vlog", "live", "news", "official", "full", "part", "ver", "version", "mix", "edit", "ai",
}


def _keep_word(word: str, water: bool = True) -> bool:
    """热词过滤：去空、去纯数字/符号、去英文无意义泛词、去时政、去通稿；支持英文热梗。"""
    w = (word or "").strip()
    if len(w) < 2 or len(w) > 28:
        return False
    if re.fullmatch(r"[0-9._\-\s]+", w):
        return False
    if re.fullmatch(r"[A-Za-z0-9._\-\s]+", w):
        low = w.lower().strip()
        if len(low) < 3 or low in _EN_STOPWORDS:
            return False
    if _POLITICS_RE.search(w) or _NOISE_RE.search(w):
        return False
    if water and _WATER_RE.search(w):
        return False
    return True


def _fetch_douyin_hot(today: str, limit: int = 12) -> list[dict]:
    """抖音热榜。官方接口时常改，几个候选地址挨个试，全挂就安静跳过。"""
    urls = [
        "https://www.iesdouyin.com/web/api/v2/hotsearch/billboard/word/",
        "https://aweme.snssdk.com/aweme/v1/hot/search/list/?device_platform=android",
        "https://www.douyin.com/aweme/v1/web/hot/search/list/",
    ]
    for url in urls:
        d = _fetch_json(url, timeout=5.0)
        words: list[str] = []
        word_list = d.get("word_list") or ((d.get("data") or {}).get("word_list")) or []
        for it in word_list:
            if not isinstance(it, dict):
                continue
            w = (it.get("word") or it.get("sentence") or "").strip()
            if w:
                words.append(w)
        if not words:
            continue
        out = []
        for w in words[: limit * 2]:
            if _keep_word(w):
                out.append({"word": w, "source": "抖音热榜", "date": today})
            if len(out) >= limit:
                break
        if out:
            return out
    return []


def _fetch_weibo_hot(today: str, limit: int = 12) -> list[dict]:
    """微博热搜榜（两个接口轮着试）。"""
    band: list = []
    for url in ("https://weibo.com/ajax/side/hotSearch",
                "https://weibo.com/ajax/statuses/hot_band"):
        d = _fetch_json(url, timeout=5.0)
        band = ((d.get("data") or {}).get("realtime")) or ((d.get("data") or {}).get("band_list")) or []
        if band:
            break
    out = []
    for it in band:
        if not isinstance(it, dict):
            continue
        w = (it.get("word") or it.get("note") or "").strip()
        if w and _keep_word(w):
            out.append({"word": w, "source": "微博热搜", "date": today})
        if len(out) >= limit:
            break
    return out


def sync_daily_hot_topics(force: bool = False) -> dict:
    """0 Token 定时冲浪抓热梗：B站多维度热梗盘点 + 抖音热榜 + 微博热搜 + B站热搜，最多 60 条。"""
    db = _load_db()
    now_ts = time.time()
    if not force and (now_ts - float(db.get("last_surf_ts", 0.0))) < SURF_TTL_SEC:
        return {"synced": False, "count": len(db.get("daily_hot_topics") or [])}

    MAX_TOPICS = 60
    PER_SOURCE = 16
    topics: list[dict] = []
    seen: set[str] = set()
    today = datetime.datetime.now().strftime("%Y-%m-%d")

    def _add(items: list[dict], water: bool = True) -> None:
        took = 0
        for item in items:
            w = (item.get("word") or "").strip()
            if not w or w.lower() in seen or not _keep_word(w, water=water) or w in _GENERIC_TAGS:
                continue
            seen.add(w.lower())
            topics.append(item)
            took += 1
            if took >= PER_SOURCE or len(topics) >= MAX_TOPICS:
                return

    # 1. 主源：B站近期热梗盘点（抓不到就算了，沿用上一次的，别被限流打断）
    recaps = _fetch_bili_meme_recaps(today)
    if not recaps:
        recaps = [t for t in (db.get("daily_hot_topics") or [])
                  if t.get("source") == "B站热梗盘点"]
        if recaps:
            print(f"[热梗雷达] 盘点源暂时抓不到，沿用上次 {len(recaps)} 条")
    _add(recaps, water=True)

    # 2. 多关键词热梗盘点：覆盖抽象/鬼畜/抖音/影视/游戏/外网热梗
    pool: list[dict] = []
    pool_seen: set[str] = set()
    for kw in ("抽象梗", "抖音热梗", "2026热梗", "影视热梗", "游戏热梗", "外网热梗"):
        for it in _fetch_bili_meme_recaps(today, keyword=kw, cap=8):
            w = (it.get("word") or "").strip()
            if w and w.lower() not in pool_seen:
                pool_seen.add(w.lower())
                pool.append(it)
    _add(pool[:20], water=True)

    # 3. 抖音热榜
    _add(_fetch_douyin_hot(today, 12))

    # 4. 微博热搜
    _add(_fetch_weibo_hot(today, 12))

    # 5. B站热搜（二次元/游戏向）
    bili = _fetch_json("https://s.search.bilibili.com/main/hotword", timeout=4.0)
    _add([
        {"word": (item.get("show_name") or item.get("keyword") or "").strip(),
         "source": "B站热搜", "date": today}
        for item in (bili.get("list") or [])[:16] if isinstance(item, dict)
    ])

    if topics:
        db["daily_hot_topics"] = topics[:MAX_TOPICS]
        db["last_surf_ts"] = round(now_ts, 1)
        db["last_surf_date"] = today
        _save_db(db)
        return {
            "synced": True,
            "count": len(db["daily_hot_topics"]),
            "by_source": {
                s: sum(1 for t in db["daily_hot_topics"] if t["source"] == s)
                for s in {t["source"] for t in db["daily_hot_topics"]}
            },
            "date": today,
            "sample": [t["word"] for t in db["daily_hot_topics"][:10]],
        }
    return {"synced": False, "count": len(db.get("daily_hot_topics") or [])}


def learn_meme(
    name: str,
    meaning: str,
    how_to_reply: str,
    keywords: list[str] | None = None,
    regex_pat: str = "",
    source: str = "主人教学",
) -> dict:
    """永久记入或更新一条新梗到 hot_memes.json。"""
    db = _load_db()
    clean_name = name.strip()
    kws = [k.strip() for k in (keywords or []) if k.strip()]
    if not kws and clean_name:
        kws = [clean_name]
    curated = db.get("curated_memes") or []
    meme_id = f"custom_{int(time.time())}"
    updated = False
    for m in curated:
        if isinstance(m, dict) and m.get("name") == clean_name:
            m["meaning"] = meaning.strip()
            m["how_to_reply"] = how_to_reply.strip()
            m["keywords"] = sorted(set((m.get("keywords") or []) + kws))
            if regex_pat:
                m["regex"] = regex_pat.strip()
            m["source"] = source
            m["updated_at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
            updated = True
            meme_id = m.get("id", meme_id)
            break
    if not updated:
        curated.append({
            "id": meme_id,
            "name": clean_name,
            "keywords": kws,
            "regex": regex_pat.strip(),
            "meaning": meaning.strip(),
            "how_to_reply": how_to_reply.strip(),
            "source": source,
            "added_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        })
    db["curated_memes"] = curated
    _save_db(db)
    return {"ok": True, "id": meme_id, "name": clean_name, "updated": updated}


def _normalize_meme_key(s: str) -> str:
    return re.sub(r"[\s/／、,，:：!！?？()（）\[\]【】·\-_]+", "", (s or "").strip().lower())


def learn_batch(
    items: list[dict],
    source: str = "每日学梗",
    allow_update: bool = False,
) -> dict:
    """
    批量非重复入库新梗：
    - 默认严格去重：按标准化 name 及核心 keywords 判断是否已存在；已存在则跳过不重复计入。
    - allow_update=True 时，若 name 已存在则更新其释义/接法/关键词（用于翻新旧词条如 rdj）。
    - 自动累计当日学习进度到 daily_learn_log[YYYY-MM-DD]。
    """
    with _DB_LOCK:
        db = _load_db()
        curated = db.get("curated_memes") or []
        today = datetime.datetime.now().strftime("%Y-%m-%d")
        now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")

        name_index: dict[str, dict] = {}
        kw_set: set[str] = set()
        for m in curated:
            if not isinstance(m, dict):
                continue
            nk = _normalize_meme_key(m.get("name", ""))
            if nk:
                name_index[nk] = m
            for k in (m.get("keywords") or []):
                kk = _normalize_meme_key(str(k))
                if len(kk) >= 2:
                    kw_set.add(kk)

        added = 0
        updated = 0
        skipped: list[str] = []
        base_ts = int(time.time())

        for idx, it in enumerate(items or []):
            if not isinstance(it, dict):
                continue
            clean_name = str(it.get("name") or "").strip()
            meaning = str(it.get("meaning") or "").strip()
            how_to_reply = str(it.get("how_to_reply") or it.get("reply") or "").strip()
            if not clean_name or not meaning:
                continue
            kws = [str(k).strip() for k in (it.get("keywords") or []) if str(k).strip()]
            if not kws:
                kws = [clean_name]
            regex_pat = str(it.get("regex") or "").strip()
            item_source = str(it.get("source") or source).strip()

            nk = _normalize_meme_key(clean_name)
            norm_kws = {_normalize_meme_key(k) for k in kws if len(_normalize_meme_key(k)) >= 2}

            if nk in name_index:
                if allow_update:
                    old = name_index[nk]
                    old["meaning"] = meaning
                    if how_to_reply:
                        old["how_to_reply"] = how_to_reply
                    old["keywords"] = sorted(set((old.get("keywords") or []) + kws))
                    if regex_pat:
                        old["regex"] = regex_pat
                    old["source"] = item_source
                    old["updated_at"] = now_str
                    updated += 1
                    kw_set.update(norm_kws)
                else:
                    skipped.append(clean_name)
                continue

            # 若新条目的全部核心关键词都已被现有词库覆盖，视为重复梗跳过
            if norm_kws and norm_kws.issubset(kw_set):
                skipped.append(clean_name)
                continue

            entry = {
                "id": str(it.get("id") or f"daily_{base_ts}_{idx}"),
                "name": clean_name,
                "keywords": sorted(set(kws)),
                "regex": regex_pat,
                "meaning": meaning,
                "how_to_reply": how_to_reply or "结合语境自然接梗或调侃，别硬科普出处。",
                "source": item_source,
                "added_at": now_str,
            }
            curated.append(entry)
            name_index[nk] = entry
            kw_set.update(norm_kws)
            added += 1

        db["curated_memes"] = curated
        log = db.setdefault("daily_learn_log", {})
        log[today] = int(log.get(today, 0)) + added
        # 只保留最近 30 天的学习日志
        if len(log) > 30:
            for old_day in sorted(log.keys())[:-30]:
                log.pop(old_day, None)
        _save_db(db)
        return {
            "ok": True,
            "added": added,
            "updated": updated,
            "skipped_count": len(skipped),
            "skipped_sample": skipped[:8],
            "today": today,
            "today_learned": log[today],
            "total_curated": len(curated),
        }


def get_daily_study_status(target: int = DAILY_STUDY_TARGET) -> dict:
    db = _load_db()
    today = datetime.datetime.now().strftime("%Y-%m-%d")
    learned = int((db.get("daily_learn_log") or {}).get(today, 0))
    return {
        "today": today,
        "today_learned": learned,
        "target": target,
        "remaining": max(0, target - learned),
        "total_curated": len(db.get("curated_memes") or []),
        "daily_hot_topics": len(db.get("daily_hot_topics") or []),
    }


def maybe_trigger_daily_study(target: int = DAILY_STUDY_TARGET, now: datetime.datetime | None = None) -> bool:
    """
    由 xinghui_qq_bot.watch_life_rhythm() 定期调用（极省 Token 方案）：
    - 每天 10:00~23:30 窗口内，若今日新学非重复梗数 < target（默认 30）且今日尚未触发过，
      先用纯 Python 0 Token 筛出未入库的今日热词候选与已有词名，再单次唤醒主控真身（高智商防偷懒/防写坏 JSON），
      要求主控在 2 次 search_web + 1 次 learn-batch 内极简收工，绝不反复重试烧 Token。
    """
    dt = now or datetime.datetime.now()
    hhmm = dt.hour * 100 + dt.minute
    if not (1000 <= hhmm <= 2330):
        return False

    with _DB_LOCK:
        db = _load_db()
        today = dt.strftime("%Y-%m-%d")
        learned = int((db.get("daily_learn_log") or {}).get(today, 0))
        remaining = target - learned
        if remaining <= 0:
            return False
        # 严格每天至多自动触发 1 次，避免反复唤醒烧 Token
        if str(db.get("last_study_trigger_date") or "") == today:
            return False
        db["last_study_trigger_date"] = today
        db["last_study_trigger_ts"] = round(dt.timestamp(), 1)
        _save_db(db)

    try:
        from brain_wakeup import wake_xinghui
        curated = [m for m in (db.get("curated_memes") or []) if isinstance(m, dict)]
        existing_norm = {_normalize_meme_key(str(m.get("name") or "")) for m in curated}
        for m in curated:
            for k in (m.get("keywords") or []):
                existing_norm.add(_normalize_meme_key(str(k)))

        # 0 Token 预筛未入库的今日热词候选
        fresh_candidates: list[str] = []
        for t in (db.get("daily_hot_topics") or []):
            if not isinstance(t, dict):
                continue
            w = str(t.get("word") or "").strip()
            if w and _normalize_meme_key(w) not in existing_norm:
                fresh_candidates.append(w)
            if len(fresh_candidates) >= 24:
                break

        prompt = (
            f"【星辉每日极省Token学梗任务 · {today}（目标：补足 {remaining} 条非重复新梗，当前全库 {len(curated)} 条）】\n"
            f"主人要求：由主控真身高质量完成，但**尽量少消耗 Token**，严禁啰嗦和多轮试错。\n"
            f"0 Token 预筛的今日未入库热词候选：{'、'.join(fresh_candidates) if fresh_candidates else '（暂无）'}\n"
            f"极简执行（限 3~4 步内一次性收工，不要私聊打扰主人）：\n"
            f"1. 并行最多调用 2 次 `search_web`（1次搜近期国内B站/抖音/游戏/贴吧新热梗，1次搜近期影视/外网/ACG新热梗）。\n"
            f"2. 结合上方候选与搜索结果，一次性整理 {remaining + 6} 条近期高频活人新梗（多留几条余量防撞库，避开老生常谈），"
            f"每条仅写 `name`、`keywords`、`meaning`（<=50字活人语境释义）、`how_to_reply`（普通梗留空 \"\"）、`source`，写入临时 JSON。\n"
            f"3. 运行 1 次 `python \"{xc.CODE}/meme_radar.py\" learn-batch \"<json路径>\"` 批量去重入库即可结束，无需汇报。\n"
        )
        # 路由给轻量日常分身（daily_routine），避免唤醒高上下文主控真身烧额度
        ok, _ = wake_xinghui(prompt, route_key="daily_routine", title_hint="星辉日常")
        if ok:
            print(f"[每日学梗] 已单次唤醒日常分身极简补足今日 {remaining} 条非重复新梗")
            return True
    except Exception as exc:
        print(f"[每日学梗异常] {exc}")
    return False


_KEEP_HINT_IDS = {"hand_come_back", "homophone_trap"}


def _brief_meaning(text: str, limit: int = 96) -> str:
    s = re.sub(r"\s+", " ", (text or "").strip())
    if len(s) <= limit:
        return s
    return s[:limit].rstrip("，,；;。 ") + "…"
_HARD_SKIP_WORDS = ("去世", "住院", "重病", "抑郁", "自杀", "抢救")
_SOFT_EMPATHY_WORDS = ("挂科", "亏了", "爆仓", "分手", "吵架", "生病", "发烧", "好难受", "很难过", "哭了", "崩溃了")
_ASCII_KW_RE = re.compile(r"^[a-z0-9][a-z0-9 _\-]*$", re.I)


def _kw_matched(kw: str, lower_text: str) -> bool:
    kl = (kw or "").strip().lower()
    if not kl:
        return False
    if _ASCII_KW_RE.match(kl):
        # 纯英文/数字关键词使用词边界匹配，避免 bedroom 误中 doom、egg 误中 gg
        return bool(re.search(r"(?<![a-z0-9])" + re.escape(kl) + r"(?![a-z0-9])", lower_text))
    return kl in lower_text


def match_message(text: str, is_owner: bool = False) -> str:
    """
    <1ms 0-Token 识梗匹配：
    - 仅极少数沉重事件硬跳过；普通吐槽/自嘲仍保留识梗参考，附一句柔化提醒交给星辉自己拿捏分寸
    - 未命中任何热梗/句式/今日热搜 -> 返回空字符串 ""（零 Token 开销）
    """
    raw = (text or "").strip()
    if len(raw) < 2:
        return ""
    lower = raw.lower()

    if any(sw in lower for sw in _HARD_SKIP_WORDS):
        return ""

    has_soft_mood = any(sw in lower for sw in _SOFT_EMPATHY_WORDS)
    db = _load_db()

    hits_curated: list[dict] = []
    for m in (db.get("curated_memes") or []):
        if not isinstance(m, dict):
            continue
        matched = False
        for kw in (m.get("keywords") or []):
            if kw and _kw_matched(kw, lower):
                matched = True
                break
        if not matched and m.get("regex"):
            try:
                if re.search(m["regex"], raw, re.I):
                    matched = True
            except Exception:
                pass
        if matched:
            hits_curated.append(m)
            if len(hits_curated) >= 3:
                break

    hits_hot: list[str] = []
    for t in (db.get("daily_hot_topics") or []):
        if not isinstance(t, dict):
            continue
        w = (t.get("word") or "").strip()
        if len(w) >= 3 and _kw_matched(w, lower):
            hits_hot.append(f"{w}（{t.get('source', '热搜')}）")
            if len(hits_hot) >= 2:
                break

    if not hits_curated and not hits_hot:
        # 未知新梗 0-Token 启发式预警：检测典型抖音/抽象表情包夹心句式（如 🙏😭🙏XXX、👉🤡👈、🖐😡🖐️XXX 等）
        # 只有明显带表情包对称/夹心结构且正文较短时才触发，绝不误伤正常聊天！
        emoji_chars = re.findall(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", raw)
        is_emoji_sandwich = (len(emoji_chars) >= 2 and len(raw) <= 28 and (emoji_chars[0] == emoji_chars[-1] or len(emoji_chars) >= 3))
        if is_emoji_sandwich:
            return (
                "【疑似未知新梗预警（0 Token 句式检测）】对方这句话带有明显的网络抽象/表情包玩梗句式，"
                "先别按字面意思死板回答！若不确定出处，可先用 search_web 查一下是什么梗再丝滑接梗，"
                "查懂后顺手调用 `meme_radar.py learn` 永久记进小本本！"
            )
        return ""

    lines = [
        "【热梗雷达 · 仅帮你懂语境，绝不背台词或科普词源，按你自己的脾气随机应变决定接不接】"
    ]
    if has_soft_mood:
        lines.append("- 分寸提醒：对方可能带点自嘲或小郁闷，自己看语气决定轻松接梗还是温柔安慰。")
    for m in hits_curated:
        brief = _brief_meaning(m.get("meaning", ""), limit=140)
        mid = str(m.get("id") or "")
        hint = (m.get("how_to_reply") or "").strip()
        # 只对固定动作格式梗或谐音防坑梗保留简短格式提示，普通热梗不塞台词模板
        if mid in _KEEP_HINT_IDS and hint:
            lines.append(f"- 「{m.get('name', '')}」：{brief}（提示：{_brief_meaning(hint, limit=80)}）")
        else:
            lines.append(f"- 「{m.get('name', '')}」：{brief}")
    if hits_hot:
        lines.append(f"- 命中今日热词：{'、'.join(hits_hot)}（若不清楚具体事件先 search_web 查清再接，绝不瞎猜）")
    return "\n".join(lines)


def _fetch_html(url: str, timeout: float = 4.5, headers: dict | None = None) -> str:
    hdrs = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    for opener in (_NO_PROXY_OPENER, urllib.request.build_opener()):
        try:
            with opener.open(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except Exception:
            continue
    return ""


def _strip_tags(s: str) -> str:
    s = re.sub(r"<[^>]+>", "", s or "")
    s = s.replace("&quot;", '"').replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&#39;", "'").replace("&nbsp;", " ")
    return re.sub(r"\s+", " ", s).strip()


def lookup_meme_online(term: str) -> dict:
    """
    实时多源上网查梗：
    1. 先查本地 hot_memes.json（命中直接 0ms 返回）；
    2. 并发/依次抓取：百度百科词条摘要 + B站热梗解说搜索 + Bing 中文「什么梗」搜索摘要；
    返回结构化解释片段，供星辉看懂后再自然接梗，并可顺手 learn 永久沉淀进本地词库。
    """
    q = (term or "").strip()
    if not q:
        return {"ok": False, "term": "", "error": "关键词为空"}

    # 1. 本地词库优先命中
    db = _load_db()
    q_low = q.lower()
    for m in (db.get("curated_memes") or []):
        if not isinstance(m, dict):
            continue
        name = (m.get("name") or "").lower()
        kws = [str(k).lower() for k in (m.get("keywords") or [])]
        if q_low in name or any(q_low == k or (len(q_low) >= 2 and q_low in k) for k in kws):
            return {
                "ok": True,
                "term": q,
                "source": "local_db",
                "hit": m,
                "summary": f"本地已收录「{m.get('name')}」：{m.get('meaning')} | 接法参考：{m.get('how_to_reply')}",
            }

    snippets: list[str] = []

    # 2. 百度百科秒懂 API（国内直连极快）
    try:
        bk_url = f"https://baike.baidu.com/api/openapi/BaikeLemmaCardApi?scope=103&format=json&appid=379020&bk_key={urllib.parse.quote(q)}"
        bk = _fetch_json(bk_url, timeout=4.0)
        abstract = (bk.get("abstract") or "").strip()
        if abstract:
            snippets.append(f"[百度百科] {abstract[:220]}")
    except Exception:
        pass

    # 3. Bing 中文网页搜索（覆盖小鸡词典、知乎、贴吧、萌娘百科、搜狗百科等最新网络黑话解释）
    try:
        bing_url = f"https://cn.bing.com/search?q={urllib.parse.quote(q + ' 什么梗 什么意思 网络用语')}"
        html = _fetch_html(bing_url, timeout=4.5)
        if html:
            blocks = re.findall(r'<li class="b_algo"[^>]*>(.*?)</li>', html, re.S)
            added = 0
            for blk in blocks:
                tm = re.search(r"<h2[^>]*>(.*?)</h2>", blk, re.S)
                title = _strip_tags(tm.group(1)) if tm else ""
                pm = re.search(r'<div class="b_caption"[^>]*>.*?<p[^>]*>(.*?)</p>', blk, re.S) or re.search(r"<p[^>]*>(.*?)</p>", blk, re.S)
                desc = _strip_tags(pm.group(1)) if pm else ""
                if desc and len(desc) >= 12:
                    snippets.append(f"[网页] {title[:40]}：{desc[:180]}")
                    added += 1
                    if added >= 3:
                        break
    except Exception:
        pass

    # 4. B站热梗解说视频搜索（贴吧抽象梗/二游梗/抖音新梗解说最全）
    try:
        bili_url = f"https://api.bilibili.com/x/web-interface/search/type?search_type=video&keyword={urllib.parse.quote(q + ' 什么梗')}&page_size=5"
        bdata = _fetch_json(bili_url, timeout=4.0)
        items = ((bdata.get("data") or {}).get("result") or [])
        added = 0
        for it in items:
            if not isinstance(it, dict):
                continue
            title = _strip_tags(it.get("title") or "")
            desc = _strip_tags(it.get("description") or "")
            if title and (q.lower() in title.lower() or "梗" in title):
                line = f"[B站热梗] {title[:60]}" + (f" — {desc[:120]}" if desc else "")
                snippets.append(line)
                added += 1
                if added >= 2:
                    break
    except Exception:
        pass

    if not snippets:
        return {
            "ok": False,
            "term": q,
            "source": "online",
            "snippets": [],
            "summary": f"暂未从国内直连源搜到「{q}」的明确解释，建议用 search_web 工具再查一次，切勿瞎猜。",
        }

    return {
        "ok": True,
        "term": q,
        "source": "online",
        "snippets": snippets,
        "summary": "\n".join(snippets),
        "learn_hint": f'查懂后可顺手入库（重点写清日常聊天里的核心含义和常见用法，不用废话出处来源）：python "{xc.CODE}/meme_radar.py" learn "{q}" "<在聊天里到底表达什么意思+常见用法>" "<自然接梗方式>" --keywords "{q}" --source "联网查梗"',
    }


def main():
    parser = argparse.ArgumentParser(description="星辉每日冲浪热梗小本本 & 0 Token 识梗雷达")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_sync = sub.add_parser("sync", help="0 Token 抓取今日热搜热词")
    p_sync.add_argument("--force", action="store_true", help="忽略 6h 缓存强制抓取")

    p_match = sub.add_parser("match", help="测试文本是否命中已知热梗")
    p_match.add_argument("text", help="要检测的消息正文")

    p_lookup = sub.add_parser("lookup", help="实时上网查不懂的网络梗/黑话/谐音梗")
    p_lookup.add_argument("term", help="要查询的词或短语（如 滚木）")

    p_learn = sub.add_parser("learn", help="永久学习一条新梗")
    p_learn.add_argument("name", help="梗名称")
    p_learn.add_argument("meaning", help="梗含义与语境")
    p_learn.add_argument("reply", help="活人接梗方式")
    p_learn.add_argument("--keywords", default="", help="逗号分隔触发关键词")
    p_learn.add_argument("--regex", default="", help="可选正则模板")
    p_learn.add_argument("--source", default="主人教学", help="来源标记")

    p_batch = sub.add_parser("learn-batch", help="从 JSON 文件批量非重复入库新梗")
    p_batch.add_argument("json_file", help="包含梗对象列表的 JSON 文件路径")
    p_batch.add_argument("--source", default="每日学梗", help="默认来源标记")
    p_batch.add_argument("--update", action="store_true", help="允许更新同名旧词条")

    sub.add_parser("study-status", help="查看今日每日学梗进度")
    sub.add_parser("list-names", help="输出全库已收录词名（供去重核对）")
    sub.add_parser("list", help="查看当前热梗库概览")

    args = parser.parse_args()
    if args.cmd == "sync":
        res = sync_daily_hot_topics(force=args.force)
        print(json.dumps(res, ensure_ascii=False))
    elif args.cmd == "match":
        out = match_message(args.text)
        print(out or "(未命中热梗)")
    elif args.cmd == "lookup":
        res = lookup_meme_online(args.term)
        print(res.get("summary") or json.dumps(res, ensure_ascii=False))
        if res.get("learn_hint"):
            print("\n" + res["learn_hint"])
    elif args.cmd == "learn":
        kws = [k.strip() for k in args.keywords.split(",") if k.strip()]
        res = learn_meme(args.name, args.meaning, args.reply, keywords=kws, regex_pat=args.regex, source=args.source)
        print(json.dumps(res, ensure_ascii=False))
    elif args.cmd == "learn-batch":
        with open(args.json_file, "r", encoding="utf-8") as f:
            payload = json.load(f)
        if not isinstance(payload, list):
            raise SystemExit("JSON 根节点必须是数组")
        res = learn_batch(payload, source=args.source, allow_update=args.update)
        print(json.dumps(res, ensure_ascii=False))
    elif args.cmd == "study-status":
        print(json.dumps(get_daily_study_status(), ensure_ascii=False))
    elif args.cmd == "list-names":
        db = _load_db()
        names = [str(m.get("name") or "").strip() for m in (db.get("curated_memes") or []) if isinstance(m, dict) and m.get("name")]
        print(" | ".join(names))
    elif args.cmd == "list":
        db = _load_db()
        st = get_daily_study_status()
        print(f"固定热梗: {len(db.get('curated_memes') or [])} 条 | 今日已学: {st['today_learned']}/{st['target']} 条 | 今日热搜: {len(db.get('daily_hot_topics') or [])} 条 (更新: {db.get('last_surf_date') or '未同步'})")


if __name__ == "__main__":
    main()
