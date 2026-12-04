"""自动报价工具函数。独立模块，避免 auto_quote ↔ quote_analyzer 循环依赖。

内容：focus 窗口过滤、空壳 scene 检测、剥 VIN/OE 正则。
被 auto_quote.py 和 quote_analyzer.py 共同使用。
"""
import logging
import re
from datetime import timedelta

from backend.models.message import Message
from backend.services.text_utils import normalize_spaced_digits

log = logging.getLogger(__name__)

# focus 时间窗常量
NEW_MSG_FOCUS_WINDOW_MINUTES = 60


def _all_scenes_shell(scenes) -> bool:
    """所有 scene 都缺 part_name → 空壳（只有 VIN/OE 没配件名）。"""
    if not scenes:
        return False
    return all(
        not (s.get("part_name") or "").strip()
        for s in scenes
    )


# 剥 VIN（17 位大写字母+数字，不含 O/I/Q）
_STRIP_VIN_RE = re.compile(r'[A-HJ-NPR-Z0-9]{17}', re.IGNORECASE)
# 剥带前缀的号码（LR025632、GDB12345）
_STRIP_OEM_PREFIX_RE = re.compile(r'\b[A-Z]{1,4}\d{5,}\b', re.IGNORECASE)
# 剥纯数字（≥6 位）
_STRIP_OEM_DIGITS_RE = re.compile(r'\b\d{6,}\b')
# 剥品牌车型词（避免把"宝马 530Li"误判成配件名）
_BRAND_CAR_WORDS = frozenset({
    '宝马', '奔驰', '奥迪', '大众', '丰田', '保时捷', '路虎', '沃尔沃',
    '本田', '日产', '福特', '别克', '雪佛兰', '凯迪拉克', '雷克萨斯',
    '英菲尼迪', '讴歌', '马自达', '斯巴鲁', '三菱', '现代', '起亚', '双龙',
    'MINI', 'Jeep', '特斯拉', '理想', '蔚来', '小鹏', '问界', '方程豹',
    '轿车', 'SUV', '越野车', 'MPV', '皮卡', '跑车', '新能源车', '电车', '混动',
    'VIN', '车架号', '年份', '排量', '手自一体', '自动', '手动',
})


def _strip_noise_line(line: str) -> str:
    """剥一行里的 VIN/OE/纯数字/品牌车型，剩下的就是可能的配件名片段。

    先做空格归一化（"264 200 3201" → "2642003201"），否则带空格的号码会残留
    导致 _has_part_text_in_window 误判（号码数字被当成配件名的一部分）。
    """
    cur = normalize_spaced_digits(line)
    for pat in (_STRIP_VIN_RE, _STRIP_OEM_PREFIX_RE, _STRIP_OEM_DIGITS_RE):
        cur = pat.sub(' ', cur)
    for w in sorted(_BRAND_CAR_WORDS, key=len, reverse=True):
        cur = re.sub(re.escape(w), ' ', cur, flags=re.IGNORECASE)
    cur = re.sub(r'^[\s]*[★☆]?[\s]*\d{1,2}[\s]*[、\.．]\s*', '', cur)
    cur = re.sub(r'[①②③④⑤⑥⑦⑧⑨⑩]+', ' ', cur)
    cur = re.sub(r'[（(][^)）]*[)）]', ' ', cur)
    return cur.strip()


def _has_part_text_in_window(messages, focus_ids) -> bool:
    """窗口里有没有"像配件名的中文短词"（后缀表漏的缩写）。"""
    for m in messages:
        if m.id not in focus_ids:
            continue
        if m.direction != Message.DIR_IN or m.msg_type != Message.MSG_TEXT:
            continue
        for raw_line in (m.content or "").splitlines():
            cleaned = _strip_noise_line(raw_line)
            hit = re.search(r'[\u4e00-\u9fa5]{2,4}', cleaned)
            if hit:
                return True
    return False


def _filter_focus_by_time(new_msgs, source="hook") -> set:
    """new_msgs → focus_ids：只保留"最新 IN 消息往前 60min"窗口内的 IN 消息。

    锚点永远用"这批新消息里最新那条客户消息的时间"——不管 source 是 hook 还是 sweep。
    扫/不扫由上层 sweep_missed_quotes 的时间门槛控制（当前时间往前 60min 才触发），
    focus 窗口本身不区分来源。
    """
    in_msgs = [m for m in new_msgs if m.direction == Message.DIR_IN]
    if not in_msgs:
        return set()

    anchor_time = max(m.create_time for m in in_msgs)
    cutoff = anchor_time - timedelta(minutes=NEW_MSG_FOCUS_WINDOW_MINUTES)

    focus = set()
    skipped = 0
    for m in in_msgs:
        if m.create_time >= cutoff:
            focus.add(m.id)
        else:
            skipped += 1

    if skipped:
        log.info(
            "focus 时间过滤 source=%s anchor=%s cutoff=%s 保留=%d 跳过=%d",
            source, anchor_time, cutoff, len(focus), skipped,
        )
    return focus
