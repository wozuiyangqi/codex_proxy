<script setup lang="ts">
import { ref, computed } from 'vue'
import {
  ChevronRight,
  LoaderCircle,
  CheckCircle2,
  CircleDashed,
  AlertCircle,
  X,
  Activity,
  History,
} from 'lucide-vue-next'
import { api, type Step } from './types'
import BrowserActions from './BrowserActions.vue'
import CommandApproval from './CommandApproval.vue'
const props = defineProps<{ steps: Step[]; room: number; message: number; live: boolean }>()
const emit = defineEmits<{ error: [e: unknown]; history: [id: string] }>()
const expanded = ref(false),
  review = ref<HTMLDialogElement>(),
  working = ref(false),
  err = ref('')
const action = ref<{
  status: string
  root: string
  kind: string
  path: string
  result?: string
  content: string
  preview: string
  edit_count?: number
  parents: string[]
  change?: string
  automatic?: boolean
} | null>(null)
const endpoint = ref('')
const outcomes = ref<Record<string, string>>({})
const status: Record<string, string> = {
  reviewing: '监督中',
  pending: '待审阅',
  approved: '已完成',
  rejected: '已拒绝',
  expired: '已过期',
  failed: '未完成',
  running: '执行中',
  interrupted: '已中断',
}
const icons = {
  running: LoaderCircle,
  done: CheckCircle2,
  skipped: CircleDashed,
  failed: AlertCircle,
}
const problem = computed(
  () =>
    props.steps.filter(
      (s) =>
        !s.recovered &&
        !s.blocked &&
        !s.screen_uncertain &&
        (s.status === 'failed' || s.status === 'skipped'),
    ).length,
)
const blocked = computed(() => props.steps.filter((s) => s.blocked).length)
const uncertain = computed(() => props.steps.filter((s) => s.screen_uncertain).length)
const current = computed(() => props.steps.find((s) => s.status === 'running'))
const reviews = computed(() => props.steps.filter((s) => s.action))
const changes = computed(() => props.steps.filter((s) => s.change))
function seeChange(id: string) {
  review.value?.close()
  emit('history', id)
}
async function open(id: string) {
  endpoint.value = '/rooms/' + props.room + '/actions/' + id
  err.value = ''
  try {
    action.value = await api(endpoint.value)
    outcomes.value[id] = action.value!.status
    review.value?.showModal()
  } catch (e) {
    emit('error', e)
  }
}
async function decide(approve: boolean) {
  if (working.value || !action.value) return
  working.value = true
  try {
    const result = await api(endpoint.value, 'POST', { approve })
    Object.assign(action.value, result)
    outcomes.value[endpoint.value.split('/').at(-1)!] = result.status
  } catch (e) {
    err.value = (e as Error).message
  } finally {
    working.value = false
  }
}
</script>
<template>
  <div class="execution">
    <button class="run-label" :aria-expanded="expanded" @click="expanded = !expanded">
      <Activity :size="14" />{{ current ? current.title : '执行过程 · ' + steps.length + ' 步' }}
      <span v-if="problem" class="issue">{{ problem }} 项未完成</span>
      <span v-if="uncertain" class="issue">{{ uncertain }} 项系统未确认</span>
      <span v-if="blocked" class="issue">{{ blocked }} 项已拦截</span>
      <ChevronRight :size="13" :class="{ open: expanded }" />
    </button>
    <ol v-if="expanded">
      <li v-for="(s, i) in steps" :key="i" :class="s.screen_uncertain ? 'uncertain' : s.status">
        <component :is="icons[s.status]" :size="14" />
        <div>
          <b>{{ s.title }}</b><small v-if="s.site">{{ s.site }}</small
          ><span>{{ s.detail || '处理中…' }}</span>
          <small v-if="s.recovered">此后已修复并验证通过</small>
          <button v-if="s.change" class="step-link" @click="seeChange(s.change)">查看修改记录</button>
          <small v-if="s.screen_uncertain" :title="s.receipt && 'Codex 回执 ' + s.receipt"
            >请以实际画面为准，勿重复操作</small
          >
          <small v-else-if="s.receipt || s.revision"
            >{{ s.receipt ? 'Codex 回执 ' + s.receipt : '' }}
            {{ s.revision ? '版本 ' + s.revision.slice(0, 8) : '' }}</small
          >
        </div>
        <time>{{ new Date(s.time).toLocaleTimeString('zh-CN', { hour12: false }) }}</time>
      </li>
    </ol>
    <CommandApproval
      v-if="steps.some((s) => s.operation)"
      :steps="steps"
      :room="room"
      :live="live"
      @error="emit('error', $event)"
    />
    <BrowserActions
      v-if="steps.some((s) => s.tool?.startsWith('swarm_browser_'))"
      :steps="steps"
      :room="room"
      :message="message"
      :live="live"
      @error="emit('error', $event)"
    />
    <button class="written" v-if="changes.length" @click="seeChange(changes.at(-1)!.change!)">
      <History :size="14" />{{
        changes.length === 1 ? '查看修改记录' : '查看最近修改 · 本次 ' + changes.length + ' 项'
      }}
    </button>
    <div v-for="step in reviews" :key="step.action" class="review">
      <span>{{ step.title }} · {{ step.detail }}</span
      ><button @click="open(step.action!)">
        {{ step.automatic ? '查看日志' : status[outcomes[step.action!]] || '查看申请' }}
      </button>
    </div>
    <dialog ref="review" @cancel="working && $event.preventDefault()">
      <div class="modal-box" v-if="action">
        <div class="modal-head">
          <h2>
            {{
              action.automatic
                ? '隔离检查日志'
                : action.kind === 'test'
                  ? '审阅测试申请'
                  : action.kind === 'patch'
                    ? '审阅局部修改'
                    : '审阅文件修改'
            }}
          </h2>
          <span class="space"></span><small>{{ status[action.status] }}</small
          ><button class="icon" @click="review?.close()" :disabled="working"><X /></button>
        </div>
        <p>{{ action.root }}{{ action.path ? ' / ' + action.path : '' }}</p>
        <p v-if="action.status === 'reviewing'">
          请等执行人通过本轮监督后，重新打开申请。执行中止时草稿自动失效。
        </p>
        <p v-if="action.status === 'pending' && action.parents?.length">
          确认后将补齐目录 {{ action.parents.join('、') }}
        </p>
        <p v-if="action.automatic">成员已获完整开发权限。检查在无网络的临时项目副本中运行。</p>
        <p v-else-if="action.kind === 'test'">
          将在临时副本中执行项目测试代码。只复制允许读取的小型文本文件，禁止网络访问。请仅运行你信任的项目。
        </p>
        <p v-else-if="action.kind === 'patch'">
          共
          {{ action.edit_count }}
          处修改。下方仅显示改动片段和起始行号。写入前会核对文件版本并备份原文件。
        </p>
        <pre>{{ action.preview }}</pre>
        <details v-if="action.kind === 'write'">
          <summary>写入后的完整文件</summary>
          <pre>{{ action.content }}</pre>
        </details>
        <pre v-if="action.result">{{ action.result }}</pre>
        <button v-if="action.change" class="btn" @click="seeChange(action.change)">
          <History :size="15" />查看修改记录
        </button>
        <p v-if="err" class="failed">{{ err }}</p>
        <div v-if="action.status === 'pending'" class="modal-foot">
          <button class="btn" @click="decide(false)" :disabled="working">拒绝</button
          ><button class="btn dark" @click="decide(true)" :disabled="working">
            {{ working ? '执行中…' : action.kind === 'test' ? '批准运行测试' : '确认写入文件' }}
          </button>
        </div>
      </div>
    </dialog>
  </div>
</template>
<style scoped>
.execution {
  margin: 7px 0;
  color: #656c65;
  font-size: 12px;
}
.run-label,
.review {
  padding: 5px 8px;
  background: #f6f7f4;
  border-radius: 8px;
  max-width: 100%;
  overflow-wrap: anywhere;
  text-align: left;
}
.run-label:hover {
  background: var(--hover);
}
.written,
.step-link {
  color: #a42b65;
  font-size: 12px;
  justify-self: start;
}
.written {
  border-radius: 8px;
  background: #fff0f7;
  padding: 5px 9px;
  margin: 3px 0 3px 5px;
}
.written:hover {
  background: #ffe3ef;
}
.open {
  transform: rotate(90deg);
}
.issue,
.skipped svg {
  color: #a56d1c;
}
ol {
  list-style: none;
  padding: 4px 10px 6px;
  margin: 4px 0;
}
li {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 6px 0;
  overflow-wrap: anywhere;
}
li svg {
  margin-top: 3px;
  color: var(--green);
}
li div {
  flex: 1;
  display: grid;
}
.failed svg {
  color: inherit;
}
li small,
time {
  font-size: 11px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}
.review {
  display: flex;
  justify-content: space-between;
  margin-top: 6px;
  background: #fffaeb;
  padding: 9px 10px;
}
.review button {
  color: #805613;
  font-weight: 600;
  flex-shrink: 0;
}
dialog {
  width: min(780px, 95vw);
}
pre {
  max-height: 45vh;
  white-space: pre-wrap;
  overflow: auto;
  overflow-wrap: anywhere;
  font:
    13px/1.5 ui-monospace,
    monospace;
  background: var(--mist);
  padding: 12px;
  border-radius: 9px;
}
</style>
