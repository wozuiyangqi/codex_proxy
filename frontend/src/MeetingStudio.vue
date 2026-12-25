<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, shallowRef } from 'vue'
import {
  ArrowLeft,
  ArrowRight,
  AudioLines,
  Check,
  ChevronRight,
  CircleAlert,
  Download,
  FileAudio,
  FolderOpen,
  History,
  LoaderCircle,
  Mic2,
  Pause,
  Play,
  Plus,
  RefreshCw,
  ShieldCheck,
  Smartphone,
  Trash2,
  X,
} from 'lucide-vue-next'
import type { Member, Room } from './types'
import { api, blob, bytes, download, postBlob, saveBlob } from './types'
import { clock, isRecording } from './meetings.js'
import { clipName, maxRecordings, showTime, wholePlan } from './meetingClips.js'
import { localDate, meetingHost, message, modes } from './meetingTypes'
import type {
  ClipJob,
  ClipState,
  Header,
  Meeting,
  NativeFile,
  Note,
  Segment,
  Selection,
} from './meetingTypes'
import MeetingClipBar from './MeetingClipBar.vue'
import MeetingEditor from './MeetingEditor.vue'
import MeetingResult from './MeetingResult.vue'
import MeetingWriters from './MeetingWriters.vue'
import './meetings.css'

const props = defineProps<{
  user: number
  room: number
  rooms: Room[]
  members: Member[]
  draftLength: number
  pending: boolean
}>()
const emit = defineEmits<{
  task: [text: string]
  move: [room: number, key: string]
  removed: [key: string]
}>()
const host = meetingHost()
type Input = NativeFile | File
type View = 'library' | 'edit' | 'select' | 'note'
const box = ref<HTMLDialogElement>(),
  chooser = ref<HTMLInputElement>()
const visible = ref(false),
  drag = ref(false),
  dirty = ref(false),
  busy = ref(false),
  available = ref(true)
const view = ref<View>('library'),
  issue = ref(''),
  file = shallowRef<Input>(),
  hint = ref(0),
  target = ref(0)
const records = ref<Header[]>([]),
  current = shallowRef<Meeting>(),
  note = shallowRef<Note>(),
  initial = ref<Selection>()
const base = computed(() => '/rooms/' + props.room + '/meetings')
const path = computed(() => base.value + '/' + current.value?.id)
const active = computed(
  () => current.value?.status === 'processing' || current.value?.status === 'queued',
)
const roomName = computed(() => props.rooms.find((r) => r.id === props.room)?.name)
const playing = ref(0),
  player = ref(''),
  caption = ref('')
const selecting = ref(false),
  chosenFiles = ref<string[]>([])
const filePlan = computed(() => wholePlan(records.value, chosenFiles.value))
const clipState = ref<ClipState>('')
let preparing: AbortController | undefined
let epoch = 0,
  playback = 0,
  timer = 0
const wave = [
  12, 20, 13, 28, 41, 18, 11, 29, 52, 38, 21, 26, 63, 73, 34, 19, 29, 17, 39, 59, 42, 25, 16, 22, 32,
  55, 76, 47, 21, 18, 12, 32, 48, 24, 35, 14, 11,
]
function fail(e: unknown) {
  issue.value = message(e)
}
function stopAudio() {
  playback++
  if (player.value) URL.revokeObjectURL(player.value)
  player.value = ''
  caption.value = ''
  playing.value = 0
}
function cancelAudio() {
  if (!preparing) return
  preparing.abort()
  preparing = undefined
  clipState.value = ''
  busy.value = false
}
function changedCuts() {
  if (playing.value === -1) stopAudio()
}
function clearFiles() {
  changedCuts()
  chosenFiles.value = []
}
function toggleFiles() {
  clearFiles()
  selecting.value = !selecting.value
}
function toggleFile(row: Header) {
  if (busy.value || row.status !== 'ready') return
  changedCuts()
  const n = chosenFiles.value.indexOf(row.id)
  if (n >= 0) chosenFiles.value.splice(n, 1)
  else if (chosenFiles.value.length >= maxRecordings) fail('一次最多合并 ' + maxRecordings + ' 份录音')
  else chosenFiles.value.push(row.id)
}
async function processAudio({ plan, format, preview }: ClipJob) {
  if (busy.value || !plan.count || !plan.items.length) return
  if (preview && playing.value === -1) return stopAudio()
  stopAudio()
  const seq = epoch,
    here = base.value,
    controller = new AbortController()
  preparing = controller
  busy.value = true
  issue.value = ''
  clipState.value = preview ? 'preview' : 'saving'
  try {
    const data = await postBlob(
      here + '/export-audio',
      { items: plan.items, format },
      controller.signal,
    )
    if (controller.signal.aborted || epoch !== seq || here !== base.value || !visible.value) return
    const files = !!plan.items[0].whole
    if (preview) {
      caption.value = '已选 ' + plan.count + (files ? ' 份' : ' 段') + ' · ' + showTime(plan.ms)
      playing.value = -1
      player.value = URL.createObjectURL(data)
    } else saveBlob(data, clipName(plan.title, plan.count, format, files))
  } catch (e) {
    if (!controller.signal.aborted && epoch === seq) fail(e)
  } finally {
    if (preparing === controller) {
      preparing = undefined
      busy.value = false
      clipState.value = ''
    }
  }
}
async function play(row: Segment, name: string) {
  if (clipState.value) return
  const same = row.id === playing.value
  stopAudio()
  if (same) return
  const ticket = playback
  playing.value = row.id
  try {
    const data = await blob(
      path.value + '/clip?start=' + Math.max(0, row.start - 180) + '&end=' + (row.end + 200),
    )
    if (ticket !== playback) return
    caption.value = name + ' · ' + clock(row.start) + ' – ' + clock(row.end)
    player.value = URL.createObjectURL(data)
  } catch (e) {
    if (ticket === playback) {
      stopAudio()
      fail(e)
    }
  }
}
function allowLeave() {
  return !busy.value && (!dirty.value || window.confirm('校对尚未保存。放弃这些修改并离开？'))
}
function discard() {
  if (file.value && 'id' in file.value)
    void host?.postMessage({ action: 'discard', id: file.value.id }).catch(() => {})
  file.value = undefined
}
function reset() {
  ++epoch
  window.clearTimeout(timer)
  cancelAudio()
  stopAudio()
  selecting.value = false
  chosenFiles.value = []
  issue.value = ''
  initial.value = undefined
  dirty.value = false
  drag.value = false
}
function close(force = false) {
  if (!force && !allowLeave()) return
  reset()
  discard()
  box.value?.close()
  visible.value = false
  current.value = undefined
  note.value = undefined
  records.value = []
}
function schedule(fn: () => Promise<void>, ms = 850) {
  window.clearTimeout(timer)
  const seq = epoch
  timer = window.setTimeout(() => {
    if (seq === epoch && visible.value) void fn()
  }, ms)
}
async function list() {
  const seq = epoch
  try {
    const index = await api(base.value)
    if (epoch !== seq) return
    available.value = index.available
    if (
      chosenFiles.value.some(
        (id) => !index.items.some((r: Header) => r.id === id && r.status === 'ready'),
      )
    ) {
      cancelAudio()
      clearFiles()
      fail('已选录音已变更，请重新选择')
    }
    records.value = index.items
    if (records.value.some((r) => ['processing', 'queued'].includes(r.status))) schedule(list, 1400)
  } catch (e) {
    if (epoch === seq) fail(e)
  }
}
async function library() {
  if (!allowLeave()) return
  reset()
  discard()
  current.value = undefined
  note.value = undefined
  view.value = 'library'
  target.value = props.room
  hint.value = 0
  await list()
}
async function open(key = '', nid = '', selected?: Input) {
  if (visible.value && !allowLeave()) return false
  reset()
  discard()
  visible.value = true
  view.value = 'library'
  current.value = undefined
  note.value = undefined
  target.value = props.room
  hint.value = 0
  // Accept the selection synchronously. A late list response cannot replace
  // the recording a user selected in the meantime.
  if (selected) acceptFile(selected)
  await nextTick()
  if (!visible.value) return false
  if (!box.value?.open) box.value?.showModal()
  box.value?.querySelector<HTMLElement>('.mt-frame')?.focus({ preventScroll: true })
  if (key) await enter(key, nid)
  else await list()
  return true
}
async function enter(key: string, nid = '') {
  if (!allowLeave()) return
  reset()
  discard()
  const seq = epoch
  try {
    busy.value = true
    const result: Meeting = await api(base.value + '/' + key)
    if (epoch !== seq) return
    current.value = result
    hint.value = result.hint
    view.value = 'edit'
    if (result.status === 'queued' || result.status === 'processing') schedule(() => refresh(key))
    else {
      const latest = nid || result.notes.find((n) => n.status === 'running')?.id
      if (latest) await showNote(latest)
    }
  } catch (e) {
    if (epoch === seq) fail(e)
  } finally {
    if (seq === epoch) busy.value = false
  }
}
async function refresh(key: string) {
  const seq = epoch
  try {
    const data: Meeting = await api(base.value + '/' + key)
    if (epoch !== seq) return
    current.value = data
    if (active.value) schedule(() => refresh(key))
  } catch (e) {
    if (seq === epoch) fail(e)
  }
}
async function offer(input: Input) {
  if (file.value && 'id' in file.value && 'id' in input && file.value.id === input.id) return
  if (busy.value) return
  if (!visible.value || view.value !== 'library') return open('', '', input)
  acceptFile(input)
}
function acceptFile(input: Input) {
  issue.value = ''
  if (!isRecording(input.name) || input.size <= 0 || input.size > 1024 ** 3) {
    fail('请选择 1 GiB 以内的 M4A、MP3 或 WAV 录音。')
    return
  }
  discard()
  clearFiles()
  selecting.value = false
  if (input instanceof File)
    void host?.postMessage({ action: 'supersede', user: props.user }).catch(() => {})
  file.value = input
}
async function choose(action: 'memos' | 'downloads' | 'choose') {
  if (!host) {
    chooser.value?.click()
    return
  }
  try {
    await host.postMessage({ action })
  } catch (e) {
    fail(e)
  }
}
function picked(e: Event) {
  const input = e.target as HTMLInputElement
  const chosen = input.files?.[0]
  input.value = ''
  if (chosen) void offer(chosen)
}
function drop(e: DragEvent) {
  drag.value = false
  const files = e.dataTransfer?.files
  if (files?.length === 1) void offer(files[0])
  else fail('请一次拖入一段录音。若无法直接拖入，请先存入访达。')
}
async function start() {
  const chosen = file.value,
    room = target.value
  if (!chosen || !room || busy.value) return
  busy.value = true
  issue.value = ''
  try {
    const q = new URLSearchParams({ filename: chosen.name, speakers: String(hint.value) })
    if ('id' in chosen) {
      if (!host) throw new Error('请重新选择文件')
      const ticket = await host.postMessage({
        action: 'stage',
        id: chosen.id,
        user: props.user,
        room,
      })
      q.set('ticket', ticket)
      file.value = undefined
    }
    const data = await api(
      '/rooms/' + room + '/meetings?' + q,
      'POST',
      chosen instanceof File ? chosen : undefined,
    )
    busy.value = false
    file.value = undefined
    if (room !== props.room) {
      close(true)
      emit('move', room, data.id)
    } else await enter(data.id)
  } catch (e) {
    fail(e)
  } finally {
    busy.value = false
  }
}
async function control(action: 'pause' | 'resume') {
  if (!current.value || busy.value) return
  reset()
  busy.value = true
  try {
    await api(
      path.value + '/' + action + (action === 'resume' ? '?speakers=' + hint.value : ''),
      'POST',
    )
    await refresh(current.value.id)
  } catch (e) {
    fail(e)
    await refresh(current.value.id)
  } finally {
    busy.value = false
  }
}
async function remove(row: Header) {
  if (
    busy.value ||
    !window.confirm(
      '删除「' + row.title + '」的本机录音副本、校对、纪要和群内入口？来源文件和另存的文档会保留。',
    )
  )
    return
  busy.value = true
  try {
    await api(base.value + '/' + row.id, 'DELETE')
    emit('removed', row.id)
    await list()
  } catch (e) {
    fail(e)
  } finally {
    busy.value = false
  }
}
async function save(payload: unknown, confirmed: boolean) {
  if (busy.value) return
  issue.value = ''
  busy.value = true
  try {
    current.value = await api(path.value + '/transcript', 'PUT', payload)
    dirty.value = false
    if (confirmed) compose()
  } catch (e) {
    fail(e)
  } finally {
    busy.value = false
  }
}
function edit() {
  if (!allowLeave()) return
  reset()
  view.value = 'edit'
  note.value = undefined
}
function compose(qa = false, repeat = false) {
  if (!current.value?.confirmed) {
    fail('请先确认讲话人标注')
    return
  }
  const last = repeat ? note.value : undefined
  reset()
  if (last)
    initial.value = {
      revision: current.value.revision,
      speakers: last.speakers.map((s) => s.id),
      writers: last.writers.map((s) => s.id),
      mode: qa ? 'question' : last.mode,
      question: qa ? '' : last.question,
    }
  view.value = 'select'
}
async function generate(data: Selection) {
  if (busy.value) return
  busy.value = true
  issue.value = ''
  try {
    const { id } = await api(path.value + '/notes', 'POST', data)
    await showNote(id)
  } catch (e) {
    fail(e)
  } finally {
    busy.value = false
  }
}
async function showNote(id: string) {
  const seq = epoch
  const here = path.value
  try {
    const result: Note = await api(here + '/notes/' + id)
    if (seq !== epoch) return
    view.value = 'note'
    note.value = result
    if (result.status === 'running') schedule(() => showNote(id), 1050)
    else if (current.value) await refresh(current.value.id)
  } catch (e) {
    if (seq === epoch) fail(e)
  }
}
async function history(e: Event) {
  const sel = e.target as HTMLSelectElement
  const id = sel.value
  sel.value = ''
  if (!id || !allowLeave()) return
  reset()
  busy.value = true
  try {
    await showNote(id)
  } finally {
    busy.value = false
  }
}
async function stop() {
  const id = note.value?.id
  if (!id || busy.value) return
  reset()
  busy.value = true
  try {
    await api(path.value + '/notes/' + id + '/stop', 'POST')
    await showNote(id)
  } catch (e) {
    fail(e)
  } finally {
    busy.value = false
  }
}
async function getFile(kind: string, writer?: number) {
  if (!current.value || busy.value) return
  busy.value = true
  try {
    if (kind === 'source')
      await download(path.value + '/source', current.value.title + current.value.ext)
    else if (['txt', 'srt'].includes(kind))
      await download(path.value + '/transcript.' + kind, current.value.title + ' · 转写.' + kind)
    else if (note.value) {
      const w = note.value.writers.find((w) => w.id === writer)
      const suffix = w ? ' · ' + w.name : ''
      await download(
        path.value +
          '/notes/' +
          note.value.id +
          '/export/' +
          kind +
          (writer ? '?writer=' + writer : ''),
        note.value.title + ' · ' + modes[note.value.mode] + suffix + '.' + kind,
      )
    }
  } catch (e) {
    fail(e)
  } finally {
    busy.value = false
  }
}
function task(text: string) {
  if (props.pending) return fail('当前消息正在发送，请稍后再转为任务')
  if (text.length + props.draftLength + 2 > 12000)
    return fail('草稿太长，请减少选中的待办或先处理现有草稿')
  if (props.draftLength && !window.confirm('群聊有未发送的草稿，是否将待办追加到末尾？')) return
  close(true)
  emit('task', text)
}
function notify(id: string, status: string) {
  if (!visible.value) return false
  if (view.value === 'library') void list()
  else if (current.value?.id === id && status === 'deleted') close(true)
  return view.value === 'library' || current.value?.id === id
}
defineExpose({ open, offer, notify })
onBeforeUnmount(() => {
  reset()
  discard()
})
</script>

<template>
  <Teleport to="body">
    <dialog
      ref="box"
      class="mtg"
      aria-label="会议助手"
      @cancel.prevent="close()"
      @dragover.prevent.stop="drag = true"
      @dragleave.stop="
        (e) => {
          if (!(e.currentTarget as HTMLElement).contains(e.relatedTarget as Node)) drag = false
        }
      "
      @drop.prevent.stop="drop"
    >
      <div v-if="visible" class="mt-frame" tabindex="-1">
        <header class="mt-head">
          <i class="mt-logo"><AudioLines :size="21" /></i>
          <div class="mt-brand">
            <b>会议助手</b><small>{{ roomName }}</small>
          </div>
          <template v-if="current">
            <nav v-if="current.status === 'ready'" class="mt-steps">
              <button
                :disabled="busy || note?.status === 'running' || view === 'edit'"
                :aria-current="view === 'edit'"
                @click="edit"
              >
                <Check v-if="current.confirmed" :size="14" />校对与标注</button
              ><ChevronRight :size="14" />
              <button
                :disabled="
                  busy || dirty || !current.confirmed || note?.status === 'running' || view === 'select'
                "
                :aria-current="view === 'select'"
                @click="compose()"
              >
                选择范围
              </button>
              <template v-if="view === 'note'"><ChevronRight :size="14" /><b>整理结果</b></template>
            </nav>
            <select
              v-if="current.notes.length"
              class="mt-history"
              value=""
              aria-label="历史结果"
              :disabled="busy"
              @change="history"
            >
              <option value="" disabled>历史结果 ({{ current.notes.length }})</option>
              <option v-for="n in current.notes" :key="n.id" :value="n.id">
                {{ localDate(n.created) }} · {{ modes[n.mode] }} · {{ n.people.join('、') }} ·
                {{ n.scope.join('、') }}
                {{
                  n.status === 'running' ? '（生成中）' : n.status !== 'done' ? '（未全部完成）' : ''
                }}
              </option>
            </select>
            <button class="mt-btn" @click="library" :disabled="busy" aria-label="录音列表">
              <History :size="15" /><span>录音列表</span>
            </button>
          </template>
          <button class="mt-square" aria-label="关闭会议助手" :disabled="busy" @click="close()">
            <X :size="18" />
          </button>
        </header>
        <div role="alert" v-if="issue" class="mt-issue">
          <CircleAlert :size="15" />{{ issue
          }}<button @click="issue = ''" aria-label="关闭提醒"><X :size="15" /></button>
        </div>
        <div class="mt-player" v-if="playing">
          <AudioLines :size="17" /><b>{{ caption || '加载片段…' }}</b>
          <audio
            v-if="player"
            :src="player"
            controls
            autoplay
            preload="auto"
            :key="player"
            @ended="stopAudio"
            @error="
              () => {
                stopAudio()
                fail('该片段无法播放，请重试')
              }
            "
          ></audio>
          <button @click="stopAudio" aria-label="停止试听"><X :size="16" /></button>
        </div>
        <template v-if="view === 'library'">
          <div class="mt-main">
            <section class="mt-import">
              <div class="mt-hero">
                <div class="mt-wave" aria-hidden="true">
                  <span
                    v-for="(h, i) in wave"
                    :key="i"
                    :style="{
                      height: h + '%',
                      opacity: String(0.32 + 0.68 * Math.sin(((i + 1) * Math.PI) / (wave.length + 1))),
                    }"
                  ></span>
                </div>
                <template v-if="!file">
                  <h2>从一段录音开始</h2>
                  <p>把录音拖到这里，先在 Mac 上转写和区分讲话人。</p>
                  <button class="mt-primary" :disabled="!available || busy" @click="choose('choose')">
                    <Plus :size="16" />选择录音<kbd v-if="host">⌘O</kbd>
                  </button>
                  <small v-if="available">M4A、MP3、WAV · 最长 6 小时 · 最大 1 GiB</small>
                  <small v-else>请使用包含本机语音引擎的 GPTBot.app</small>
                </template>
                <template v-else>
                  <div class="mt-file">
                    <FileAudio :size="19" /><b :title="file.name">{{ file.name }}</b
                    ><span>{{ bytes(file.size) }}</span
                    ><button :disabled="busy" aria-label="取消选择" @click="discard">
                      <X :size="15" />
                    </button>
                  </div>
                  <div class="mt-options">
                    <label
                      >接收群聊
                      <select v-model.number="target" :disabled="busy" aria-label="接收群聊">
                        <option v-for="r in rooms" :key="r.id" :value="r.id">{{ r.name }}</option>
                      </select>
                    </label>
                    <label
                      >讲话人数
                      <select v-model.number="hint" :disabled="busy" aria-label="讲话人数">
                        <option :value="0">自动估算</option>
                        <option v-for="n in 64" :value="n" :key="n">{{ n }} 人</option>
                      </select>
                    </label>
                  </div>
                  <small class="mt-voice-tip">{{
                    hint
                      ? '按所选人数区分主要讲话人，拿不准的发言单独列出。'
                      : '有电视声或音乐时，建议选实际发言人数。'
                  }}</small>
                  <button class="mt-primary" :disabled="busy || !available || !target" @click="start">
                    <LoaderCircle v-if="busy" class="mt-spin" :size="16" /><AudioLines
                      v-else
                      :size="16"
                    />{{ busy ? '正在导入…' : '开始本机转写' }}
                  </button>
                </template>
              </div>
              <div class="mt-apple">
                <h3><Smartphone :size="17" />来自 iPhone 的录音</h3>
                <p>
                  已同步 iCloud 时，在 Mac 打开语音备忘录并拖入录音。也可以在 iPhone 共享已渲染的
                  M4A，隔空投送到这台 Mac。
                </p>
                <div class="mt-shortcuts" v-if="host">
                  <button class="mt-btn" :disabled="busy" @click="choose('memos')">
                    <Mic2 :size="15" />语音备忘录
                  </button>
                  <button class="mt-btn" :disabled="busy" @click="choose('downloads')">
                    <Download :size="15" />从下载选择 <kbd>⇧⌘O</kbd>
                  </button>
                </div>
              </div>
              <input ref="chooser" hidden type="file" accept=".wav,.mp3,.m4a" @change="picked" />
            </section>
            <section class="mt-recent">
              <h3>
                <History :size="17" />本群录音 <small>{{ records.length }}</small>
                <button
                  v-if="selecting || records.some((r) => r.status === 'ready')"
                  class="mt-text mt-multi"
                  :disabled="busy"
                  :aria-pressed="selecting"
                  @click="toggleFiles"
                >
                  <Download v-if="!selecting" :size="14" />{{ selecting ? '退出多选' : '多选下载' }}
                </button>
              </h3>
              <p v-if="selecting">按勾选顺序合并已转写的录音。取消再选可调整顺序。</p>
              <p v-else>打开录音可选取片段、继续校对或查看纪要。</p>
              <div class="mt-index">
                <div
                  v-for="r in records"
                  :key="r.id"
                  class="mt-row"
                  :class="{ 'mt-checked': chosenFiles.includes(r.id) }"
                >
                  <button
                    class="mt-open"
                    :disabled="busy || (selecting && r.status !== 'ready')"
                    :aria-pressed="selecting ? chosenFiles.includes(r.id) : undefined"
                    @click="selecting ? toggleFile(r) : enter(r.id)"
                  >
                    <i v-if="selecting" class="mt-order">{{ chosenFiles.indexOf(r.id) + 1 || '' }}</i>
                    <FileAudio v-else :size="18" />
                    <span
                      ><b>{{ r.title }}</b
                      ><small
                        >{{ localDate(r.created) }} ·
                        {{ r.duration ? clock(r.duration) : bytes(r.size) }}</small
                      ></span
                    >
                    <small class="mt-state" :class="r.status">{{
                      r.status === 'processing' ? r.progress + '%' : r.phase
                    }}</small>
                  </button>
                  <button
                    v-if="!selecting"
                    aria-label="删除录音"
                    title="删除本机副本和纪要"
                    :disabled="busy"
                    class="mt-square"
                    @click="remove(r)"
                  >
                    <Trash2 :size="15" />
                  </button>
                </div>
                <div v-if="!records.length" class="mt-empty mt-new">
                  <FolderOpen :size="30" /><b>还没有会议录音</b><span>导入后会保存在这个群里</span>
                </div>
              </div>
            </section>
          </div>
          <MeetingClipBar
            v-if="selecting && chosenFiles.length"
            :plan="filePlan"
            :busy="busy"
            :state="clipState"
            :playing="playing === -1"
            @clear="clearFiles"
            @cancel="cancelAudio"
            @send="processAudio"
          />
          <footer v-else class="mt-footer">
            <span class="mt-hint"
              ><ShieldCheck :size="15" />原声留在本机，确认标注后再选择发给 Codex 的文字。</span
            >
            <small v-if="host">使用手册在 Mac 菜单栏的“会议”中</small>
          </footer>
        </template>
        <template v-else-if="current">
          <div v-if="current.status !== 'ready'" class="mt-process">
            <div class="mt-progress" :style="{ '--progress': current.progress + '%' }">
              <b>{{ current.progress }}%</b>
            </div>
            <h2>{{ current.phase }}</h2>
            <span
              >{{ current.title }} ·
              {{ current.duration ? clock(current.duration) : bytes(current.size) }}</span
            >
            <p v-if="active">关闭此窗口后仍会在本机处理。退出应用后可从已完成的分段继续。</p>
            <p v-else-if="current.error">{{ current.error }}</p>
            <p v-else>继续时会从上一个已完成的分段开始。</p>
            <button v-if="active" class="mt-btn" :disabled="busy" @click="control('pause')">
              <Pause :size="14" />暂停转写
            </button>
            <template v-else>
              <label v-if="current.status === 'failed'"
                >讲话人数
                <select v-model.number="hint">
                  <option :value="0">自动估算</option>
                  <option v-for="n in 64" :key="n" :value="n">{{ n }} 人</option>
                </select>
              </label>
              <button class="mt-primary" :disabled="busy" @click="control('resume')">
                <Play v-if="current.status === 'paused'" :size="14" /><RefreshCw v-else :size="14" />{{
                  current.status === 'paused' ? '继续转写' : '重试'
                }}
              </button>
            </template>
            <button class="mt-text" @click="library"><ArrowLeft :size="14" />返回录音列表</button>
          </div>
          <MeetingEditor
            v-else-if="view === 'edit'"
            :record="current"
            :path="path"
            :key="current.id"
            :busy="busy"
            :playing="playing"
            :clip-state="clipState"
            @audio="processAudio"
            @cuts-changed="changedCuts"
            @cancel-audio="cancelAudio"
            @dirty="dirty = $event"
            @play="play"
            @stop="stopAudio"
            @save="save"
            @error="fail"
            @download="getFile"
            @next="compose()"
          />
          <MeetingWriters
            v-else-if="view === 'select'"
            :record="current"
            :members="members"
            :busy="busy"
            :initial="initial"
            @back="edit"
            @generate="generate"
          />
          <MeetingResult
            v-else-if="note"
            :key="note.id"
            :note="note"
            :busy="busy"
            :playing="playing"
            :revision="current.revision"
            @play="play"
            @task="task"
            @export="getFile"
            @stop="stop"
            @again="compose($event, true)"
          />
        </template>
        <div v-if="drag" class="mt-drag">
          <AudioLines :size="30" />松开以选择一段录音<ArrowRight :size="20" />
        </div>
      </div>
    </dialog>
  </Teleport>
</template>
