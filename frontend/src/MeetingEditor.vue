<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import {
  ArrowRight,
  AudioLines,
  Check,
  ChevronLeft,
  ChevronRight,
  CircleAlert,
  GitMerge,
  ListFilter,
  Play,
  Save,
  Scissors,
  Search,
  Undo2,
  Volume2,
  X,
} from 'lucide-vue-next'
import type { ClipJob, ClipState, Meeting, Segment, Speaker, TimeSpan } from './meetingTypes'
import { annotation, clock, merge, pageOf, sample } from './meetings.js'
import { BACKGROUND, isPerson, newSpeaker, setSpeaker } from './voiceGroups.js'
import { chooseRows, cutPlan, maxCuts, readTime, showTime } from './meetingClips.js'
import MeetingClipBar from './MeetingClipBar.vue'
import MeetingCalibration from './MeetingCalibration.vue'

const props = defineProps<{
  record: Meeting
  path: string
  busy: boolean
  playing: number
  clipState: ClipState
}>()
const emit = defineEmits<{
  play: [row: Segment, name: string]
  stop: []
  save: [payload: unknown, confirmed: boolean]
  dirty: [value: boolean]
  download: [format: 'txt' | 'srt' | 'source']
  error: [e: unknown]
  next: []
  audio: [job: ClipJob]
  cancelAudio: []
  cutsChanged: []
}>()
const draft = ref<Meeting>(JSON.parse(JSON.stringify(props.record)))
const calibrating = ref(false)
const beforeCalibration = ref<{ record: Meeting; dirty: boolean }>()
const background = computed(() => draft.value.speakers.find((p) => p.kind === 'background'))
const dirty = ref(false),
  who = ref(0),
  query = ref(''),
  review = ref(false),
  page = ref(0),
  merging = ref(0)
const focused = ref(0),
  scroll = ref<HTMLElement>()
const pageSize = 40
const picked = ref(new Set<number>())
const ranges = ref<TimeSpan[]>([])
const onlyPicked = ref(false),
  cutting = ref(false)
const from = ref(''),
  until = ref(''),
  invalid = ref('')
const fromField = ref<HTMLInputElement>()
const spanList = ref<HTMLElement>()
const plan = computed(() => cutPlan(props.record, picked.value, ranges.value))
watch(
  () => props.record,
  (record) => {
    // Saving names and text does not move the cuts. Preserve the user's selection.
    draft.value = JSON.parse(JSON.stringify(record))
    beforeCalibration.value = undefined
    calibrating.value = false
    dirty.value = false
    merging.value = 0
    if (!record.speakers.some((s) => s.id === who.value)) who.value = 0
  },
)
watch(plan, () => emit('cutsChanged'))
function clearCuts() {
  picked.value = new Set()
  ranges.value = []
  onlyPicked.value = false
}
function toggleCut(id: number) {
  if (picked.value.has(id)) picked.value.delete(id)
  else picked.value.add(id)
  if (!picked.value.size) onlyPicked.value = false
}
function toggleRows() {
  picked.value = chooseRows(picked.value, rows.value)
  if (!picked.value.size) onlyPicked.value = false
}
async function toggleRange() {
  cutting.value = !cutting.value
  invalid.value = ''
  if (cutting.value) {
    await nextTick()
    fromField.value?.focus()
  }
}
async function addRange() {
  if (props.busy) return
  invalid.value = ''
  try {
    const start = readTime(from.value),
      end = readTime(until.value)
    if (end <= start || end > props.record.duration)
      throw new Error('结束时间应晚于开始时间，且不超过 ' + showTime(props.record.duration))
    if (ranges.value.some((r) => r.start === start && r.end === end)) throw new Error('该时段已添加')
    if (ranges.value.length >= maxCuts) throw new Error('请先减少选择')
    ranges.value.push({ start, end })
    ranges.value.sort((a, b) => a.start - b.start)
    from.value = until.value = ''
    cutting.value = false
    await nextTick()
    spanList.value
      ?.querySelector('[data-cut="' + start + '-' + end + '"]')
      ?.scrollIntoView({ inline: 'nearest', block: 'nearest' })
  } catch (e) {
    invalid.value = (e as Error).message
  }
}
function touch() {
  beforeCalibration.value = undefined
  dirty.value = true
  emit('dirty', true)
}
function showCalibration(show: boolean) {
  emit('stop')
  calibrating.value = show
}
function applyCalibration(record: Meeting) {
  const saved = { record: draft.value, dirty: dirty.value }
  draft.value = record
  merging.value = who.value = page.value = 0
  query.value = ''
  onlyPicked.value = review.value = false
  showCalibration(false)
  touch()
  beforeCalibration.value = saved
}
function undoCalibration() {
  const saved = beforeCalibration.value
  if (!saved || props.busy) return
  emit('stop')
  draft.value = saved.record
  dirty.value = saved.dirty
  emit('dirty', dirty.value)
  beforeCalibration.value = undefined
  merging.value = who.value = page.value = 0
}
function save(confirmed: boolean) {
  if (confirmed && !dirty.value && props.record.confirmed) return emit('next')
  try {
    emit('save', annotation(props.record, draft.value, confirmed), confirmed)
  } catch (e) {
    emit('error', e)
  }
}
const groups = computed(() => {
  const bySpeaker = new Map<number, Segment[]>()
  for (const row of draft.value.segments) {
    const a = bySpeaker.get(row.speaker) || []
    a.push(row)
    bySpeaker.set(row.speaker, a)
  }
  return draft.value.speakers.map((s) => {
    const rows = bySpeaker.get(s.id) ?? []
    return { person: s, n: rows.length, clip: sample(rows, s.id) as Segment | null }
  })
})
const countReview = computed(() => draft.value.segments.filter((s) => s.flags.length).length)
const pending = computed(() => groups.value.find((g) => g.person.kind === 'review' && g.n))
const personCount = computed(() => groups.value.filter((g) => isPerson(g.person) && g.n).length)
const rows = computed(() => {
  if (onlyPicked.value) return draft.value.segments.filter((s) => picked.value.has(s.id))
  const q = query.value.trim().toLocaleLowerCase()
  return draft.value.segments.filter(
    (s) =>
      (!who.value || s.speaker === who.value) &&
      (!review.value || s.flags.length) &&
      (!q || s.text.toLocaleLowerCase().includes(q)),
  )
})
const pickedHere = computed(() => rows.value.reduce((n, s) => n + Number(picked.value.has(s.id)), 0))
const pages = computed(() => Math.max(1, Math.ceil(rows.value.length / pageSize)))
const visible = computed(() => rows.value.slice(page.value * pageSize, (page.value + 1) * pageSize))
watch([who, query, review], () => {
  onlyPicked.value = false
})
watch([who, query, review, onlyPicked], () => {
  page.value = 0
  scroll.value?.scrollTo(0, 0)
})
watch(pages, (n) => {
  page.value = Math.min(page.value, n - 1)
})
watch(page, () => scroll.value?.scrollTo(0, 0))
function play(row: Segment) {
  focused.value = row.id
  emit('play', row, draft.value.speakers.find((s) => s.id === row.speaker)?.name || '讲话人')
}
async function listen(row: Segment) {
  who.value = 0
  onlyPicked.value = false
  query.value = ''
  review.value = false
  await nextTick()
  page.value = pageOf(rows.value, row.id, pageSize)
  play(row)
  await nextTick()
  scroll.value?.querySelector('[data-turn="' + row.id + '"]')?.scrollIntoView({ block: 'nearest' })
}
function combine(from: number, to: number) {
  if (!to) return
  const added =
    to === BACKGROUND ? (newSpeaker(draft.value.speakers, 'background') as Speaker) : undefined
  const name = added?.name ?? draft.value.speakers.find((s) => s.id === to)?.name
  if (!window.confirm('将这一组的全部发言并入「' + name + '」？保存前可以放弃本次修改。')) return
  if (added) {
    draft.value.speakers.push(added)
    to = added.id
  }
  merge(draft.value, from, to)
  merging.value = 0
  if (who.value === from) who.value = to
  touch()
}
function reassign(row: Segment, ev: Event) {
  const select = ev.target as HTMLSelectElement
  const id = Number(select.value)
  let person = draft.value.speakers.find((p) => p.id === id)
  if (id === 0 || id === BACKGROUND) {
    if (draft.value.speakers.length >= 64) {
      select.value = String(row.speaker)
      emit('error', '最多 64 个分组，请先合并部分分组')
      return
    }
    person = newSpeaker(draft.value.speakers, id === BACKGROUND ? 'background' : 'person') as Speaker
    draft.value.speakers.push(person)
  }
  if (!person) return
  setSpeaker(row, person)
  touch()
}
const tint = (id: number) => ({
  '--t': ['#b83973', '#356e99', '#378065', '#815bb0', '#ac6125', '#3e699f'][(id - 1) % 6],
})
</script>

<template>
  <MeetingCalibration
    v-if="calibrating"
    :draft="draft"
    :path="path"
    :playing="playing"
    @play="(s, name) => emit('play', s, name)"
    @stop="emit('stop')"
    @close="showCalibration(false)"
    @apply="applyCalibration"
  />
  <div v-else class="me-editor">
    <div class="me-title">
      <input
        v-model="draft.title"
        :disabled="busy"
        @input="touch"
        maxlength="120"
        aria-label="会议名称"
      />
      <small>{{ clock(record.duration) }} · {{ record.segments.length }} 段发言</small>
      <button
        v-if="beforeCalibration"
        class="mt-text me-undo"
        :disabled="busy"
        @click="undoCalibration"
      >
        <Undo2 :size="14" />撤销校准
      </button>
      <button v-else class="mt-btn me-calibrate" :disabled="busy" @click="showCalibration(true)">
        <AudioLines :size="15" />校准声音
      </button>
      <select
        value=""
        :disabled="busy || dirty"
        title="下载保存后的录音或转写"
        aria-label="下载录音或转写"
        @change="
          (e) => {
            const el = e.target as HTMLSelectElement
            emit('download', el.value as 'txt' | 'srt' | 'source')
            el.value = ''
          }
        "
      >
        <option value="" disabled>下载</option>
        <option value="txt">转写文本 TXT</option>
        <option value="srt">字幕 SRT</option>
        <option value="source">原始录音</option>
      </select>
    </div>
    <div class="me-layout">
      <section class="me-side">
        <div class="me-section-top">
          <h3>
            标注讲话人 <small>{{ personCount }}</small>
          </h3>
          <button v-if="who" class="mt-text" @click="who = 0">显示全部</button>
          <button v-else-if="pending" class="me-pending" @click="who = pending.person.id">
            待确认 {{ pending.n }} 段
          </button>
        </div>
        <p>
          {{
            pending || background
              ? '待确认和背景声音不会用于整理。可逐段改归属。'
              : '试听后填写姓名。同一人分成多组时，可校准声音或手动合并。'
          }}
        </p>
        <div class="me-groups">
          <article
            v-for="{ person: p, n, clip } in groups"
            :key="p.id"
            class="me-group"
            :style="tint(p.id)"
            :class="{ picked: who === p.id, special: !isPerson(p) }"
            :data-kind="p.kind || 'person'"
          >
            <div class="me-group-title">
              <button
                class="me-filter"
                :aria-pressed="who === p.id"
                @click="who = who === p.id ? 0 : p.id"
                title="筛选这个人的发言"
              >
                <i>{{
                  isPerson(p) ? String(p.id).padStart(2, '0') : p.kind === 'review' ? '?' : '–'
                }}</i>{{ n }} 段
              </button>
              <button
                :disabled="!clip"
                @click="clip && listen(clip)"
                :aria-label="'试听' + p.name"
                class="mt-text"
              >
                <Volume2 v-if="clip && playing === clip.id" :size="14" /><Play v-else :size="13" />试听
              </button>
              <button
                v-if="groups.length > 1 || !background"
                class="me-action"
                :disabled="busy"
                @click="merging = merging === p.id ? 0 : p.id"
                :aria-label="'合并' + p.name"
              >
                <GitMerge :size="14" />合并
              </button>
            </div>
            <div v-if="isPerson(p)" class="me-fields">
              <input
                v-model="p.name"
                :disabled="busy"
                :aria-label="'讲话人 ' + p.id + ' 姓名'"
                maxlength="40"
                placeholder="姓名"
                @focus="($event.target as HTMLInputElement).select()"
                @input="touch"
              />
              <input
                v-model="p.role"
                :disabled="busy"
                :aria-label="'讲话人 ' + p.id + ' 角色'"
                maxlength="60"
                placeholder="角色（选填）"
                @input="touch"
              />
            </div>
            <div v-else class="me-special">
              <b>{{ p.name }}</b><button class="mt-text" @click="who = p.id">逐段查看</button>
            </div>
            <div v-if="merging === p.id" class="me-fields">
              <select
                aria-label="合并到"
                :disabled="busy"
                @change="(e) => combine(p.id, Number((e.target as HTMLSelectElement).value))"
              >
                <option value="">并入另一位讲话人…</option>
                <option
                  v-for="other in draft.speakers.filter((s) => s.id !== p.id)"
                  :key="other.id"
                  :value="other.id"
                >
                  {{ other.name }}
                </option>
                <option v-if="!background" :value="BACKGROUND">标为背景声音</option>
              </select>
              <button @click="merging = 0" aria-label="取消合并"><X :size="14" /></button>
            </div>
            <small v-if="!n">保存时会移除空分组</small>
          </article>
        </div>
      </section>
      <section class="me-timeline">
        <div class="me-filters">
          <div class="me-find">
            <Search :size="15" /><input
              type="search"
              placeholder="搜索发言"
              v-model="query"
              aria-label="搜索发言"
            />
          </div>
          <select v-model.number="who" aria-label="按讲话人筛选">
            <option :value="0">全部讲话人</option>
            <option v-for="p in draft.speakers" :value="p.id" :key="p.id">{{ p.name }}</option>
          </select>
          <button class="me-review" :aria-pressed="review" @click="review = !review">
            <ListFilter :size="15" />待复核 {{ countReview }}
          </button>
        </div>
        <div class="me-choose">
          <label>
            <input
              type="checkbox"
              aria-label="全选当前筛选的全部发言"
              :checked="!!rows.length && pickedHere === rows.length"
              :indeterminate="!!pickedHere && pickedHere < rows.length"
              :disabled="busy || !rows.length"
              @change="toggleRows"
            />
            {{ onlyPicked ? '取消全选' : who || query.trim() || review ? '全选筛选结果' : '全选发言' }}
            {{ rows.length }}
          </label>
          <button
            v-if="picked.size"
            class="mt-text me-only"
            :aria-pressed="onlyPicked"
            @click="onlyPicked = !onlyPicked"
          >
            {{ onlyPicked ? '返回列表' : '只看已选' }}
          </button>
          <button
            class="mt-text me-trim"
            :aria-expanded="cutting"
            :disabled="busy"
            @click="toggleRange"
          >
            <Scissors :size="13" />按时间截取
          </button>
        </div>
        <form
          v-if="cutting"
          class="me-custom"
          @submit.prevent="addRange"
          @keydown.esc.prevent.stop="toggleRange"
        >
          <input
            ref="fromField"
            v-model="from"
            placeholder="00:05"
            maxlength="16"
            aria-label="截取开始时间"
            :disabled="busy"
          />
          <span>至</span>
          <input
            v-model="until"
            placeholder="00:15.5"
            maxlength="16"
            aria-label="截取结束时间"
            :disabled="busy"
          />
          <button type="submit" class="mt-btn" :disabled="busy">添加</button>
          <button type="button" class="mt-square" aria-label="关闭时间输入" @click="toggleRange">
            <X :size="14" />
          </button>
          <small :class="{ invalid }" role="status">{{
            invalid || '可填秒、分:秒、时:分:秒，最长至 ' + showTime(record.duration)
          }}</small>
        </form>
        <div v-if="ranges.length" ref="spanList" class="me-spans" aria-label="已选时间段">
          <button
            v-for="(r, i) in ranges"
            :key="r.start + '-' + r.end"
            :data-cut="r.start + '-' + r.end"
            class="me-range"
            :aria-label="'移除 ' + showTime(r.start) + ' 至 ' + showTime(r.end)"
            :disabled="busy"
            @click="ranges.splice(i, 1)"
          >
            {{ showTime(r.start) }} – {{ showTime(r.end) }}<X :size="13" />
          </button>
        </div>
        <div class="me-scroll" ref="scroll">
          <article
            v-for="s in visible"
            :key="s.id"
            :data-turn="s.id"
            class="me-turn"
            :class="{ focused: focused === s.id, picked: picked.has(s.id) }"
            :style="tint(s.speaker)"
          >
            <div class="me-turn-tools">
              <label
                class="me-tick"
                :title="'选取第 ' + s.id + ' 段录音 · ' + showTime(s.start) + ' – ' + showTime(s.end)"
              >
                <input
                  type="checkbox"
                  :checked="picked.has(s.id)"
                  :disabled="busy"
                  :aria-label="'选取第 ' + s.id + ' 段录音'"
                  @change="toggleCut(s.id)"
                />
              </label>
              <button class="me-time" @click="play(s)" :title="'播放第 ' + s.id + ' 段'">
                <Volume2 v-if="playing === s.id" :size="14" /><Play v-else :size="12" />{{
                  clock(s.start)
                }}
              </button>
              <select
                :value="s.speaker"
                :disabled="busy"
                @change="reassign(s, $event)"
                :aria-label="'第 ' + s.id + ' 段讲话人'"
              >
                <option v-for="p in draft.speakers" :value="p.id" :key="p.id">{{ p.name }}</option>
                <option :value="0">＋ 新讲话人</option>
                <option v-if="!background" :value="BACKGROUND">标为背景声音</option>
              </select>
              <small v-if="s.flags.length" class="me-flags"
                ><CircleAlert :size="13" />{{ s.flags.join(' · ') }}</small
              >
            </div>
            <textarea
              v-model="s.text"
              :disabled="busy"
              rows="1"
              maxlength="2400"
              :aria-label="'第 ' + s.id + ' 段文字'"
              placeholder="试听并补充未听清的文字"
              @input="touch"
            ></textarea>
          </article>
          <p class="mt-empty" v-if="!visible.length">没有符合条件的发言</p>
        </div>
        <div v-if="pages > 1" class="me-pages">
          <button :disabled="!page" @click="page--"><ChevronLeft :size="14" />上一页</button>
          <span>{{ page + 1 }} / {{ pages }} · {{ rows.length }} 段</span>
          <button :disabled="page + 1 >= pages" @click="page++">
            下一页<ChevronRight :size="14" />
          </button>
        </div>
      </section>
    </div>
    <MeetingClipBar
      v-if="plan.count"
      :plan="plan"
      :hidden="picked.size - pickedHere"
      :busy="busy"
      :state="clipState"
      :playing="playing === -1"
      @send="emit('audio', $event)"
      @clear="clearCuts"
      @cancel="emit('cancelAudio')"
    />
    <footer class="mt-footer">
      <span class="mt-hint">{{
        dirty
          ? '有未保存的修改'
          : plan.count
            ? '同一时段内的其他声音也会保留。'
            : '勾选发言可合并下载，点击时间可试听。'
      }}</span>
      <button class="mt-btn" :disabled="busy || !dirty" @click="save(false)">
        <Save :size="15" />保存校对
      </button>
      <button class="mt-primary" :disabled="busy" @click="save(true)">
        <Check :size="16" />{{ record.confirmed && !dirty ? '选择整理范围' : '确认标注'
        }}<ArrowRight :size="15" />
      </button>
    </footer>
  </div>
</template>

<style scoped>
.me-editor,
.me-side,
.me-timeline {
  display: flex;
  flex-direction: column;
  min-height: 0;
  min-width: 0;
}
.me-editor {
  flex: 1;
}
.me-title,
.me-section-top,
.me-filters,
.me-group-title,
.me-turn-tools,
.me-pages,
.me-find,
.me-fields {
  display: flex;
  align-items: center;
  gap: 10px;
}
.me-title {
  padding: 12px 22px;
  position: relative;
  border-bottom: 1px solid var(--line);
}
.me-title input {
  min-width: 0;
  font-size: 17px;
  font-weight: 600;
  flex: 1;
  border: 1px solid transparent;
  border-radius: 7px;
  padding: 4px 7px;
}
.me-title input:hover,
.me-turn textarea:hover {
  border-color: #ece4e8;
}
.me-title select {
  padding: 5px 10px;
  width: 86px;
  font-size: 12px;
}
.me-title .me-calibrate,
.me-undo {
  padding: 6px 9px;
  font-size: 12px;
  color: #a12c63;
  gap: 5px;
}
.me-title .me-calibrate {
  border-color: #efcfe0;
  background: #fff6fa;
}
.me-pending {
  font-size: 12px;
  color: #8a5417;
  background: #fff1dc;
  border-radius: 6px;
  padding: 4px 6px;
}
.me-group.special {
  background: #fffaf3;
  --t: #865925 !important;
}
.me-group[data-kind='background'] {
  background: #f7f7fa;
  --t: #666674 !important;
}
.me-special {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin-top: 8px;
  color: var(--t);
}
.me-special b {
  font-size: 13px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.me-special button {
  font-size: 12px;
}
.me-layout {
  display: grid;
  grid-template-columns: minmax(245px, 30%) 1fr;
  flex: 1;
  min-height: 0;
}
.me-side {
  border-right: 1px solid var(--line);
  background: #fcfafb;
  padding: 17px 15px 0;
}
.me-section-top {
  justify-content: space-between;
}
.me-side p {
  font-size: 12px;
  color: #7a7177;
  margin: 4px 0 12px;
}
.me-groups,
.me-scroll {
  min-height: 0;
  overflow-y: auto;
  flex: 1;
  overscroll-behavior: contain;
}
.me-group {
  padding: 10px 12px;
  background: white;
  border-radius: 12px;
  border: 1px solid #ece6e9;
  margin: 0 0 9px;
}
.me-group.picked {
  border-color: var(--t);
}
.me-filter,
.me-action,
.me-group-title button {
  font-size: 12px;
  gap: 4px;
  white-space: nowrap;
}
.me-filter {
  margin-right: auto;
  color: var(--t);
}
.me-filter i {
  font-style: normal;
  font-weight: 600;
  display: inline-grid;
  place-items: center;
  width: 24px;
  height: 24px;
  border-radius: 50%;
  background: color-mix(in srgb, var(--t) 11%, white);
}
.me-action {
  color: #66616a;
}
.me-fields {
  gap: 6px;
  margin-top: 8px;
}
.me-fields input,
.me-fields select {
  flex: 1;
  min-width: 0;
  background: #fbfafb;
  border: 1px solid #eae5e8;
  padding: 6px 8px;
  border-radius: 7px;
  font-size: 13px;
  width: 0;
}
.me-timeline {
  padding: 14px 18px 0;
}
.me-filters {
  padding: 1px 0 11px;
  border-bottom: 1px solid #f1eef0;
  flex-wrap: wrap;
}
.me-find {
  flex: 1;
  gap: 6px;
  min-width: 90px;
  border: 1px solid #ebe6e9;
  padding: 6px 10px;
  border-radius: 9px;
  color: #938c92;
}
.me-find input {
  width: 100%;
  outline: none;
  border: 0;
  background: none;
  font-size: 13px;
  color: #2e2a2e;
  padding: 0;
}
.me-find:focus-within {
  border-color: #c46c96;
}
.me-filters select {
  max-width: 32%;
  font-size: 12px;
  padding: 6px 8px;
}
.me-review {
  font-size: 12px;
  border-radius: 7px;
  color: #815e2d;
  padding: 6px;
  gap: 4px;
}
.me-review[aria-pressed='true'] {
  background: #fff3df;
}
.me-turn {
  padding: 10px 7px 5px;
  border-bottom: 1px solid #f1eef0;
}
.me-turn.focused {
  background: #fffbfd;
}
.me-turn.picked {
  background: #fff5fa;
  box-shadow: inset 3px 0 #d64b8d;
}
.me-choose,
.me-choose label,
.me-tick,
.me-spans,
.me-custom {
  display: flex;
  align-items: center;
  gap: 8px;
}
.me-choose {
  padding: 7px 6px;
  color: #706674;
  font-size: 12px;
  flex-wrap: wrap;
  border-bottom: 1px solid var(--line);
}
.me-choose label,
.me-tick {
  cursor: pointer;
  min-height: 22px;
}
.me-choose button {
  font-size: 12px;
}
.me-tick {
  padding: 2px 3px;
}
.me-choose input,
.me-tick input {
  accent-color: var(--accent);
  margin: 0;
  width: 15px;
  height: 15px;
  cursor: pointer;
}
.me-only[aria-pressed='true'] {
  font-weight: 600;
}
.me-trim {
  margin-left: auto;
}
.me-custom {
  background: #fdf8fb;
  padding: 7px;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 12px;
}
.me-custom input {
  width: 75px;
  flex: 1;
  min-width: 60px;
  padding: 5px 7px;
  border: 1px solid #ebe0e6;
  border-radius: 7px;
  font-variant-numeric: tabular-nums;
}
.me-custom button {
  padding: 5px 9px;
  font-size: 12px;
}
.me-custom small {
  flex-basis: 100%;
  font-size: 11px;
}
.me-custom small.invalid {
  color: #a53d31;
}
.me-spans {
  flex-shrink: 0;
  max-width: 100%;
  overflow-x: auto;
  gap: 5px;
  padding: 6px;
  border-bottom: 1px solid #f1eef0;
}
.me-range {
  flex: none;
  white-space: nowrap;
  font-size: 12px;
  background: #f8edf3;
  border-radius: 8px;
  padding: 4px 7px;
  color: #88345d;
}
.me-time,
.me-turn-tools select {
  color: var(--t);
  font-size: 12px;
  font-weight: 550;
}
.me-time {
  font-variant-numeric: tabular-nums;
  min-width: 67px;
  gap: 4px;
  justify-content: start;
}
.me-turn-tools select {
  border: none;
  padding: 2px 4px;
  background: color-mix(in srgb, var(--t) 8%, white);
  max-width: min(42%, 190px);
  text-overflow: ellipsis;
}
.me-flags {
  display: flex;
  align-items: center;
  gap: 4px;
  color: #9b6714;
  min-width: 0;
  overflow-wrap: anywhere;
}
.me-turn textarea {
  background: none;
  width: 100%;
  resize: vertical;
  field-sizing: content;
  min-height: 34px;
  max-height: 155px;
  padding: 5px 6px;
  line-height: 1.6;
  border-radius: 6px;
  border: 1px solid transparent;
  vertical-align: top;
}
.me-pages {
  justify-content: center;
  gap: 25px;
  font-size: 12px;
  padding: 9px;
  border-top: 1px solid var(--line);
}
@supports not (field-sizing: content) {
  .me-turn textarea {
    min-height: 61px;
  }
}
@media (max-width: 820px) {
  .me-choose,
  .me-turn-tools {
    gap: 5px;
  }
  .me-choose label,
  .me-choose button {
    font-size: 11px;
  }
  .me-turn-tools select {
    max-width: 32%;
  }
  .me-flags {
    font-size: 11px;
  }
  .me-side {
    padding: 12px 10px 0;
  }
  .me-timeline {
    padding: 12px 10px 0;
  }
  .me-title {
    padding-inline: 10px;
    gap: 6px;
  }
  .me-title small {
    display: none;
  }
  .me-filters {
    gap: 5px;
  }
  .me-review {
    font-size: 11px;
  }
}
</style>
