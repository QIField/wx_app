<script setup>
/** 联系人/群聊详情卡：账号信息 + 统一备注编辑器 + CRM客户关联 + 发消息入口。 */
import { computed, onUnmounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Loading, Plus } from '@element-plus/icons-vue'
import { useContactsStore } from '../stores/contacts'
import { useChatStore } from '../stores/chat'
import { displayNameOf, fmtTime, nameResolved } from '../utils/format'
import { fetchRemarkConfig, saveRemarkConfig, fetchChatRelations, unbindChatRelation } from '../api'
import ContactAvatar from './ContactAvatar.vue'
import RemarkEditor from './RemarkEditor.vue'
import PartnerBindDialog from './PartnerBindDialog.vue'

const emit = defineEmits(['enter-chat'])
const contacts = useContactsStore()
const chat = useChatStore()

const contact = computed(() => contacts.selectedContact)
const typeName = computed(() => (contact.value?.chat_type === 2 ? '群聊' : '好友'))
const hint = ref('')
let hintTimer = null
onUnmounted(() => clearTimeout(hintTimer))

/** CRM 客户关联区状态 */
const bindings = ref([])
const bindingsLoading = ref(false)
const bindingsError = ref('')
const showBindDialog = ref(false)
const unbindingPartner = ref(null)  // { partner_id, fullname }

/** 加载当前联系人已绑定的 CRM 客户 */
async function loadBindings() {
  if (!contact.value) { bindings.value = []; return }
  // 群聊暂不支持 CRM 绑定（绑定锚点是个人 openid）
  if (contact.value.chat_type === 2) { bindings.value = []; return }
  bindingsLoading.value = true
  bindingsError.value = ''
  try {
    const data = await fetchChatRelations(contact.value.id)
    bindings.value = data?.list || []
  } catch (e) {
    bindingsError.value = e.message || '加载失败'
    bindings.value = []
  } finally {
    bindingsLoading.value = false
  }
}

/** 切换联系人自动重拉绑定 */
watch(
  () => contact.value?.id,
  () => { if (contact.value) loadBindings() },
)

function onBound() {
  showBindDialog.value = false
  loadBindings()
}

async function doUnbind() {
  const p = unbindingPartner.value
  if (!p || !contact.value) return
  try {
    await unbindChatRelation({
      row_id: contact.value.id,
      partner_id: p.partner_id,
    })
    ElMessage.success('已解绑')
    unbindingPartner.value = null
    loadBindings()
  } catch (e) {
    ElMessage.error(e.message || '解绑失败')
  }
}

function confirmUnbind(p) {
  ElMessageBox.confirm(
    `确定要解除当前微信用户与 CRM 客户「${p.fullname}」的关联吗？`,
    '确认解绑',
    {
      confirmButtonText: '确认解绑',
      cancelButtonText: '取消',
      type: 'warning',
      confirmButtonClass: 'el-button--danger',
    },
  )
    .then(() => {
      unbindingPartner.value = p
      doUnbind()
    })
    .catch(() => {})
}

/** 备注保存后：同时 patch contacts + chatStore 里的 name
 *  —— displayNameOf(item) 统一读 item.name，改这一处全局响应：
 *  ContactDetail 头部、通讯录搜索结果、ConvList 左栏、当前会话顶部标题。 */
function onRemarkSaved(cfg) {
  const newName = cfg?.display_name
  if (!newName) return
  contacts.patchNameById(contact.value.id, newName)
  if (contact.value.conversation_id) chat.patchConvName(contact.value.conversation_id, newName)
}

/** 发消息：按 contact_id 建/取会话再进（后端校验归属；不传 wxid——脱敏契约）。 */
const opening = ref(false)
async function enterChat() {
  const c = contact.value
  if (!c || opening.value) return
  opening.value = true
  try {
    await chat.openWithContact(c.id, c.chat_type, c.conversation_id)
    emit('enter-chat')
  } catch (e) {
    hint.value = e.message || '发起会话失败'
    clearTimeout(hintTimer)
    hintTimer = setTimeout(() => (hint.value = ''), 2200)
  } finally {
    opening.value = false
  }
}
</script>

<template>
  <div class="contact-detail">
    <template v-if="contact">
      <div class="d-head">
        <ContactAvatar
          :name="contact.name"
          :alias="contact.alias"
          :avatar="contact.avatar"
          :chat-type="contact.chat_type"
          class="avatar"
        />
        <div class="d-title">
          <div class="d-name">{{ displayNameOf(contact) }}</div>
          <!-- 脱敏契约：不再展示「微信号」，改匿名标识 / 资料未同步提示 -->
          <div v-if="nameResolved(contact)" class="d-sub num">匿名标识：{{ contact.alias }}</div>
          <div v-else class="d-sub">资料未同步 · 以匿名编码代称</div>
        </div>
        <span class="type-chip">{{ typeName }}</span>
      </div>

      <div class="d-sec">账号信息</div>
      <div class="kv">
        <div class="kv-row"><span class="k">类型</span><span>{{ typeName }}</span></div>
        <div class="kv-row"><span class="k">最近活跃</span><span class="num">{{ fmtTime(contact.last_msg_at) || '—' }}</span></div>
      </div>

      <!-- 统一备注编辑器：与聊天侧栏同一组件，用户级配置全场景一致 -->
      <RemarkEditor
        :fetch="fetchRemarkConfig"
        :save="saveRemarkConfig"
        :target-key="contact.id"
        @saved="onRemarkSaved"
      />

      <!-- CRM 客户关联区（M:N 三方客户关联 v2） -->
      <div v-if="contact.chat_type !== 2" class="crm-section">
        <div class="crm-head">
          <div class="crm-title">
            <span>CRM 客户关联</span>
            <span class="crm-tag num">{{ bindingsLoading ? '…' : (bindings.length || '0') }} 个已绑定</span>
          </div>
          <el-button size="small" type="primary" @click="showBindDialog = true">
            <el-icon style="margin-right:4px;"><Plus /></el-icon>
            绑定客户
          </el-button>
        </div>

        <!-- 加载态 -->
        <div v-if="bindingsLoading" class="crm-state">
          <el-icon class="is-loading" :size="14"><Loading /></el-icon>
          <span>正在查询已绑定的 CRM 客户…</span>
        </div>

        <!-- 错误态 -->
        <div v-else-if="bindingsError" class="crm-state crm-error">
          <span>{{ bindingsError }}</span>
        </div>

        <!-- 空态 -->
        <div v-else-if="!bindings.length" class="crm-empty">
          当前微信用户尚未关联任何 CRM 客户
        </div>

        <!-- 已绑定列表 -->
        <div v-else class="crm-list">
          <div v-for="b in bindings" :key="b.partner_id" class="crm-item">
            <div class="crm-item-ava">{{ (b.fullname || '?')[0] }}</div>
            <div class="crm-item-main">
              <div class="crm-item-name">{{ b.fullname }}</div>
              <div class="crm-item-meta">
                <span class="lvl-tag" :class="{vip: b.level_name?.includes('VIP'), a: b.level_name?.startsWith('A'), b: b.level_name?.startsWith('B')}">{{ b.level_name || '普通' }}</span>
                <span v-if="b.region">· {{ b.region }}</span>
                <span>· ID <span class="num">{{ b.partner_id }}</span></span>
              </div>
              <div v-if="b.bind_remark" class="crm-item-remark">📝 {{ b.bind_remark }}</div>
              <div class="crm-item-time">绑定于 {{ b.bind_time }}</div>
            </div>
            <el-button size="small" text type="danger" @click="confirmUnbind(b)">解绑</el-button>
          </div>
        </div>
      </div>
      <div v-else class="crm-section crm-disabled">
        <div class="crm-disabled-text">群聊暂不支持 CRM 客户关联</div>
      </div>

      <div class="d-actions">
        <el-button type="primary" size="small" :loading="opening" @click="enterChat">发消息</el-button>
        <span v-if="hint" class="hint">{{ hint }}</span>
      </div>
    </template>

    <div v-else class="empty">
      <svg viewBox="0 0 24 24" width="38" height="38" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
        <path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2" /><circle cx="9" cy="7" r="4" /><path d="M22 21v-2a4 4 0 0 0-3-3.87" /><path d="M16 3.13a4 4 0 0 1 0 7.75" />
      </svg>
      <p>在左侧选择好友或群聊查看资料</p>
      <p class="kbd-tip">按 <kbd>/</kbd> 快速搜索联系人</p>
    </div>

    <!-- 绑定 CRM 客户弹窗 -->
    <PartnerBindDialog
      v-if="showBindDialog"
      :contact-id="contact?.id"
      :bound-list="bindings"
      @close="showBindDialog = false"
      @bound="onBound"
    />
  </div>
</template>

<style scoped>
.contact-detail { height: 100%; overflow-y: auto; user-select: none; }
.contact-detail input { user-select: text; }

.d-head {
  display: flex; align-items: center; gap: 14px;
  padding: 18px 20px;
  user-select: none;
  border-bottom: 1px solid var(--c-border);
  background: linear-gradient(180deg, #fafbfd, #fff);
}
.avatar {
  width: 52px; height: 52px; flex-shrink: 0;
  border-radius: var(--r-md);
  background: var(--c-primary);
  color: #fff; font-size: 20px; font-weight: 600;
  display: flex; align-items: center; justify-content: center;
  user-select: none;
}
.avatar.group { background: var(--c-ok); }
.d-title { flex: 1; min-width: 0; }
.d-name { font-size: 17px; font-weight: 600; }
.d-sub { margin-top: 3px; font-size: 12px; color: var(--c-text-sub); }
.type-chip {
  flex-shrink: 0;
  font-size: 11px; line-height: 18px;
  padding: 0 8px; border-radius: 3px;
  background: var(--c-primary-soft); color: var(--c-primary-deep);
  border: 1px solid #b9d0ff;
}

.d-sec {
  padding: 12px 20px 6px;
  font-size: 11px; font-weight: 700; letter-spacing: 1px;
  color: var(--c-text-sub);
}
.kv { padding: 0 20px; }
.kv-row {
  display: flex; gap: 12px;
  padding: 6px 0;
  border-bottom: 1px dashed #eef1f6;
  font-size: 12.5px;
}
.kv-row:last-child { border-bottom: none; }
.k { width: 64px; flex-shrink: 0; color: var(--c-text-sub); }

.d-actions {
  display: flex; align-items: center; gap: 10px;
  padding: 16px 20px 20px;
  margin-top: 10px;
  border-top: 1px solid var(--c-border);
  background: #fafbfd;
}
.hint { font-size: 11.5px; color: var(--c-warn); }

.empty {
  height: 100%;
  display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 10px;
  color: var(--c-text-sub);
}
.empty p { margin: 0; font-size: 12.5px; }
.kbd-tip kbd {
  font-family: var(--font-num, 'Bahnschrift');
  font-size: 11px;
  border: 1px solid var(--c-border-strong);
  border-bottom-width: 2px; border-radius: 3px;
  padding: 0 5px; color: var(--c-text-sub);
  background: #f8fafd;
}

/* ===== CRM 客户关联区 ===== */
.crm-section {
  margin: 4px 20px 0;
  padding: 10px 12px;
  background: #fafbfd;
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
}
.crm-disabled {
  background: #f4f6fa;
  text-align: center;
}
.crm-disabled-text {
  font-size: 11px; color: var(--c-text-sub); padding: 8px 0;
}

.crm-head {
  display: flex; justify-content: space-between; align-items: center;
  margin-bottom: 8px;
}
.crm-title {
  font-size: 12.5px; font-weight: 600;
  display: flex; align-items: center; gap: 8px;
}
.crm-tag {
  font-size: 11px; line-height: 18px; padding: 0 7px;
  background: var(--c-primary-soft); color: var(--c-primary-deep);
  border-radius: 9px; border: 1px solid #b9d0ff;
}

.crm-state {
  display: flex; align-items: center; gap: 6px;
  padding: 12px; text-align: center;
  font-size: 12px; color: var(--c-text-sub);
}
.crm-error { color: var(--c-danger); }

.crm-empty {
  padding: 14px; text-align: center;
  font-size: 12px; color: var(--c-text-sub);
  background: #fff; border: 1px dashed var(--c-border); border-radius: var(--r-sm);
}

.crm-list { display: flex; flex-direction: column; gap: 6px; }
.crm-item {
  display: flex; gap: 10px; align-items: center;
  padding: 8px 10px;
  background: #fff; border: 1px solid var(--c-border); border-radius: var(--r-sm);
  transition: border-color 0.15s;
}
.crm-item:hover { border-color: var(--c-primary); }

.crm-item-ava {
  width: 32px; height: 32px; flex-shrink: 0;
  border-radius: var(--r-sm);
  background: var(--c-warn); color: #fff;
  font-size: 13px; font-weight: 600;
  display: flex; align-items: center; justify-content: center;
}
.crm-item-main { flex: 1; min-width: 0; }
.crm-item-name {
  font-size: 12.5px; font-weight: 600;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.crm-item-meta {
  margin-top: 2px;
  font-size: 11px; color: var(--c-text-sub);
}
.crm-item-remark {
  margin-top: 3px;
  font-size: 11px; color: var(--c-warn);
}
.crm-item-time {
  margin-top: 2px;
  font-size: 10.5px; color: var(--c-text-sub);
}

.lvl-tag {
  display: inline-block; font-size: 10px; line-height: 16px; padding: 0 6px;
  border-radius: 3px; font-weight: 600;
  background: #f4f6fa; color: var(--c-text-sub); border: 1px solid var(--c-border);
}
.lvl-tag.vip { background: #fff3e6; color: #b35c00; border-color: #ffcf99; }
.lvl-tag.a { background: #fff7d6; color: #8a6d00; border-color: #ffe07a; }
.lvl-tag.b { background: #e8f7ee; color: #1a7f4b; border-color: #b5e3c9; }
</style>
