<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Database, Terminal, ShieldCheck } from 'lucide-vue-next'
import { api, type Step } from './types'
const props = defineProps<{ room: number; steps: Step[]; live: boolean }>()
const emit = defineEmits<{ error: [e: unknown] }>()
const request = computed(() =>
  props.live ? props.steps.find((s) => s.command_request && s.status === 'running') : undefined,
)
const receipts = computed(() =>
  props.steps.filter((s) => s.preview && s.operation && s !== request.value),
)
const now = ref(Date.now()),
  submitting = ref('')
const left = computed(() =>
  Math.max(0, Math.ceil(((request.value?.expires || 0) - now.value) / 1000)),
)
watch(
  () => request.value?.command_request,
  (token, _, clean) => {
    submitting.value = ''
    if (!token) return
    now.value = Date.now()
    const timer = window.setInterval(() => (now.value = Date.now()), 1000)
    clean(() => window.clearInterval(timer))
  },
  { immediate: true },
)
async function decide(approve: boolean) {
  const token = request.value?.command_request
  if (!token || submitting.value || !left.value) return
  submitting.value = token
  try {
    await api('/rooms/' + props.room + '/commands/' + token, 'POST', { approve })
  } catch (e) {
    if (submitting.value === token) submitting.value = ''
    emit('error', e)
  }
}
function kind(s: Step) {
  if (s.operation === 'ssh') return 'SSH 远程检查'
  if (s.operation === 'maven') return 'Maven 编译与测试'
  if (s.operation === 'conda') return 'Conda 环境'
  return s.operation === 'shell'
    ? '受限 Shell'
    : s.operation === 'ddl'
      ? '数据库结构变更'
      : '数据库只读'
}
function outcome(s: Step) {
  if (s.recovered) return '本次失败，后续验证已通过'
  if (s.status === 'done') return s.approved ? '已批准并完成' : '已完成'
  if (s.dispatched) return '已提交，请核实结果'
  if (s.status === 'running') return s.approved ? '已批准，正在执行' : '正在处理'
  return s.approved === false ? '未批准' : '未完成'
}
</script>
<template>
  <section class="commands">
    <div v-if="request" class="approval" :key="request.command_request">
      <header>
        <component
          :is="request.operation === 'shell' || request.operation === 'ssh' ? Terminal : Database"
          :size="15"
        />
        <b>{{ kind(request) }} · 等待你审批</b>
        <span class="space"></span><time>{{ left ? left + ' 秒' : '已过期' }}</time>
      </header>
      <div class="target">{{ request.scope }}</div>
      <p v-if="request.source_path">来自项目文件 {{ request.source_path }}</p>
      <pre tabindex="0">{{ request.preview }}</pre>
      <p>{{ request.impact }}</p>
      <p v-if="request.operation === 'ddl'" class="caution">
        确认后将直接修改该库。请先确认已有数据库备份，文件回滚无法撤销此操作。
      </p>
      <div class="tools">
        <button class="btn" @click="decide(false)" :disabled="!left || !!submitting">拒绝</button>
        <button class="btn dark" @click="decide(true)" :disabled="!left || !!submitting">
          <ShieldCheck :size="15" />{{
            submitting
              ? '已提交选择…'
              : request.operation === 'ddl'
                ? '批准本条 SQL'
                : '仅批准这一次'
          }}
        </button>
      </div>
    </div>
    <details v-if="receipts.length" class="receipts">
      <summary>
        {{ receipts.every((s) => s.operation === 'maven') ? 'Maven 构建记录' : '命令与 SQL 记录' }} ·
        {{ receipts.length }} 项
        <span
          v-if="receipts.some((s) => s.dispatched && s.status !== 'done' && s.status !== 'running')"
          class="caution"
        >
          · 请核实数据库结果</span
        >
      </summary>
      <div class="item" v-for="(s, i) in receipts" :key="s.call || i">
        <b>{{ kind(s) }} · {{ outcome(s) }}</b>
        <p>{{ s.scope }}</p>
        <p v-if="s.source_path">项目文件 {{ s.source_path }}</p>
        <pre>{{ s.preview }}</pre>
        <p>{{ s.detail }}</p>
      </div>
    </details>
  </section>
</template>
<style scoped>
.commands {
  margin-top: 8px;
  max-width: 100%;
  overflow-wrap: anywhere;
  line-height: 1.6;
  color: #61565b;
}
.approval {
  background: #fffaef;
  border: 1px solid #f1d89d;
  border-radius: 10px;
  padding: 12px;
  color: #684213;
}
header,
.tools {
  display: flex;
  align-items: center;
  gap: 7px;
}
header b {
  font-size: 13px;
}
time {
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}
.target {
  font-weight: 550;
  margin-top: 6px;
}
.commands pre {
  padding: 10px 12px;
  margin: 6px 0;
  max-height: 210px;
  overflow: auto;
  border-radius: 7px;
  font:
    12px/1.6 ui-monospace,
    Menlo,
    monospace;
  color: #33272a;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  background: #fff;
  border: 1px solid #ece3e6;
  direction: ltr;
  unicode-bidi: isolate;
}
.commands p {
  margin: 4px 0;
}
.caution {
  color: #9a411c;
}
.tools {
  justify-content: flex-end;
  margin-top: 8px;
}
summary {
  cursor: pointer;
  user-select: none;
  color: #7d4060;
}
.receipts {
  margin: 6px 0;
}
.item {
  border-left: 2px solid #dfc3d2;
  padding: 4px 10px;
  margin: 6px 0;
}
</style>
