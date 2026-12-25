<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  ArrowUpRight,
  Download,
  FileCheck,
  LoaderCircle,
  MessageCircleQuestion,
  Play,
  Square,
  Volume2,
} from 'lucide-vue-next'
import type { Action, Note, Segment } from './meetingTypes'
import { localDate, modes } from './meetingTypes'
import { clock, taskDraft } from './meetings.js'
import Avatar from './Avatar.vue'

const props = defineProps<{ note: Note; revision: number; busy: boolean; playing: number }>()
const emit = defineEmits<{
  play: [row: Segment, name: string]
  task: [text: string]
  again: [qa: boolean]
  stop: []
  export: [kind: string, writer?: number]
}>()
const active = ref(props.note.writers.find((w) => w.result)?.id || props.note.writers[0].id)
const writer = computed(() => props.note.writers.find((w) => w.id === active.value)!)
const result = computed(() => writer.value.result)
const owner = ref(''),
  all = ref(false)
const running = computed(() => props.note.status === 'running')
const evidence = computed(() => new Map(props.note.evidence.map((s) => [s.id, s])))
const names = computed(() => new Map(props.note.speakers.map((s) => [s.id, s.name])))
const owners = computed(() =>
  Array.from(new Set(result.value?.actions.map((a) => a.owner || '待确认'))),
)
const tasks = computed(
  () =>
    result.value?.actions.filter((a) => !owner.value || (a.owner || '待确认') === owner.value) || [],
)
const finished = computed(() => props.note.writers.filter((w) => w.result).length)
const groups = computed(() => {
  const r = result.value
  if (!r) return []
  return [
    {
      key: 'summary',
      label: props.note.mode === 'question' ? '回答' : '摘要',
      items: [{ text: r.summary, sources: r.sources }],
    },
    { key: 'points', label: '讨论要点', items: r.points },
    { key: 'decisions', label: '会议决议', items: r.decisions },
    { key: 'actions', label: '行动清单', items: tasks.value },
    { key: 'questions', label: '待确认', items: r.questions },
  ].filter((g) => g.items.length)
})
const origin = ref(0)
const snippet = computed(() => evidence.value.get(origin.value))
watch(active, () => {
  owner.value = ''
  origin.value = 0
})
function play(id: number) {
  const row = evidence.value.get(id)
  if (!row) return
  origin.value = id
  emit('play', row, names.value.get(row.speaker) || '讲话人')
}
function handoff(rows: Action[]) {
  emit('task', taskDraft(props.note.title, rows, props.note.evidence))
}
</script>
<template>
  <div class="mr">
    <div class="mr-summary">
      <div>
        <h2>{{ note.title }}</h2>
        <small
          >{{ modes[note.mode] }} · {{ localDate(note.created) }} ·
          {{ note.segment_count }} 段发言</small
        >
      </div>
      <div class="mr-scope">
        <small>发言范围</small>
        <b :title="note.speakers.map((s) => s.name).join('、')">{{
          note.speakers.map((s) => s.name).join('、')
        }}</b>
      </div>
      <button v-if="running" @click="emit('stop')" :disabled="busy" class="mt-btn mt-danger">
        <Square :size="13" />停止
      </button>
      <button v-else @click="emit('again', true)" class="mt-btn">
        <MessageCircleQuestion :size="15" />继续提问
      </button>
    </div>
    <div v-if="note.revision !== revision" class="mr-warning">
      这是之前标注版本的结果。引用保留当时的文字，重新整理会采用当前校对。
    </div>
    <div v-if="note.status === 'interrupted' || note.status === 'stopped'" class="mr-warning">
      本次整理已中断，已完成的结果保留在这里。
    </div>
    <div v-if="note.status === 'partial'" class="mr-warning">
      部分成员未完成，可以在下方切换成员查看或单独重新整理。
    </div>
    <nav class="mr-tabs" aria-label="整理成员">
      <button
        v-for="w in note.writers"
        :key="w.id"
        @click="active = w.id"
        :aria-pressed="active === w.id"
      >
        <Avatar :index="w.avatar" />
        <span
          ><b>{{ w.name }}</b
          ><small>{{ w.role }}</small></span
        >
        <LoaderCircle v-if="['running', 'queued'].includes(w.status)" :size="15" class="mt-spin" />
        <FileCheck v-else-if="w.result" :size="14" />
        <small v-else>未完成</small>
      </button>
    </nav>
    <div class="mr-scroll" :key="active">
      <div v-if="note.question" class="mr-question">{{ note.question }}</div>
      <div v-if="!result" class="mr-status">
        <Avatar :index="writer.avatar" />
        <b>{{ writer.name }} · {{ writer.phase }}</b>
        <span v-if="running && ['queued', 'running'].includes(writer.status)">
          <LoaderCircle :size="15" class="mt-spin" />
          {{
            writer.total > 1
              ? '已完成 ' + writer.completed + ' / ' + writer.total + ' 步'
              : writer.chunks
                ? '已收到 ' + writer.chunks + ' 个回复片段'
                : '正在等待成员回复'
          }}
        </span>
        <small v-if="running">可以关闭窗口，完成后会在群聊显示纪要入口。</small>
      </div>
      <template v-else>
        <section v-for="g in groups" :key="g.key" :class="'mr-' + g.key + '-group'">
          <div class="mr-group-head">
            <h3>{{ g.label }}</h3>
            <template v-if="g.key === 'actions'">
              <select v-model="owner" aria-label="按负责人筛选待办">
                <option value="">全部负责人</option>
                <option v-for="v in owners" :value="v" :key="v">{{ v }}</option>
              </select>
              <button v-if="tasks.length > 1" class="mt-text" @click="handoff(tasks)">
                将这 {{ tasks.length }} 项转为任务<ArrowUpRight :size="14" />
              </button>
            </template>
          </div>
          <article v-for="(item, i) of g.items" :key="i">
            <div v-if="'owner' in item" class="mr-action">
              <b>{{ item.owner || '负责人待定' }}</b>
              <small>{{ (item as Action).due || '期限待确认' }}</small>
              <button class="mt-text" @click="handoff([item as Action])">
                转为任务<ArrowUpRight :size="13" />
              </button>
            </div>
            <p>
              {{ item.text }}
              <button
                v-for="id in item.sources"
                :key="id"
                class="mr-ref"
                :aria-pressed="playing === id"
                @click="play(id)"
                :title="names.get(evidence.get(id)?.speaker ?? 0) + ' · ' + evidence.get(id)?.text"
              >
                <Volume2 :size="12" v-if="playing === id" /><Play v-else :size="10" />{{
                  clock(evidence.get(id)?.start || 0)
                }}
              </button>
            </p>
          </article>
        </section>
        <small class="mr-proof"
          >{{ writer.model }} · {{ writer.chunks }} 个回复片段 ·
          时间标签可试听原声，重要结论请核对。</small
        >
      </template>
    </div>
    <div class="mr-quote" v-if="snippet">
      <b>{{ names.get(snippet.speaker) }} · {{ clock(snippet.start) }}</b
      >　{{ snippet.text }}
    </div>
    <footer class="mt-footer">
      <button class="mt-btn" :disabled="busy || running" @click="emit('again', false)">重新整理</button>
      <div v-if="finished" class="mr-export">
        <label v-if="finished > 1"><input type="checkbox" v-model="all" />合并成员结果</label>
        <Download :size="15" />
        <button
          v-for="[kind, label] in [
            ['docx', 'Word'],
            ['xlsx', 'Excel'],
            ['pptx', 'PPT'],
          ]"
          :key="kind"
          class="mt-btn"
          :disabled="busy || (!all && !result)"
          @click="emit('export', kind, all ? undefined : writer.id)"
        >
          {{ label }}
        </button>
      </div>
      <small v-else>整理完成后可下载 Word、Excel 或 PPT</small>
    </footer>
  </div>
</template>
<style scoped>
.mr {
  min-height: 0;
  flex: 1;
  display: flex;
  flex-direction: column;
}
.mr-summary,
.mr-group-head,
.mr-action,
.mr-export,
.mr-tabs,
.mr-export label {
  display: flex;
  align-items: center;
  gap: 10px;
}
.mr-summary {
  padding: 16px 26px 12px;
  gap: 20px;
}
.mr-summary > div {
  min-width: 0;
  flex: 1;
}
.mr-summary h2,
.mr-scope b {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  display: block;
}
.mr-summary h2 {
  font-size: 18px;
}
.mr-warning {
  padding: 6px 24px;
  background: #fff7e9;
  color: #865c21;
  font-size: 12px;
}
.mr-tabs {
  overflow: auto;
  padding: 3px 25px 10px;
  border-bottom: 1px solid #f2ecf0;
  flex-shrink: 0;
}
.mr-tabs button {
  white-space: nowrap;
  text-align: left;
  gap: 8px;
  padding: 6px 14px 6px 8px;
  border: 1px solid #eee9ec;
  border-radius: 10px;
}
.mr-tabs button[aria-pressed='true'] {
  background: #fff6fa;
  color: #963968;
  border-color: #efb8d1;
}
.mr-tabs .bot {
  width: 30px;
  height: 30px;
}
.mr-tabs span {
  line-height: 1.4;
}
.mr-tabs small {
  display: block;
  font-size: 11px;
}
.mr-tabs button > svg:not(.bot) {
  color: var(--accent);
}
.mr-scroll {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 18px clamp(22px, 5vw, 72px);
}
.mr-scroll section,
.mr-question {
  max-width: 880px;
  margin: 0 auto 16px;
}
.mr-question {
  color: #705565;
  background: #fcf6f9;
  padding: 12px 15px;
  border-radius: 11px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.mr-status {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  min-height: 150px;
  height: 100%;
  gap: 10px;
  color: #685963;
}
.mr-status .bot {
  width: 46px;
  height: 46px;
}
.mr-group-head {
  margin-bottom: 7px;
}
.mr-group-head h3 {
  font-size: 15px;
}
.mr-group-head select {
  padding: 3px 6px;
  font-size: 12px;
  max-width: 180px;
}
.mr-group-head button,
.mr-action button,
.mr-export {
  margin-left: auto;
}
.mr-scroll p {
  line-height: 1.85;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
  color: #38353a;
}
.mr-scroll article {
  margin-bottom: 8px;
}
.mr-actions-group article {
  padding: 12px 16px;
  border: 1px solid #e8e4e6;
  border-radius: 12px;
}
.mr-action {
  font-size: 13px;
  margin-bottom: 5px;
}
.mr-action b {
  color: #813f65;
}
.mr-ref {
  padding: 0 6px;
  gap: 3px;
  color: #a2396b;
  background: #fcf0f6;
  border-radius: 6px;
  margin-left: 5px;
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  vertical-align: baseline;
}
.mr-ref[aria-pressed='true'] {
  color: white;
  background: #af3d74;
}
.mr-quote {
  padding: 9px 26px;
  font-size: 13px;
  background: #f8f7f9;
  border-top: 1px solid #ede9ec;
  max-height: 88px;
  overflow: auto;
  overflow-wrap: anywhere;
}
.mr-export label {
  font-size: 12px;
  gap: 4px;
  cursor: pointer;
}
.mr-export input {
  accent-color: var(--accent);
}
.mr-proof {
  display: block;
  max-width: 880px;
  margin: 20px auto 0;
}
@media (max-width: 770px) {
  .mr-export {
    gap: 6px;
  }
  .mr-summary {
    padding: 10px 16px;
    gap: 8px;
  }
  .mr-tabs {
    padding-left: 16px;
  }
}
</style>
