"""修复 quote_inquiry.sender_name：空值回填 + 坏值（wxid 原文/「未知」）清洗。

所有行统一重走 _fill_sender_name（含数据库级 wxid 过滤），保证落库的
sender_name 要么是真实昵称、要么是空——绝不会是 wxid 原文或「未知」。

用法：
  python -m backend.backfill_sender_name           # dry-run
  python -m backend.backfill_sender_name --apply   # 真正写库

安全：
  - 默认 dry-run，必须显式 --apply 才 commit
  - 幂等：正常昵称行不变；坏值行被清洗或回填
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.app import create_app
from backend.extensions import db
from backend.models.quote_inquiry import QuoteInquiry


def _looks_bad(val):
    """sender_name 是 wxid 原文 或 「未知」 → 需要清洗重走。"""
    if not val:
        return True  # 空值也需要走一次（尝试回填）
    # 用 Message.sender_name == sender_wxid 才是精确判断；这里只能粗筛"看起来像 wxid"
    if val in ("未知", "none", "null", "undefined"):
        return True
    # 纯 ASCII（全字母数字下划线）→ 可能是 wxid，交给 _fill_sender_name 精筛
    return bool(val.replace("_", "").isalnum() and val.isascii())


def run(dry_run=True):
    from backend.services.quote_dispatch import _fill_sender_name

    app = create_app()
    with app.app_context():
        rows = QuoteInquiry.query.filter(QuoteInquiry.deleted_at.is_(None)).all()

        changed = []
        for row in rows:
            # 清洗：不管当前值好不好，先清空再重走 _fill_sender_name
            # 这样 wxid 原文/未知/空 都统一经过 fallback + wxid 过滤
            scene = {"sender_name": None, "_msg_id": row.message_id}
            new = _fill_sender_name(scene, row.conversation_id)
            old = row.sender_name or ""
            new_val = new or ""
            if old != new_val:
                changed.append((row.id, row.conversation_id, old or "<空>", new or "<清空>"))

        if not changed:
            print(f"共 {len(rows)} 条 — 全部符合规范，无需修复 ✓")
            return

        print(f"共 {len(rows)} 条 — {len(changed)} 条需要修正：")
        print()
        for iid, cid, old, new in changed[:30]:
            print(f"  inquiry#{iid} conv#{cid}  '{old}' → '{new}'")
        if len(changed) > 30:
            print(f"  ... 还有 {len(changed) - 30} 条")

        if not dry_run:
            for iid, cid, old, new in changed:
                r = db.session.get(QuoteInquiry, iid)
                if r:
                    r.sender_name = new if new != "<清空>" else None
            db.session.commit()
            print(f"\n✓ 已写入 {len(changed)} 条")
        else:
            print("\n（dry-run，未写入。加 --apply 执行）")


if __name__ == "__main__":
    run(dry_run="--apply" not in sys.argv)
