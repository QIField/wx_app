/** 聊天共享状态（Pinia）：多设备绑定、会话列表、当前会话、消息、WebSocket 事件分发。 */
import { defineStore } from 'pinia'
import { nextTick } from 'vue'
import { ElMessage } from 'element-plus'
import {
  checkDeviceOnline, connectWs, fetchConversationMembers, fetchConversations, fetchDevices,
  fetchMessages, jumpUnread, locateMessage, markConversationRead, openConversation, sendMediaMessage, sendTextMessage,
  updateConversation, uploadFile,
} from '../api'
import { prewarmThumbs } from '../utils/media'
import { convCacheGet, convCachePut } from '../utils/convCache'
import { notifyIncoming, setNotifyBlockedHandler } from '../utils/notify'

/** 群成员名册在途请求：连打两次 @ 只发一条请求（Pinia 状态不适合放 Promise） */
const membersInflight = new Map()

/** WS 只允许建一条：页面重复挂载（路由切换/热更新）时避免多个连接把同一条消息推多次。 */
let wsStarted = false

/** 消息唯一键：优先 id（统一转字符串，防数字/字符串混用导致去重失效）；无 id 时用
 *  「类型|发送人|时间|内容」指纹兜底，保证同一条消息无论推几次都只保留一条。 */
function msgKey(m) {
  if (m.id != null) return `id:${m.id}`
  return `f:${m.msg_type || ''}|${m.sender_wxid || ''}|${m.create_time || ''}|${m.content || ''}`
}

/** 解析消息时间戳 → 毫秒数；无效返回 Infinity（排到最后）。 */
function timeOf(m) {
  if (!m.create_time) return Infinity
  const t = Date.parse(String(m.create_time).replace(' ', 'T'))
  return Number.isNaN(t) ? Infinity : t
}

/** 消息按 create_time 升序稳定插入（同时间戳时 id 小的在前）。
 *  保证 WS 推送乱序/本地乐观气泡提前插入时，最终列表仍按真实时间正序。 */
function insertSorted(list, msg) {
  const t = timeOf(msg)
  const id = msg.id ?? Infinity
  let lo = 0, hi = list.length
  while (lo < hi) {
    const mi = (lo + hi) >> 1
    const mt = timeOf(list[mi])
    const mid = list[mi].id ?? Infinity
    if (mt > t || (mt === t && mid > id)) hi = mi
    else lo = mi + 1
  }
  list.splice(lo, 0, msg)
}

/** 消息列表去重（同一会话内按 msgKey 合并，保留先出现的那条）。 */
function dedupeMessages(list) {
  const seen = new Set()
  return list.filter((m) => {
    const key = msgKey(m)
    if (seen.has(key)) return false
    seen.add(key)
    return true
  })
}

/** 本地时间戳（与后端 last_msg_at 同格式），发消息后用于即时重排。 */
function nowStamp() {
  const d = new Date()
  const p = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} `
    + `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

/** 上传文件大小上限（与后端 UPLOAD_MAX_BYTES 默认一致）。 */
const UPLOAD_MAX_BYTES = 50 * 1024 * 1024

/** 媒体类会话摘要占位；文件类直接显示文件名。 */
const MEDIA_SUMMARY = { 2: '[图片]', 4: '[视频]' }

/** 按 MIME 分发 msg_type：image/*→2 图片，video/*→4 视频，其余（excel/pdf/zip…）→3 文件。 */
function msgTypeOf(file) {
  if (file.type.startsWith('image/')) return 2
  if (file.type.startsWith('video/')) return 4
  return 3
}

/** 量本地图片的自然宽高（上传前量一次）：随 payload 落库后，气泡加载前就能按
 *  真实比例占位，避免宽图被骨架屏的 min-height 撑出一截灰底。
 *  用 createObjectURL 读本地文件，不需要先把图传到服务端；读失败返回 null。 */
function imageSizeOf(file) {
  return new Promise((resolve) => {
    const objectUrl = URL.createObjectURL(file)
    const img = new Image()
    img.onload = () => {
      URL.revokeObjectURL(objectUrl)
      resolve({ w: img.naturalWidth, h: img.naturalHeight })
    }
    img.onerror = () => {
      URL.revokeObjectURL(objectUrl)
      resolve(null)
    }
    img.src = objectUrl
  })
}

/** 按类型组装发消息 payload：url 给中间方下载，path 给本地气泡预览。 */
function mediaPayloadOf(type, up, size) {
  if (type === 2) {
    const p = { img_url: up.url, path: up.path }
    if (size) { p.w = size.w; p.h = size.h } // 后端原样落库，前端预览当占位尺寸用
    return p
  }
  if (type === 4) return { video_url: up.url, thumb_url: '', video_duration: 0, path: up.path }
  return { file_url: up.url, file_name: up.file_name, path: up.path }
}

/** 会话摘要兜底：WS 推送优先用后端算好的 d.summary；缺失时（旧后端）
 * 未识别的微信 XML 显示 [系统消息]，系统灰条自带可读文案直接用。 */
function summaryOf(d) {
  if (d.summary) return d.summary
  const isXml = typeof d.content === 'string' && d.content.trimStart().startsWith('<')
  if (isXml) return '[系统消息]'
  if (d.payload?.system) return d.content || '[系统消息]'
  return d.content || ''
}

/** 设备卡片在线状态轮询定时器（模块级：Pinia store 单例共享）。 */
let devPollTimer = null

/** 消息列表请求序号（模块级）：切会话/切账号时递增，迟到的旧响应凭序号丢弃。
 *  修复快速切换会话时旧会话消息串进新会话窗口的竞态（标题与内容对不上）。 */
let msgListSeq = 0

export const useChatStore = defineStore('chat', {
  state: () => ({
    conversations: [],   // 当前设备下的左栏列表
    currentId: null,     // 当前选中的会话 id
    currentMessages: [], // 当前会话的聊天记录（时间正序）
    loadingMessages: false,
    hasMoreBefore: false,  // 还有更早的记录可翻（往上滚到顶触发）
    hasMoreAfter: false,   // 还有更晚的记录可翻（往下滚到底触发；定位场景补齐上下文时用）
    loadingMore: false,
    entryUnreadCount: 0,  // 本次 selectConversation 时 conv.unread_count 的快照；WS 期间冻结不更新，"跳到未读"按钮用它算倒数位置
    messagesLoaded: 0,   // loadMessages 完成计数器（ChatPanel 用它对齐"真实数据已就绪"的时机）
    devices: [],         // 绑定的聊天账号卡片 [{openid, remark, display_name, online, unread}]
    activeOpenid: '',    // 当前查看的聊天账号（缺省=第一个绑定）
    switchingDevice: false, // 切换账号中：全局 loading 锁，阻止重复点击/其他操作
    operatorName: '',    // 当前登录人姓名：本地乐观气泡直接显示操作人
    membersByConv: {},   // 群成员名册缓存 { convId: [{id,name,avatar,alias,pinyin,initials}] }
  }),

  getters: {
    currentConv: (s) => s.conversations.find((c) => c.id === s.currentId) || null,

    /** 当前会话的群成员名册（@ 提及选择器用；单聊为空数组）。 */
    currentMembers: (s) => s.membersByConv[s.currentId] || [],

    /** 找回我的某台绑定设备卡片（找不到说明消息属于别人的设备）。 */
    myDevice: (s) => (openid) => s.devices.find((d) => d.openid === openid) || null,

    activeDevice() {
      return this.myDevice(this.activeOpenid)
    },

    /** 统一未读模块：当前账号按会话列表实时求和，其他账号用设备快照计数。
     *  侧栏「会话」红点与顶栏账号卡片红点必须都从这里取数，保证两处始终同步。 */
    unreadOf() {
      return (openid) => {
        if (openid === this.activeOpenid) {
          return this.conversations.reduce((n, c) => n + (c.unread_count || 0), 0)
        }
        return this.myDevice(openid)?.unread || 0
      }
    },

    /** 当前账号总未读（侧栏「会话」按钮红点）。 */
    totalUnread() {
      return this.unreadOf(this.activeOpenid)
    },
  },

  actions: {
    /** 绑定设备卡片：首次载入默认选第一个；之后重拉即同步未读/在线状态。 */
    async loadDevices(selectFirst = false) {
      this.devices = await fetchDevices()
      if ((selectFirst || !this.activeOpenid) && this.devices.length) {
        this.activeOpenid = this.devices[0].openid
      }
    },

    /** 设备卡片轮询：后端定时任务回写 online（默认 10 分钟一轮），前端定时重拉展示最新结果。 */
    startDevicePolling(intervalMs = 60000) {
      if (devPollTimer) return
      devPollTimer = setInterval(() => { this.loadDevices() }, intervalMs)
    },

    stopDevicePolling() {
      if (devPollTimer) { clearInterval(devPollTimer); devPollTimer = null }
    },

    /** 点击账号卡片：先即时查一次在线状态刷新圆点；非当前卡片则切换会话视图。 */
    clickDevice(openid) {
      this.refreshDeviceOnline(openid) // 不等待：检测结果回来就地更新卡片圆点
      if (openid === this.activeOpenid) return
      return this.switchDevice(openid)
    },

    /** 即时在线检测：只更新对应卡片的圆点，失败保持原状。 */
    async refreshDeviceOnline(openid) {
      try {
        const data = await checkDeviceOnline(openid)
        const dev = this.myDevice(openid)
        if (dev) dev.online = data.online
      } catch { /* 检测失败不改状态，等定时检测纠正 */ }
    },

    /** 切换聊天账号：清当前会话并重拉列表（通讯录由页面监听 activeOpenid 重拉）。
     *  [perf] 端到端分段：total / devices_ms / convs_ms —— 和后端 [perf] conversations 对拼看全链路。
     *  switchingDevice=true 期间全局 loading 锁，阻止重复点击和其他操作。
     *
     *  关键时序：先请求新设备的 conversations（用局部 openid 传参），拿到结果后再切换 activeOpenid。
     *  否则 activeOpenid 已指向新设备、但 conversations 还是旧设备的，unreadOf 会把旧设备的未读数
     *  错误累加到新设备卡片上（旧设备的卡片反而瞬间归零）。 */
    async switchDevice(openid) {
      if (openid === this.activeOpenid || this.switchingDevice) return
      this.switchingDevice = true
      try {
        const t0 = performance.now()
        // 1. 先发请求：用局部 openid 拉新设备的 conversations，但不动状态
        const [devices, convs] = await Promise.all([
          fetchDevices(),
          fetchConversations(openid),
        ])
        // 2. 请求都回来了，再一次性切换状态（此时 unreadOf 对所有设备都返回正确值）
        this.activeOpenid = openid
        this.currentId = null
        this.currentMessages = []
        this.membersByConv = {} // 名册按账号隔离，换号必须清缓存
        this.hasMoreBefore = false
        this.hasMoreAfter = false
        this.devices = devices
        this.conversations = convs
        console.info(
          `[perf] switchDevice openid=${openid.slice(0, 8)} total=${(performance.now() - t0).toFixed(0)}ms`
        )
      } finally {
        this.switchingDevice = false
      }
    },

    async loadConversations(openid) {
      // 未读一律以后端为准：不因"正在打开"而清除，只有用户点击会话窗口内容才算已读
      this.conversations = await fetchConversations(openid ?? this.activeOpenid)
    },

    /** 从通讯录发起会话：按 contact_id 建/取（contact 行自带 conversation_id 时本地直进；不传 wxid——脱敏契约）。 */
    async openWithContact(contactId, chatType, convId) {
      let id = convId || null
      if (!id) {
        const conv = await openConversation(contactId, chatType, this.activeOpenid)
        id = conv.id
        await this.loadConversations()
      }
      await this.selectConversation(id)
    },

    /** 拉取会话消息并整体替换视图（整表拉取唯一入口）。
     *  每次调用递增 msgListSeq：响应回来若已切走（别的会话/账号）或已有
     *  更新一轮请求，直接丢弃——根治快速切换会话时旧响应串窗的竞态。 */
    async loadMessages(id, perfMarks) {
      const seq = ++msgListSeq
      const tApi = performance.now()
      try {
        const data = await fetchMessages(id)
        const apiMs = performance.now() - tApi
        if (seq !== msgListSeq || this.currentId !== id) return
        const tAssemble = performance.now()
        this.currentMessages = dedupeMessages(data.messages)
        this.hasMoreBefore = !!data.next_before_id
        this.hasMoreAfter = !!data.next_after_id
        convCachePut(this.activeOpenid, id, this.currentMessages, this.hasMoreBefore, this.hasMoreAfter)
        prewarmThumbs(data.messages)
        const assembleMs = performance.now() - tAssemble

        // 分层耗时总打印（由 selectConversation 传入 perfMarks）
        if (perfMarks) {
          const now = performance.now()
          const markReadMs = perfMarks.markReadDone != null
            ? perfMarks.markReadDone - perfMarks.markReadStart : null
          const snapshotMs = perfMarks.snapshotEnd - perfMarks.t0
          const totalMs = now - perfMarks.t0
          console.info(
            `[perf] 打开会话#${id}: ` +
            `markRead=${markReadMs != null ? markReadMs.toFixed(0) + 'ms' : '并行中'} ` +
            `snapshot=${snapshotMs.toFixed(0)}ms ` +
            `接口=${apiMs.toFixed(0)}ms ` +
            `组装=${assembleMs.toFixed(0)}ms ` +
            `合计=${totalMs.toFixed(0)}ms ` +
            `消息数=${data.messages.length}`
          )
          this._perfT0 = null
        } else if (this._perfT0 != null) {
          // 兼容无 perfMarks 的调用路径（如 ensureOpened 直接走 loadMessages）
          const total = performance.now() - this._perfT0
          this._perfT0 = null
          console.info(`[perf] loadMessages#${id}: 接口=${apiMs.toFixed(0)}ms 合计=${total.toFixed(0)}ms`)
        }
      } catch (e) {
        if (seq === msgListSeq && this.currentId === id) {
          ElMessage.error(`加载消息失败：${e.message || e}`)
        }
        console.warn('[chat] loadMessages 失败', id, e)
      } finally {
        if (seq === msgListSeq) {
          this.loadingMessages = false
          this.messagesLoaded++ // ← 必须在 loadingMessages=false 之后递增，否则 ChatPanel 的 finalizePosition 会被守卫挡住
        }
      }
    },

    async selectConversation(id) {
      const _pm = { t0: performance.now() } // 分层耗时锚点
      this._perfT0 = _pm.t0
      const conv = this.conversations.find((c) => c.id === id)
      // 在 markCurrentRead 清红点之前，先冻结 unread_count 快照——WS 期间不会更新，
      // ChatPanel 的"跳到未读"按钮用它算倒数定位；按钮值显示的就是这个快照
      this.entryUnreadCount = conv?.unread_count || 0
      this.currentId = id

      // markCurrentRead 并行发起（不阻塞主路径），完成时单独记录耗时
      _pm.markReadStart = performance.now()
      this.markCurrentRead().then(() => {
        _pm.markReadDone = performance.now()
        console.info(`[perf] markCurrentRead#${id}: ${(_pm.markReadDone - _pm.markReadStart).toFixed(0)}ms`)
      }).catch(() => { _pm.markReadDone = performance.now() })

      // A方案：点过的会话先渲染快照（点击即显示、无骨架屏），随后后台静默刷新纠正
      const cached = convCacheGet(this.activeOpenid, id)
      this.currentMessages = cached ? cached.messages : []
      this.hasMoreBefore = cached ? cached.hasMoreBefore : false
      this.hasMoreAfter = cached ? cached.hasMoreAfter : false
      this.loadingMessages = !cached
      _pm.snapshotEnd = performance.now()

      await this.loadMessages(id, _pm)
    },

    /** 用户点击了会话窗口范围内的内容：当前会话才算已读（本地清零并落库）。 */
    async markCurrentRead() {
      const conv = this.currentConv
      if (!conv || !conv.unread_count) return
      conv.unread_count = 0
      try {
        const res = await markConversationRead(conv.id)
        // 同步后端返回的 last_read_at 到 store，保持前后端数据一致
        if (res?.last_read_at) conv.last_read_at = res.last_read_at
      } catch (e) {
        console.warn('[chat] markCurrentRead PATCH 失败', e)
      }
    },

    /** 开窗即读（未读定位等场景复用）：已在窗口内只清红点，避免重拉消息闪烁；
     *  不在窗口内则走正常切换加载（selectConversation 内部同样会清红点落库）。 */
    async ensureOpened(id) {
      if (this.currentId === id) { this.markCurrentRead(); return }
      await this.selectConversation(id)
    },

    /** 右键菜单会话操作：乐观更新本地 → PATCH 落库（{pinned|read|muted}）→ 按后端返回校正并重排；失败回滚并抛错由调用方提示。 */
    async patchConversation(conv, patch) {
      const snap = { pinned: conv.pinned, muted: conv.muted, unread_count: conv.unread_count }
      if ('pinned' in patch) conv.pinned = patch.pinned
      if ('muted' in patch) conv.muted = patch.muted
      if ('read' in patch) conv.unread_count = patch.read ? 0 : 1 // true清未读 / false标为未读(记1)
      try {
        const data = await updateConversation(conv.id, patch)
        conv.pinned = data.pinned
        conv.muted = data.muted
        conv.unread_count = data.unread_count
      } catch (e) {
        Object.assign(conv, snap)
        throw e
      } finally {
        this.sortConversations() // 乐观/校正/回滚三种结局统一重排
      }
    },

    /** 往前翻更早的记录（滚动到顶时调）。 */
    async loadOlderMessages() {
      if (!this.currentId || !this.hasMoreBefore || this.loadingMore) return
      const convId = this.currentId
      this.loadingMore = true
      try {
        const oldest = this.currentMessages[0]?.id
        const data = await fetchMessages(convId, { beforeId: oldest })
        if (this.currentId !== convId) return
        this.currentMessages = dedupeMessages([...data.messages, ...this.currentMessages])
        this.hasMoreBefore = !!data.next_before_id
        this.hasMoreAfter = !!data.next_after_id
      } finally {
        this.loadingMore = false
      }
    },

    /** 往后翻更晚的记录（滚到底时调；定位场景补齐上下文后用）。 */
    async loadNewerMessages() {
      if (!this.currentId || !this.hasMoreAfter || this.loadingMore) return
      const convId = this.currentId
      this.loadingMore = true
      try {
        const newest = this.currentMessages[this.currentMessages.length - 1]?.id
        const data = await fetchMessages(convId, { afterId: newest })
        if (this.currentId !== convId) return
        this.currentMessages = dedupeMessages([...this.currentMessages, ...data.messages])
        this.hasMoreBefore = !!data.next_before_id
        this.hasMoreAfter = !!data.next_after_id
      } finally {
        this.loadingMore = false
      }
    },

    /** 定位消息：一次 SQL 拿目标 + 前后 ctx 条上下文，替换当前消息列表。
     *  返回 { messages, targetIndex }；调用方（ChatPanel.onHistoryLocate）负责硬跳 + 高亮。 */
    async locateConversationMessage(conversationId, messageId, ctx = 30) {
      const seq = ++msgListSeq
      const tApi = performance.now()
      const data = await locateMessage(conversationId, messageId, ctx)
      if (seq !== msgListSeq) throw new Error('定位请求已过期')
      if (this.currentId !== conversationId) {
        // 如果当前不在目标会话，先切换
        await this.selectConversation(conversationId)
      }
      const apiMs = performance.now() - tApi
      this.currentMessages = dedupeMessages(data.messages)
      this.hasMoreBefore = !!data.next_before_id
      this.hasMoreAfter = !!data.next_after_id
      console.info(
        `[chat] locateMessage#${conversationId} 接口=${apiMs.toFixed(0)}ms n=${data.messages.length} targetIndex=${data.target_index}`
      )
      return { targetIndex: data.target_index, messages: this.currentMessages }
    },

    /** 跳到未读：按 unread_count 倒数算目标消息 id，后端一次 SQL 拿目标 + 前后 ctx 条上下文。
     *  和 locate 同一套替换+硬跳流水线，解决 unread_count > 50 时前端纯滚动找不到目标的问题。
     *  返回 { messages, targetIndex, targetMsgId }；调用方（ChatPanel.onJumpUnread）负责硬跳 + 高亮。 */
    async jumpToUnread(count, ctx = 25) {
      if (!this.currentId) throw new Error('当前没有打开的会话')
      const convId = this.currentId
      const seq = ++msgListSeq
      const tApi = performance.now()
      const data = await jumpUnread(convId, count, ctx)
      if (seq !== msgListSeq) throw new Error('跳转请求已过期')
      if (this.currentId !== convId) throw new Error('跳转期间会话已切换')
      const apiMs = performance.now() - tApi
      this.currentMessages = dedupeMessages(data.messages)
      this.hasMoreBefore = !!data.next_before_id
      this.hasMoreAfter = !!data.next_after_id
      const targetMsg = this.currentMessages[data.target_index]
      console.info(
        `[chat] jumpToUnread#${convId} count=${count} 接口=${apiMs.toFixed(0)}ms n=${data.messages.length} targetIndex=${data.target_index}`
      )
      return { targetIndex: data.target_index, targetMsgId: targetMsg?.id }
    },

    /** 发送成功后的公共收尾：乐观上屏（等待期间切走会话不追加）+ 会话摘要更新置顶。 */
    _afterSend(convId, msg, summary) {
      if (this.currentId === convId) {
        insertSorted(this.currentMessages, {
          direction: 2,
          operator_name: this.operatorName || '客服',
          // 必须复用 nowStamp()（与后端列表同格式 YYYY-MM-DD HH:MM:SS）：
          // 此前用 toLocaleString('zh-CN') 产出 "2026/11/13 ..." 斜杠格式，
          // Date.parse 解析失败，撤回时间窗判断与时间轴分组都会失灵
          create_time: nowStamp(),
          ...msg,
        })
      }
      const conv = this.conversations.find((c) => c.id === convId)
      if (conv) {
        conv.last_msg = summary
        conv.last_msg_at = nowStamp() // 自己发的消息也按最后消息时间置顶
        this.sortConversations()
      }
    },

    /** 拉取并缓存群成员名册：一次取回，之后 @ 检索全在本地做（打字不发请求）。
     *  单聊/未同步名册的群后端返回空列表，前端据此不弹选择层。
     *  membersInflight 保证连打两次 @ 只会发一条请求。 */
    async loadMembers(convId) {
      const cached = this.membersByConv[convId]
      if (cached) return cached
      if (membersInflight.has(convId)) return membersInflight.get(convId)
      const pending = fetchConversationMembers(convId)
        .then((data) => {
          const list = data.list || []
          this.membersByConv[convId] = list
          return list
        })
        .finally(() => membersInflight.delete(convId))
      membersInflight.set(convId, pending)
      return pending
    },

    /** 发文本消息：先本地加"发送中"气泡，等 WS 推最终状态。
     *  atIds 是 @提醒的群成员行号（服务端换算 ats，前端始终不持有 wxid）。 */
    async sendText(content, atIds = []) {
      if (!this.currentId || !content.trim()) return
      const convId = this.currentId
      const payload = atIds.length ? { at_ids: atIds } : {}
      const data = await sendTextMessage(convId, content, payload)
      this._afterSend(convId, {
        id: data.message_id, msg_type: 1, content, payload, status: data.status,
      }, content)
    },

    /** 发媒体消息（2图片/3文件/4视频）：payload 由 sendFile 组好传入。 */
    async sendMedia(msgType, content, payload) {
      if (!this.currentId) return
      const convId = this.currentId
      const data = await sendMediaMessage(convId, msgType, content, payload)
      this._afterSend(convId, {
        id: data.message_id, msg_type: msgType, content, payload, status: data.status,
      }, MEDIA_SUMMARY[msgType] || content || '[媒体]')
    },

    /** 发文件（文件按钮入口）：上传 → 按 MIME 分发类型与 payload → sendMedia。
     *  大小/类型规则收敛在这里，组件只负责选文件和转圈。 */
    async sendFile(file) {
      if (!this.currentId) return
      if (file.size > UPLOAD_MAX_BYTES) throw new Error('文件不能超过 50MB')
      const type = msgTypeOf(file)
      // 图片在浏览器本地先量宽高（不占网络）：预览侧按真实比例占位，杜绝下方灰条
      const size = type === 2 ? await imageSizeOf(file) : null
      const up = await uploadFile(file)
      await this.sendMedia(type, type === 3 ? up.file_name : '', mediaPayloadOf(type, up, size))
    },

    /** 按后端同一规则重排：置顶优先，其余按最后消息时间倒序（无时间排最后）。 */
    sortConversations() {
      this.conversations.sort((a, b) => {
        const pa = a.pinned || 0
        const pb = b.pinned || 0
        if (pa !== pb) return pb - pa
        const ta = a.last_msg_at || ''
        const tb = b.last_msg_at || ''
        return ta < tb ? 1 : ta > tb ? -1 : 0
      })
    },

    /** 连接 WebSocket 并按 data.openid 分发推送。 */
    connect() {
      if (wsStarted) return // 已建连：重复挂载不再新建（旧连接断线会自动重连，无需重开）
      // 提示音被浏览器音频策略拦截时给一次性提示（utils/notify 只回调一次）
      setNotifyBlockedHandler(() => ElMessage.info('提示音被浏览器音频策略拦截，点击页面任意处即可恢复'))
      // 断线重连成功后补拉一次：后端重启/网络闪断期间错过的推送（未读红点、
      // 新消息气泡）靠这里找回来，不用手动刷新页面
      const resync = () => {
        this.loadConversations()
        if (this.currentId) this.loadMessages(this.currentId).catch(() => {})
      }
      connectWs((event, data) => {
        // 路由规则：本账号 → 正常处理；我的其他账号 → 卡片未读+1；别人的 → 忽略。
        // 旧事件不带 openid 时保持原行为（进当前视图）。
        if (data?.openid && data.openid !== this.activeOpenid) {
          if (event === 'new_message' && this.myDevice(data.openid)) this.onCrossMessage(data)
          return
        }
        if (event === 'new_message') this.onNewMessage(data)
        else if (event === 'send_result') this.onSendResult(data)
        else if (event === 'conv_updated') this.onConvUpdated(data)
        else if (event === 'message_revoked') this.onMessageRevoked(data)
      }, resync)
    },

    /** 其他绑定账号来消息：对应卡片未读 +1（不弹框、不响铃；红点由 unreadOf 统一派生）。 */
    onCrossMessage(d) {
      const dev = this.myDevice(d.openid)
      if (!dev) return
      if (d.direction === 1) {
        dev.unread = (dev.unread || 0) + 1
      }
    },

    /** 资料解析完成后推送：重拉列表；当前会话重拉消息（昵称/头像补齐即刷新）。 */
    async onConvUpdated() {
      await this.loadConversations()
      if (this.currentId) await this.loadMessages(this.currentId)
    },

    onNewMessage(d) {
      const conv = this.conversations.find((c) => c.id === d.conversation_id)
      if (conv) {
        // 系统灰条直接用原文；残留的微信 XML（未识别类型）不进会话摘要
        conv.last_msg = summaryOf(d)
        conv.last_msg_at = d.create_time
        // 打开着的会话同样累计未读：只有用户点击会话窗口内容才清零
        if (d.direction === 1) conv.unread_count = (conv.unread_count || 0) + 1
        this.sortConversations() // 新消息必须置顶（置顶会话除外，按时间倒序）
      } else {
        this.loadConversations() // 新联系人的会话不在列表里，重拉
      }

      // 两侧语义合并：isViewing 供下方提示音判断"正在查看不响"（main）；
      // 内层保留 id 映射与去重，保证 v-for :key 唯一、重复推送幂等（11.7）
      const isViewing = d.conversation_id === this.currentId
      if (isViewing) {
        // WS 推送字段是 message_id，必须映射成 id：否则 v-for 的 :key 全是 undefined，
        // Vue 复用 DOM 会让图片气泡错位/被文本行顶替。无 id 时用「类型|发送人|时间|内容」
        // 指纹做稳定 key，保证同一条消息重复推送也只会合并成一条，而不是越推越多。
        const incoming = { ...d, direction: d.direction, status: 1 }
        incoming.id = d.message_id ?? d.id ?? msgKey(incoming)
        const key = msgKey(incoming)
        const exist = this.currentMessages.find((m) => msgKey(m) === key)
        if (exist) Object.assign(exist, incoming)
        else insertSorted(this.currentMessages, incoming)
      }

      if (d.direction === 1) {
        // 微信合并提示音：免打扰/正在查看/系统灰条不响，窗口内一批一响（utils/notify）
        notifyIncoming({ muted: !!conv?.muted, viewing: isViewing, system: !!d.payload?.system })
      }
    },

    onSendResult(d) {
      const msg = this.currentMessages.find((m) => m.id === d.message_id)
      if (msg) msg.status = d.status
    },

    /** 撤回成功（自己/对方）：打标记，气泡变灰条；会话列表摘要同步换成撤回文案 + 时间戳。 */
    onMessageRevoked(d) {
      const msg = this.currentMessages.find((m) => m.id === d.message_id)
      if (msg) msg.payload = { ...(msg.payload || {}), revoked: true }
      const conv = this.conversations.find((c) => c.id === d.conversation_id)
      if (conv) {
        conv.last_msg = d.direction === 2 ? '你撤回了一条消息' : '对方撤回了一条消息'
        if (d.create_time) conv.last_msg_at = d.create_time
        this.sortConversations()
      }
    },

    /** 备注/昵称变更后就地刷新会话列表里对应的 name：ConvList 左栏、当前会话顶部标题
     *  都从 conv.name 读（通过 displayNameOf 统一出口），改这里就全响应。 */
    patchConvName(convId, newName) {
      if (!newName) return
      const conv = this.conversations.find((c) => c.id === convId)
      if (conv) conv.name = newName
    },
  },
})
