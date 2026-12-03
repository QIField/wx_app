"""wxid → 真实昵称 公共解析模块。

Message 表存库时 sender_name 可能是 wxid 原文（中间方不提供昵称），
展示/落库前需要把 wxid 反查成真实昵称。这里提供统一口径：

  判断 wxid 原文 → Message.sender_name == Message.sender_wxid（数据库精确）
  反查链路       → GroupMember 群备注优先 → GroupMember 群昵称 → Contact.name 兜底

和 group_member.py 的区别：
  group_member.py 服务于消息 API/WS 广播场景，带匿名化脱敏；
  本模块服务于业务链路（询价落库、报价文本生成），不脱敏，要真实姓名。
"""
import re


# 正则（安全网）——无法用 Message 精确判断时的兜底
_WXID_RE = re.compile(r'^[a-zA-Z0-9_\-]+(@openim)?$')


def looks_like_wxid(s):
    """正则兜底：纯 ASCII → 可能是 wxid。"""
    if not s:
        return False
    return bool(_WXID_RE.match(s))


def is_name_wxid_masked(sender_name, sender_wxid):
    """数据库精确判断：Message.sender_name == sender_wxid → 解析失败，name 是 wxid 原文。"""
    if not sender_name or not sender_wxid:
        return False
    return sender_name == sender_wxid


def wxid_to_display_name(wxid, conversation_id=None):
    """wxid → 展示昵称（GroupMember 优先 → Contact 兜底）。

    群聊优先查 GroupMember（群备注 member_remark > 群昵称 nickname），
    因为群里的群备注比 Contact.name 更贴近客户实际身份；
    单聊或 GroupMember 没条目 → Contact.name 兜底。

    返回 None 表示找不到可展示的真实昵称。
    """
    if not wxid:
        return None
    from backend.extensions import db
    from backend.models.conversation import Conversation

    # 群聊优先 GroupMember
    if conversation_id:
        conv = db.session.get(Conversation, conversation_id)
        if conv and conv.wxid:
            from backend.models.group_member import GroupMember
            g = GroupMember.query.filter(
                GroupMember.chatroom_wxid == conv.wxid,
                GroupMember.wxid == wxid,
                GroupMember.deleted_at.is_(None),
            ).first()
            if g:
                dn = g.display_name.strip() if g.display_name else None
                if dn and dn != wxid:
                    return dn

    # Contact 兜底
    from backend.models.contact import Contact
    c = Contact.query.filter(Contact.wxid == wxid, Contact.deleted_at.is_(None)).first()
    if c and c.name:
        return c.name.strip()
    return None
