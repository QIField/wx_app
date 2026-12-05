"""中间方任务查询共享工具：uuid 下发 → get_ 查询 → processing_result 解包。

收消息资料同步都走"uuid 下发任务 → get_xxx 查询 processing_result"套路，
本模块统一封装：按 uuid 收割任务记录、结果解包（ret==200 取 data）、
processing_result 的 dict/JSON 字符串归一，以及未知字段名的多候选取值。
供 group_profile / friend_profile 复用。
"""
import json
import re
import time
import uuid as uuid_lib

from backend.adapter import client

QUERY_RETRY = 5         # 同步查询时的重试次数（好友列表等同步场景用；群任务两段式无需等待）
QUERY_WAIT_SECONDS = 2  # 每次重试间隔（实测约 4 秒内出结果）


def new_task_uuid():
    return str(uuid_lib.uuid4())


def query_record(module, get_action, task_uuid, openid="", retries=QUERY_RETRY):
    """查询下发结果（带间隔重试，供好友列表等同步场景用；群任务收割不用它等）。

    实测（2026-10-29）：data 是任务记录数组，每条含 uuid + processing_result；
    结果不是立即生成（约 4 秒内）。2026-10-30 补充实测：中间方走设备中转，
    结果延迟波动大（快则 3 秒，慢则 16 秒+），群资料立即补拉用更大重试预算。
    """
    for i in range(retries):
        row = query_record_once(module, get_action, task_uuid, openid)
        if row:
            return row
        if i < retries - 1:
            time.sleep(QUERY_WAIT_SECONDS)
    return None


def query_record_once(module, get_action, task_uuid, openid=""):
    """单次查询，不重试。返回本任务的已完成记录或 None。

    中间方接口契约（api.md L346-352）：
    - get_xxx 查询接口用 uuid 做唯一查询条件（公共参数 openid 是设备鉴权，不过滤结果集）
    - data 是任务记录数组，每条的 uuid 字段 = 你查询时传的 uuid
    - 任务未完成 → processing_result 是"处理中"类文案，ret=None
    - 该 uuid 无记录 → data: []

    兼容：部分接口中间方直接把业务结果对象放在 data 里
    （{ret, msg, data}），不再包任务记录数组——检测到这种形态时，
    直接构造一条伪任务记录，下游 unwrap_result 无需改动。
    """
    body = client.call(module, get_action, {}, uuid=task_uuid, openid=openid)
    raw = body.get("data") if isinstance(body, dict) else None

    # 新格式：data 是业务结果对象（含 ret）→ 包成伪任务记录
    if isinstance(raw, dict) and "ret" in raw:
        return {"uuid": task_uuid, "processing_result": raw}

    # 旧格式：data 是任务记录数组
    rows = raw
    if isinstance(rows, dict):
        rows = rows.get("list") or []
    if not isinstance(rows, list):
        return None

    for row in rows:
        if not isinstance(row, dict):
            continue
        # uuid 精确匹配 + ret 已生成（任务完成）
        if row.get("uuid") != task_uuid:
            continue
        if as_dict(row.get("processing_result")).get("ret") is None:
            continue
        return row
    return None


def unwrap_result(record):
    """任务记录 → 中间方业务数据 data（无记录或 ret != 200 返回 None）。

    2026-10-30 实测 processing_result 形如 {"ret":200, "msg":"操作成功", "data":...}。
    """
    if not record:
        return None
    result = as_dict(record.get("processing_result"))
    if result.get("ret") != 200:
        return None
    return result.get("data")


def as_dict(value):
    """processing_result 可能是 dict 或 JSON 字符串，统一转 dict。

    中间方对成员很多的大群，processing_result 生成时 memberList 序列化
    输出被截断 → JSON 不完整 → 标准 json.loads 会失败。这里加容错：
    用正则从截断字符串里抠出关键字段（ret / data.nickName / data.smallHeadImgUrl），
    让 unwrap_result 至少能拿到 ret=200 + 群名 + 头像，成员名册后续可单独补。
    """
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value:
        try:
            obj = json.loads(value)
            return obj if isinstance(obj, dict) else {}
        except (ValueError, TypeError):
            return _salvage_truncated_json(value)
    return {}


def _salvage_truncated_json(text):
    """截断 JSON 容错解析：抠出 ret 和 data 里的关键字段。

    匹配点：中间方大群 memberList 序列化后长度超 60KB 会在最后一个成员对象
    的 bigHeadImgUrl 字段处截断（见 2026-12-05 匿名 11CD4B 群案例），
    外层 ret / nickName / smallHeadImgUrl 都在字符串前 500 字符内，
    不会被截断。
    """

    # ret 字段："ret": 200 或 "ret": "200"
    ret_match = re.search(r'"ret"\s*:\s*"?(\d+)"?', text)
    if not ret_match:
        return {}
    ret = int(ret_match.group(1))

    # nickName 字段：在 "data": {...} 里
    nick_match = re.search(r'"nickName"\s*:\s*"([^"]*)"', text)
    avatar_match = re.search(r'"smallHeadImgUrl"\s*:\s*"([^"]*)"', text)
    big_avatar_match = re.search(r'"bigHeadImgUrl"\s*:\s*"([^"]*)"', text)
    owner_match = re.search(r'"chatRoomOwner"\s*:\s*"([^"]*)"', text)

    data = {}
    if nick_match:
        data["nickName"] = nick_match.group(1)
    avatar = avatar_match.group(1) if avatar_match else None
    big_avatar = big_avatar_match.group(1) if big_avatar_match else None
    if avatar:
        data["smallHeadImgUrl"] = avatar
    elif big_avatar:
        data["smallHeadImgUrl"] = big_avatar
    if owner_match:
        data["chatRoomOwner"] = owner_match.group(1)

    return {"ret": ret, "msg": "", "data": data}


def pick(mapping, keys):
    """在未知字段名里按候选顺序取第一个非空值（联调校准点）。"""
    for key in keys:
        value = mapping.get(key)
        if value:
            return str(value)
    return None
