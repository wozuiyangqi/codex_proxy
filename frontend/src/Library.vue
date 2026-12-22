<script setup lang="ts">
import { ref, computed, watch } from 'vue'
import {
  X,
  Plus,
  Bot,
  BookOpen,
  ArrowLeft,
  RefreshCw,
  ChevronRight,
  Pencil,
  Share2,
} from 'lucide-vue-next'
import { api, type Catalog, type Profile } from './types'
const props = defineProps<{ catalog: Catalog }>()
const emit = defineEmits<{ close: []; error: [e: unknown]; refresh: [] }>()
const kind = ref<'agents' | 'skills'>('agents')
const term = ref('')
const detail = ref<Profile | null>(null)
const editing = ref(false)
const pending = ref(false)
const list = computed(() =>
  props.catalog[kind.value].filter((p) =>
    (p.name + ' ' + p.description).toLowerCase().includes(term.value.toLowerCase()),
  ),
)
function back() {
  detail.value = null
  editing.value = false
}
watch(kind, () => {
  back()
  term.value = ''
})
async function open(p: Profile) {
  try {
    detail.value = await api('/library/' + kind.value + '/' + p.name)
  } catch (e) {
    emit('error', e)
  }
}
function create() {
  detail.value = {
    name: '',
    description: '',
    instructions: '',
    revision: '',
    shared: false,
    model: '',
    effort: '',
  }
  editing.value = true
}
async function save() {
  if (!detail.value || pending.value) return
  const { name, description, instructions, revision } = detail.value
  pending.value = true
  try {
    await api('/library/agents', 'POST', { name, description, instructions, revision })
    emit('refresh')
    back()
  } catch (e) {
    emit('error', e)
  } finally {
    pending.value = false
  }
}
async function sharing() {
  if (!detail.value || pending.value) return
  const { name, shared, revision } = detail.value
  if (
    !shared &&
    !confirm('将当前版本的完整说明和正文提供给这台机器上的所有 GPTBot 账号，允许其查看和绑定？')
  )
    return
  pending.value = true
  try {
    const response = await api('/library/' + kind.value + '/' + name + '/sharing', 'PUT', {
      shared: !shared,
      revision,
    })
    detail.value.shared = response.shared
    emit('refresh')
  } catch (e) {
    emit('error', e)
  } finally {
    pending.value = false
  }
}
</script>
<template>
  <div class="modal-head">
    <button class="icon" v-if="detail" @click="back" aria-label="返回能力库"><ArrowLeft /></button>
    <h2>{{ editing ? (detail?.revision ? '编辑 Agent' : '新建 Agent') : detail?.name || '能力库' }}</h2>
    <span class="space"></span>
    <button
      v-if="!detail"
      class="icon"
      @click="emit('refresh')"
      title="重新扫描本机"
      aria-label="重新扫描"
    >
      <RefreshCw />
    </button>
    <button class="icon" aria-label="关闭" @click="emit('close')"><X /></button>
  </div>
  <template v-if="!detail">
    <div class="catalog-tabs">
      <button :class="{ active: kind === 'agents' }" @click="kind = 'agents'">
        <Bot :size="16" />Agent <span>{{ catalog.agents.length }}</span>
      </button>
      <button :class="{ active: kind === 'skills' }" @click="kind = 'skills'">
        <BookOpen :size="16" />Skill <span>{{ catalog.skills.length }}</span>
      </button>
    </div>
    <p class="guide">
      {{
        kind === 'agents'
          ? '一个成员可绑定一个 Agent。原生蜂群中点名成员即可使用。'
          : '一个成员可绑定多个 Skill，回复时通过工具逐个加载。'
      }}
    </p>
    <div class="catalog-search">
      <input type="search" aria-label="搜索能力" v-model="term" placeholder="搜索名称或说明" />
      <button class="btn dark" v-if="kind === 'agents' && catalog.editable" @click="create">
        <Plus :size="16" />新建
      </button>
    </div>
    <div class="catalog-list">
      <button v-for="p in list" :key="p.name" @click="open(p)">
        <span
          ><b>{{ p.name }}</b> <small v-if="p.shared">已共享</small>
          <p>{{ p.description }}</p></span
        ><ChevronRight :size="16" />
      </button>
      <p class="catalog-empty" v-if="!list.length">
        {{
          term
            ? '没有匹配项'
            : catalog.editable
              ? '未发现可用配置，请检查 ~/.codex/' + kind
              : '暂无可用能力，请让管理员在能力库中共享。'
        }}
      </p>
    </div>
    <p v-for="warning in catalog.warnings" class="failed" :key="warning">{{ warning }}</p>
  </template>
  <template v-else-if="!editing">
    <p>{{ detail.description }}</p>
    <div class="file-origin">{{ detail.source }}</div>
    <pre class="profile-body">{{ detail.instructions }}</pre>
    <div class="modal-foot" v-if="catalog.editable">
      <button class="btn" @click="sharing" :disabled="pending">
        <Share2 :size="15" />{{ detail.shared ? '停止共享' : '共享给本机账号' }}</button
      ><span class="space"></span>
      <button v-if="kind === 'agents'" class="btn dark" @click="editing = true">
        <Pencil :size="14" />编辑 Agent
      </button>
    </div>
  </template>
  <form v-else @submit.prevent="save">
    <label
      >Agent 名称<input
        v-model.trim="detail.name"
        required
        :disabled="!!detail.revision"
        pattern="[A-Za-z0-9][A-Za-z0-9_\-]{0,63}"
        placeholder="例如 api_reviewer"
    /></label>
    <label
      >用途<input v-model="detail.description" required maxlength="2048" placeholder="适合处理哪些任务"
    /></label>
    <label
      >执行指令<textarea
        v-model="detail.instructions"
        required
        rows="10"
        maxlength="50000"
        placeholder="说明职责、工作方式和边界"
      ></textarea>
    </label>
    <p>保存到本机 ~/.codex/agents。修改时备份旧版本，并停止共享旧配置。</p>
    <div class="modal-foot">
      <button type="button" class="btn" @click="back">取消</button
      ><button class="btn dark" :disabled="pending">保存到本机</button>
    </div>
  </form>
</template>
<style scoped>
.catalog-tabs,
.catalog-search {
  display: flex;
  gap: 8px;
  align-items: center;
  margin-bottom: 14px;
}
.catalog-tabs {
  border-bottom: 1px solid var(--line);
}
.catalog-tabs button {
  padding: 8px 14px 10px;
  border-bottom: 2px solid transparent;
  color: var(--muted);
}
.catalog-tabs .active {
  border-color: #e2a934;
  color: inherit;
  font-weight: 600;
}
.catalog-tabs span {
  font-size: 12px;
  padding: 0 6px;
  border-radius: 6px;
  background: var(--mist);
}
.catalog-search {
  margin: 14px 0 6px;
}
.catalog-search input {
  flex: 1;
  margin: 0 !important;
}
.catalog-list {
  max-height: 50dvh;
  overflow: auto;
}
.catalog-list button {
  width: 100%;
  justify-content: space-between;
  text-align: left;
  padding: 13px 10px;
  border-bottom: 1px solid var(--line);
}
.catalog-list button:hover {
  background: var(--mist);
}
.catalog-list b {
  font-size: 14px;
  overflow-wrap: anywhere;
}
.catalog-list small {
  color: var(--green);
}
.catalog-empty {
  text-align: center;
  padding: 48px 10px;
}
.file-origin {
  font-size: 12px;
  color: var(--muted);
  margin-top: 7px;
}
.profile-body {
  max-height: 46dvh;
  overflow: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  padding: 16px;
  background: var(--mist);
  border-radius: 12px;
  font: 13px/1.75 inherit;
}
</style>
