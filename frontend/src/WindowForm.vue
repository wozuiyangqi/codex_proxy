<script setup lang="ts">
import { computed, ref, onBeforeUnmount, watch } from 'vue'
import {
  Eye,
  MousePointerClick,
  MonitorUp,
  Timer,
  ShieldCheck,
  X,
  LoaderCircle,
  Settings2,
} from 'lucide-vue-next'
import { api, type WindowShare, type Member, type ScreenMode } from './types'
import { windowMode, windowModes } from './screen.js'

const props = defineProps<{ room: number; members: Member[]; preferred: number; busy: boolean }>()
const emit = defineEmits<{ close: []; edit: [m: Member]; start: [share: WindowShare, room: number] }>()
const member = ref(
  props.preferred ||
    props.members.find((m) => windowModes(m.screen).length)?.id ||
    props.members[0]?.id ||
    0,
)
const selected = computed(() => props.members.find((m) => m.id === member.value))
const choices = computed(() => windowModes(selected.value?.screen))
const mode = ref<ScreenMode>(windowMode(selected.value?.screen))
const seconds = ref(0)
const selecting = ref(false)
const issue = ref('')
let visible = true
const labels = {
  read: ['仅识别', '查看窗口画面，不操作'],
  confirm: ['逐次确认', '点击、填写或滚动前询问'],
  auto: ['自动操作', '连续操作，覆盖前确认'],
}
watch([member, () => selected.value?.screen], ([, cap]) => {
  mode.value = windowMode(cap, mode.value)
  issue.value = ''
})
onBeforeUnmount(() => {
  visible = false
})
async function choose() {
  if (!selected.value || !choices.value.includes(mode.value) || selecting.value || props.busy) return
  const room = props.room
  const endpoint = '/rooms/' + room + '/screen'
  selecting.value = true
  issue.value = ''
  try {
    const value = (await api(endpoint, 'POST', {
      member: member.value,
      mode: mode.value,
      seconds: seconds.value,
    })) as WindowShare
    if (!visible || room !== props.room) {
      await api(endpoint + '/' + value.id, 'DELETE')
      return
    }
    emit('start', value, room)
  } catch (e) {
    issue.value = (e as Error).message
  } finally {
    selecting.value = false
  }
}
</script>
<template>
  <div class="modal-head">
    <h2>共享一个 Mac 窗口</h2>
    <button class="icon" @click="emit('close')" aria-label="关闭" :disabled="selecting"><X /></button>
  </div>
  <form class="window-setup" @submit.prevent="choose">
    <div class="scope">
      <MonitorUp :size="22" />
      <div>
        <b>只授权给一位成员</b>
        <p>发出任务后生效，本轮结束时自动停止。下轮需重新选择。</p>
      </div>
    </div>
    <div v-if="!members.length" class="missing">请先在群里添加成员。</div>
    <template v-else>
      <div class="picker">
        <label
          >执行成员
          <select v-model="member" aria-label="共享窗口给谁" :disabled="selecting">
            <option v-for="m in members" :key="m.id" :value="m.id">
              {{ m.name }} · {{ m.role }}{{ windowModes(m.screen).length ? '' : '（未授权）' }}
            </option>
          </select>
        </label>
        <button
          type="button"
          class="btn"
          v-if="selected"
          @click="emit('edit', selected)"
          :disabled="selecting"
        >
          <Settings2 :size="15" />设置屏幕权限
        </button>
      </div>
      <div v-if="!choices.length" class="missing">
        该成员还没有屏幕权限。点「设置屏幕权限」，选择允许的最高权限并保存。
      </div>
      <template v-else>
        <fieldset :disabled="selecting">
          <legend>本轮权限</legend>
          <div class="options">
            <label v-for="level in choices" :key="level" :class="{ on: mode === level }">
              <input type="radio" :value="level" v-model="mode" name="window-level" />
              <component
                :is="level === 'read' ? Eye : level === 'confirm' ? MousePointerClick : ShieldCheck"
                :size="16"
              />
              <strong>{{ labels[level][0] }}</strong>
              <small>{{ labels[level][1] }}</small>
            </label>
          </div>
        </fieldset>
        <label
          ><span><Timer :size="15" /> 授权时长</span>
          <select aria-label="窗口授权时长" :disabled="selecting" v-model="seconds">
            <option :value="0">直到本轮任务结束</option>
            <option v-for="n in [1, 3, 5]" :key="n" :value="n * 60">最多 {{ n }} 分钟</option>
          </select>
        </label>
        <p class="safety">
          窗口画面和控件信息会发给
          Codex，包括切换标签页后的内容。请先移开敏感信息。可在悬浮条随时停止共享。
        </p>
        <p v-if="mode !== 'read'">需要 macOS 辅助功能权限。仅可操作能识别的按钮、文本框和滚动条。</p>
      </template>
    </template>
    <p v-if="issue || busy" class="failed" role="alert">
      {{ issue || '请等待当前任务结束再共享窗口。' }}
    </p>
    <div class="modal-foot">
      <button class="btn" type="button" @click="emit('close')" :disabled="selecting">取消</button>
      <button type="submit" class="btn dark" :disabled="selecting || busy || !choices.length">
        <LoaderCircle v-if="selecting" :size="16" class="spin" /><MonitorUp v-else :size="16" />
        {{ selecting ? '请在 Mac 上选择窗口…' : '选择一个窗口' }}
      </button>
    </div>
  </form>
</template>
<style scoped>
.window-setup {
  display: flex;
  flex-direction: column;
  gap: 15px;
}
.window-setup label {
  margin: 0;
}
.window-setup select {
  height: 38px;
  appearance: none;
  padding-right: 35px;
  background: white
    url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='16' height='16' viewBox='0 0 24 24'%3E%3Cpath d='m6 9 6 6 6-6' fill='none' stroke='%23635f61' stroke-width='2' stroke-linecap='round'/%3E%3C/svg%3E")
    no-repeat right 12px center;
}
.scope {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  border-radius: 14px;
  padding: 15px;
  background: #fff3f8;
  color: #9b2a60;
}
.scope p,
.window-setup p {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.6;
}
.scope p {
  margin-top: 3px;
  color: #805365;
}
.picker,
.options {
  display: flex;
  gap: 9px;
}
.picker {
  align-items: flex-end;
}
.picker label,
.options label {
  flex: 1;
  min-width: 0;
}
.picker .btn {
  height: 38px;
}
fieldset {
  border: none;
  min-width: 0;
  padding: 0;
  margin: 0;
}
legend {
  font-size: 13px;
  margin-bottom: 7px;
}
.options label {
  position: relative;
  display: block;
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 10px;
  cursor: pointer;
}
.options label.on {
  border-color: #dd73a7;
  background: #fff6fa;
  color: #982658;
}
.options input {
  position: absolute;
  inset: 0;
  opacity: 0;
  margin: 0;
  cursor: pointer;
}
.options label:focus-within {
  outline: 2px solid var(--accent);
}
.options strong {
  margin-left: 6px;
  font-size: 13px;
}
.options small {
  display: block;
  margin-top: 4px;
  color: #6f6d6d;
  line-height: 1.5;
}
.missing,
.safety {
  padding: 11px 14px;
  border-radius: 10px;
  background: #f6f7f5;
  font-size: 13px;
  color: #545851;
}
.window-setup .modal-foot {
  margin-top: 4px;
}
</style>
