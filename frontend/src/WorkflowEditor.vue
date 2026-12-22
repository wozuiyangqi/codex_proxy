<script setup lang="ts">
import { computed, ref } from 'vue'
import { ArrowRight, Plus, ShieldCheck, X, Workflow, WandSparkles } from 'lucide-vue-next'
import { link } from './supervision.js'
import { checkFlow, flowFromText } from './flow.js'
import type { Member, Flow, Rule } from './types'

const props = defineProps<{
  people: Member[]
  initial: Flow
  saved: Rule[]
  draft: string
  limit: number
}>()
const emit = defineEmits<{ close: []; apply: [plan: Flow] }>()
const copy = <T,>(value: T): T => JSON.parse(JSON.stringify(value))
const plan = ref(copy(props.initial))
const suggestion = computed(() => flowFromText(props.people, props.draft))
const issue = computed(() => checkFlow(props.people, plan.value))
const ids = computed(() => props.people.map((p) => p.id))
const available = computed(() =>
  props.saved.filter((r) => ids.value.includes(r.supervisor) && ids.value.includes(r.executor)),
)
const workers = computed(() =>
  props.people.filter(
    (p) =>
      !plan.value.rules.some((r) => r.supervisor === p.id) ||
      plan.value.rules.some((r) => r.executor === p.id) ||
      plan.value.dependencies.some((d) => [d.before, d.after].includes(p.id)),
  ),
)
function add(lead: boolean) {
  const order = lead
    ? props.people
    : workers.value.concat(props.people.filter((p) => !workers.value.includes(p)))
  for (const a of order)
    for (const b of order) {
      if (a.id === b.id) continue
      if (lead) {
        if (plan.value.rules.some((r) => r.supervisor === a.id && r.executor === b.id)) continue
        plan.value.rules.push(link(a.id, b.id))
      } else {
        if (plan.value.dependencies.some((d) => d.before === a.id && d.after === b.id)) continue
        plan.value.dependencies.push({ before: a.id, after: b.id })
      }
      return
    }
}
</script>
<template>
  <div class="modal-head">
    <h2>编排任务</h2>
    <span class="space"></span>
    <button class="icon" aria-label="关闭" @click="emit('close')"><X /></button>
  </div>
  <p>
    总指挥先分工，最后汇总。没有前置任务的成员可同时开始，最多并发
    {{ limit }} 人。监督和交接只影响编排模式。
  </p>
  <div class="roster">
    <span v-for="p in people" :key="p.id">{{ p.name }}</span>
  </div>
  <div class="suggest" v-if="suggestion.rules.length || suggestion.dependencies.length">
    <button class="plain" @click="plan = copy(suggestion)">
      <WandSparkles :size="15" />采用消息中的关系
    </button>
    <small>将替换下方设置，请核对后应用</small>
  </div>
  <div class="rowhead">
    <ShieldCheck :size="16" /><b>谁来监督</b><span class="space"></span>
    <button v-if="available.length" class="plain" @click="plan.rules = copy(available)">
      沿用群监督关系
    </button>
    <button class="btn" :disabled="people.length < 2" @click="add(true)">
      <Plus :size="14" />添加监督
    </button>
  </div>
  <p v-if="!plan.rules.length">可选。同一位执行人可以接受多人监督。</p>
  <div v-for="(r, i) in plan.rules" :key="i" class="rule">
    <div class="line">
      <select aria-label="监督人" v-model="r.supervisor">
        <option v-for="p in people" :key="p.id" :value="p.id">{{ p.name }}</option>
      </select>
      <span>监督</span>
      <select aria-label="被监督人" v-model="r.executor">
        <option v-for="p in people" :key="p.id" :value="p.id">{{ p.name }}</option>
      </select>
      <button class="icon" :aria-label="'移除监督 ' + (i + 1)" @click="plan.rules.splice(i, 1)">
        <X :size="16" />
      </button>
    </div>
    <div class="policy">
      <select aria-label="纠偏方式" v-model="r.policy">
        <option value="block">打断并纠偏</option>
        <option value="notify">仅提醒</option>
        <option value="confirm">暂停等我裁决</option>
      </select>
      <input
        aria-label="监督重点"
        v-model="r.focus"
        maxlength="500"
        placeholder="监督重点（选填）"
      />
    </div>
    <small
      >检查{{
        r.stages
          .map((s) => ({ progress: '进度', write: '操作前', test: '测试结果', final: '答复' })[s])
          .join('、')
      }}{{ r.code ? ' · 含代码差异' : '' }}</small
    >
  </div>
  <div class="rowhead">
    <Workflow :size="16" /><b>谁完成后再交接</b><span class="space"></span>
    <button class="btn" :disabled="people.length < 2" @click="add(false)">
      <Plus :size="14" />添加交接
    </button>
  </div>
  <p>同一人有多个前置任务时，等全部成功才会收到交付内容。上游中止时跳过下游，独立分支继续。</p>
  <div v-for="(d, i) in plan.dependencies" :key="i" class="line">
    <select aria-label="前置成员" v-model="d.before">
      <option v-for="p in people" :key="p.id" :value="p.id">{{ p.name }}</option>
    </select>
    <span>完成后 <ArrowRight :size="13" /></span>
    <select aria-label="接手成员" v-model="d.after">
      <option v-for="p in people" :key="p.id" :value="p.id">{{ p.name }}</option>
    </select>
    <button
      class="icon"
      :aria-label="'移除交接 ' + (i + 1)"
      @click="plan.dependencies.splice(i, 1)"
    >
      <X :size="16" />
    </button>
  </div>
  <p v-if="issue" role="alert" class="failed">{{ issue }}</p>
  <p v-else>执行成员为 {{ workers.map((p) => p.name).join('、') }}。仅担任监督的成员不参与执行。</p>
  <div class="modal-foot">
    <button class="plain" @click="plan = { rules: [], dependencies: [] }">清空关系</button>
    <span class="space"></span><button class="btn" @click="emit('close')">取消</button>
    <button class="btn dark" :disabled="!!issue" @click="emit('apply', plan)">应用编排</button>
  </div>
</template>
<style scoped>
.roster,
.rowhead,
.line,
.policy,
.suggest {
  display: flex;
  align-items: center;
  gap: 8px;
}
.roster,
.suggest {
  flex-wrap: wrap;
}
.roster span {
  padding: 4px 8px;
  background: var(--mist);
  border-radius: 6px;
  font-size: 12px;
}
.rowhead {
  margin: 20px 0 12px;
  font-size: 14px;
}
.rowhead svg,
.suggest .plain {
  color: #a62060;
}
.plain {
  font-size: 12px;
}
.suggest {
  margin: 12px 0;
  padding: 10px 12px;
  background: #fff1f6;
  border-radius: 10px;
}
.rule {
  padding: 8px 12px;
  background: #faf8fa;
  border-radius: 11px;
  margin: 9px 0;
}
.line,
.policy {
  margin: 6px 0 10px;
}
.line > span {
  display: flex;
  align-items: center;
  gap: 4px;
  white-space: nowrap;
  color: #765064;
  font-size: 13px;
}
.line select,
.policy input {
  flex: 1;
  min-width: 0;
}
.policy select {
  max-width: 155px;
}
small {
  color: #766b72;
  font-size: 12px;
}
.line .icon {
  flex-shrink: 0;
}
</style>
