<script setup lang="ts">
import { computed, ref } from 'vue'
import {
  Network,
  ChevronDown,
  CheckCircle2,
  CircleDashed,
  LoaderCircle,
  CircleAlert,
  ShieldCheck,
  ArrowRight,
  MousePointerClick,
} from 'lucide-vue-next'
import { stagesFor } from './flow.js'
import type { Chain, Message } from './types'

const props = defineProps<{ chain: Chain; rows: Message[]; active?: boolean }>()
const emit = defineEmits<{ jump: [id: number] }>()
const expanded = ref(!!props.active)
const stages = computed(() => stagesFor(props.chain, props.rows, !!props.active))
const nodes = computed(() => stages.value.flatMap((s) => s.nodes))
const done = computed(() => nodes.value.filter((n) => n.state === 'done').length)
const pending = computed(() => nodes.value.filter((n) => n.pending))
const running = computed(() => nodes.value.filter((n) => n.state === 'running').map((n) => n.name))
const reviewCount = computed(() => props.rows.filter((r) => r.step === 7).length)
const names = (id: number) => props.chain.people.find((p) => p.id === id)?.name
const brief = computed(
  () =>
    (props.chain.selecting && props.active ? '按任务和成员专长匹配' : '') ||
    (props.chain.primary ? names(props.chain.primary) + ' 主责 · ' + props.chain.why : '') ||
    [
      ...props.chain.rules.map((r) => names(r.supervisor) + ' 监督 ' + names(r.executor)),
      ...props.chain.dependencies.map((d) => names(d.before) + ' → ' + names(d.after)),
    ].join(' · ') ||
    props.chain.people.map((p) => p.name).join('、'),
)
const modeLabel = {
  auto: '智能分配',
  parallel: '并行',
  review: '交叉讨论',
  debate: '正反辩论',
  supervise: '实时监督',
  workflow: '任务编排',
  maven: 'Maven 无人值守',
  native: '原生蜂群',
}
</script>
<template>
  <section class="call-chain" :class="{ fixed: active }" aria-label="任务调用链">
    <button class="headline" :aria-expanded="expanded" @click="expanded = !expanded">
      <Network :size="15" /><strong>调用链</strong><span>{{ modeLabel[chain.mode] }}</span>
      <span class="summary" :title="brief">{{
        !expanded || !running.length ? brief : running.join('、') + ' 进行中'
      }}</span>
      <span v-if="reviewCount" class="metric">{{ reviewCount }} 次核对</span>
      <span class="metric">{{ done }} / {{ nodes.length }} 完成</span>
      <ChevronDown :class="{ up: expanded }" :size="14" />
    </button>
    <div v-if="active && pending.length" class="requests">
      <button v-for="n in pending" :key="n.id" @click="emit('jump', n.id!)">
        <MousePointerClick :size="14" />{{ n.name }} ·
        {{ n.command || n.screen ? n.label : n.label === '接管中' ? '交还浏览器' : '确认浏览器操作' }}
        <ArrowRight :size="12" />
      </button>
    </div>
    <div v-if="expanded" class="stages">
      <div v-if="chain.why" class="why">{{ chain.why }}</div>
      <div v-for="(stage, i) in stages" :key="i" class="stage">
        <span class="stage-label">{{ stage.title }}</span>
        <div class="nodes">
          <button
            v-for="(n, j) in stage.nodes"
            :key="j"
            class="node"
            :class="[n.state, { attention: n.pending }]"
            :disabled="!n.id"
            :aria-label="
              [n.name, n.label, n.predecessors ? '等待 ' + n.predecessors + ' 交接' : ''].join(' ')
            "
            :title="n.id ? '定位到' + n.name + '的回复' : '尚未启动'"
            @click="n.id && emit('jump', n.id)"
          >
            <component
              :is="
                n.state === 'done'
                  ? CheckCircle2
                  : n.state === 'running'
                    ? LoaderCircle
                    : ['failed', 'stopped', 'interrupted'].includes(n.state)
                      ? CircleAlert
                      : CircleDashed
              "
              :size="13"
              class="state-icon"
            />
            <span v-if="n.predecessors" class="dep"
              >{{ n.predecessors }} <ArrowRight :size="12"
            /></span>
            <b>{{ n.name }}</b>
            <span v-if="n.primary" class="relation">主责</span>
            <span v-if="n.targets" class="relation">监督 {{ n.targets }}</span>
            <span v-if="n.reviewers" class="relation"
              ><ShieldCheck :size="12" />{{ n.reviewers }}</span
            >
            <span class="state">{{ n.label }}</span>
          </button>
        </div>
      </div>
      <small v-if="chain.mode === 'workflow'"
        >按标明的交接关系等待，独立分支可同时执行。点击已启动的成员查看回复。</small
      >
    </div>
  </section>
</template>
<style scoped>
.call-chain {
  border: 1px solid #ece5e9;
  border-radius: 12px;
  background: #fffcfd;
  margin: 2px 0 16px;
  font-size: 12px;
  overflow: hidden;
  min-width: 0;
  flex: none;
}
.call-chain.fixed {
  margin: 0;
  border: 0;
  border-bottom: 1px solid #eee5ea;
  border-radius: 0;
  padding: 0 clamp(12px, 2.2vw, 26px);
  background: #fffafd;
}
.headline {
  width: 100%;
  padding: 10px 12px;
  gap: 9px;
  white-space: nowrap;
  color: #6b5d66;
  font-size: 12px;
}
.fixed .headline {
  padding: 9px 0;
}
.headline strong,
.headline svg {
  color: #a32e61;
}
.headline .summary {
  min-width: 0;
  text-overflow: ellipsis;
  overflow: hidden;
  flex: 1;
  text-align: left;
  color: #776f74;
}
.headline .up {
  transform: rotate(180deg);
}
.metric {
  font-variant-numeric: tabular-nums;
}
.requests {
  display: flex;
  gap: 6px;
  overflow-x: auto;
  padding: 0 0 6px;
}
.requests button {
  background: #fff0d0;
  color: #8c4a12;
  padding: 5px 9px;
  border-radius: 7px;
  white-space: nowrap;
  font-size: 12px;
}
.stages {
  display: grid;
  gap: 6px;
  padding: 0 12px 10px;
  max-height: 340px;
  overflow: auto;
}
.fixed .stages {
  padding: 0 0 9px;
  max-height: min(28vh, 240px);
}
.stage {
  display: flex;
  gap: 8px;
  align-items: baseline;
}
.why {
  color: #67495a;
  overflow-wrap: anywhere;
  line-height: 1.55;
}
.stage-label {
  color: #867580;
  font-weight: 500;
  min-width: 4.5em;
  text-align: right;
  flex: none;
}
.nodes {
  display: flex;
  gap: 5px;
  flex-wrap: wrap;
  min-width: 0;
}
.node {
  font-size: 12px;
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  border-radius: 7px;
  gap: 5px;
  max-width: 100%;
  padding: 4px 7px;
  border: 1px solid #e9e6e9;
  background: white;
  line-height: 1.4;
  color: #474047;
  overflow-wrap: anywhere;
  text-align: left;
}
.node b {
  font-weight: 550;
}
.node:disabled {
  opacity: 1;
  color: #776f75;
  background: #f7f5f6;
  border-style: dashed;
}
.node:hover:enabled {
  border-color: #bb6f91;
}
.node .state,
.node .dep,
.node .relation {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  color: #817781;
  min-width: 0;
  white-space: normal;
}
.node .relation {
  color: #75435d;
}
.node.running {
  border-color: #f1c3d7;
  background: #fff0f6;
}
.node.running .state,
.node.running .state-icon {
  color: #ab265f;
}
.node.running .state-icon {
  animation: spin 1.1s linear infinite;
}
.node.done .state-icon,
.node.done .state {
  color: #257451;
}
.node.failed .state,
.node.stopped .state,
.node.interrupted .state {
  color: #ac4029;
}
.node.attention {
  background: #fff1d7;
  border-color: #efbe64;
}
small {
  color: #7b7378;
  font-size: 11px;
  padding: 3px 0 0;
}
@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}
@media (prefers-reduced-motion: reduce) {
  .node.running .state-icon {
    animation: none;
  }
}
@media (max-width: 680px) {
  .stage-label {
    min-width: 2.5em;
  }
  .headline .metric:not(:last-of-type) {
    display: none;
  }
}
</style>
