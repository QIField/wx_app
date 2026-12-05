"""自动报价工具函数。独立模块，避免 auto_quote ↔ quote_analyzer 循环依赖。

内容：
  1. focus 窗口过滤、空壳 scene 检测、剥 VIN/OE 正则
  2. auto_quote_enabled 开关查询（入口层 + 分析层共用）
  3. AI 兜底后处理：_msg_id 关联 + 报价话术过滤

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


# ---------- auto_quote_enabled 开关查询 ----------

def _check_auto_quote_enabled(wxid, scope, openid=None):
    """查询指定联系人/群的 auto_quote_enabled 开关。

    查 ContactRemarkConfig：scope_type + target_wxid + openid 精确命中；
    openid 为空或没匹配 → 兼容迁移过渡（openid 为 NULL 的旧行）。
    完全无记录或开关值为 False → 返回 False。

    入口层 auto_quote._remark_enabled 和分析层 quote_analyzer 兜底共用此函数，
    避免两处各自写一遍同样的查询逻辑。
    """
    from backend.models.contact_remark_config import ContactRemarkConfig
    q = ContactRemarkConfig.query.filter_by(
        scope_type=scope, target_wxid=wxid, deleted_at=None,
    )
    row = None
    if openid:
        row = q.filter(ContactRemarkConfig.openid == openid).first()
    if row is None:
        row = q.filter(ContactRemarkConfig.openid.is_(None)).first()
    return bool(row.auto_quote_enabled) if row else False


# ---------- AI 兜底后处理 ----------

def _attach_msg_id_to_scenes(scenes, messages, focus_ids):
    """给 scenes 补上 _msg_id（AI 兜底返回的没有这个字段）。

    rule_extract 路径在生成 scene 时已经显式 set 了 _msg_id。
    但 AI 兜底（extract_parts）返回的 scenes 不含 message.id——传给 AI 的
    chat_content 只带了时间/昵称/标签/内容，没传 id，AI 也回不出来。

    策略（从精确到宽松）：
      1. scene.inquiry_content 是某条 IN 消息 content 的子串 → 精确命中
      2. scene 含 OE 号（6+位数字）且某条 IN 消息也含相同 OE → OE 匹配
      3. 以上都找不到 → 关联到 focus IN 中 id 最小的那条（最早的新询价）

    同一条消息被多个 scene 关联是允许的（一条消息可拆成多个 scene）。
    """
    if not scenes:
        return scenes

    # focus 里的 IN 消息（候选池）
    focus_ins = [
        m for m in messages
        if m.direction == Message.DIR_IN
        and (focus_ids is None or m.id in focus_ids)
    ]
    # 没有 focus IN → 退回全窗口 IN 消息
    candidates = focus_ins or [m for m in messages if m.direction == Message.DIR_IN]
    if not candidates:
        return scenes

    def _norm(s):
        return re.sub(r'\s+', '', (s or ''))

    for s in scenes:
        if s.get('_msg_id'):
            continue  # rule_extract 已经加过了

        ic_norm = _norm(s.get('inquiry_content'))
        matched = None

        # 1. 子串匹配（双向）
        if ic_norm:
            for m in candidates:
                m_norm = _norm(m.content)
                if ic_norm and (ic_norm in m_norm or m_norm in ic_norm):
                    matched = m
                    break

        # 2. OE 号匹配（scene 的 6+ 位数字在某条消息里也存在）
        if matched is None and ic_norm:
            scene_digits = set(re.findall(r'\d{6,}', ic_norm))
            if scene_digits:
                for m in candidates:
                    msg_digits = set(re.findall(r'\d{6,}', _norm(m.content)))
                    if scene_digits & msg_digits:
                        matched = m
                        break

        # 3. 兜底：最早的 focus IN 消息
        if matched is None:
            matched = min(candidates, key=lambda m: m.id)

        s['_msg_id'] = matched.id

    return scenes


def _filter_ai_quote_reply(scenes):
    """AI 兜底可能把报价话术当成询价 → 过滤掉。

    现有 _looks_like_quote_reply 只在"消息级别"做过滤（整条消息是报价话术才跳过），
    但 AI 兜底返回的 scene 可能把客户发来的报价转发文本、或者多消息拼接片段里的
    报价话术当成询价返回——这些 scene 的 inquiry_content 里含 ¥/￥+数字，
    但原始单条消息本身不是完整报价话术，所以消息级过滤漏过了。
    这里在 dispatch 前再兜一次 scene 级过滤。
    """
    from backend.services.rule_extract import _looks_like_quote_reply

    kept, filtered = [], []
    for s in scenes:
        if _looks_like_quote_reply(s.get('inquiry_content') or ''):
            filtered.append(s)
        else:
            kept.append(s)
    if filtered:
        log.info(
            "AI 兜底过滤掉 %d 条报价话术场景 inquiry_content=%s",
            len(filtered), [s.get('inquiry_content', '')[:40] for s in filtered[:3]],
        )
    return kept
