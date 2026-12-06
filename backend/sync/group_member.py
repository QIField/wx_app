"""群成员资料：memberList 落库、发送者资料解析、缺头像批量补拉。

昵称来自 chatroom_info.memberList（群资料收割时顺带落库）；头像该接口不返回，
对缺额成员批量调 brief_info 补齐（实测对非好友群成员有效）。

兜底（2026-12-06 新增）：部分老群 chatroom_info / chatroom_member_list
不返回 memberList，GroupMember 永远为空 → 消息发言人退回匿名。
此时从消息表挖 sender_wxid → chatroom_member_detail 补全昵称+头像+备注。
"""
from backend.extensions import db
from backend.models.conversation import Conversation
from backend.models.group_member import GroupMember
from backend.services import anonymize
from backend.sync.friend_profile import query_brief_infos
from backend.sync.roster import reconcile

AVATAR_BATCH = 40    # 每轮最多补 40 个成员头像（brief_info 20/次，分两次调用）
BRIEF_BATCH = 20     # brief_info 单次 wxid 上限（中间方文档约定），补拉按此分批下发
MAX_AVATAR_FAILS = 5  # 同一成员连续拿不到头像的次数上限，达到后跳过（进程重启清零）
DETAIL_BATCH = 20    # chatroom_member_detail 单次最多 20 个 wxid（中间方文档约定）
DETAIL_MEMBER_LIMIT = 50  # 每群兜底最多补 50 个活跃发言人（消息表里 sender_wxid 去重）

# (openid, wxid) -> 连续补拉失败次数（内存即可，参照 group_profile._fail_counts 同款约定）
_avatar_fails = {}


def reset_avatar_fails():
    """清空补拉失败计数（单测用；生产随进程重启自然清零）。"""
    _avatar_fails.clear()


def save_members(openid, chatroom_wxid, members):
    """memberList 全量对齐：新增/复活成员，退群成员标记 deleted_at。

    memberList 是群的权威名册，为空时直接返回，避免接口偶发空数组
    把整群成员误标为已删除。
    """
    rows = [m for m in members or [] if isinstance(m, dict) and m.get("wxid")]
    if not rows:
        return False
    by_wxid = {m["wxid"]: m for m in rows}
    existing = {
        gm.wxid: gm
        for gm in GroupMember.query.filter_by(
            openid=openid, chatroom_wxid=chatroom_wxid
        ).all()
    }
    created, changed = reconcile(existing, list(by_wxid))
    for wxid in created:
        db.session.add(GroupMember(
            openid=openid, chatroom_wxid=chatroom_wxid,
            wxid=wxid,
            nickname=by_wxid[wxid].get("nickname") or None,
            member_remark=by_wxid[wxid].get("member_remark") or None,
            avatar=by_wxid[wxid].get("avatar") or None,
        ))
    for wxid, m in by_wxid.items():
        row = existing.get(wxid)
        if row is None:
            continue
        # 只补空值，不覆盖已有值（成员改了备注不应该被覆盖回来）
        if not row.nickname and m.get("nickname"):
            row.nickname = m["nickname"]
            changed = True
        if not row.member_remark and m.get("member_remark"):
            row.member_remark = m["member_remark"]
            changed = True
        if not row.avatar and m.get("avatar"):
            row.avatar = m["avatar"]
            changed = True
    return changed or bool(created)


def fill_members_via_detail(openid, chatroom_wxid, limit=DETAIL_MEMBER_LIMIT):
    """chatroom_info 没返回 memberList 时的兜底：
    消息表挖 sender_wxid → chatroom_member_detail → 返回 members 列表。

    返回格式和 chatroom_info.memberList 解析后一致：
        [{'wxid', 'nickname', 'avatar', 'member_remark'}, ...]
    返回空列表表示没挖到 wxid 或接口全部失败。

    触发时机：apply_group_info / refresh_groups_now 里 info 有值但 members 空。
    """
    from datetime import timedelta

    from backend.adapter import client
    from backend.models.message import Message
    from backend.sync.task_query import (
        new_task_uuid,
        pick,
        query_record,
        unwrap_result,
    )

    # 1. 扫消息表挖 sender_wxid（近 30 天，去重，按最新发言倒序取 limit 条）
    conv = Conversation.query.filter_by(openid=openid, wxid=chatroom_wxid).first()
    if not conv:
        return []
    cutoff = conv.last_msg_at - timedelta(days=30) if conv.last_msg_at else None
    q = (
        db.session.query(Message.sender_wxid)
        .filter_by(conversation_id=conv.id, deleted_at=None)
        .filter(Message.sender_wxid.isnot(None))
    )
    if cutoff is not None:
        q = q.filter(Message.create_time >= cutoff)
    # 去重 + 按最新发言倒序
    wxid_rows = q.distinct(Message.sender_wxid).order_by(Message.create_time.desc()).limit(limit).all()
    wxids = [row[0] for row in wxid_rows if row[0]]
    if not wxids:
        return []

    # 2. 按 DETAIL_BATCH 分批调 chatroom_member_detail
    members = []
    for i in range(0, len(wxids), DETAIL_BATCH):
        chunk = wxids[i:i + DETAIL_BATCH]
        tu = new_task_uuid()
        try:
            client.call(
                "group_api", "chatroom_member_detail",
                {"chatroom_id": chatroom_wxid, "member_wxids": ",".join(chunk)},
                tu, openid=openid or "",
            )
            record = query_record("group_api", "get_chatroom_member_detail", tu, openid, retries=3)
        except Exception:  # noqa: BLE001 单批失败不影响其他批
            continue
        if not record:
            continue
        data_raw = unwrap_result(record)
        if not isinstance(data_raw, list):
            continue
        for item in data_raw:
            if not isinstance(item, dict):
                continue
            wid = item.get("userName") or item.get("wxid")
            if not wid:
                continue
            nickname = pick(item, ("nickName", "nickname", "displayName"))
            if not nickname:
                continue  # 没昵称等于没拿到有效资料，跳过避免污染
            members.append({
                "wxid": wid,
                "nickname": nickname,
                "member_remark": pick(item, ("remark",)) or None,
                "avatar": pick(item, ("bigHeadImgUrl", "smallHeadImgUrl")) or None,
            })
    return members


def sender_map_for(conv, wxids):
    """会话发言人的昵称/头像映射；单聊返回空（发言人即会话对方，走会话头像）。

    消息 API 与 WS 广播共用：存库 sender_name 是 wxid 原文，展示前统一在此解析。
    """
    if conv.chat_type != Conversation.CHAT_GROUP:
        return {}
    return sender_profiles(conv.openid, conv.wxid, wxids)


def sender_profiles(openid, chatroom_wxid, wxids):
    """批量查群成员资料 → {wxid: {member_remark, nickname, avatar}}；
    查不到的成员不在结果里。

    兜底策略（2026-12-06 新增）：chatroom_info 对部分老群不返回 memberList，
    导致 GroupMember 为空——此时用 Contact 通讯录的 name/avatar 兜底，
    让发言人至少能显示昵称，不会全部退回 wxid 原文。
    """
    ids = [w for w in set(wxids or []) if w]
    if not ids:
        return {}
    rows = (
        GroupMember.query.filter_by(openid=openid, chatroom_wxid=chatroom_wxid,
                                   deleted_at=None)
        .filter(GroupMember.wxid.in_(ids))
        .all()
    )
    result = {
        r.wxid: {"member_remark": r.member_remark, "nickname": r.nickname, "avatar": r.avatar}
        for r in rows
    }
    # Contact 兜底：GroupMember 查不到的 wxids → 通讯录里找好友条目补 nickname/avatar
    miss = [w for w in ids if w not in result]
    if miss:
        from backend.models.contact import Contact

        contacts = (
            Contact.query.filter(
                Contact.openid == openid,
                Contact.deleted_at.is_(None),
                Contact.type == Contact.TYPE_FRIEND,
                Contact.wxid.in_(miss),
            )
            .all()
        )
        for c in contacts:
            result[c.wxid] = {
                "member_remark": None,
                "nickname": c.name,
                "avatar": c.avatar,
            }
    return result


def display_name_of_profile(profile):
    """群成员资料 → 展示名（不脱敏，只做优先级提取）。

    优先级：member_remark > nickname，两者都空返回 None。
    脱敏与兜底（匿名标识 / wxid）由调用方负责——不同场景的兜底策略不同：
    消息气泡要匿名化，sysmsg 灰条直接展示 wxid 也可接受。
    """
    if not profile:
        return None
    remark = (profile.get("member_remark") or "").strip()
    if remark:
        return remark
    nickname = (profile.get("nickname") or "").strip()
    return nickname or None


def sender_view(wxid, info=None, snapshot_name=None):
    """发言人展示字段唯一拼装点（HTTP 消息 API 与 WS 广播共用，防两处口径漂移）。

    展示优先级：群内备注(member_remark) > 群内昵称(nickname) > 快照名 > 匿名标识。
    脱敏契约：出参绝不含 wxid 原文；昵称与快照都未解析才算真匿名
    （sender_anon 显式标记），@openim 等"有名字没头像"的成员不算匿名，
    前端走名称首字兜底而不是匿名图标。
    """
    nickname = anonymize.resolved_name(display_name_of_profile(info), wxid)
    snapshot = anonymize.resolved_name(snapshot_name, wxid)
    return {
        "sender_name": nickname or snapshot or anonymize.anon_label(wxid),
        "sender_avatar": (info or {}).get("avatar") if nickname else None,
        "sender_anon": not nickname and not snapshot,
        "sender_alias": anonymize.alias_of(wxid),
    }


def refresh_avatars_of_device(openid, chatroom_wxid=None, batch=AVATAR_BATCH):
    """补拉缺头像的群成员：批量 brief_info 补头像（实测对非好友有效）。

    chatroom_wxid 传入时只补该群（消息触发路径，收割后立即补），
    缺省补该设备全部缺额（30 分钟兜底轮）。返回是否有更新（供调用方广播）。

    防队列头饥饿（2026-11-13 排查根因）：brief_info 对 @openim 企业互联账号
    等特殊成员永远不返回头像，这类行按 id 排序长期霸占批次前段——实测曾把
    每轮 40 个名额吃掉 28 个、队列头成员被重复请求 193 次。故对连续
    MAX_AVATAR_FAILS 次补不到的成员跳过，把名额让给后面补得到的成员。
    """
    q = GroupMember.query.filter(
        GroupMember.openid == openid,
        GroupMember.deleted_at.is_(None),
        GroupMember.avatar.is_(None),
    )
    if chatroom_wxid:
        q = q.filter(GroupMember.chatroom_wxid == chatroom_wxid)
    targets = []
    for row in q.order_by(GroupMember.id).all():  # 缺额千级，全量遍历成本可忽略
        if _avatar_fails.get((openid, row.wxid), 0) >= MAX_AVATAR_FAILS:
            continue  # 已判死的名额：跳过，不占本轮批次
        targets.append(row)
        if len(targets) >= batch:
            break
    if not targets:
        return False
    # brief_info 单次 ≤20 个 wxid（文档约定，超限可能被中间方截断）：按 BRIEF_BATCH 分批
    infos = {}
    for i in range(0, len(targets), BRIEF_BATCH):
        chunk = [t.wxid for t in targets[i:i + BRIEF_BATCH]]
        infos.update(query_brief_infos(chunk, openid))
    changed = False
    for row in targets:
        info = infos.get(row.wxid) or {}
        if info.get("head_img_url"):
            _avatar_fails.pop((openid, row.wxid), None)  # 成功即清零
            row.avatar = info["head_img_url"]
            changed = True
        else:
            # 中间方没返回记录或没带头像：连续失败 +1，达到上限后后续轮跳过
            key = (openid, row.wxid)
            _avatar_fails[key] = _avatar_fails.get(key, 0) + 1
        if info.get("nickname") and not row.nickname:
            row.nickname = info["nickname"]
            changed = True
    return changed


# ---------- 群成员 remark 兜底同步 ----------

REMARK_GROUP_LIMIT = 3    # 每轮最多同步 3 个群的成员 remark（chatroom_member_detail 成本较高）
REMARK_BATCH = 20          # chatroom_member_detail 单次最多 20 个 wxid（中间方文档约定）


def sync_member_remarks(openid=None):
    """兜底轮：调 chatroom_member_detail 给 GroupMember.member_remark 补值。

    - openid 传入时只处理该设备的群；缺省处理全部设备
    - 只处理 member_remark 为空的群（已有值跳过，避免覆盖）
    - 每轮最多 3 个群 × 每群 20 个成员，后续轮续跑
    """
    from backend.sync.task_query import (
        as_dict,
        new_task_uuid,
        pick,
        query_record,
        unwrap_result,
    )
    from backend.adapter import client
    from backend.services.devices import pollable_devices

    devices = [openid] if openid else list(pollable_devices())
    total_changed = False
    for dev_openid in devices:
        rows = GroupMember.query.filter(
            GroupMember.openid == dev_openid,
            GroupMember.deleted_at.is_(None),
            GroupMember.member_remark.is_(None),
        ).all()
        if not rows:
            continue
        # 按群去重取前 N 个群（每群取首批成员）
        group_batches = {}  # chatroom_wxid -> [wxids...]
        for r in rows:
            group_batches.setdefault(r.chatroom_wxid, []).append(r.wxid)
            if len(group_batches) >= REMARK_GROUP_LIMIT:
                break

        changed_this = False
        for chatroom_wxid, wxids in list(group_batches.items())[:REMARK_GROUP_LIMIT]:
            chunk = wxids[:REMARK_BATCH]
            if not chunk:
                continue
            tu = new_task_uuid()
            try:
                client.call(
                    "group_api", "chatroom_member_detail",
                    {"chatroom_id": chatroom_wxid, "member_wxids": ",".join(chunk)},
                    tu, openid=dev_openid or "",
                )
                record = query_record("group_api", "get_chatroom_member_detail", tu, dev_openid)
            except Exception:  # noqa: BLE001 单群失败不影响其他群
                continue
            if not record:
                continue
            data_raw = unwrap_result(record)
            if not isinstance(data_raw, list):
                continue
            # wxid → remark
            wxid_remark = {}
            for item in data_raw:
                if not isinstance(item, dict):
                    continue
                wid = item.get("userName") or item.get("wxid")
                remark = pick(item, ("remark",))
                if wid and remark:
                    wxid_remark[wid] = remark
            if not wxid_remark:
                continue
            for r in rows:
                if r.chatroom_wxid != chatroom_wxid or not r.member_remark:
                    continue
            # 重新查本群需要补 remark 的行（上面 rows 可能已在本轮被其他群变更了）
            group_rows = GroupMember.query.filter_by(
                openid=dev_openid, chatroom_wxid=chatroom_wxid, deleted_at=None, member_remark=None,
            ).filter(GroupMember.wxid.in_(chunk)).all()
            for row in group_rows:
                remark = wxid_remark.get(row.wxid)
                if remark:
                    row.member_remark = remark
                    changed_this = True
        if changed_this:
            db.session.commit()
            total_changed = True
    return total_changed
