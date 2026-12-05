<script setup>
/** 中栏：聊天窗 + 输入框。消息行渲染见 MessageRow.vue（气泡/灰条/卡片），输入与发送见 ChatComposer.vue。
 * 侧栏/骨架屏/多选转发状态见 composables/（usePeerSidePanel/useChatSkeleton/useMultiForward）。 */
import { computed, nextTick, onBeforeUnmount, onMounted, onUnmounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { useChatStore } from '../stores/chat'
import { revokeMessage } from '../api'
import { msgTextOf, canRevoke } from '../utils/message'
import { messageMediaUrlOf } from '../utils/media'
import { copyImage, copyText } from '../utils/clipboard'
import { buildTimeline } from '../utils/timeline'
import { attachTextSelection, detachTextSelection, clearSelection, copyFragmentOf } from '../utils/textSelection'
import { usePeerSidePanel } from '../composables/usePeerSidePanel'
import { useChatSkeleton } from '../composables/useChatSkeleton'
import { useMultiForward } from '../composables/useMultiForward'
import MessageRow from './MessageRow.vue'
import ContextMenu from './ContextMenu.vue'
import ChatComposer from './ChatComposer.vue'
import ForwardPicker from './ForwardPicker.vue'
import ForwardRecord from './ForwardRecord.vue'
import ChatSidePanel from './ChatSidePanel.vue'
import HistoryDialog from './HistoryDialog.vue'

const chat = useChatStore()
const scroller = ref(null)
const composerRef = ref(null)
const rootRef = ref(null) // 根元素：用于监听 v-show 可见性变化
const entryUnreadCount = ref(0) // 本地副本：从 chat store 同步，按钮点击后清 0 隐藏

/* 右侧「客户资料」侧栏：点头像 / 顶部备注名展开，统一备注配置入口 */
const { side, peerLabel, openPeerSide, onRowProfile, onSideSaved } = usePeerSidePanel()

/* 多选与转发：底栏勾选、目标选择器、逐条下发 */
const {
  multi, pickedIds, pickerVisible,
  enterMulti, exitMulti, togglePick, startForward, onPickerConfirm,
} = useMultiForward()

/* 合并卡片回看中的消息 id（历史卡片，ForwardRecord 拉快照） */
const recordMsgId = ref(null)

/* 历史消息弹窗 */
const historyVisible = ref(false)
const historyQuery = ref('')

/* 打开历史弹窗（当前会话内搜索） */
function openHistory() {
  if (!chat.currentId) return
  historyQuery.value = ''
  historyVisible.value = true
}

/* 高亮定位目标消息的 id（CSS 类名匹配） */
const highlightMsgId = ref(null)

/** 正在定位聊天气泡：调 locate 接口拿目标 + 上下文 → 替换消息列表 → 硬跳 + 高亮。
 *  替代原来的"循环翻页直到找到"串行方案（后端一次 SQL 搞定，快一个数量级）。 */
const locating = ref(false)

async function onHistoryLocate(item) {
  const targetConvId = item.convId
  if (!targetConvId) {
    console.warn('[ChatPanel] locateMessage: 缺少 convId，放弃定位', item)
    return
  }

  locating.value = true
  try {
    // === 只有 convId 没有 id → 打开会话滚到底即可（QuoteCard 未关联具体消息的场景） ===
    if (!item.id) {
      await chat.ensureOpened(targetConvId)
      historyVisible.value = false
      await nextTick()
      await new Promise(r => requestAnimationFrame(r))
      locating.value = false // 解锁再滚到底
      stickBottom()
      return
    }

    // ========== 阶段1：后端 locate 接口一次拿目标 + 前后 30 条上下文 ==========
    // store 内部会切换会话 + 替换 currentMessages，返回 targetIndex
    const { targetIndex } = await chat.locateConversationMessage(targetConvId, item.id, 30)
    historyVisible.value = false

    // 等待 DOM 渲染（timeline 重建 + 新 MessageRow 挂载）
    await nextTick()
    await new Promise(r => requestAnimationFrame(r))

    // ========== 阶段2：精确定位 + 高亮 ==========
    locating.value = false // 解锁滚动控制权

    highlightMsgId.value = null

    const targetEl = document.querySelector(`[data-mid="${item.id}"]`)
    if (targetEl) {
      highlightMsgId.value = item.id
      centerOn(targetEl)
    } else {
      console.warn('[ChatPanel] locateMessage: locate 接口命中 index=%d 但 DOM data-mid 不存在，保底滚到底', targetIndex)
      stickBottom()
    }

    setTimeout(() => { highlightMsgId.value = null }, 3000)
  } catch (e) {
    console.error('[ChatPanel] locateMessage 失败', e)
    ElMessage.error('定位消息失败：' + (e.message || e))
  } finally {
    locating.value = false
  }
}

/* ---------- 图片全屏预览：当前会话所有图片可左右切换 ---------- */
const preview = ref(null) // { urls: string[], index: number }；null 即关闭

/* 预览数据源：当前会话里的图片消息，取址与气泡一致（自己发的走本地 path）。
   引用图/表情不进列表；点它们时按单图预览兜底。 */
const previewUrls = computed(() =>
  chat.currentMessages.filter((m) => m.msg_type === 2).map(messageMediaUrlOf)
)

/* 点中的图片在列表里定位下标（el-image-viewer 靠 initial-index 打开对应那张） */
function openPreview(url) {
  const urls = previewUrls.value
  const index = urls.indexOf(url)
  preview.value = index >= 0 ? { urls, index } : { urls: [url], index: 0 }
}

/* 自定义文本选中引擎：Esc/失焦清选等全局监听（骨架屏的尺寸测量见 useChatSkeleton） */
onMounted(() => attachTextSelection())
onUnmounted(() => detachTextSelection())

/* ---------- 输入区高度变化 → 消息区联动滚动 ----------
   监听 ChatComposer 整体容器（拖拽/表情面板/@浮层/输入法均触达），
   若用户贴底则实时重新锚定，保持最后一条消息始终可见；
   非贴底状态不打扰翻历史的视野。 */
let composerRO = null
onMounted(() => {
  const el = composerRef.value?.$el
  if (!el) return
  composerRO = new ResizeObserver(() => {
    if (nearBottom) stickBottom()
  })
  composerRO.observe(el)
})
onBeforeUnmount(() => composerRO?.disconnect())

/* ---------- v-show 可见性变化：从 display:none 切回 block 时，
   如果 selectConversation 已经在隐藏期间执行完了，所有 watch 都不会再触发，
   但 scrollTop 还停在 0 或错误位置。
   MutationObserver 监听根元素 style 属性（v-show 改 display 时触发），
   offsetParent 从 null 变成有值 → 补一次 finalizePosition。 */
let visibilityMO = null
let prevOffsetParent = null
onMounted(() => {
  const root = rootRef.value
  if (!root) return
  prevOffsetParent = root.offsetParent
  visibilityMO = new MutationObserver(() => {
    const cur = root.offsetParent
    if (cur !== prevOffsetParent && cur !== null) {
      // 刚从 display:none 切回可见
      finalizePosition()
    }
    prevOffsetParent = cur
  })
  visibilityMO.observe(root, { attributes: true, attributeFilter: ['style', 'class'] })
})
onBeforeUnmount(() => visibilityMO?.disconnect())

/* 骨架屏：进会话先给呼吸占位，行数按聊天区高度铺满 */
const { skeletonRows } = useChatSkeleton(scroller)

const timeline = computed(() => buildTimeline(chat.currentMessages))

/* 滚动容器唯一入口：el-scrollbar 背后真正滚动的原生 div。此前
   scroller.value?.wrapRef 散落 4 处，收敛后判空与取值口径统一 */
function scrollWrap() {
  return scroller.value?.wrapRef
}

/* 置底：直接赋值 scrollTop，瞬时到位（不做平滑滚动） */
function stickBottom() {
  const w = scrollWrap()
  if (w) w.scrollTop = w.scrollHeight
}

/* 是否贴在底部（±120px 容差）：媒体异步加载撑高时，只有贴底才重新锚定 */
let nearBottom = true
function maybeStickBottom() {
  if (nearBottom) stickBottom()
}

function onScroll({ scrollTop }) {
  // 滚到顶 → 往前翻更早的（hasMoreBefore）
  if (scrollTop === 0) chat.loadOlderMessages()
  const w = scrollWrap()
  if (!w) return
  // 滚到底 → 往后翻更晚的（hasMoreAfter，定位场景补齐上下文后用）
  if (w.scrollHeight - scrollTop - w.clientHeight < 80) chat.loadNewerMessages()
  nearBottom = w.scrollHeight - scrollTop - w.clientHeight < 120
}

/* 上翻加载旧消息的高度补偿：DOM 更新前先记滚动位置，更新后把新增高度
   补回 scrollTop，视野停在与之前相同的消息上（原生锚定的 JS 兜底路径） */
async function compensatePrepend() {
  const prev = scrollWrap()
  const prevH = prev.scrollHeight
  const prevTop = prev.scrollTop
  await nextTick()
  const w = scrollWrap()
  if (w) w.scrollTop = w.scrollHeight - prevH + prevTop
}

/** 把消息 DOM 居中滚到可视区。onHistoryLocate 和未读定位共用。 */
function centerOn(el) {
  const wrap = scrollWrap()
  if (!wrap) return
  const targetRect = el.getBoundingClientRect()
  const wrapRect = wrap.getBoundingClientRect()
  const offsetInWrap = targetRect.top - wrapRect.top + wrap.scrollTop
  const rawTop = offsetInWrap - wrap.clientHeight / 2 + targetRect.height / 2
  const maxTop = Math.max(0, wrap.scrollHeight - wrap.clientHeight)
  wrap.scrollTop = Math.min(Math.max(0, rawTop), maxTop)
}

/* 媒体加载完成由 MessageRow emit mediaload 通知，贴底锚定见 maybeStickBottom */

/* 切会话→定位到最新一条；追加新消息→贴底才跟随；上翻加载旧消息→保持视野不动。
   关键陷阱：store 对 currentMessages 是原地 push（引用不变），而 Vue watch 的旧值
   快照只存引用不存内容 —— 回调触发时新值与旧值是同一个数组，靠「新旧末条 id 对比」
   判追加永远得到相等，自己发的消息就永远走不到强制贴底。
   因此用闭包 seen 记录上次的会话 id / 首末条消息 id 自行比对；length 仅作触发器
   （原地 push 不改引用，不监听长度的话 push 根本不会触发本 watch）。 */
let seen = null // 上次处理到的 { convId, firstId, lastId }
watch(
  () => [chat.currentId, chat.currentMessages, chat.currentMessages.length],
  async ([id, msgs]) => {
    if (!id) {
      seen = null // 会话关闭后清状态，避免重开同一会话时被误判为「未切换」
      return
    }
    const firstId = msgs[0]?.id ?? null
    const lastId = msgs[msgs.length - 1]?.id ?? null
    const switched = !seen || seen.convId !== id
    const appended = !switched && lastId !== seen.lastId
    // prepended 必须带 !switched 前置：首次打开会话时 seen 还是 null，
    // 不加会在 seen.firstId 上空指针崩溃，导致整个贴底 watch 永久失效
    const prepended = !switched && !appended && firstId !== seen.firstId
    seen = { convId: id, firstId, lastId }
    // 定位翻页期间（locating=true）跳过所有滚动操作：
    // watch 不再触发 compensatePrepend / stickBottom / maybeStickBottom，
    // scrollTop 保持不动，让 DOM 在后台静默 prepend 直到阶段2解锁。
    if (locating.value) return
    if (!scrollWrap()) return
    if (switched || appended) {
      const force = switched || (appended && (chat._perfT0 != null || msgs[msgs.length - 1]?.direction === 2))
      if (force) nearBottom = true
      await nextTick()
      force ? stickBottom() : maybeStickBottom()
    } else if (prepended) {
      compensatePrepend()
    } else if (nearBottom) {
      await nextTick()
      stickBottom()
    }
  },
  { immediate: true }
)

/* 撤回消息的"重新编辑"：原文回填输入框并聚焦（回填逻辑在 ChatComposer） */
function onReEdit(content) {
  composerRef.value?.fillAndFocus(content)
}

/* 切会话/换账号必须退出多选：勾选集合按会话隔离，跨会话残留会转发错消息。
   同时清掉自定义文本选中：.msgs 以 currentId 作 :key 全量重建，旧 Range 已失效 */
watch(() => [chat.currentId, chat.activeOpenid], () => {
  exitMulti()
  clearSelection()
})

/* 最终贴底：等 scrollHeight 稳定后再执行。进会话一律贴底，
   未读定位改由"跳到未读"按钮手动触发。 */
let finalizeSeq = 0
async function finalizePosition() {
  const t0 = performance.now()
  const wrap = scrollWrap()
  if (!wrap) return
  if (chat.loadingMessages || !chat.currentId || !chat.currentMessages.length) return

  const seq = ++finalizeSeq
  await nextTick()
  if (seq !== finalizeSeq) return
  await new Promise((r) => requestAnimationFrame(r))

  const wrapNow = scrollWrap()
  if (!wrapNow) return
  stickBottom()
  console.info(`[perf] finalizePosition#${chat.currentId}: ${(performance.now() - t0).toFixed(0)}ms (含 nextTick+rAF+stickBottom)`)
}

/* loadMessages 真正完成后（messagesLoaded 递增）触发 finalizePosition，
   确保用真实数据（而非缓存快照）贴底；同时同步 entryUnreadCount 快照。 */
watch(
  () => [chat.messagesLoaded, chat.currentId],
  ([loaded, id]) => {
    if (!loaded || !id) return
    // 从 store 同步快照值到本地 ref（store 值是 selectConversation 时冻结的）
    const snap = chat.entryUnreadCount
    entryUnreadCount.value = snap > 0 ? snap : 0
    finalizePosition()
  },
)

/* 点击"跳到未读"：调后端 jump_unread 接口拿目标 + 前后 ctx 条上下文，
   替换消息列表后居中定位目标，复用 locate 的高亮框；点击后按钮隐藏。
   locating=true 防止主 watch 的 compensatePrepend 跟 centerOn 打架。 */
async function onJumpUnread() {
  const conv = chat.conversations.find((c) => c.id === chat.currentId)
  const count = conv?.unread_count || entryUnreadCount.value
  if (count <= 0) { entryUnreadCount.value = 0; return }

  locating.value = true
  try {
    const { targetMsgId } = await chat.jumpToUnread(count, 25)
    await nextTick()
    await new Promise((r) => requestAnimationFrame(r))

    if (targetMsgId) {
      const el = document.querySelector(`.msgs [data-mid="${targetMsgId}"]`)
      if (el) {
        highlightMsgId.value = targetMsgId
        await nextTick()
        centerOn(el)
        setTimeout(() => { highlightMsgId.value = null }, 3000)
      } else {
        console.warn('[UNREAD] DOM找不到 targetMsgId=', targetMsgId)
      }
    }
  } catch (e) {
    console.warn('[UNREAD] 失败', e)
    ElMessage.warning('跳转未读失败')
  } finally {
    locating.value = false
    entryUnreadCount.value = 0 // 不管成功失败，按钮点击后都隐藏
  }
}

/* ---------- 消息右键菜单 ---------- */
const menu = ref(null) // { msg, x, y }；null 即收起

/* 菜单项随消息能力启停：图片走"复制图片"，其余文本类"复制"，
 * 自己发的未撤回且在 2 分钟内的消息追加"撤回"；转发/多选常驻（收藏后续追加） */
const menuItems = computed(() => {
  const m = menu.value?.msg
  if (!m) return []
  if (multi.value) return [] // 多选模式里右键菜单收口，避免两套选中状态互相打架
  const items = []
  if (m.msg_type === 2) items.push({ key: 'copy', label: '复制图片' })
  else items.push({ key: 'copy', label: '复制', disabled: !msgTextOf(m) })
  items.push({ key: 'forward', label: '转发', sepBefore: true })
  items.push({ key: 'multi', label: '多选' })
  if (canRevoke(m)) items.push({ key: 'revoke', label: '撤回', sepBefore: true })
  return items
})

/* 撤回：调后端下发中间方，成功后复用 store 的撤回处理换灰条
 * （WS 广播 message_revoked 也会到达，store 幂等不冲突）；
 * 失败透传后端提示（如"超过 2 分钟，无法撤回"） */
async function revokeMsg(m) {
  try {
    await revokeMessage(m.id)
    chat.onMessageRevoked({
      message_id: m.id,
      conversation_id: m.conversation_id ?? chat.currentId,
      direction: 2, // 出方向：摘要文案走"你撤回了一条消息"
    })
    ElMessage.success('已撤回')
  } catch (exc) {
    ElMessage.error(exc.message || '撤回失败')
  }
}

/* 菜单分发：撤回走 revokeMsg；复制——文本写文本剪贴板（自定义选区引擎的选中片段
 * 优先，按 msg.id 对比归属；无选中兜底全文），图片复制通道（API/选中复制）由
 * clipboard.copyImage 按环境自选，失败统一 toast */
async function onMenuSelect(key) {
  const m = menu.value?.msg
  menu.value = null
  if (!m) return
  if (key === 'revoke') return revokeMsg(m)
  if (key === 'forward') return startForward({ convId: chat.currentId, msgIds: [m.id] })
  if (key === 'multi') return enterMulti()
  if (key !== 'copy') return
  try {
    if (m.msg_type === 2) {
      await copyImage(
        messageMediaUrlOf(m), // 复制与展示同一张，自己发的也能复制
        document.querySelector(`img[data-mid="${m.id}"]`),
      )
      ElMessage.success('已复制图片')
    } else {
      const frag = copyFragmentOf(m.id) // 选中归属本气泡才返回片段，否则空串
      await copyText(frag || msgTextOf(m))
      ElMessage.success('已复制')
      if (frag) clearSelection() // 片段复制成功后清选（对齐原生复制后选区消失的习惯）
    }
  } catch {
    ElMessage.error('复制失败，可放大图片右键复制')
  }
}

/** 暴露给父层调用的定位接口：{ convId, id } → 切会话 + 滚消息 + 高亮 */
defineExpose({ locateMessage: onHistoryLocate })
</script>

<template>
  <!-- 鼠标在会话窗口内任意位置按下即算已读（含标题栏、消息区、空白、输入框、拖拽条） -->
  <div class="chat" ref="rootRef" @mousedown="chat.markCurrentRead()">
    <div class="chat-main" v-loading="locating" element-loading-text="定位聊天气泡中…">
    <div class="head">
      <template v-if="chat.currentConv">
        <span class="peer peer-link" title="点击设置备注" @click="openPeerSide">{{ peerLabel }}</span>
        <el-tag v-if="chat.currentConv.chat_type === 2" size="small" type="info" effect="plain">群聊</el-tag>
      </template>
      <span v-else>选择左侧会话</span>

      <!-- 历史消息按钮（与聊天名称同一行的最右侧） -->
      <button
        v-if="chat.currentId"
        class="history-btn"
        title="搜索历史消息"
        @click="openHistory"
      >
        <svg xmlns="http://www.w3.org/2000/svg" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
          <path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/>
          <path d="M3 3v5h5"/>
          <path d="M12 7v5l4 2"/>
        </svg>
      </button>
    </div>

    <el-scrollbar ref="scroller" class="scroll" @scroll="onScroll">
      <div v-if="chat.loadingMore" class="tip">加载更早的消息…</div>
      <div v-if="chat.loadingMessages" class="skeleton" aria-hidden="true">
        <template v-for="(r, i) in skeletonRows" :key="i">
          <div v-if="r.time" class="sk-time"></div>
          <div v-else class="sk-row" :class="r.dir" :style="{ '--sk-d': `${-(i % 6) * 0.18}s` }">
            <span class="sk-ava"></span>
            <span class="sk-bubble" :style="{ width: r.w + 'px', height: r.h + 'px' }"></span>
          </div>
        </template>
      </div>
      <el-empty v-else-if="!chat.currentId" description="← 先选一个会话" :image-size="80" />
      <div v-else class="msgs" :key="chat.currentId">
        <template v-for="row in timeline" :key="row.id">
          <div v-if="row.type === 'time'" class="time-line num">
            <span>{{ row.label }}</span>
          </div>
          <MessageRow
            v-else
            :msg="row"
            :conv="chat.currentConv"
            :selectable="multi"
            :picked="pickedIds.has(row.id)"
            :highlight="highlightMsgId === row.id"
            @preview="openPreview"
            @reedit="onReEdit"
            @mediaload="maybeStickBottom"
            @menu="menu = $event"
            @toggle="togglePick"
            @openrecord="recordMsgId = $event.id"
            @profile="onRowProfile"
          />
        </template>
      </div>

      <!-- 跳到未读：进会话后显示，点击后消失；按 entryUnreadCount 倒数定位 -->
      <button
        v-if="entryUnreadCount > 0"
        class="jump-unread"
        type="button"
        @click="onJumpUnread"
      >
        <svg class="ju-arrow" viewBox="0 0 24 24" width="14" height="14">
          <path fill="currentColor" d="M12 7l-8 8h16z"/>
        </svg>
        <span>{{ entryUnreadCount }}</span>
        <span class="ju-label">条新消息</span>
      </button>
    </el-scrollbar>

    <!-- 多选模式底栏：只有「取消/转发」（评审定稿，不放删除）；替代输入框 -->
    <div v-if="multi" class="multi-bar">
      <span class="mb-count">已选 {{ pickedIds.size }} 条</span>
      <span class="mb-hint">选择要转发的消息</span>
      <span class="mb-space"></span>
      <el-button size="small" @click="exitMulti">取消</el-button>
      <el-button
        size="small"
        type="primary"
        :disabled="!pickedIds.size"
        @click="startForward({ convId: chat.currentId, msgIds: [...pickedIds] })"
      >转发</el-button>
    </div>
    <!-- 输入与发送（可拖高、Enter 发送），重新编辑经 ref 回填；多选时隐藏 -->
    <ChatComposer v-show="!multi" ref="composerRef" />
    </div>

    <!-- 右侧「客户资料」侧栏：宽度过渡让位，不遮挡聊天区 -->
    <transition name="rks">
      <ChatSidePanel v-if="side" :target="side" @close="side = null" @saved="onSideSaved" />
    </transition>

    <!-- 图片全屏预览：url-list 多图时 Element 自带左右箭头/键盘方向键切换（微信式） -->
    <el-image-viewer
      v-if="preview"
      :url-list="preview.urls"
      :initial-index="preview.index"
      hide-on-click-modal
      @close="preview = null"
    />

    <!-- 消息右键菜单：弹层职责在 ContextMenu（定位翻转/收起生命周期） -->
    <ContextMenu :pos="menu" :items="menuItems" @select="onMenuSelect" @close="menu = null" />

    <!-- 转发目标选择器：确认后统一逐条真实下发 -->
    <ForwardPicker
      v-if="pickerVisible"
      @confirm="onPickerConfirm"
      @close="pickerVisible = false"
    />
    <!-- 合并卡片回看：历史卡片仍可回看（拉 forward_snapshot 快照） -->
    <ForwardRecord
      :msg-id="recordMsgId"
      @close="recordMsgId = null"
    />

    <!-- 历史消息搜索弹窗 -->
    <HistoryDialog
      v-model:visible="historyVisible"
      :conv-id="chat.currentId"
      :initial-query="historyQuery"
      @locate="onHistoryLocate"
    />
  </div>
</template>

<style scoped>
.chat { display: flex; height: 100%; }
/* 主聊天列：侧栏展开时 flex 让位，聊天区照常可用 */
.chat-main { flex: 1; min-width: 0; display: flex; flex-direction: column; }
.head {
  display: flex; align-items: center; gap: 8px;
  padding: 10px 16px;
  border-bottom: 1px solid var(--c-border);
  background: var(--c-panel);
}
.peer { font-weight: 600; font-size: 14px; user-select: none; }
/* 顶部备注名可点：展开统一备注侧栏（与点头像同源） */
.peer-link { cursor: pointer; }
.peer-link:hover { color: var(--c-primary); }

/* 历史消息按钮：右侧固定位，与标题同行 */
.history-btn {
  margin-left: auto;
  display: flex; align-items: center; justify-content: center;
  width: 28px; height: 28px; padding: 0;
  border: 1px solid var(--c-border-strong);
  border-radius: var(--r-md);
  background: #fff;
  color: var(--c-text-sub);
  cursor: pointer; transition: all 0.15s;
  flex-shrink: 0;
}
.history-btn:hover {
  border-color: var(--c-primary);
  color: var(--c-primary);
  background: var(--c-primary-soft);
}
.scroll { flex: 1; background: var(--c-bg); position: relative; overflow: hidden; }

/* 跳到未读：右下角悬浮胶囊按钮（微信风格） */
.jump-unread {
  position: absolute; right: 14px; bottom: 16px; z-index: 50;
  display: flex; align-items: center; gap: 6px;
  padding: 7px 14px; border-radius: 999px;
  border: none; cursor: pointer;
  background: var(--c-primary); color: #fff;
  font-size: 12px; line-height: 1;
  box-shadow: 0 2px 10px rgba(0, 0, 0, 0.18);
  transition: transform 0.15s ease, opacity 0.15s ease;
  user-select: none;
}
.jump-unread:hover { transform: translateY(-1px); }
.jump-unread:active { transform: translateY(0); }
.jump-unread .ju-arrow { display: block; flex-shrink: 0; }
.jump-unread > span:first-of-type { font-weight: 600; font-size: 13px; }
.jump-unread .ju-label { opacity: 0.9; }
/* S1 滚动锚定：上方媒体加载改变高度时，浏览器原生把位移补偿回 scrollTop，
   视野不动（无宽高预占位的历史消息走此兜底；Safari 不支持时退化为现状） */
.scroll :deep(.el-scrollbar__wrap) { overflow-anchor: auto; }
.tip { text-align: center; color: var(--c-text-sub); font-size: 12px; padding: 8px; }

/* 时间分隔线：居中小胶囊，只在时间断层出现（与 badge 同风格），不再通栏压线 */
.time-line { display: flex; justify-content: center; margin: 14px 0 10px; }
.time-line span {
  font-size: 11px; line-height: 1;
  color: var(--c-primary);
  background: var(--c-primary-soft);
  padding: 4px 10px;
  border-radius: 999px;
  user-select: none;
}

/* 骨架屏：进会话先给呼吸占位，行数按聊天区高度铺满（生成逻辑见 composables/useChatSkeleton） */
.skeleton { padding: 18px 16px 4px; overflow: hidden; }
.sk-row { display: flex; gap: 8px; margin-bottom: 16px; --sk-d: 0s; }
.sk-row.out { flex-direction: row-reverse; }
.sk-ava { width: 30px; height: 30px; flex-shrink: 0; border-radius: var(--r-sm); }
.sk-bubble { border-radius: var(--r-lg); }
.sk-time { --sk-d: 0s; width: 92px; height: 20px; border-radius: 999px; margin: 4px auto 16px; }
.sk-ava, .sk-bubble, .sk-time {
  background: linear-gradient(100deg, #e2e8f2 40%, #f3f6fb 50%, #e2e8f2 60%);
  background-size: 200% 100%;
  animation: shimmer 1.1s linear infinite;
  animation-delay: var(--sk-d); /* 负延迟 = 相位错开，微光成波浪而不是整屏同步闪 */
}
@keyframes shimmer { to { background-position: -200% 0; } }

/* 数据到位后容器整体淡入（:key 切会话重挂载触发）；之后单条新消息仍走 .msg 的 pop */
.msgs { padding: 4px 16px 16px; animation: list-in 0.18s ease-out; }
@keyframes list-in { from { opacity: 0; } to { opacity: 1; } }

/* 多选底栏：替代输入框，与输入区同款顶边框；计数加粗主色 */
.multi-bar {
  display: flex; align-items: center; gap: 10px;
  padding: 10px 16px;
  border-top: 1px solid var(--c-border);
  background: var(--c-panel);
}
.mb-count { font-size: 13px; font-weight: 600; color: var(--c-primary); user-select: none; }
.mb-hint { font-size: 11px; color: var(--c-text-sub); user-select: none; }
.mb-space { flex: 1; }

/* 资料侧栏：宽度滑入/滑出（rk-side 自身 overflow:hidden，让位而非遮挡） */
.rks-enter-active, .rks-leave-active { transition: width 0.2s ease, opacity 0.18s ease; }
.rks-enter-from, .rks-leave-to { width: 0; opacity: 0; }
</style>
