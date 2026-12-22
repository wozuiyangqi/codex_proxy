<script setup lang="ts">
import { computed, ref } from 'vue'
import {
  ArrowLeft,
  ChevronRight,
  Download,
  FileDiff,
  FilePenLine,
  FilePlus2,
  FolderPlus,
  History,
  RefreshCw,
  RotateCcw,
  X,
} from 'lucide-vue-next'
import { api, bytes, download } from './types'
import { diffBlocks, undoHint } from './presentation.js'

const props = defineProps<{ room: number }>()
const kinds = {
  mkdir: '创建目录',
  modify: '修改文件',
  create: '新建文件',
  write: '写入文件',
  patch: '局部修改',
}
const icons = {
  mkdir: FolderPlus,
  modify: FilePenLine,
  create: FilePlus2,
  write: FilePenLine,
  patch: FileDiff,
}
const states = {
  applied: '已生效',
  reverted: '已回滚',
  conflict: '冲突',
  failed: '未写入',
  writing: '写入中',
  rolling_back: '回滚中',
  interrupted: '已中断',
}
type Change = {
  id: string
  kind: keyof typeof kinds
  status: keyof typeof states
  source: 'auto' | 'review'
  actor: string
  root: string
  path: string
  created: number
  reverted_at?: number
  rollback_error?: string
  has_backup: boolean
  edit_count?: number
  size_before?: number
  size_after?: number
  result: string
}
type Detail = Change & { preview: string; parents: string[]; bound: boolean }

const dialog = ref<HTMLDialogElement>()
const records = ref<Change[]>([])
const more = ref(false)
const item = ref<Detail>()
const operation = ref('')
const error = ref('')
const base = computed(() => '/rooms/' + props.room + '/changes')
const hint = computed(() => (item.value ? undoHint(item.value) : ''))
const blocks = computed(() => diffBlocks(item.value?.preview || ''))
const stamp = (value: number) => new Date(value).toLocaleString('zh-CN', { hour12: false })

async function run(label: string, work: () => Promise<void>) {
  if (operation.value) return
  error.value = ''
  operation.value = label
  try {
    await work()
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    operation.value = ''
  }
}

function list(append = false) {
  return run('加载中', async () => {
    const before = append ? '?before=' + records.value.at(-1)!.id : ''
    const page = await api(base.value + before)
    records.value = append ? records.value.concat(page.items) : page.items
    more.value = page.more
    item.value = undefined
  })
}

function inspect(key: string) {
  return run('加载中', async () => {
    item.value = await api(base.value + '/' + key)
  })
}

function open(key?: string) {
  records.value = []
  item.value = undefined
  more.value = false
  dialog.value?.showModal()
  if (key) void inspect(key)
  else void list()
}

function undo(row: Detail) {
  return run('回滚中', async () => {
    const result: Change = await api(base.value + '/' + row.id + '/rollback', 'POST')
    item.value = { ...row, rollback_error: undefined, ...result }
  })
}

function backup(row: Detail) {
  return run('下载中', () =>
    download(base.value + '/' + row.id + '/backup', row.path.split('/').at(-1) + '.bak'),
  )
}

defineExpose({ open })
</script>
<template>
  <dialog ref="dialog" aria-labelledby="changes-title" @cancel="operation && $event.preventDefault()">
    <div class="modal-box">
      <div class="modal-head">
        <button
          v-if="item"
          class="icon"
          aria-label="全部修改记录"
          :disabled="!!operation"
          @click="list()"
        >
          <ArrowLeft />
        </button>
        <History v-else :size="20" class="accent" />
        <h2 id="changes-title">{{ item ? '修改详情' : '修改记录' }}</h2>
        <span class="space"></span>
        <button
          class="icon"
          aria-label="刷新修改记录"
          :disabled="!!operation"
          @click="item ? inspect(item.id) : list()"
        >
          <RefreshCw :size="16" />
        </button>
        <button class="icon" :disabled="!!operation" aria-label="关闭修改记录" @click="dialog?.close()">
          <X />
        </button>
      </div>
      <template v-if="item">
        <div class="title-row">
          <span class="state" :class="item.status">{{ states[item.status] }}</span>
          <strong>{{ kinds[item.kind] }} · {{ item.path }}</strong>
        </div>
        <p class="meta">
          {{ item.actor }} · {{ item.source === 'auto' ? '自动读写' : '经你确认' }} ·
          {{ stamp(item.created) }}
        </p>
        <p>项目目录　{{ item.root }}</p>
        <p
          v-if="
            item.kind === 'patch' &&
            item.edit_count &&
            item.size_before != null &&
            item.size_after != null
          "
        >
          {{ item.edit_count }} 处修改 · {{ bytes(item.size_before) }}
          <template v-if="item.size_after !== item.size_before">
            （{{ item.size_after > item.size_before ? '+' : ''
            }}{{ item.size_after - item.size_before }} 字节）
          </template>
          · 仅展示改动片段及起始行号
        </p>
        <p v-if="item.parents.length && item.kind !== 'mkdir'">
          新建目录　{{ item.parents.join('、') }}
        </p>
        <p v-if="item.reverted_at" class="good" role="status">
          已于 {{ stamp(item.reverted_at) }} 回滚
        </p>
        <p v-if="['failed', 'conflict', 'interrupted'].includes(item.status)" class="failed">
          {{ item.result }}
        </p>
        <pre
          v-if="item.preview"
          class="diff"
          aria-label="修改差异"
          tabindex="0"
        ><span v-for="(block, i) in blocks" :key="i" :class="block.style">{{ block.text || ' ' }}</span></pre>
        <p v-if="item.status === 'applied' && !item.bound">
          已解绑或切换项目。重新绑定原目录后才能回滚。
        </p>
        <div class="protection" v-if="hint">
          <RotateCcw :size="16" />
          <p>{{ hint }}如果目标在此后发生变化，将停止回滚。</p>
        </div>
        <p v-if="!error && item.rollback_error" class="failed">{{ item.rollback_error }}</p>
      </template>
      <template v-else>
        <p>本群成员的自动读写和已确认的修改都保存在这里。打开记录可查看差异、下载原文件或回滚。</p>
        <div class="records" v-if="records.length">
          <button
            class="entry"
            v-for="r in records"
            :key="r.id"
            :disabled="!!operation"
            @click="inspect(r.id)"
          >
            <component :is="icons[r.kind]" :size="18" />
            <span class="copy">
              <strong>{{ kinds[r.kind] }} · {{ r.path }}</strong>
              <small
                >{{ r.actor }} · <template v-if="r.edit_count">{{ r.edit_count }} 处 · </template
                >{{ stamp(r.created) }}</small
              >
            </span>
            <span class="state" :class="r.status">{{ states[r.status] }}</span>
            <ChevronRight :size="15" />
          </button>
          <button v-if="more" class="plain older" :disabled="!!operation" @click="list(true)">
            加载更早的记录
          </button>
        </div>
        <div v-else-if="!operation && !error" class="empty-history">本群还没有修改记录</div>
      </template>
      <p v-if="error" class="failed" role="alert">{{ error }}</p>
      <div class="modal-foot" v-if="item || operation">
        <button v-if="item?.has_backup" class="btn" :disabled="!!operation" @click="backup(item)">
          <Download :size="15" />下载原文件
        </button>
        <span class="space"></span>
        <small role="status" v-if="operation">{{ operation }}…</small>
        <button class="btn dark" v-if="item && hint" :disabled="!!operation" @click="undo(item)">
          <RotateCcw :size="15" />一键回滚
        </button>
        <button class="btn" v-else-if="item" :disabled="!!operation" @click="list()">全部记录</button>
      </div>
    </div>
  </dialog>
</template>

<style scoped>
dialog {
  width: min(720px, 95vw);
}
.accent {
  color: var(--accent);
}
.records {
  max-height: 57vh;
  overflow-y: auto;
  margin-top: 16px;
}
.entry {
  width: 100%;
  padding: 13px 8px;
  gap: 12px;
  text-align: left;
  border-bottom: 1px solid var(--line);
}
.entry:hover {
  background: var(--mist);
  border-radius: 10px;
}
.entry svg {
  color: #7c7f79;
  flex: none;
}
.copy {
  display: grid;
  gap: 3px;
  flex: 1;
  min-width: 0;
}
strong {
  overflow-wrap: anywhere;
  font-size: 14px;
  font-weight: 550;
}
small {
  color: var(--muted);
  overflow-wrap: anywhere;
}
.state {
  flex: none;
  color: #62666b;
  background: #eff0ef;
  border-radius: 6px;
  font-size: 12px;
  padding: 3px 7px;
}
.state.applied,
.good {
  color: #186f51;
  background: #e9f8f0;
}
.good {
  padding: 7px 10px;
  margin-top: 10px;
  border-radius: 8px;
}
.state.conflict,
.state.failed,
.state.interrupted {
  color: #a43f28;
  background: #fff1eb;
}
.older {
  display: flex;
  margin: 12px auto;
}
.empty-history {
  padding: 60px 0;
  text-align: center;
  color: var(--muted);
}
.title-row {
  display: flex;
  align-items: center;
  gap: 10px;
}
.meta {
  margin: 10px 0 2px;
}
.diff {
  max-height: 38vh;
  overflow: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font:
    12px/1.65 ui-monospace,
    monospace;
  background: var(--mist);
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 8px 0;
}
.diff span {
  display: block;
  padding: 0 12px;
}
.plus {
  background: #e5f6ec;
  color: #185d45;
}
.minus {
  background: #ffe9ed;
  color: #87263d;
}
.range {
  color: #6c73a0;
}
.protection {
  display: flex;
  gap: 9px;
  align-items: flex-start;
}
.protection svg {
  color: #a42b65;
  margin-top: 3px;
  flex: none;
}
@media (max-width: 520px) {
  .entry {
    gap: 6px;
    padding: 10px 3px;
  }
  .entry svg:first-child {
    display: none;
  }
  .btn {
    padding: 8px 9px;
  }
}
</style>
