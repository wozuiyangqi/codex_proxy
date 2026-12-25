<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { ArrowLeft, ArrowRight, AudioLines, Check, LoaderCircle, Play, Volume2 } from 'lucide-vue-next'
import { api } from './types'
import type { Meeting, Segment, Speaker } from './meetingTypes'
import { message } from './meetingTypes'
import { clock } from './meetings.js'
import {
  BACKGROUND,
  KEEP,
  REVIEW,
  applyCalibration,
  calibrationPlan,
  canSample,
  groupVoices,
} from './voiceGroups.js'

const props = defineProps<{ draft: Meeting; path: string; playing: number }>()
const emit = defineEmits<{
  play: [row: Segment, name: string]
  stop: []
  close: []
  apply: [meeting: Meeting]
}>()
const groups = computed(() => groupVoices(props.draft))
const references = ref(new Set<number>())
function choose(id: number, event: Event) {
  if ((event.target as HTMLInputElement).checked) references.value.add(id)
  else references.value.delete(id)
}
const plan = ref<{ choices: Record<number, number>; targets: { id: number; person: Speaker }[] }>()
const running = ref(false)
const issue = ref('')
const list = ref<HTMLElement>()
let controller: AbortController | undefined
const label = (id: number) => '原组 ' + String(id).padStart(2, '0')
const pending = computed(() =>
  groups.value.reduce((n, g) => n + (plan.value?.choices[g.id] === REVIEW ? g.count : 0), 0),
)
function reset() {
  controller?.abort()
  controller = undefined
  running.value = false
  plan.value = undefined
  issue.value = ''
  list.value?.scrollTo(0, 0)
  emit('stop')
}
onBeforeUnmount(() => controller?.abort())
async function analyze() {
  if (running.value || !references.value.size) return
  issue.value = ''
  emit('stop')
  const handle = new AbortController()
  controller = handle
  running.value = true
  const revision = props.draft.revision
  const samples = [...references.value]
  try {
    const data = await api(
      props.path + '/voices',
      'POST',
      { revision, references: samples },
      handle.signal,
    )
    if (handle.signal.aborted) return
    if (data.revision !== revision || props.draft.revision !== revision)
      throw new Error('发言记录已更新，请重新打开会议')
    plan.value = calibrationPlan(props.draft, samples, data.mapping)
    list.value?.scrollTo(0, 0)
  } catch (e) {
    if (!handle.signal.aborted) issue.value = message(e)
  } finally {
    if (controller === handle) {
      controller = undefined
      running.value = false
    }
  }
}
function apply() {
  if (!plan.value) return
  try {
    emit('apply', applyCalibration(props.draft, plan.value))
  } catch (e) {
    issue.value = message(e)
  }
}
</script>

<template>
  <div class="vc">
    <div class="vc-intro">
      <button class="mt-text" @click="emit('close')"><ArrowLeft :size="15" />返回校对</button>
      <span>仅在本次录音中匹配</span>
    </div>
    <div class="vc-heading">
      <i><AudioLines :size="21" /></i>
      <div>
        <h3>{{ plan ? '核对匹配结果' : '为每位讲话人选一个样本' }}</h3>
        <p>
          {{
            plan
              ? '下拉可改归属。待确认和背景声音不会用于整理，原录音和文字会保留。'
              : '先试听原始分组，给每个人勾选一组清楚的发言。电视声、歌声和不确定的声音留空。'
          }}
        </p>
      </div>
    </div>
    <div class="vc-table" ref="list">
      <div class="vc-row vc-labels">
        <span>原始分组</span><span>当前归属</span><span>代表片段</span>
        <span>{{ plan ? '应用后的归属' : '声音样本' }}</span>
      </div>
      <div
        v-for="g in groups"
        :key="g.id"
        :data-voice="g.id"
        class="vc-row"
        :class="{ selected: references.has(g.id) }"
      >
        <div class="vc-detail">
          <b>{{ label(g.id) }}</b>
          <small>{{ g.count }} 段 · {{ g.ms < 1000 ? '不足 1 秒' : clock(g.ms) }}</small>
        </div>
        <div class="vc-detail">
          <b :title="g.mixed ? '已逐段分配' : g.person.name">{{
            g.mixed ? '已逐段分配' : g.person.name
          }}</b>
          <small v-if="!g.mixed && g.person.role">{{ g.person.role }}</small>
        </div>
        <button
          class="mt-text vc-listen"
          :disabled="running"
          :aria-label="'试听' + label(g.id)"
          @click="emit('play', g.clip, label(g.id))"
        >
          <Volume2 v-if="playing === g.clip.id" :size="14" /><Play v-else :size="13" />{{
            clock(g.clip.start)
          }}
        </button>
        <template v-if="plan">
          <span v-if="references.has(g.id)" class="vc-sample">
            <Check :size="14" /> <b>{{ plan.targets.find((t) => t.id === g.id)?.person.name }}</b>
            <small>样本</small>
          </span>
          <select
            v-else
            v-model.number="plan.choices[g.id]"
            :aria-label="label(g.id) + '匹配结果'"
            :class="{ uncertain: plan.choices[g.id] === REVIEW }"
          >
            <option v-for="t in plan.targets" :key="t.id" :value="t.id">
              {{ t.person.name }} · {{ label(t.id) }}
            </option>
            <option :value="REVIEW">待确认</option>
            <option :value="BACKGROUND">背景声音</option>
            <option :value="KEEP">保留原归属</option>
          </select>
        </template>
        <label v-else-if="canSample(g)" class="vc-check">
          <input
            type="checkbox"
            :disabled="running"
            :aria-label="label(g.id) + '用作样本'"
            :value="g.id"
            :checked="references.has(g.id)"
            @change="choose(g.id, $event)"
          />
          {{ references.has(g.id) ? '已选为样本' : '用作样本' }}
        </label>
        <small v-else>{{
          g.mixed ? '保留逐段校对' : g.person.kind === 'background' ? '已标为背景' : '发言太短'
        }}</small>
      </div>
    </div>
    <div v-if="issue" class="mt-issue" role="alert">{{ issue }}</div>
    <footer class="mt-footer">
      <span class="mt-hint" aria-live="polite">
        <template v-if="running"><LoaderCircle class="mt-spin" :size="15" />正在本机比较声音…</template>
        <template v-else-if="plan">{{ pending }} 段待确认 · 应用后仍需保存校对</template>
        <template v-else>已选 {{ references.size }} 个样本 · 共 {{ groups.length }} 组</template>
      </span>
      <button class="mt-btn" v-if="plan || running" @click="reset">
        {{ running ? '取消匹配' : '重选样本' }}
      </button>
      <button v-if="plan" class="mt-primary" @click="apply"><Check :size="15" />应用到校对</button>
      <button v-else-if="!running" class="mt-primary" :disabled="!references.size" @click="analyze">
        开始匹配 <ArrowRight :size="15" />
      </button>
    </footer>
  </div>
</template>

<style scoped>
.vc {
  display: flex;
  flex-direction: column;
  min-height: 0;
  flex: 1;
  --gutter: clamp(14px, 3.5vw, 44px);
}
.vc-intro,
.vc-heading,
.vc-check,
.vc-sample {
  display: flex;
  align-items: center;
  gap: 9px;
}
.vc-intro {
  padding: 15px var(--gutter) 0;
  justify-content: space-between;
  font-size: 12px;
  color: #807580;
}
.vc-heading {
  padding: 18px var(--gutter) 20px;
  gap: 13px;
}
.vc-heading i {
  display: grid;
  place-items: center;
  border-radius: 12px;
  background: #fbe8f1;
  color: #af326c;
  flex: none;
  width: 42px;
  height: 42px;
}
.vc-heading h3 {
  font-size: 18px;
  letter-spacing: 0.1px;
}
.vc-heading p {
  margin: 3px 0 0;
  color: #6f6570;
  font-size: 13px;
  line-height: 1.6;
}
.vc-table {
  min-height: 0;
  overflow: auto;
  overscroll-behavior: contain;
  flex: 1;
  padding: 0 var(--gutter) 16px;
}
.vc-row {
  display: grid;
  grid-template-columns: 1fr 1.1fr 1fr 1.5fr;
  align-items: center;
  gap: 12px;
  padding: 12px 16px;
  border-bottom: 1px solid #f2edf0;
  font-size: 13px;
  min-height: 64px;
}
.vc-labels {
  position: sticky;
  top: 0;
  z-index: 1;
  min-height: 36px;
  padding-block: 9px;
  border-radius: 9px;
  background: #f8f6f8;
  color: #726872;
  font-size: 12px;
}
.vc-row > * {
  min-width: 0;
}
.vc-row.selected {
  background: #fef7fb;
}
.vc-detail {
  display: grid;
  gap: 2px;
}
.vc-row b,
.vc-row small {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  min-width: 0;
}
.vc-row b {
  font-weight: 550;
}
.vc-row small {
  font-size: 12px;
}
.vc-check,
.vc-listen {
  width: fit-content;
  color: #84365a;
  font-size: 13px;
  cursor: pointer;
  min-height: 30px;
}
.vc-listen {
  font-variant-numeric: tabular-nums;
  gap: 6px;
}
.vc-check input {
  accent-color: #b42e6b;
  width: 16px;
  height: 16px;
  margin: 0;
}
.vc-sample {
  color: #9b2c60;
  gap: 5px;
}
.vc-sample svg,
.vc-sample small {
  flex: none;
}
.vc-row select {
  font-size: 13px;
  width: 100%;
}
.vc-row select.uncertain {
  color: #8c5c18;
  background: #fffaf1;
  border-color: #f2e0bf;
}
@media (max-width: 820px), (max-height: 650px) {
  .vc {
    --gutter: 14px;
  }
  .vc-heading {
    padding-block: 10px;
  }
  .vc-intro {
    padding-top: 9px;
  }
  .vc-heading h3 {
    font-size: 16px;
  }
  .vc-heading p {
    font-size: 12px;
  }
  .vc-row {
    padding: 7px 9px;
    min-height: 51px;
    gap: 7px;
  }
  .vc-labels {
    min-height: 30px;
  }
}
</style>
