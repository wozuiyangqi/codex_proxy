<script setup lang="ts">
import { computed } from 'vue'
import { ShieldCheck, PauseCircle, Square, CornerDownLeft, ScanEye } from 'lucide-vue-next'
import type { Message } from './types'
import LiveStatus from './LiveStatus.vue'
const props = defineProps<{ message: Message }>()
defineEmits<{ stop: [] }>()
const step = computed(() => props.message.steps?.[0])
const live = computed(() => ['running', 'queued'].includes(props.message.status))
const outcome = computed(() =>
  live.value
    ? 'checking'
    : props.message.status === 'stopped'
      ? 'stopped'
      : step.value?.decision || 'pause',
)
const names = {
  pass: '通过',
  correct: '打断纠偏',
  pause: '暂停',
  stopped: '已停止',
  checking: '核对中',
}
</script>

<template>
  <article class="checkpoint" :class="outcome" :id="'reply-' + message.id" tabindex="-1">
    <div class="heading">
      <ShieldCheck v-if="outcome === 'pass'" :size="16" />
      <ScanEye v-else-if="live" :size="16" />
      <CornerDownLeft v-else-if="outcome === 'correct'" :size="16" />
      <PauseCircle v-else :size="16" />
      <strong
        >{{ message.name }} → {{ step?.executor }} ·
        {{
          step?.policy === 'notify' && (outcome === 'correct' || outcome === 'pause')
            ? '仅提醒'
            : step?.policy === 'confirm' && outcome === 'correct'
              ? '待裁决'
              : names[outcome]
        }}</strong
      >
      <span>第 {{ step?.number }} 次 · {{ step?.title }}{{ step?.code ? ' · 已查看差异' : '' }}</span>
      <small v-if="step?.duration">{{ (step.duration / 1000).toFixed(1) }} 秒</small>
      <button
        v-if="live && step?.policy !== 'notify'"
        class="plain"
        @click="$emit('stop')"
        :aria-label="'停止执行人' + step?.executor"
      >
        <Square :size="12" />停止该执行人
      </button>
    </div>
    <details v-if="outcome === 'pass'">
      <summary :title="step?.detail">{{ step?.detail }}</summary>
      <p>{{ message.content }}</p>
    </details>
    <template v-else>
      <div class="source">{{ step?.detail }}</div>
      <LiveStatus v-if="live" :message="message" />
      <p v-else>{{ message.content || message.detail }}</p>
    </template>
  </article>
</template>

<style scoped>
.checkpoint {
  --tint: #316654;
  background: #f1f8f5;
  border-radius: 10px;
  margin: 0 0 9px 51px;
  padding: 9px 13px;
  font-size: 13px;
  overflow-wrap: anywhere;
}
.correct {
  --tint: #994618;
  background: #fff4e9;
}
.checking {
  --tint: #385a88;
  background: #f2f6fd;
}
.pause,
.stopped {
  --tint: #944052;
  background: #fff2f5;
}
.heading {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  color: var(--tint);
}
.heading > span,
small {
  font-size: 11px;
}
.heading button,
small {
  margin-left: auto;
}
.source,
summary {
  margin-top: 4px;
  color: #575c56;
  white-space: pre-wrap;
}
summary {
  cursor: pointer;
}
details:not([open]) summary {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
p {
  margin-top: 5px;
  white-space: pre-wrap;
}
.checkpoint .thinking {
  padding-bottom: 0;
}
@media (max-width: 650px) {
  .checkpoint {
    margin-left: 0;
  }
}
</style>
