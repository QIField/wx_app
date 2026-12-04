"""统一调度中心 · 两层门槛完整 E2E 测试（全虚假数据，独立 test_ 前缀）。

两层门槛设计：
  第一层：sweep_missed_quotes 扫不扫
    最新 IN 消息在"当前时间往前 60min"内才触发
  第二层：analyze_group 里 _filter_focus_by_time 提不提
    锚点 = 这批新消息里最新 IN 消息时间，往前 60min

场景：
  S1  钩子正常触发 → 跨 conv 拉消息去重 → quote_inquiry 落表
  S2  全局进度条防重 → 同一条 message.id 第二次被跳过
  S3  sweep 扫不扫 · 最新消息 70min 前 → 第一层跳过
  S4  sweep 扫不扫 · 最新消息 30min 前 → 第一层触发 → 补报
  S5  focus 窗口 · 一批消息跨度 80min → 锚点=最新 IN → 旧的被过滤
  S6  多设备跨 conv 合并去重 → 按 new_msg_id 去重
  S7  Leader 切换 → 新 Leader 用同一个全局进度条，不重复报价
  S8  sweep 扫不扫 · 设备离线 → 跳过
"""
from datetime import datetime, timedelta

from backend.app import create_app
from backend.extensions import db
from backend.models.contact_remark_config import ContactRemarkConfig
from backend.models.conversation import Conversation
from backend.models.message import Message
from backend.models.quote_inquiry import QuoteInquiry
from backend.models.quote_group_state import QuoteGroupState
from backend.services.auto_quote import (
    _upsert_group_state, analyze_group, sweep_missed_quotes,
    _filter_focus_by_time,
)
from backend.services.quote_context import fetch_recent_messages_by_group


TEST_OPENID_A = "B636769FFDAE0882AAB8C4D0138D0677"  # 真实在线设备1
TEST_OPENID_B = "717F6F47BBAD51CE3D63EE6271745505"  # 真实在线设备2
TEST_GROUP = "test_unified_group@chatroom"

# 在 __main__ 里设置的 app，测试函数用它
_APP = None


def _setup_group():
    _cleanup_all()
    conv_a = Conversation(openid=TEST_OPENID_A, wxid=TEST_GROUP,
                          chat_type=Conversation.CHAT_GROUP, name="测试群A")
    conv_b = Conversation(openid=TEST_OPENID_B, wxid=TEST_GROUP,
                          chat_type=Conversation.CHAT_GROUP, name="测试群B")
    db.session.add_all([conv_a, conv_b])
    db.session.flush()
    for oid in (TEST_OPENID_A, TEST_OPENID_B):
        db.session.add(ContactRemarkConfig(
            scope_type="group", target_wxid=TEST_GROUP, openid=oid,
            auto_quote_enabled=1, quote_mode="preview",
        ))
    db.session.commit()
    return conv_a, conv_b


def _add_msg(conv_id, content, create_time, direction=Message.DIR_IN,
             sender_wxid="test_wxid", sender_name="老王"):
    m = Message(
        conversation_id=conv_id, msg_type=Message.MSG_TEXT,
        direction=direction, sender_wxid=sender_wxid, sender_name=sender_name,
        content=content, create_time=create_time,
        middle_msg_id=f"m_{conv_id}_{id(content)}_{int(create_time.timestamp())}",
        new_msg_id=f"n_{conv_id}_{id(content)}_{int(create_time.timestamp())}",
    )
    db.session.add(m)
    db.session.commit()
    return m


def _mark_dup(conv_id_a, conv_id_b, create_time, content):
    """造一条跨 conv 重复的消息（同一个 new_msg_id，两个 conv 各一份）。"""
    nid = f"dup_{int(create_time.timestamp())}_{id(content)}"
    m1 = Message(conversation_id=conv_id_a, msg_type=Message.MSG_TEXT,
                 direction=Message.DIR_IN, sender_wxid="test_wxid", sender_name="老王",
                 content=content, create_time=create_time,
                 middle_msg_id=f"midA_{nid}", new_msg_id=nid)
    m2 = Message(conversation_id=conv_id_b, msg_type=Message.MSG_TEXT,
                 direction=Message.DIR_IN, sender_wxid="test_wxid", sender_name="老王",
                 content=content, create_time=create_time,
                 middle_msg_id=f"midB_{nid}", new_msg_id=nid)
    db.session.add_all([m1, m2])
    db.session.commit()
    return m1, m2


def _count_test_inquiries():
    conv_ids = [c.id for c in Conversation.query.filter(Conversation.wxid == TEST_GROUP).all()]
    if not conv_ids:
        return 0
    return QuoteInquiry.query.filter(QuoteInquiry.conversation_id.in_(conv_ids)).count()


def _cleanup_all():
    try:
        db.session.rollback()
    except Exception:
        pass
    try:
        db.session.execute(db.delete(QuoteGroupState).where(QuoteGroupState.group_wxid == TEST_GROUP))
        db.session.execute(db.delete(ContactRemarkConfig).where(ContactRemarkConfig.target_wxid == TEST_GROUP))
        conv_ids = [c.id for c in Conversation.query.filter(Conversation.wxid == TEST_GROUP).all()]
        for cid in conv_ids:
            db.session.execute(db.delete(Message).where(Message.conversation_id == cid))
            db.session.execute(db.delete(QuoteInquiry).where(QuoteInquiry.conversation_id == cid))
        Conversation.query.filter(Conversation.wxid == TEST_GROUP).delete()
        db.session.commit()
    except Exception:
        db.session.rollback()


# ============================================================
# 各场景
# ============================================================
def test_S1():
    """钩子正常触发 → 跨 conv 去重 → quote_inquiry 落表"""
    print("S1 钩子正常触发")
    conv_a, _ = _setup_group()
    now = datetime.utcnow()
    _add_msg(conv_a.id, "204 330 88 11  TEST", now - timedelta(seconds=10))
    _upsert_group_state(TEST_GROUP, TEST_OPENID_A)
    db.session.commit()

    analyze_group(TEST_GROUP, source="hook")

    state = QuoteGroupState.query.get(TEST_GROUP)
    cnt = _count_test_inquiries()
    assert cnt >= 1, f"应至少落 1 条，实际 {cnt}"
    assert state.last_analyzed_msg_id > 0
    print(f"  ✅ 落单={cnt} 进度条={state.last_analyzed_msg_id}")


def test_S2():
    """进度条防重 → 同一条 message.id 第二次 analyze 被跳过"""
    print("S2 进度条防重")
    conv_a, _ = _setup_group()
    now = datetime.utcnow()
    _add_msg(conv_a.id, "204 330 88 11  TEST", now - timedelta(seconds=10))
    _upsert_group_state(TEST_GROUP, TEST_OPENID_A)
    db.session.commit()

    analyze_group(TEST_GROUP, source="hook")
    prog1 = QuoteGroupState.query.get(TEST_GROUP).last_analyzed_msg_id
    cnt1 = _count_test_inquiries()

    analyze_group(TEST_GROUP, source="hook")
    prog2 = QuoteGroupState.query.get(TEST_GROUP).last_analyzed_msg_id
    cnt2 = _count_test_inquiries()

    assert prog1 == prog2, f"进度条不该推进: {prog1}→{prog2}"
    assert cnt1 == cnt2, f"不该新增 quote_inquiry: {cnt1}→{cnt2}"
    print(f"  ✅ 进度条不变 {prog1} 落单不变 {cnt1}")


def test_S3():
    """sweep 第一层门槛 · 最新消息 70min 前 → 跳过"""
    print("S3 sweep 扫不扫 - 70min 前 → 跳过")
    conv_a, _ = _setup_group()
    now = datetime.utcnow()
    _add_msg(conv_a.id, "204 330 88 11  TEST", now - timedelta(minutes=70))
    _upsert_group_state(TEST_GROUP, TEST_OPENID_A)
    db.session.commit()

    before = _count_test_inquiries()
    sweep_missed_quotes(_APP)
    after = _count_test_inquiries()

    assert before == after, f"70min 前的不该被扫到: {before}→{after}"
    print(f"  ✅ 第一层跳过 before={before} after={after}")


def test_S4():
    """sweep 第一层门槛 · 最新消息 30min 前 → 触发 → 补报"""
    print("S4 sweep 扫不扫 - 30min 前 → 触发 → 补报")
    conv_a, _ = _setup_group()
    now = datetime.utcnow()
    _add_msg(conv_a.id, "204 330 88 11  TEST", now - timedelta(minutes=30))
    _upsert_group_state(TEST_GROUP, TEST_OPENID_A)
    db.session.commit()

    before = _count_test_inquiries()
    sweep_missed_quotes(_APP)
    after = _count_test_inquiries()

    assert after > before, f"30min 前的应该被补报: {before}→{after}"
    print(f"  ✅ 第一层触发 before={before} after={after}")


def test_S5():
    """focus 窗口 · 一批消息跨度 80min → 锚点=最新 IN → 旧的被过滤"""
    print("S5 focus 窗口 - 一批消息跨度 80min → 旧的被过滤")
    conv_a, _ = _setup_group()
    now = datetime.utcnow()
    old_msg = _add_msg(conv_a.id, "204 330 88 11  TEST", now - timedelta(minutes=85))
    new_msg = _add_msg(conv_a.id, "204 330 68 11  TEST", now - timedelta(minutes=5))
    _upsert_group_state(TEST_GROUP, TEST_OPENID_A)
    db.session.commit()

    focus = _filter_focus_by_time([old_msg, new_msg], source="hook")

    assert new_msg.id in focus, "最新那条应该在 focus 里"
    assert old_msg.id not in focus, f"85min 前的那条不该在 focus 里"
    print(f"  ✅ 锚点=最新IN 只留近 60min 内的 focus={focus}")


def test_S6():
    """跨 conv 合并 + 按 new_msg_id 去重"""
    print("S6 跨 conv 合并 + 去重")
    conv_a, conv_b = _setup_group()
    now = datetime.utcnow()
    m1 = _add_msg(conv_a.id, "204 330 88 11  A", now - timedelta(minutes=10))
    m2 = _add_msg(conv_b.id, "204 330 68 11  B", now - timedelta(minutes=5))
    m3a, m3b = _mark_dup(conv_a.id, conv_b.id, now - timedelta(minutes=8),
                         "204 330 78 11  DUP")

    all_msgs = fetch_recent_messages_by_group(TEST_GROUP, limit=50)
    new_ids_seen = set()
    dup_count = 0
    for m in all_msgs:
        if m.new_msg_id in new_ids_seen:
            dup_count += 1
        new_ids_seen.add(m.new_msg_id)

    assert dup_count == 0, f"应该 0 重复，实际 {dup_count}"
    m3_found = sum(1 for m in all_msgs if m.new_msg_id == m3a.new_msg_id)
    assert m3_found == 1, f"去重后 m3 应该只留 1 条，实际 {m3_found}"
    print(f"  ✅ 拉到 {len(all_msgs)} 条 m3 去重后={m3_found} 重复组数={dup_count}")


def test_S7():
    """Leader 切换 → 新 Leader 用同一个全局进度条，不重复报价"""
    print("S7 Leader 切换 - 全局进度条不重复报价")
    conv_a, conv_b = _setup_group()
    now = datetime.utcnow()
    _add_msg(conv_a.id, "204 330 88 11  TEST", now - timedelta(minutes=10))
    _upsert_group_state(TEST_GROUP, TEST_OPENID_A)
    db.session.commit()
    analyze_group(TEST_GROUP, source="hook")

    first_prog = QuoteGroupState.query.get(TEST_GROUP).last_analyzed_msg_id
    print(f"  设备 A 分析完: prog={first_prog}")

    state = QuoteGroupState.query.get(TEST_GROUP)
    state.owner_device = TEST_OPENID_B
    db.session.commit()
    _add_msg(conv_b.id, "204 330 68 11  TEST", now - timedelta(minutes=3))
    db.session.flush()

    before = _count_test_inquiries()
    analyze_group(TEST_GROUP, source="hook")
    after = _count_test_inquiries()

    new_prog = QuoteGroupState.query.get(TEST_GROUP).last_analyzed_msg_id
    assert after == before + 1, f"只应该新增 1 条: {before}→{after}"
    assert new_prog > first_prog
    print(f"  ✅ 增量 1 条不重复 进度条推进到 {new_prog}")


def test_S8():
    """sweep 第一层门槛 · owner 设备离线 → 跳过"""
    print("S8 sweep 扫不扫 - 设备离线 → 跳过")
    conv_a, _ = _setup_group()
    now = datetime.utcnow()
    _add_msg(conv_a.id, "204 330 88 11  TEST", now - timedelta(minutes=5))  # 很新
    _upsert_group_state(TEST_GROUP, "fake_offline_openid_not_in_db")
    db.session.commit()

    before = _count_test_inquiries()
    sweep_missed_quotes(_APP)
    after = _count_test_inquiries()

    assert before == after, f"owner 离线的不该被扫到: {before}→{after}"
    print(f"  ✅ 第一层跳过 before={before} after={after}")


# ============================================================
# 主入口
# ============================================================
if __name__ == "__main__":
    _APP = create_app()

    print("=" * 70)
    print("统一调度中心 · 两层门槛完整 E2E 测试")
    print(f"第一层（sweep 扫不扫）: 最新 IN 在当前时间往前 60min 内")
    print(f"第二层（focus 提不提）: 锚点=最新 IN 时间，往前 60min")
    print("=" * 70)

    all_pass = True
    tests = [test_S1, test_S2, test_S3, test_S4, test_S5, test_S6, test_S7, test_S8]

    with _APP.app_context():
        for fn in tests:
            try:
                fn()
            except Exception as e:
                all_pass = False
                print(f"  ❌ {fn.__name__} FAILED: {e}")
                import traceback
                traceback.print_exc()
            print()

    # 清理
    with _APP.app_context():
        _cleanup_all()

    print("=" * 70)
    if all_pass:
        print("🎉 全部 8 个 E2E 场景通过！")
    else:
        print("❌ 有场景失败")
    print("=" * 70)
