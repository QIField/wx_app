"""群资料解析：群名 + 群头像（两段流水线）。

本轮收割上一轮下发的结果（结果早已生成，秒级命中）+ 给缺资料的群补发
新任务，不同步等待中间方（结果约 4 秒内生成）。消息触发的立即补拉链路
（refresh_groups_now）由 profile_sync 门面编排，失败计数/流水线状态共享。
"""
from backend.adapter import client
from backend.extensions import db
from backend.models.conversation import Conversation
from backend.sync import group_member
from backend.sync.task_query import (
    as_dict,
    new_task_uuid,
    pick,
    query_record,
    query_record_once,
    unwrap_result,
)
from backend.ws.hub import broadcast

PROFILE_BATCH = 100   # 每轮最多下发 100 个群资料任务（下发很快；结果下轮收割）
MAX_FAIL_RETRY = 5    # 同一个 wxid 连续失败 5 次后放弃（进程重启清零）
GROUP_NOW_LIMIT = 3   # 消息触发的立即补拉：单轮最多同步等 3 个群（防阻塞收消息轮询）
GROUP_NOW_RETRIES = 10  # 立即补拉同步等待预算：10 次 × 2 秒 = 20 秒（实测延迟波动大）

_fail_counts = {}    # (openid, wxid) -> 连续失败次数（内存即可）
_pending = {}        # task_uuid -> (conversation_id, wxid, openid)：已下发待收割的群资料任务
_pending_fails = {}  # task_uuid -> 收割失败轮数（超 5 轮丢弃，防永久占坑）

# 名册兜底对账：活跃群周期性同步 memberList（防 sysmsg 丢失导致退群成员残留）
# (openid, wxid) → 上次 chatroom_info 下发时间戳；仅兜底使用，进程重启清零
_roster_sync_ts = {}
ROSTER_SYNC_CUTOFF = 3600   # 同一群兜底对账冷却期 1 小时


def missing_profile(conv):
    """资料是否缺失：群名/头像缺失，或群聊的成员名册还没落库。

    成员名册（group_member）是消息发言人昵称/头像的数据源，所以
    "资料看起来齐全但名册为空"的群也要算缺资料，触发 chatroom_info 补拉。
    """
    if conv.name in (None, "", conv.wxid) or not conv.avatar:
        return True
    if conv.chat_type != Conversation.CHAT_GROUP:
        return False
    from backend.models.group_member import GroupMember

    has_members = (
        db.session.query(GroupMember.id)
        .filter_by(openid=conv.openid, chatroom_wxid=conv.wxid, deleted_at=None)
        .first()
        is not None
    )
    return not has_members


def sync_group_names():
    collect_group_results()
    dispatch_group_tasks()


def collect_group_results(openid=None):
    """收割上一轮下发的任务：结果早已生成，单次查询即命中。

    openid 传入时只收割该设备的任务（登录增量路径），缺省收割全部。
    """
    done = []
    for task_uuid, (conv_id, wxid, dev_openid) in _pending.items():
        if openid and dev_openid != openid:
            continue
        record = query_record_once("group_api", "get_chatroom_info", task_uuid, dev_openid)
        if not record:
            _pending_fails[task_uuid] = _pending_fails.get(task_uuid, 0) + 1
            if _pending_fails[task_uuid] >= 5:
                # 连续 5 轮没收割到：放弃并计入群失败数（限流，防止重复下发死循环）
                _fail_counts[(dev_openid, wxid)] = _fail_counts.get((dev_openid, wxid), 0) + 1
                done.append(task_uuid)
            continue
        done.append(task_uuid)
        info = parse_group_info(record, dev_openid, wxid)
        if info:
            apply_group_info(conv_id, wxid, info)
    for task_uuid in done:
        _pending.pop(task_uuid, None)
        _pending_fails.pop(task_uuid, None)


def dispatch_group_tasks(openid=None):
    """给缺资料且未在下发中的群补发 chatroom_info 任务（按会话所属设备下发）。

    openid 传入时只处理该设备的群（登录全量路径），缺省处理全部。
    已判定离线的设备不发任务（失败会白烧重试次数），翻身在线后自动恢复。

    兜底对账：缺资料群处理完后，若仍有剩余下发名额，给活跃但已齐资料的群
    周期性同步 memberList（防 sysmsg 丢失导致退群成员残留）。
    """
    import time as _time

    from backend.models.group_member import GroupMember
    from backend.services.devices import offline_devices

    offline = offline_devices()
    if openid:
        if openid in offline:
            return
        offline = set()
    pending_wxids = {(dev_openid, wxid) for _, wxid, dev_openid in _pending.values()}
    slots = PROFILE_BATCH - len(_pending)
    if slots <= 0:
        return

    # ---- 第一段：给缺资料的群下发 ----
    for conv in unnamed_groups(limit=slots, openid=openid):
        if conv.openid in offline:
            continue
        key = (conv.openid, conv.wxid)
        if key in pending_wxids:
            continue
        if _fail_counts.get(key, 0) >= MAX_FAIL_RETRY:
            continue
        task_uuid = new_task_uuid()
        client.call("group_api", "chatroom_info", {"chatroom_id": conv.wxid},
                    task_uuid, openid=conv.openid or "")
        _pending[task_uuid] = (conv.id, conv.wxid, conv.openid)
        pending_wxids.add(key)

    # ---- 第二段：兜底名册对账 ----
    # 缺资料群处理完后，剩余 slots 给活跃但已齐资料的群同步 memberList
    remaining = PROFILE_BATCH - len(_pending)
    if remaining <= 0:
        return
    now = _time.time()
    for conv in _active_groups_needing_roster_sync(remaining, openid=openid, offline=offline):
        key = (conv.openid, conv.wxid)
        if key in pending_wxids:
            continue
        if _fail_counts.get(key, 0) >= MAX_FAIL_RETRY:
            continue
        if now - _roster_sync_ts.get(key, 0) < ROSTER_SYNC_CUTOFF:
            continue
        task_uuid = new_task_uuid()
        client.call("group_api", "chatroom_info", {"chatroom_id": conv.wxid},
                    task_uuid, openid=conv.openid or "")
        _pending[task_uuid] = (conv.id, conv.wxid, conv.openid)
        _roster_sync_ts[key] = now
        pending_wxids.add(key)


def _active_groups_needing_roster_sync(limit, openid=None, offline=None):
    """活跃且已齐资料的群（有未删除成员、有最近消息）：兜底名册对账候选。

    只挑"资料齐全 + 有活跃成员"的群——缺资料的群已在 unnamed_groups 覆盖。
    有活跃成员说明群在用，退群清理有价值；没活跃成员的空壳群暂时不管。
    """
    from backend.models.group_member import GroupMember

    filters = [
        Conversation.deleted_at.is_(None),
        Conversation.chat_type == Conversation.CHAT_GROUP,
        GroupMember.deleted_at.is_(None),
    ]
    if openid:
        filters.append(Conversation.openid == openid)
    if offline:
        filters.append(Conversation.openid.notin_(offline))
    return (
        Conversation.query.outerjoin(
            GroupMember,
            db.and_(
                GroupMember.openid == Conversation.openid,
                GroupMember.chatroom_wxid == Conversation.wxid,
            ),
        )
        .filter(*filters)
        .group_by(Conversation.id)
        .order_by(Conversation.last_msg_at.desc())
        .limit(limit)
        .all()
    )


def unnamed_groups(limit, openid=None):
    """需要补群资料的会话：缺名称/头像，或群成员名册还没落库（两来源合并去重）。"""
    rooms = []
    seen = set()

    def _collect(rows):
        for conv in rows:
            if conv.id not in seen:
                seen.add(conv.id)
                rooms.append(conv)

    _collect(_name_missing_groups(limit, openid))
    if len(rooms) < limit:
        _collect(_members_missing_groups(limit - len(rooms), openid))
    return rooms[:limit]


def _name_missing_groups(limit, openid=None):
    """没有名字的群会话（name 为空或还显示着 wxid 原始编号）。"""
    query = Conversation.query.filter(
        Conversation.deleted_at.is_(None),
        Conversation.chat_type == Conversation.CHAT_GROUP,
        db.or_(Conversation.name.is_(None), Conversation.name == Conversation.wxid),
    )
    if openid:
        query = query.filter(Conversation.openid == openid)
    return (
        query
        # MySQL 5.7 不支持 NULLS LAST，用 IS NULL 布尔排序两端方言通吃（空值排最后）
        .order_by(
            Conversation.last_msg_at.is_(None),
            Conversation.last_msg_at.desc(),
            Conversation.id,
        )
        .limit(limit)
        .all()
    )


def _members_missing_groups(limit, openid=None):
    """成员名册为空的群会话（发言人昵称/头像的数据源）。"""
    from backend.models.group_member import GroupMember

    filters = [
        Conversation.deleted_at.is_(None),
        Conversation.chat_type == Conversation.CHAT_GROUP,
        GroupMember.id.is_(None),
    ]
    if openid:
        filters.append(Conversation.openid == openid)
    return (
        Conversation.query.outerjoin(
            GroupMember,
            db.and_(
                GroupMember.openid == Conversation.openid,
                GroupMember.chatroom_wxid == Conversation.wxid,
                GroupMember.deleted_at.is_(None),
            ),
        )
        .filter(*filters)
        .order_by(
            Conversation.last_msg_at.is_(None),
            Conversation.last_msg_at.desc(),
            Conversation.id,
        )
        .limit(limit)
        .all()
    )


def refresh_groups_now(openid, groups):
    """立即补拉群资料：同步下发 + 等待收割，单轮最多 GROUP_NOW_LIMIT 个。"""
    pending_keys = {(o, w) for _, w, o in _pending.values()}
    done = 0
    for conv in groups:
        if done >= GROUP_NOW_LIMIT:
            break  # 超出的留给 30 分钟兜底轮，避免阻塞收消息轮询
        key = (conv.openid, conv.wxid)
        if key in pending_keys or _fail_counts.get(key, 0) >= MAX_FAIL_RETRY:
            continue
        done += 1  # 按尝试次数计数：失败也占用本轮名额
        task_uuid = new_task_uuid()
        client.call("group_api", "chatroom_info", {"chatroom_id": conv.wxid},
                    task_uuid, openid=conv.openid or "")
        record = query_record("group_api", "get_chatroom_info", task_uuid, openid,
                              retries=GROUP_NOW_RETRIES)
        if record is None:
            _fail_counts[key] = _fail_counts.get(key, 0) + 1
            continue
        info = parse_group_info(record, openid, conv.wxid)
        if info:
            apply_group_info(conv.id, conv.wxid, info)
        else:
            # 已出结果但 ret != 200：接口真实失败，计入失败数交给限流/兜底
            _fail_counts[key] = _fail_counts.get(key, 0) + 1


def apply_group_info(conv_id, wxid, info):
    """落库群资料并清理失败计数。

    注意：调用方保证 info 是 truthy（parse_group_info 成功返回了有效 dict），
    所以无论本次 db 层面有没有实质变更（changed=False），都应清理 _fail_counts——
    否则只要中间方偶发一次异常（ConnectTimeoutError/ret!=200），就会把这条群"锁死"
    在 MAX_FAIL_RETRY=5 的门槛上，直到 Flask 进程重启才能恢复。
    """
    from backend.sync.contact_remark_sync import upsert_group_remark

    conv = db.session.get(Conversation, conv_id)
    if not conv:
        return
    changed = False
    if info.get("nickname"):
        conv.name = info["nickname"]
        changed = True
    if info.get("avatar") and not conv.avatar:
        conv.avatar = info["avatar"]
        changed = True
    # memberList 顺带落群成员名册（消息展示靠它解析发言人昵称）
    # 兜底：chatroom_info 对老群不返回 memberList → 从消息表挖 wxid → chatroom_member_detail 补全
    members = info.get("members") or []
    if not members:
        members = group_member.fill_members_via_detail(conv.openid, wxid)
    if members and group_member.save_members(conv.openid, wxid, members):
        changed = True
    # 中间方群备注 → ContactRemarkConfig (scope=group)
    if upsert_group_remark(wxid, info.get("remark"), conv.openid):
        changed = True
    # 无论 changed 是否为 True，info truthy 就说明中间方给了有效结果，
    # 失败计数必须清零——这是"解套"的关键一步
    key = (conv.openid, conv.wxid)
    if changed:
        db.session.commit()
        broadcast("conv_updated", {"conversation_id": conv.id})
    _fail_counts.pop(key, None)


def parse_group_info(record, openid="", wxid=""):
    """任务记录 → {nickname, avatar, members, remark}。

    chatroom_info 的 memberList 头像全是 null（实测），传 openid + wxid 时
    额外调 chatroom_member_list 补头像——一次调完群资料+成员头像，省掉
    原来兜底轮里单独跑 refresh_avatars_of_device 这一步。
    """
    data_raw = unwrap_result(record)
    if data_raw is None:
        return None
    data = as_dict(data_raw)
    members = []
    for row in data.get("memberList") or []:
        if isinstance(row, dict) and row.get("wxid"):
            members.append({
                "wxid": row["wxid"],
                "nickname": pick(row, ("nickName", "nickname", "displayName")),
                "member_remark": pick(row, ("remark", "memberRemark", "displayName")),
            })
    # 补成员头像：chatroom_info.memberList 头像全 null，chatroom_member_list 有值
    if openid and wxid and members:
        _fill_member_avatars(openid, wxid, members)
    return {
        "nickname": pick(data, ("nickName", "nickname", "chatroom_name", "name")),
        "avatar": pick(data, ("smallHeadImgUrl", "bigHeadImgUrl", "head_img_url", "avatar")),
        "remark": pick(data, ("remark",)),
        "members": members,
    }


def _fill_member_avatars(openid, wxid, members):
    """chatroom_member_list 批量补成员头像，已补过的不再覆盖。

    单群失败不影响其他群的 collect_group_results，所以内部吞异常；
    查不到结果时 members 里保持无头像状态，不写回。
    用 query_record 带重试：刚等完 chatroom_info 结果立刻下发
    chatroom_member_list，结果通常 2-4 秒生成，等一次就够。
    """
    task_uuid = new_task_uuid()
    try:
        client.call("group_api", "chatroom_member_list",
                    {"chatroom_id": wxid}, task_uuid, openid=openid or "")
        record = query_record("group_api", "get_chatroom_member_list", task_uuid, openid,
                              retries=3)
    except Exception:  # noqa: BLE001 单群补头像失败静默
        return
    if not record:
        return
    raw = unwrap_result(record)
    if not isinstance(raw, dict):
        return
    new_list = raw.get("memberList") or []
    wxid_avatar = {}
    for m in new_list:
        if isinstance(m, dict) and m.get("wxid"):
            wxid_avatar[m["wxid"]] = pick(m, ("bigHeadImgUrl", "smallHeadImgUrl"))
    for m in members:
        if not m.get("avatar"):
            m["avatar"] = wxid_avatar.get(m.get("wxid"))


def query_chatroom_info(chatroom_id, openid=""):
    """同步取单个群资料（同步等待中间方结果，用于 contact_api.fetch_groups）。

    传 openid 时 parse_group_info 自动补成员头像（chatroom_member_list）。
    """
    task_uuid = new_task_uuid()
    client.call("group_api", "chatroom_info", {"chatroom_id": chatroom_id},
                task_uuid, openid=openid)
    record = query_record("group_api", "get_chatroom_info", task_uuid, openid)
    return parse_group_info(record, openid, chatroom_id)
