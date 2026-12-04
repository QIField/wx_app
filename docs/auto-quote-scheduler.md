# 自动报价统一调度中心 设计与维护文档

> 2026-12-04 定稿。配套提交 `90d95ce`。
> 解决的问题：多设备同一群重复报价、离线期间消息漏报、跨 conv 拉消息重复。

---

## 1. 架构总览

```
消息入库
   │
   ▼
on_new_message(conversation_id, message_time)     [auto_quote.py 入口层]
   │
   ├─ is_eligible()  资格判定（通讯录开关 AND 设备级 AI 开关 AND 时间闸门）
   │
   ├─ [群聊] _upsert_group_state()  建/更 quote_group_state 群级状态
   │        reset_timer(group_wxid, openid=conv.openid)
   │
   └─ [单聊] reset_timer(conv_id)          保持旧逻辑，不走群级调度
   │
   ▼ 3s 去抖后
_analyze_with_context(key, openid)
   │
   ├─ key 是 str 且以 @chatroom 结尾 → analyze_group(group_wxid, caller_openid=openid)
   │                                        [quote_analyzer.py 群级分析]
   │
   └─ 其他 → analyze_conversation(conv_id)   保持旧逻辑（单聊/旧入口）
   │
   ▼
┌─────────────────────────────────────────────────────────┐
│ analyze_group(group_wxid, source, caller_openid)        │
│                                                         │
│ 1. 读 quote_group_state → 发现 Leader 切换（caller_openid ≠ owner_device） │
│    自动更新 owner_device + commit                        │
│                                                         │
│ 2. 跨 conv JOIN + new_msg_id GROUP BY 去重拉消息         │
│    fetch_recent_messages_by_group(group_wxid, limit=50, min_time=gate_dt) │
│                                                         │
│ 3. 全局进度条过滤 WHERE m.id > state.last_analyzed_msg_id │
│    同一条 message.id 只会被拉到一次 → 防重复              │
│                                                         │
│ 4. focus 第二层窗口（锚点=最新 IN 时间往前 60min）       │
│    _filter_focus_by_time(new_msgs) → focus_ids           │
│                                                         │
│ 5. Step 1 rule_extract → 空壳 scene 检测 → Step 2 AI 兜底 │
│                                                         │
│ 6. dispatch → quote_inquiry 落表                         │
│                                                         │
│ 7. 更新全局进度条 state.last_analyzed_msg_id = max(msg.id) │
│    state.last_analyzed_at = now, commit                  │
└─────────────────────────────────────────────────────────┘

定时器：sweep_missed_quotes() 每 5min 扫 quote_group_state（群级补漏）
   │
   ├─ 第一层扫描门槛                                      [quote_sweep.py]
   │   a. owner_device ∈ pollable_devices()（在线）
   │   b. last_analyzed_msg_id < 群 MAX(message.id)（有漏）
   │   c. 群最新 IN 消息时间 >= now - 60min（近一小时才补）
   │
   └─ 三个都满足 → analyze_group(group_wxid, source="sweep")
                  （不传 caller_openid → 不触发 Leader 切换更新，sweep 统一用当前 owner）
```

### 单聊 vs 群聊 差异

| 维度 | 单聊 | 群聊 |
|---|---|---|
| 状态表 | 不用 quote_group_state | 用 quote_group_state（主键 group_wxid） |
| mutex 锁 | 不需要（单聊只有一台设备） | 需要（Leader 选举） |
| 去抖 key | int conv_id | str group_wxid |
| 拉消息 | 单 conv 拉 | 跨 conv JOIN + new_msg_id 去重 |
| 进度条防重 | conv 内 message.id 过滤 | **全局** message.id 过滤（跨 conv 唯一） |
| sweep 补漏 | 不会扫单聊 | 只扫群聊 |

---

## 2. 模块职责（本次重构拆分）

| 文件 | 行数 | 职责 |
|---|---|---|
| `models/quote_group_state.py` | 32 | 群级状态表 ORM |
| `services/auto_quote.py` | ~180 | **入口层**：资格判定、去抖计时、进程内状态、群级状态 upsert、on_new_message 钩子入口、对外 API re-export |
| `services/quote_utils.py` | ~140 | **共享工具**：focus 窗口过滤、空壳 scene 检测、剥 VIN/OE/品牌车型、`NEW_MSG_FOCUS_WINDOW_MINUTES` 常量 |
| `services/quote_analyzer.py` | ~200 | **分析核心**：analyze_conversation（单聊）、analyze_group（群级统一） |
| `services/quote_sweep.py` | ~80 | **定时补漏**：sweep_missed_quotes + 两层第一层扫描门槛 |
| `services/quote_context.py` | 177 | 拉消息工具：`fetch_recent_messages`（单 conv）、`fetch_recent_messages_by_group`（跨 conv + 去重）、`build_chat_content`、`split_by_progress` |

### 调用关系（无循环依赖）

```
auto_quote.py
  ├─ import quote_utils           （共享工具）
  ├─ from quote_analyzer import   （re-export 对外 API）
  └─ from quote_sweep import      （re-export 对外 API）

quote_analyzer.py
  ├─ import quote_utils           （共享工具）
  ├─ import quote_context         （拉消息）
  ├─ import quote_dispatch        （分流落表）
  └─ import rule_extract / qq_client

quote_sweep.py
  └─ import quote_analyzer.analyze_group
```

---

## 3. quote_group_state 表

```sql
CREATE TABLE quote_group_state (
  group_wxid        VARCHAR(128) PRIMARY KEY    -- 群 wxid（唯一）
  owner_device      VARCHAR(64)  NOT NULL       -- 当前 owner 设备 openid
  last_analyzed_msg_id  BIGINT   NOT NULL DEFAULT 0  -- 全局进度条：已分析到哪条 message.id
  last_analyzed_at  DATETIME                  -- 上次分析时间（补漏判断用）
  last_message_at   DATETIME                  -- 该群最新 IN 消息时间
  updated_at        DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
  INDEX idx_qgs_owner      (owner_device)
  INDEX idx_qgs_last_msg   (last_message_at)
);
```

### 字段语义

| 字段 | 谁写 | 什么时候更新 |
|---|---|---|
| `owner_device` | `_upsert_group_state`（首次收消息）或 `analyze_group`（Leader 切换自动感知） | 新设备首次收到群消息 / 新 Leader 接管时 |
| `last_analyzed_msg_id` | `analyze_group` 成功处理完一批消息后 | 设为 `MAX(message.id)` 已处理 |
| `last_analyzed_at` | `analyze_group` 每次进入时 | 失败也会设 |
| `last_message_at` | **预留**（当前未更新，sweep 用子查询现算） | 未来可优化 |

### mutex_lock vs quote_group_state 分工

| 维度 | mutex_lock | quote_group_state |
|---|---|---|
| 解决什么 | "谁能跑"（同一时刻只有一台设备处理） | "跑到哪了"（全局进度条） |
| 持久化 | Redis / mutex_lock 表 | quote_group_state 表 |
| 过期 | 30s 无心跳 → 锁过期 → 新 Leader 选举 | 长期存在，不自动删除 |
| 互补关系 | mutex 挡掉 Follower 设备（不跑） | 即使只有一台设备跑，也需要全局进度条防止同群跨 conv 重复 |

---

## 4. 两层门槛详解

### 第一层：sweep 扫描门槛（扫不扫）

**位置**：`sweep_missed_quotes()` in `quote_sweep.py`

**触发条件（三个 AND）：**

| 条件 | SQL / 代码 | 含义 |
|---|---|---|
| a. owner 在线 | `owner_device ∈ pollable_devices()` | 离线设备不能调 analyze_group（没人跑） |
| b. 进度条落后 | `last_analyzed_msg_id < MAX(message.id)` | 有漏才补 |
| c. 最新 IN 在 60min 内 | `latest_in_time >= now - 60min` | 只补"近期漏报"；离线 3 小时的漏报不值得补（客户已经跟进/跑了） |

**独立于第二层**：第一层决定"要不要触发 analyze_group"，但 analyze_group 内部的第二层 focus 窗口自己还有过滤。

### 第二层：focus 窗口（提不提）

**位置**：`_filter_focus_by_time()` in `quote_utils.py`

**锚点**：**永远是这批新消息里最新 IN 消息的 create_time**，不管 source 是 hook 还是 sweep。

```
anchor_time = MAX(m.create_time for m in new_msgs WHERE direction = IN)
cutoff      = anchor_time - 60min
focus_ids   = { m.id | m ∈ new_msgs AND direction=IN AND create_time >= cutoff }
```

**为什么统一锚点？**
- hook 场景：以最新消息为锚，往前看上下文（客户连发的 OE/VIN 要一起看）
- sweep 场景：也是以最新 IN 为锚（"如果客户 30min 前报了一个 OE，那 15min 前又报了另一个，我从新的那个往回扫 60min 就够了"）

两层窗口独立：

```
[当前时间] ──────────────────────────────────────┐
                                                │ 第一层：sweep 扫描窗口
                                                │  (now - 60min)
[最新 IN 时间] ───────────────────────────┐     │
                                           │ 第二层：focus 窗口
                                           │  (anchor - 60min)
                                           ▼     ▼
         ← 旧消息... 被 focus 过滤掉 → 新消息 →
```

### 时间闸门（ai_enabled_at_dt）

**位置**：`is_eligible()` in `auto_quote.py` 和 `analyze_conversation/analyze_group` 拉消息时的 `min_time=gate_dt`

**语义**：AI 从"关"改成"开"的时间点。闸门之前的历史消息：
- 钩子触发时：`is_eligible` 里 `message_time < gate_at → False`，整条链路跳过
- sweep 拉消息时：`fetch_recent_messages_by_group(..., min_time=gate_dt)` 直接在 SQL 层过滤

---

## 5. 跨 conv 合并 + new_msg_id 去重

### 为什么需要去重

同一群在两台设备各有一个 conv：

```
conv_id=10  (设备 A)  conv_id=249 (设备 B)
├── msg 1 (new_msg_id=nid_001)     ├── msg X (new_msg_id=nid_001)  ← 同一条！
├── msg 2 (new_msg_id=nid_002)     ├── msg Y (new_msg_id=nid_002)  ← 同一条！
└── msg 3 (new_msg_id=nid_003)     └── msg Z (new_msg_id=nid_004)
```

JOIN 两个 conv 会拿到 6 行，但去重后应该只有 4 条真实消息。

### 去重方式

```sql
SELECT m.*, MIN(m.id) AS orig_id
FROM message m
JOIN conversation c ON m.conversation_id = c.id
WHERE c.wxid = :group_wxid AND m.deleted_at IS NULL
GROUP BY m.new_msg_id
ORDER BY orig_id ASC
LIMIT :limit
```

**为什么用 `new_msg_id` 而不是 `middle_msg_id`？**
- `new_msg_id` 是中间方"对这条消息的全局唯一 ID"，同一群多设备 conv 里完全相同
- `middle_msg_id` 可能是设备级 ID，不一定跨 conv 相同

---

## 6. Leader 切换自动感知

### 链路

```
设备 A 离线 30s → mutex_lock 过期
设备 B 收到新消息
  → mutex.should_process() → 抢锁成功（新 Leader）
  → on_new_message(conv_id_B)
    → _upsert_group_state(conv.wxid, conv.openid_B)
        ↑ 如果 quote_group_state.owner_device 还是 A → 更新成 B
    → reset_timer(group_wxid, openid=B)
  → 3s 后 _analyze_with_context(group_wxid, openid=B)
    → analyze_group(group_wxid, caller_openid=B)
        ↑ 发现 caller_openid(=B) ≠ state.owner_device(=A)
        → log.info("Leader 切换 A→B")
        → state.owner_device = B
        → state.updated_at = now
        → commit
        之后才开始拉消息分析
```

### 为什么 analyze_group 里还要再更新一次

`_upsert_group_state` 在入口时已经更了。但 sweep 路径**不传 caller_openid**（统一用当前 owner），所以 analyze_group 入口的 Leader 感知只对"钩子路径、新 Leader 跑"有意义。sweep 时 owner 已经是对的。

**两层都写 owner_device → 幂等**：相同值不产生实质变化。

---

## 7. 防重机制总览

| 层级 | 机制 | 代码位置 |
|---|---|---|
| mutex 层 | Follower 设备的消息被 should_process 静默丢弃 | `plugins/mutex_protocol/__init__.py` |
| quote_group_state 层 | `WHERE m.id > last_analyzed_msg_id` 进度条过滤 | `quote_analyzer.analyze_group` |
| new_msg_id 层 | 跨 conv JOIN 后 GROUP BY 去重 | `quote_context.fetch_recent_messages_by_group` |
| dispatch 层 | **不做 oem_no 查重**（同一条消息如果客户连发两次相同 OE，应该报两次） | 设计决策 |

---

## 8. 测试覆盖（12 E2E + 40 单测）

### E2E 场景

| 场景 | 文件 | 验证点 |
|---|---|---|
| S1 钩子正常触发 | `_e2e_unified.py` | on_new_message → reset_timer → analyze_group → dispatch → quote_inquiry 落表 |
| S2 全局进度条防重 | 同上 | 同一条 message.id 第二次 analyze 被跳过 |
| S3 sweep 第一层 · 70min 前 → 跳过 | 同上 | latest_in_time 距 now 70min > 60min 门槛 |
| S4 sweep 第一层 · 30min 前 → 触发补报 | 同上 | 30min 前的漏被 sweep 补 |
| S5 focus 第二层锚点统一 | 同上 | 一批消息跨度 80min，旧的被 focus 窗口过滤 |
| S6 跨 conv 合并 + 去重 | 同上 | 3 条消息含 1 对重复，去重后 0 重复 |
| S7 Leader 切换不重复报价 | 同上 | owner 从 A 改 B，只新增 1 条新消息的询价 |
| S8 sweep · owner 离线 → 跳过 | 同上 | pollable_devices 里找不到 → continue |
| P0 锁过期选举 + owner 自动更新 | `_e2e_supplement.py` | mutex 清空 → DEV_B should_process 放行 → analyze_group(caller_openid=B) → owner_device 自动从 A 改 B |
| P1a AI 兜底链路 | 同上 | rule_extract 产不出 scene → qq_client.extract_parts 被调 |
| P1b 时间闸门 ai_enabled_at | 同上 | gate_time 20min 前，old_msg 在闸门前 10min 被 min_time 过滤 |
| P1c 黑名单 → blocked | 同上 | QuoteConfig.parts_blacklist=["BBAAMM"] → dispatch._hit_blacklist → status=ST_BLOCKED |

### 跑测试命令

```powershell
# 全量 E2E
$env:PYTHONPATH = "G:\work\BBR\FLASK\wx_app"
python backend\tests\_e2e_unified.py
python backend\tests\_e2e_supplement.py

# 单测
python -m pytest backend\tests\test_auto_quote.py backend\tests\test_contract_c.py -q
```

---

## 9. 已修 Bug 清单（生产 bug + 重构回归 bug）

### 生产 bug（E2E 过程中发现）

| Bug | 根因 | 影响 | 修复 |
|---|---|---|---|
| sweep 永远触发不了 analyze_group | SQL `direction = 'IN'` 但 direction 是整数 `1` | latest_in_time 永远 None，第一层门槛永远不过 | 改成 `direction = 1` |
| compare TypeError | MySQL execute 返回 datetime 有时是 str | `str >= datetime` 直接崩 | 加 `fromisoformat` 兜底 |
| DetachedInstanceError | `db.session.remove()` 循环内 ORM 实例变 detached | sweep 扫完第一个群就崩 | 先用 tuple 取纯值再循环 |
| 嵌套 context session 不一致 | sweep 内部 `with app.app_context()` 和外部测试 context 分离 | 造的数据 sweep 看不到 | `has_app_context()` 检测，有就复用 |

### 重构回归 bug

| Bug | 根因 | 修复 |
|---|---|---|
| `_app` 永远 None | init_app 里丢了 `global _app` 声明 | 加 `global _app` |
| `_remark_enabled` scope 查不到 | scope 从 `"user"` 误改成 `"contact"` | 改回 `"user"` |
| openid is NULL 兼容过渡行查不到 | 丢了 `openid.is_(None)` fallback | 补回去 |
| mock 没打到 quote_analyzer | 只 mock auto_quote.qq_client，没 mock 新模块 | mock backend + auto_quote + quote_analyzer 三处 |
| **Leader 切换 owner_device 不更新** | analyze_group 入口只 `get` state，从不把调用方 openid 写回去 | 加 `caller_openid` 参数，入口处自动更新 |

---

## 10. 后续拓展点

| 方向 | 说明 | 优先级 |
|---|---|---|
| **auto_send_pending 真实发送** | quote_mode=auto 时调中间方 API 发消息，scheduler 定时扫 pending。当前只落单不自动发 | P1（依赖外部 API） |
| **单聊补漏** | 如果发现"消息已入库但没生成 quote_inquiry"的情况，考虑加 `quote_conv_progress` 表，每个 conv 扫 `last_analyzed_msg_id vs MAX(message.id)` 差距 | P2（需线上数据确认有漏） |
| **时间闸门（ai_enabled_at）统一到群级** | 目前 quote_config 是设备级的。多设备同一群，某台设备 AI 开了、另一台没开 → 谁来分析？当前看 owner_device 的配置。如果 owner 那台 AI 关了，群级其实没人分析。可以考虑 quote_group_state 里加 `ai_enabled_at` 字段，sweep 按群级判断 | P2 |
| **quote_group_state.last_message_at 回填** | 当前 sweep 用子查询现算 `MAX(CASE WHEN direction=1 THEN create_time END)`。可以在 `on_new_message` 里顺手更新 last_message_at，sweep 直接读字段 | P3（性能优化） |
| **progress 卡住告警** | 如果 `last_analyzed_at` 超过 24h 没推进但群里一直在收新消息（`MAX(message.id)` 持续增长）→ owner 设备可能离线很久了。可考虑告警/自动切 owner | P3 |
| **sweep 多群并行** | 当前 sweep 是串行 for 循环扫所有群。活跃群多了之后可以加并发（ThreadPoolExecutor，限流） | P3 |

---

## 11. 关键 SQL / 配置速查

**建表 SQL（db_migrate.py 自动执行）：**
```sql
CREATE TABLE IF NOT EXISTS quote_group_state (
  group_wxid VARCHAR(128) PRIMARY KEY,
  owner_device VARCHAR(64) NOT NULL,
  last_analyzed_msg_id BIGINT NOT NULL DEFAULT 0,
  last_analyzed_at DATETIME NULL,
  last_message_at DATETIME NULL,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  INDEX idx_qgs_owner (owner_device),
  INDEX idx_qgs_last_msg (last_message_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
```

**生产数据修复 SQL（上线前手动执行）：**
```sql
-- 1. 恢复 BBR 群 owner_device（测试数据可能污染）
UPDATE quote_group_state
SET owner_device = 'B636769FFDAE0882AAB8C4D0138D0677',
    last_analyzed_msg_id = 0, updated_at = NOW()
WHERE group_wxid = '46007508158@chatroom';

-- 2. 给 BBR 群开自动报价
UPDATE contact_remark_config
SET auto_quote_enabled = 1, quote_mode = 'auto'
WHERE scope_type='group' AND target_wxid='46007508158@chatroom'
  AND openid='B636769FFDAE0882AAB8C4D0138D0677';

-- 3. 设备级开 AI 开关
UPDATE quote_config SET ai_enabled = 1
WHERE scope='device' AND openid='B636769FFDAE0882AAB8C4D0138D0677';
```

**scheduler 注册（app.py 自动执行）：**
```python
# init_scheduler() 里
scheduled("quote_sweep", lambda: sweep_missed_quotes(app)),
           minutes=SWEEP_INTERVAL_MINUTES,   # 5
           id="quote_group_sweep",
```

---

## 12. 提交规范与本次对照

| 规范 | 本次 |
|---|---|
| 没有流程图不写业务代码 | ✅ 先画架构图（见本文件 §1） |
| 一个文件一个职责，超 400 行必须拆 | ✅ auto_quote.py 619→180；新增 quote_utils/quote_analyzer/quote_sweep 三模块 |
| 函数超 80 行考虑拆 | ✅ analyze_conversation 112→抽 `_progress_and_commit` + 共享工具；sweep_missed_quotes 84 行保持可接受 |
| 每完成 2-3 个功能做一次重构 | ✅ 群级 analyze_group / sweep / 两层门槛 → 测完即拆模块 |
| 核心业务写单测 | ✅ 40 单测 + 12 E2E |
| 提交规范 feat / fix / refactor | ✅ `90d95ce feat: 统一调度中心 + 群级补漏 + 模块拆分重构` |
