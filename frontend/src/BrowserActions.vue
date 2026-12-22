<script setup lang="ts">
import { computed, ref, watch, onBeforeUnmount } from 'vue'
import { Camera, Monitor, RefreshCw, X, ShieldCheck } from 'lucide-vue-next'
import { api, blob, type Step } from './types'
const props = defineProps<{ steps: Step[]; room: number; message: number; live: boolean }>()
const emit = defineEmits<{ error: [e: unknown] }>()
const request = computed(() =>
  props.live ? props.steps.find((s) => s.browser_request && s.status === 'running') : undefined,
)
const shots = computed(() => props.steps.filter((s) => s.shot && s.status === 'done'))
const site = computed(() => [...props.steps].reverse().find((s) => s.site)?.site)
const root = computed(() => '/rooms/' + props.room + '/browser/')
const now = ref(Date.now())
const remaining = computed(() =>
  Math.max(0, Math.ceil(((request.value?.expires || 0) - now.value) / 1000)),
)
const active = ref(false),
  loading = ref(false)
const viewer = ref<HTMLDialogElement>()
const source = ref(''),
  title = ref(''),
  path = ref('')
const err = ref('')
let generation = 0
watch(
  () => request.value?.browser_request,
  (token, _, onCleanup) => {
    if (!token) return
    now.value = Date.now()
    const timer = window.setInterval(() => (now.value = Date.now()), 1000)
    onCleanup(() => window.clearInterval(timer))
  },
  { immediate: true },
)
function clear() {
  generation++
  if (source.value) URL.revokeObjectURL(source.value)
  source.value = ''
  loading.value = false
}
onBeforeUnmount(clear)
async function view(shot?: Step) {
  if (loading.value) return
  const current = ++generation
  loading.value = true
  err.value = ''
  path.value = root.value + (shot ? 'shots/' + shot.shot : 'live/' + props.message)
  title.value = (shot ? '截图 · ' : '当前画面 · ') + (shot?.site || site.value || '独立浏览器')
  try {
    const image = await blob(path.value)
    if (current !== generation) return
    if (source.value) URL.revokeObjectURL(source.value)
    source.value = URL.createObjectURL(image)
    if (!viewer.value?.open) viewer.value?.showModal()
  } catch (e) {
    if (viewer.value?.open) err.value = (e as Error).message
    else emit('error', e)
  } finally {
    loading.value = false
  }
}
async function decide(decision: 'approve' | 'reject' | 'takeover') {
  if (active.value || !request.value?.browser_request || !remaining.value) return
  active.value = true
  try {
    await api(root.value + request.value.browser_request, 'POST', { decision })
    viewer.value?.close()
  } catch (e) {
    emit('error', e)
  } finally {
    active.value = false
  }
}
</script>
<template>
  <div v-if="site || request || shots.length" class="browser">
    <div v-if="request" class="approval">
      <b
        ><ShieldCheck :size="14" />{{
          request.handoff === 'active'
            ? '你正在接管浏览器'
            : request.handoff
              ? '成员申请手动接管'
              : '请确认这一次操作'
        }}
        · {{ remaining }} 秒</b
      >
      <span>{{ request.site }}</span>
      <p>{{ request.detail }}</p>
      <div class="buttons">
        <button class="btn" :disabled="active || !remaining" @click="decide('reject')">
          {{ request.handoff === 'active' ? '中止接管' : '拒绝' }}
        </button>
        <button
          class="btn dark"
          :disabled="active || !remaining"
          @click="decide(request.handoff === 'pending' ? 'takeover' : 'approve')"
        >
          {{
            request.handoff === 'active'
              ? '交还浏览器'
              : request.handoff
                ? '我来接管'
                : '允许这一次'
          }}
        </button>
      </div>
    </div>
    <div class="links">
      <button
        v-if="live && site && request?.handoff !== 'active'"
        :disabled="loading"
        @click="view()"
      >
        <Monitor :size="14" />查看当前画面
      </button>
      <button v-for="(s, i) in shots" :key="s.shot" :disabled="loading" @click="view(s)">
        <Camera :size="14" />截图 {{ i + 1 }}
      </button>
    </div>
    <dialog ref="viewer" @close="clear" @click.self="viewer?.close()">
      <div class="modal-box">
        <div class="modal-head">
          <b>{{ title }}</b
          ><span class="space"></span>
          <button
            v-if="live && path.includes('/live/')"
            class="plain"
            @click="view()"
            :disabled="loading"
          >
            <RefreshCw :size="14" />刷新
          </button>
          <button class="icon" aria-label="关闭截图" @click="viewer?.close()"><X /></button>
        </div>
        <p v-if="err" class="failed">{{ err }}</p>
        <img v-if="source" :src="source" :alt="title" />
      </div>
    </dialog>
  </div>
</template>
<style scoped>
.browser {
  margin-top: 6px;
}
.approval {
  border: 1px solid #efd596;
  background: #fffbef;
  padding: 10px 12px;
  border-radius: 10px;
  color: #78500a;
  margin-bottom: 6px;
}
.approval b,
.buttons,
.links {
  display: flex;
  gap: 7px;
  align-items: center;
  flex-wrap: wrap;
}
.approval span {
  display: block;
  margin-top: 5px;
  overflow-wrap: anywhere;
}
.approval p {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  max-height: 14em;
  overflow: auto;
  margin: 5px 0 10px;
  color: #4d3826;
  font-size: 13px;
  line-height: 1.6;
}
.buttons {
  justify-content: flex-end;
}
.links button {
  color: #8c2c59;
  font-size: 12px;
  padding: 5px 8px;
  border-radius: 7px;
  background: #fff0f6;
}
.links button:hover {
  background: #ffe1ef;
}
dialog {
  width: min(92vw, 1080px);
}
img {
  width: 100%;
  max-height: 72vh;
  object-fit: contain;
}
</style>
