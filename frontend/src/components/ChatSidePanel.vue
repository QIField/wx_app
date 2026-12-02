<script setup>
/** 聊天右侧「客户资料」侧栏：头部信息 + 统一备注编辑器 + CRM客户关联。
 *  由 ChatPanel 触发展开（点头像 / 顶部备注名），收起走头部按钮或 Esc；
 *  群成员目标时展示所属群来源，配置仍为该用户的用户级（全局生效）。 */
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { fetchChatRelations, unbindChatRelation } from '../api'
import ContactAvatar from './ContactAvatar.vue'
import RemarkEditor from './RemarkEditor.vue'
import PartnerBindDialog from './PartnerBindDialog.vue'

const props = defineProps({
  /** { key, apiId, title, subtitle, alias, avatar, chatType, fetch, save, fromGroup, _convId } */
  target: { type: Object, required: true },
})
const emit = defineEmits(['close', 'saved'])

const isGroup = computed(() => props.target.chatType === 2)

/** CRM 客户关联区状态 */
const bindings = ref([])
const bindingsLoading = ref(false)
const bindingsError = ref('')
const showBindDialog = ref(false)

const contactId = computed(() => props.target.apiId)

async function loadBindings() {
  if (!contactId.value || isGroup.value) { bindings.value = []; return }
  bindingsLoading.value = true
  bindingsError.value = ''
  try {
    const data = await fetchChatRelations(contactId.value)
    bindings.value = data?.list || []
  } catch (e) {
    bindingsError.value = e.message || '加载失败'
    bindings.value = []
  } finally {
    bindingsLoading.value = false
  }
}

watch(
  () => props.target.key,
  () => loadBindings(),
  { immediate: true },
)

function onBound() {
  showBindDialog.value = false
  loadBindings()
}

function confirmUnbind(p) {
  ElMessageBox.confirm(
    `确定要解除当前微信用户与 CRM 客户「${p.fullname}」的关联吗？`,
    '确认解绑',
    { confirmButtonText: '确认解绑', cancelButtonText: '取消', type: 'warning' },
  )
    .then(async () => {
      try {
        await unbindChatRelation({ row_id: contactId.value, partner_id: p.partner_id })
        ElMessage.success('已解绑')
        loadBindings()
      } catch (e) {
        ElMessage.error(e.message || '解绑失败')
      }
    })
    .catch(() => {})
}

function onKey(e) {
  if (e.key === 'Escape') emit('close')
}
onMounted(() => window.addEventListener('keydown', onKey))
onUnmounted(() => window.removeEventListener('keydown', onKey))
</script>

<template>
  <aside class="rk-side">
    <div class="rk-head">
      <ContactAvatar
        :name="target.title"
        :alias="target.alias"
        :avatar="target.avatar"
        :chat-type="target.chatType"
        class="rk-ava"
      />
      <div class="rk-title">
        <div class="rk-name">{{ target.title }}</div>
        <!-- 脱敏契约：展示匿名标识，不出现 wxid -->
        <div v-if="target.subtitle" class="rk-sub num">{{ target.subtitle }}</div>
      </div>
      <button class="rk-collapse" title="收起" aria-label="收起资料侧栏" @click="emit('close')">
        <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m15 18-6-6 6-6"/></svg>
      </button>
    </div>

    <div class="rk-body">
      <div v-if="target.fromGroup" class="rk-from">来自群聊成员</div>
      <RemarkEditor
        :key="target.key"
        :fetch="target.fetch"
        :save="target.save"
        :target-key="target.apiId"
        @saved="emit('saved', $event)"
      />

      <!-- CRM 客户关联区 -->
      <div v-if="!isGroup && contactId" class="crm-wrap">
        <div class="crm-head">
          <span class="crm-title">CRM 客户关联 <span class="crm-count num">{{ bindingsLoading ? '…' : bindings.length }}</span></span>
          <el-button size="small" type="primary" @click="showBindDialog = true">+ 绑定</el-button>
        </div>

        <div v-if="bindingsLoading" class="crm-tip">加载中…</div>
        <div v-else-if="bindingsError" class="crm-tip crm-err">{{ bindingsError }}</div>
        <div v-else-if="!bindings.length" class="crm-tip">未绑定任何 CRM 客户</div>
        <div v-else class="crm-list">
          <div v-for="b in bindings" :key="b.partner_id" class="crm-item">
            <div class="crm-ava">{{ (b.fullname || '?')[0] }}</div>
            <div class="crm-main">
              <div class="crm-nm">{{ b.fullname }}</div>
              <div class="crm-meta">
                <span class="lv" :class="{vip: b.level_name?.includes('VIP'), a: b.level_name?.startsWith('A'), b: b.level_name?.startsWith('B')}">{{ b.level_name || '普通' }}</span>
                <span class="id">ID <span class="num">{{ b.partner_id }}</span></span>
              </div>
            </div>
            <el-button size="small" text type="danger" @click="confirmUnbind(b)">解绑</el-button>
          </div>
        </div>
      </div>
      <div v-else-if="isGroup" class="crm-wrap crm-disabled">群聊暂不支持 CRM 客户关联</div>
    </div>

    <PartnerBindDialog
      v-if="showBindDialog && contactId"
      :contact-id="contactId"
      :bound-list="bindings"
      @close="showBindDialog = false"
      @bound="onBound"
    />
  </aside>
</template>

<style scoped>
.rk-side {
  width: 300px; flex-shrink: 0;
  height: 100%;
  display: flex; flex-direction: column;
  overflow: hidden;
  border-left: 1px solid var(--c-border);
  background: var(--c-panel);
  user-select: none;
}
.rk-side input { user-select: text; }

.rk-head {
  display: flex; align-items: center; gap: 12px;
  padding: 16px 14px;
  border-bottom: 1px solid var(--c-border);
  background: linear-gradient(180deg, #fafbfd, #fff);
}
.rk-ava {
  width: 44px; height: 44px; flex-shrink: 0;
  border-radius: var(--r-md);
  background: var(--c-primary);
  color: #fff; font-size: 17px; font-weight: 600;
  display: flex; align-items: center; justify-content: center;
}
.rk-ava.group { background: var(--c-ok); }
.rk-title { flex: 1; min-width: 0; }
.rk-name { font-size: 15px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rk-sub { margin-top: 3px; font-size: 11px; color: var(--c-text-sub); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rk-collapse {
  flex-shrink: 0;
  width: 26px; height: 26px;
  display: flex; align-items: center; justify-content: center;
  border: 1px solid var(--c-border); border-radius: var(--r-sm);
  background: #fff; color: var(--c-text-sub); cursor: pointer;
  transition: color 0.15s, border-color 0.15s;
}
.rk-collapse:hover { color: var(--c-primary); border-color: var(--c-primary); }

.rk-body { flex: 1; overflow-y: auto; }
.rk-from {
  margin: 10px 16px 0;
  font-size: 11px; color: var(--c-text-sub);
  background: #f5f7fa; border-radius: var(--r-sm);
  padding: 5px 8px;
}

/* CRM 客户关联区（侧栏版本 · 更紧凑） */
.crm-wrap {
  margin: 8px 10px 14px;
  padding: 8px 10px;
  background: #fafbfd; border: 1px solid var(--c-border); border-radius: var(--r-sm);
}
.crm-disabled {
  text-align: center; padding: 8px; font-size: 11px; color: var(--c-text-sub);
  background: #f4f6fa; border: 1px dashed var(--c-border); border-radius: var(--r-sm);
  margin: 8px 10px 14px;
}

.crm-head {
  display: flex; justify-content: space-between; align-items: center;
  margin-bottom: 6px;
}
.crm-title { font-size: 12px; font-weight: 600; }
.crm-count {
  display: inline-block; margin-left: 6px;
  font-size: 10.5px; line-height: 16px; padding: 0 6px;
  background: var(--c-primary-soft); color: var(--c-primary-deep);
  border-radius: 9px; border: 1px solid #b9d0ff;
}

.crm-tip { padding: 8px; text-align: center; font-size: 11px; color: var(--c-text-sub); }
.crm-err { color: var(--c-danger); }

.crm-list { display: flex; flex-direction: column; gap: 4px; }
.crm-item {
  display: flex; align-items: center; gap: 6px;
  padding: 6px 8px;
  background: #fff; border: 1px solid var(--c-border); border-radius: var(--r-sm);
}
.crm-item:hover { border-color: var(--c-primary); }
.crm-ava {
  width: 24px; height: 24px; flex-shrink: 0;
  border-radius: var(--r-sm);
  background: var(--c-warn); color: #fff;
  font-size: 11px; font-weight: 600;
  display: flex; align-items: center; justify-content: center;
}
.crm-main { flex: 1; min-width: 0; }
.crm-nm { font-size: 12px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.crm-meta { margin-top: 1px; font-size: 10.5px; color: var(--c-text-sub); display: flex; gap: 6px; align-items: center; }
.crm-meta .id { color: var(--c-border-strong); }
.lv {
  font-size: 9.5px; line-height: 14px; padding: 0 5px;
  border-radius: 3px; font-weight: 600;
  background: #f4f6fa; color: var(--c-text-sub); border: 1px solid var(--c-border);
}
.lv.vip { background: #fff3e6; color: #b35c00; border-color: #ffcf99; }
.lv.a { background: #fff7d6; color: #8a6d00; border-color: #ffe07a; }
.lv.b { background: #e8f7ee; color: #1a7f4b; border-color: #b5e3c9; }
</style>
