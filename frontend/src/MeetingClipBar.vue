<script setup lang="ts">
import { computed, ref } from 'vue'
import { Download, LoaderCircle, Play, Square } from 'lucide-vue-next'
import type { ClipJob, ClipPlan, ClipState } from './meetingTypes'
import { maxAudioMs, maxCuts, showTime } from './meetingClips.js'

const props = defineProps<{
  plan: ClipPlan
  busy: boolean
  state: ClipState
  playing: boolean
  hidden?: number
}>()
const emit = defineEmits<{ send: [job: ClipJob]; clear: []; cancel: [] }>()
const format = ref<'wav' | 'm4a'>('m4a')
const files = computed(() => !!props.plan.items[0]?.whole)
const limit = computed(() =>
  props.plan.ms > maxAudioMs
    ? '合计超过 6 小时，请减少选择'
    : props.plan.count > maxCuts
      ? '片段超过 24,000 段，请减少选择'
      : '',
)
const detail = computed(() => {
  if (limit.value) return limit.value
  const prefix = props.hidden ? '含筛选外 ' + props.hidden + ' 段 · ' : ''
  if (files.value) return '按勾选顺序拼接整份录音'
  return prefix + (props.plan.overlap ? '重叠时间只保留一次' : '按时间顺序保留所选原声')
})
function send(preview: boolean) {
  if (props.busy || !props.plan.count || limit.value) return
  emit('send', { plan: props.plan, format: format.value, preview })
}
</script>
<template>
  <div class="mc-bar" aria-label="所选录音">
    <div class="mc-info" role="status">
      <b>已选 {{ plan.count }} {{ files ? '份' : '段' }} · {{ showTime(plan.ms) }}</b>
      <small :class="{ warning: limit || hidden }">{{ detail }}</small>
    </div>
    <button class="mt-text mc-clear" :disabled="busy" @click="emit('clear')">清空</button>
    <template v-if="state">
      <span class="mc-loading"
        ><LoaderCircle class="mt-spin" :size="15" />{{
          state === 'preview' ? '正在准备试听…' : '正在准备下载…'
        }}</span
      >
      <button class="mt-btn" @click="emit('cancel')">取消</button>
    </template>
    <template v-else>
      <button
        class="mt-btn mc-play"
        @click="send(true)"
        :disabled="busy || !!limit"
        :aria-label="playing ? '停止试听已选录音' : '试听已选录音'"
      >
        <Square v-if="playing" :size="13" /><Play v-else :size="13" />{{ playing ? '停止' : '试听' }}
      </button>
      <select class="mc-format" aria-label="录音下载格式" v-model="format" :disabled="busy">
        <option value="m4a">M4A</option>
        <option value="wav">WAV</option>
      </select>
      <button class="mt-primary mc-save" @click="send(false)" :disabled="busy || !!limit">
        <Download :size="15" />{{ plan.count > 1 ? '合并下载' : files ? '下载录音' : '下载片段' }}
      </button>
    </template>
  </div>
</template>
<style scoped>
.mc-bar {
  display: flex;
  flex-shrink: 0;
  align-items: center;
  gap: 10px;
  padding: 10px 22px;
  border-top: 1px solid #efd6e2;
  background: #fff7fb;
  color: #92275b;
}
.mc-info {
  display: grid;
  min-width: 0;
  margin-right: auto;
}
.mc-info b {
  font-size: 13px;
  font-variant-numeric: tabular-nums;
}
.mc-info small {
  font-size: 11px;
  color: #816879;
}
.mc-info small.warning {
  color: #99550f;
}
.mc-clear {
  padding: 6px;
}
.mc-loading {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
}
.mc-play {
  min-width: 74px;
}
.mc-save {
  min-width: 110px;
}
.mc-format {
  font-size: 13px;
  padding: 8px 9px;
  color: #46343e;
  min-width: 77px;
}
@media (max-width: 820px), (max-height: 650px) {
  .mc-bar {
    gap: 6px;
    padding: 6px 12px;
  }
  .mc-clear {
    padding: 5px;
  }
  .mc-format {
    min-width: 70px;
  }
  .mc-play {
    min-width: 65px;
  }
  .mc-save {
    min-width: 96px;
  }
}
</style>
