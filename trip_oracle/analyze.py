"""拥挤指数：把余票压力换算成 1~5 档，供展示与预测共用。

为什么不直接看"余票张数"：
  不同目的地车次数量差异巨大（吉林 60+ 趟、白河 10 趟以内），
  绝对张数不可比，必须归一化成"售罄比例 + 座位宽松度"。
"""
from __future__ import annotations

import time

SEAT_REF = 120          # 每趟车"宽松"的参考座位数
LEVEL_CUTS = (0.15, 0.30, 0.50, 0.70)
LEVEL_TEXT = {1: "舒适", 2: "较舒适", 3: "一般", 4: "拥挤", 5: "很挤"}


def crowd_index(d: dict) -> float:
    known = d.get("trains_known") or 0
    if not known:
        return -1.0
    soldout_ratio = (d.get("trains_soldout") or 0) / known
    loose = min(1.0, (d.get("seats_total") or 0) / (known * SEAT_REF))
    return round(0.7 * soldout_ratio + 0.3 * (1 - loose), 4)


def level(idx: float) -> int:
    if idx < 0:
        return 0
    for i, cut in enumerate(LEVEL_CUTS, start=1):
        if idx < cut:
            return i
    return 5


def build_crowd_rows(daily_rows: list[dict]) -> list[dict]:
    """把日汇总行合成拥挤等级。

    daily_rows 现在同时含去程（direction='out'）和回程（'return'），
    同一 (目的地, 日期) 取两侧中更紧的指数——"去得了回不来"也算不可行。
    """
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    grouped: dict[tuple[str, str], list[float]] = {}
    for d in daily_rows:
        idx = crowd_index(d)
        if idx < 0:
            continue
        grouped.setdefault((d["dest"], d["travel_date"]), []).append(idx)
    out = []
    for (dest, dt), idxs in sorted(grouped.items()):
        idx = max(idxs)
        out.append({
            "travel_date": dt,
            "dest": dest,
            "crowd_index": idx,
            "crowd_level": level(idx),
            "computed_at": now,
        })
    return out


# ---------------- 天气分类评分（雪/雨区别对待） ----------------
SNOW_CODES = {71, 73, 75, 77, 85, 86}          # 降雪类
RAIN_CODES = {51, 53, 55, 56, 57, 61, 63, 80, 81}   # 小到中雨/冻雨
HEAVY_CODES = {65, 66, 67, 82, 95, 96, 99}     # 大雨/雷暴/极端


def weather_flag(code, dest_tags: list[str] | None = None, month: int | None = None) -> dict:
    """把天气码分类成 (标签, 惩罚 0~1)。惩罚为负表示加分（如自然型目的地降雪）。

    - 降雪对"自然"型目的地（冬季）是卖点，不减分反而加；
    - 对城市型是出行不便，轻度减分；
    - 降雨一律减分，强降雨/雷暴重减。
    """
    tags = dest_tags or []
    winter = (month in (11, 12, 1, 2, 3)) if month else True
    code = int(code) if code is not None else None
    if code is None:
        return {"flag": "", "penalty": 0.0}
    if code in HEAVY_CODES:
        return {"flag": "强降雨/雷暴", "penalty": 0.6}
    if code in SNOW_CODES:
        if "自然" in tags and winter:
            return {"flag": "降雪·观景加分", "penalty": -0.15}
        return {"flag": "降雪·路面湿滑", "penalty": 0.15}
    if code in RAIN_CODES:
        return {"flag": "降雨", "penalty": 0.35}
    return {"flag": "", "penalty": 0.0}


# ---------------- 假期/周末拥挤放大系数 ----------------
# 背景：拥挤指数来自余票压力与热度反演，两者在假期都会系统性低估
#（淡季余票 0 → 指数 0，看不出假期差异）。对不同假期乘不同倍数，
# 周末小倍数；乘法保序——平日无压力的目的地乘完仍不凸显。
#
# 数据来源与局限（2026-11-04 复核）：
# 参照长白山 2025 全域真值（管委会通报，全年 1201.61 万人次）：
#   春节 1.77 / 五一 1.79 / 端午 1.54 / 国庆中秋 2.46（假期日均 ÷ 全年日均）
# 逐项对照：春节 1.8≈1.77、五一 1.9 vs 1.79(+6%)、端午 1.4 vs 1.54(-9%)、国庆 2.2 vs 2.46(-11%)。
# 元旦/清明/中秋无对应真值，为按假期长度插值的经验值。
# 注意：真值仅长白山一个目的地、一个年份，且是「全域」口径（含景区外商圈民宿），
# 未逐目的地校准；因此这些倍数是**量级参照**，不是精确标定，误差可达 ±20%~30%。
HOLIDAY_WINDOWS = {
    # (起始月, 日, 结束月, 日, 倍数)
    (10, 1, 10, 8, 2.2),    # 国庆（8天，最挤）
    (12, 31, 1, 2, 1.6),    # 元旦（跨年小长假）
    (4, 4, 4, 6, 1.5),      # 清明
    (5, 1, 5, 5, 1.9),      # 五一
    (6, 12, 6, 14, 1.4),    # 端午（2027 参考）
    (9, 15, 9, 17, 1.5),    # 中秋（2027 参考）
    (2, 5, 2, 11, 1.8),     # 春节（2027，出行集中但旅游客流次于国庆）
}
WEEKEND_MULT = {4: 1.25, 5: 1.25, 6: 1.05}   # 周五/周六 1.25，周日 1.05


def holiday_multiplier(d) -> float:
    """给定 date，返回拥挤度放大系数。假期 > 周末，取 max。"""
    m = (d.month, d.day)
    for m1, d1, m2, d2, k in HOLIDAY_WINDOWS:
        if (m1, d1) <= (m2, d2):          # 同年窗口
            if (m1, d1) <= m <= (m2, d2):
                return k
        else:                              # 跨年窗口（如元旦 12/31~1/2）
            if m >= (m1, d1) or m <= (m2, d2):
                return k
    return WEEKEND_MULT.get(d.weekday(), 1.0)


# ---------------- 热闹度 / 清静度：同一份人流数据的两种读法 ----------------
# 背景（2026-12 老师反馈）：不是所有人都想躲人。热闹有热闹的理由——活动多、
# 氛围足、深夜也有得吃；清静有清静的好处——能放空、好拍照、花钱少。
# 所以"人多"不该是单调的减分项，而应该是**中性事实**，由用户意图决定它的正负。
#
# 两个指标用的是同一批数据，只是读取方向相反：
#   热闹度 vitality = 抖音内容热度 + 玩法密度（夜生活/演出/美食）+ 客流强度
#   清静度 serenity = 空（1-拥挤）+ 清静资产 + 天气舒适
# 抖音指数在这里第一次真正派上用场：它量的不是"要去的人"，而是"有多少内容/玩法"。

def minmax(vals: dict[str, float]) -> dict[str, float]:
    """跨目的地 min-max 归一。量纲不同的热度必须先归一才能相加。"""
    xs = [v for v in vals.values() if v is not None]
    if len(xs) < 2:
        return {k: 0.5 for k in vals}
    lo, hi = min(xs), max(xs)
    if hi - lo < 1e-9:
        return {k: 0.5 for k in vals}
    return {k: max(0.0, min(1.0, (v - lo) / (hi - lo))) for k, v in vals.items()}


def log_minmax(vals: dict[str, float]) -> dict[str, float]:
    """先取对数再归一。

    抖音指数的量级差太悬殊（长白山 9.9 万、吉林市 300 出头，差 300 倍），
    直接 min-max 会让一个极端值把其余 5 个全部压成 0，等于只看得见一个目的地。
    取 log 后 300→5.7、9.9万→11.5，差距被压缩到 2 倍量级，排序仍然保留，
    但不会再出现"一家独大、五家归零"。
    """
    import math
    xs = [v for v in vals.values() if v and v > 0]
    if len(xs) < 2:
        return {k: 0.5 for k in vals}
    logs = {k: math.log(v) for k, v in vals.items() if v and v > 0}
    lo, hi = min(logs.values()), max(logs.values())
    if hi - lo < 1e-9:
        return {k: 0.5 for k in vals}
    out = {k: max(0.0, min(1.0, (lv - lo) / (hi - lo))) for k, lv in logs.items()}
    for k in vals:
        out.setdefault(k, 0.0)
    return out


def lively_asset(vibe: dict) -> float:
    """玩法密度：夜生活 40% + 演出/节庆 35% + 美食 25%。"""
    v = vibe or {}
    return round(0.40 * v.get("nightlife", 0.3) + 0.35 * v.get("events", 0.3)
                 + 0.25 * v.get("food", 0.3), 4)


def vitality(douyin_norm: float, vibe: dict, crowd_index: float) -> float:
    """热闹度 0~1。

    玩法密度 50%——夜生活/演出/美食的供给，是"热闹"的物理基础，最该占大头；
    抖音内容热度 30%——有人拍、有人传，说明"有东西可玩"，但它也包含"打卡型"景区，
            所以只做辅助，不让单一爆款把排序带偏；
    客流 20%——真有人去才热闹得起来，这是"人多"唯一的正面用法。
    """
    crowd_norm = max(0.0, min(1.0, crowd_index / 0.8)) if crowd_index >= 0 else 0.5
    return round(0.50 * lively_asset(vibe) + 0.30 * douyin_norm + 0.20 * crowd_norm, 4)


def serenity(vibe: dict, crowd_index: float, weather_penalty: float = 0.0) -> float:
    """清静度 0~1。

    清静资产 45%（山/湖/古镇——人多也躲得开，这才是"能清静"的底子）；
    空 40%（1-拥挤，最直接的"没人"信号）；
    天气 15%（下雨会毁掉户外清静）。

    为什么把"空"从 50% 降到 40%：淡季 12306 全线有票，所有城市的拥挤项都接近满分，
    沈阳这种大城市会被算成"很清静"——这显然不对。清静不只是"没人抢票"，
    更是"有没有地方可躲"，所以资产项权重要压过客流项。
    """
    v = vibe or {}
    crowd_norm = max(0.0, min(1.0, crowd_index / 0.8)) if crowd_index >= 0 else 0.5
    wx_ok = max(0.0, min(1.0, 1 - weather_penalty))
    return round(0.40 * (1 - crowd_norm) + 0.45 * v.get("quiet", 0.5) + 0.15 * wx_ok, 4)


def mood_label(v: float, s: float) -> str:
    """给目的地贴一个"偏哪一头"的标签。

    注意不能用 v 和 s 直接相减比较：淡季全城都松散，清静度的基线天然偏高
    （拥挤项接近满分），减出来的差会集体偏向清静。所以改成绝对阈值判断。
    """
    if v >= 0.55 and s >= 0.72:
        return "两头都占"
    if v >= 0.55:
        return "偏热闹"
    if s >= 0.72:
        return "偏清静"
    return "两头都一般"


def mood_match(mood: str, v: float, s: float) -> tuple[float, str]:
    """把两个指标压成一个匹配度，并给出"这地方偏哪一头"的标签。

    lively / quiet 直接取对应指标；
    balanced 取"极化程度" 0.5+0.5×|v-s|：要么特别热闹、要么特别清静的地方
    排前面，不温不火的中间地带排后面——没有偏好时，"有个性"本身就是价值。
    """
    if mood == "lively":
        return round(v, 4), mood_label(v, s)
    if mood == "quiet":
        return round(s, 4), mood_label(v, s)
    return round(0.5 + 0.5 * abs(v - s), 4), mood_label(v, s)


def reasons(vibe: dict, v: float, s: float, level_text: str,
            cost: int, budget: int, rain: float, mood: str, name: str = "") -> tuple[list[str], list[str]]:
    """把分数翻译成人话：每条推荐都要说清"好在哪"和"代价是什么"。

    不写死文案，全部按数据阈值生成——换目的地、换季节都成立。
    这是"热闹不是缺点"最直接的体现：同一个目的地，在两种心情下
    会得到不同的正面理由（热闹时说活动多，清静时说不用排队）。
    """
    pros: list[str] = []
    cons: list[str] = []
    if mood == "lively":
        if vibe.get("events", 0) >= 0.75:
            pros.append("演出/节庆集中，周末档期密")
        if vibe.get("nightlife", 0) >= 0.7:
            pros.append("夜生活足，晚上 10 点后还有得逛")
        if vibe.get("food", 0) >= 0.8:
            pros.append("美食密集，适合边走边吃")
        if v >= 0.6 and not pros:
            pros.append(f"热闹度 {v:.2f}，人气和玩法都够")
        if not pros:
            pros.append(f"人流压力小，{name}适合慢慢逛" if v < 0.4 else "人气适中，不算冷清")
        if level_text in ("拥挤", "很挤"):
            cons.append(f"拥挤等级「{level_text}」，热门点位要排队")
        if cost > budget:
            cons.append(f"比预算高 ¥{cost - budget}")
        if rain >= 50:
            cons.append(f"降雨概率 {rain:.0f}%")
        if not cons:
            cons.append("人流适中，热闹但不至于挤")
    elif mood == "quiet":
        if s >= 0.65:
            pros.append(f"清静度 {s:.2f}，能放空、拍照不用躲人")
        if level_text in ("舒适", "较舒适"):
            pros.append(f"拥挤「{level_text}」，边走边停不用排队")
        if cost <= budget:
            pros.append(f"¥{cost} 在预算内，住宿也便宜")
        if vibe.get("nightlife", 0.5) < 0.4:
            cons.append("晚上 8 点后基本没夜生活")
        if vibe.get("events", 0.5) < 0.35:
            cons.append("活动少，行程得自己安排")
        if rain >= 50:
            cons.append(f"降雨概率 {rain:.0f}%，户外清静打折")
        if not pros:
            pros.append("人流压力小，行程弹性大")
        if not cons:
            cons.append("配套一般，别指望太多可选项")
    else:
        if v - s >= 0.1:
            pros.append(f"偏热闹（热闹度 {v:.2f}）：活动、夜宵都齐")
            cons.append("人多，需要提前订票和位子")
        elif s - v >= 0.1:
            pros.append(f"偏清静（清静度 {s:.2f}）：适合什么都不干")
            cons.append("可玩的项目少，适合短停")
        else:
            pros.append("热闹与清静都不极端，容错高")
            cons.append("没有特别突出的亮点")
        if cost > budget:
            cons.append(f"比预算高 ¥{cost - budget}")
    return pros[:3], cons[:3]
