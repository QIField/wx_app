"""拼音工具：后端 pypinyin 统一预计算，前端零依赖。

所有搜索框（会话列表/通讯录/账号管理/群成员 @提及）共用，
出参统一携带 pinyin（全拼）/ initials（首字母）两个字段，
前端 matchKeyword 直接把它们当普通字段匹配即可。

v1.1 优化：新增 pinyin_all(name) —— 一次调 lazy_pinyin 拿到 tokens，
派生 full_pinyin / initials / pinyin_tokens，三个结果一次算完。
list_conversations 的 names_seen 预计算直接用它，原来每个唯一名字
调 3 次 pypinyin → 现在只调 1 次，省 2/3 调用量。
"""
import functools
from pypinyin import lazy_pinyin, Style


@functools.lru_cache(maxsize=4096)
def pinyin_all(name):
    """一次计算三元组 (full_pinyin, pinyin_tokens, initials)，lru_cache 命中零开销。"""
    if not name:
        return "", [], ""
    tokens = lazy_pinyin(name)
    toks_lower = [t.lower() for t in tokens]
    full = "".join(toks_lower)
    initials = "".join(toks_lower[i][0] for i in range(len(toks_lower)) if toks_lower[i])
    return full, toks_lower, initials


def full_pinyin(name):
    """中文名 → 全拼小写（如 张峰 → zhangfeng）；空名/None 返回空串。"""
    return pinyin_all(name)[0]


def initials(name):
    """中文名 → 拼音首字母小写（如 张峰 → zf）；空名/None 返回空串。"""
    return pinyin_all(name)[2]


def pinyin_tokens(name):
    """中文名 → 逐字拼音 token 列表（小写，如 张峰 → ['zhang','feng']）。"""
    return pinyin_all(name)[1]


def pinyin_hit(tokens, kw):
    """拼音命中（字边界对齐）：kw 必须从某个字的拼音**开头**连续拼出。

    张峰 ['zhang','feng']：zhang / zhangfeng / feng 命中（feng 从"峰"的拼音开头起）；
    housheng 对 杭州圣驰 ['hang','zhou','sheng','chi'] 不命中（起点落在 zhou 字中间）。
    """
    if not kw or not tokens:
        return False
    n = len(kw)
    for i in range(len(tokens)):
        seg = ""
        for t in tokens[i:]:
            seg += t
            if len(seg) >= n:
                # 前缀已定：相等即命中，否则再拼也不会命中
                if seg.startswith(kw):
                    return True
                break
    return False


def letter(name):
    """排序字母：首字拼音首字母大写；非 A-Z（数字/符号/未解析）归入 #。"""
    if not name:
        return "#"
    ch = (initials(name)[:1] or name[:1]).upper()
    return ch if "A" <= ch <= "Z" else "#"
