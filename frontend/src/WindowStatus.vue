<script setup lang="ts">
import { computed, ref, onBeforeUnmount, watch, onMounted } from 'vue'
import { Monitor, Square, ShieldCheck, Maximize2, X, Eye, ChevronUp } from 'lucide-vue-next'
import { api, blob, type WindowShare } from './types'
import { remaining, highlight, windowTime } from './screen.js'

const props = defineProps<{ room: number; share: WindowShare; name: string }>()
const emit = defineEmits<{
  update: [room: number, id: string, next: WindowShare | null]
  error: [e: unknown]
}>()
const endpoint = '/rooms/' + props.room + '/screen'
const id = props.share.id
const room = props.room
const now = ref(Date.now())
const expanded = ref(false),
  busy = ref(false),
  stopping = ref(false),
  disconnected = ref(false)
const url = ref('')
const large = ref<HTMLDialogElement>()
const natural = ref({ w: 0, h: 0 })
const current = computed(() => props.share.pending)
const showFrame = computed(
  () =>
    !disconnected.value &&
    (!props.share.expires || props.share.expires > now.value) &&
    (!!current.value || expanded.value),
)
const wait = computed(() =>
  current.value ? Math.max(0, Math.ceil((current.value.expires - now.value) / 1000)) : 0,
)
const box = computed(() => highlight(current.value?.rect, natural.value.w, natural.value.h))
const label = computed(
  () => ({ read: '仅识别', confirm: '逐次确认', auto: '自动操作' })[props.share.mode],
)
const step = computed(() =>
  current.value
    ? { click: '点击', fill: '填写', scroll: current.value.value === 'up' ? '向上滚动' : '向下滚动' }[
        current.value.kind
      ]
    : '',
)
let timer: number,
  clock: number,
  seq = 0,
  picture = 0,
  ended = false
function forget() {
  if (url.value) URL.revokeObjectURL(url.value)
  url.value = ''
}
async function refresh() {
  const request = ++seq
  try {
    const data = await api(endpoint)
    if (ended || request !== seq) return
    disconnected.value = false
    emit('update', room, id, data.id === id ? data : null)
  } catch {
    if (!ended && request === seq) disconnected.value = true
  }
}
async function loop() {
  await refresh()
  if (!ended) timer = window.setTimeout(loop, 850)
}
async function stop() {
  if (stopping.value) return
  stopping.value = true
  try {
    await api(endpoint + '/' + id, 'DELETE')
    emit('update', room, id, null)
  } catch (e) {
    emit('error', e)
    await refresh()
  } finally {
    stopping.value = false
  }
}
async function decide(approve: boolean) {
  if (!current.value || busy.value || !wait.value) return
  busy.value = true
  const token = current.value.token
  try {
    await api(endpoint + '/' + id + '/decision/' + token, 'POST', { approve })
    await refresh()
  } catch (e) {
    emit('error', e)
    await refresh()
  } finally {
    busy.value = false
  }
}
async function fetchFrame() {
  const request = ++picture
  large.value?.close()
  forget()
  natural.value = { w: 0, h: 0 }
  if (!showFrame.value || !props.share.reads) return
  try {
    const image = await blob(endpoint + '/' + id + '/frame')
    if (!ended && picture === request) url.value = URL.createObjectURL(image)
  } catch {
    if (!ended && picture === request) await refresh()
  }
}
function loaded(e: Event) {
  const el = e.target as HTMLImageElement
  natural.value = { w: el.naturalWidth, h: el.naturalHeight }
}
watch([showFrame, () => props.share.reads, () => current.value?.token], fetchFrame, { immediate: true })
onMounted(() => {
  clock = window.setInterval(() => {
    now.value = Date.now()
  }, 500)
  void loop()
})
onBeforeUnmount(() => {
  ended = true
  clearTimeout(timer)
  clearInterval(clock)
  large.value?.close()
  forget()
})
</script>
<template>
  <section class="window-status" :class="{ pending: !!current }" aria-label="窗口共享状态">
    <div class="top">
      <Monitor :size="16" />
      <b :title="name + ' · ' + share.app">{{ name }} · {{ share.app }}</b>
      <span>{{ label }} · {{ windowTime(share, now) }}</span>
      <span class="space"></span>
      <button
        class="peek"
        v-if="!current && share.reads"
        :aria-expanded="expanded"
        @click="expanded = !expanded"
      >
        <component :is="expanded ? ChevronUp : Eye" :size="14" />{{ expanded ? '收起' : '查看画面' }}
      </button>
      <button type="button" class="stop" @click="stop" :disabled="stopping">
        <Square :size="10" fill="currentColor" />停止共享
      </button>
    </div>
    <p class="tips" v-if="disconnected" role="alert">
      暂时不能核实授权状态。请通过 Mac 悬浮条直接停止。
    </p>
    <p class="tips" v-else-if="!share.started">
      发送任务后才会读取窗口。等待发送 · 剩余 {{ remaining(share.expires, now) }}
    </p>
    <div v-if="showFrame" class="details">
      <div class="frame">
        <button @click="large?.showModal()" title="放大查看最近一次识别的画面" v-if="url">
          <img :src="url" alt="最近一次识别的窗口" @load="loaded" />
          <i v-if="box" :style="box"></i>
          <Maximize2 :size="18" />
        </button>
        <span v-else>暂无画面 <button @click="fetchFrame" class="plain">刷新</button></span>
      </div>
      <div v-if="current" class="approval">
        <strong>待确认 · {{ step }}「{{ current.label }}」</strong>
        <pre v-if="current.kind === 'fill'">{{ current.value }}</pre>
        <small
          >{{ current.kind === 'fill' ? '将替换文本框全部内容。' : ''
          }}{{ wait ? wait + ' 秒内确认' : '已过期' }}</small
        >
        <div class="decision-buttons">
          <button class="btn" @click="decide(false)" :disabled="busy || !wait">拒绝</button>
          <button
            class="btn dark"
            @click="decide(true)"
            :disabled="busy || !wait || !box || !url || disconnected"
          >
            <ShieldCheck :size="14" />仅批准本次
          </button>
        </div>
      </div>
      <div v-else class="approval">
        <strong>最近一次识别的画面</strong>
        <small>已读取 {{ share.reads }} 次 · 发出 {{ share.actions }} 次操作</small>
        <small>根据任务按需更新。结束后清除本地预览。</small>
      </div>
    </div>
    <dialog ref="large" class="large" @click.self="large?.close()">
      <button class="icon" @click="large?.close()" aria-label="关闭窗口预览"><X /></button>
      <div class="full" v-if="url">
        <img :src="url" alt="共享窗口预览" />
        <i v-if="box" :style="box"></i>
      </div>
    </dialog>
  </section>
</template>
<style scoped>
.window-status {
  flex: none;
  padding: 7px 18px;
  background: #fff6fa;
  border-bottom: 1px solid #f6d9e6;
  color: #85244e;
  font-size: 12px;
}
.window-status.pending {
  background: #fff9ee;
  color: #73440e;
  border-color: #f2dfb8;
}
.top,
.details,
.decision-buttons {
  display: flex;
  gap: 10px;
  align-items: center;
}
.top b {
  white-space: nowrap;
  overflow: hidden;
  max-width: 34%;
  text-overflow: ellipsis;
}
.top span,
.top button {
  flex-shrink: 0;
  white-space: nowrap;
}
.top button {
  padding: 4px 8px;
  border-radius: 8px;
}
.peek:hover {
  background: #fae2ee;
}
.stop {
  color: white;
  background: #b32857;
  font-weight: 600;
}
.stop:hover {
  background: #972044;
}
.tips {
  font-size: 12px;
  margin: 3px 0;
  color: #694957;
}
.details {
  padding: 9px 0 4px;
  max-height: 29vh;
  overflow: auto;
  align-items: flex-start;
}
.frame {
  display: flex;
  justify-content: center;
  align-items: center;
  flex: 0 1 36%;
  min-width: 0;
  min-height: 54px;
  color: #6b6265;
}
.frame > button,
.full {
  display: inline-flex;
  position: relative;
  justify-content: center;
  align-items: center;
  min-width: 0;
}
.frame img {
  max-height: 133px;
  max-width: 100%;
  display: block;
  border-radius: 6px;
  box-shadow: 0 1px 6px #2613231b;
}
.frame svg {
  position: absolute;
  bottom: 5px;
  right: 5px;
  background: white;
  padding: 3px;
  border-radius: 5px;
  color: #431d30;
}
.frame i,
.full i {
  position: absolute;
  border-radius: 4px;
  outline: 2px solid #ed2768;
  background: #ff267518;
  pointer-events: none;
}
.approval {
  display: flex;
  gap: 5px;
  flex-direction: column;
  flex: 1;
  min-width: 0;
  overflow-wrap: anywhere;
}
.approval strong {
  font-size: 13px;
}
.approval small {
  font-size: 12px;
  color: #716452;
}
.approval pre {
  margin: 0;
  white-space: pre-wrap;
  overflow: auto;
  max-height: 58px;
  overflow-wrap: anywhere;
  padding: 5px 8px;
  background: #ffffffcc;
  border: 1px solid #f0d9c0;
  border-radius: 6px;
  color: #241913;
}
.decision-buttons .btn {
  font-size: 12px;
  min-height: 29px;
  padding: 3px 11px;
}
.decision-buttons .btn:not(.dark) {
  background: white;
  color: #583f2a;
  border-color: #d4b894;
}
.large {
  width: fit-content;
  max-width: 96vw;
  max-height: 90vh;
  padding: 12px;
  overflow: auto;
}
.large > button {
  display: flex;
  margin: 0 0 5px auto;
}
.full img {
  display: block;
  max-width: 91vw;
  max-height: 78vh;
}
@media (max-width: 1070px) {
  .window-status {
    padding-inline: 9px;
  }
  .top {
    gap: 5px;
  }
  .top b {
    max-width: 26%;
  }
  .peek {
    font-size: 11px;
  }
}
</style>
