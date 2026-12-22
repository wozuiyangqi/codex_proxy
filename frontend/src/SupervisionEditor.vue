<script setup lang="ts">
import { computed, ref, watch, nextTick, onMounted } from 'vue'
import {
  ArrowRight,
  ArrowRightLeft,
  Check,
  CircleAlert,
  Plus,
  ShieldCheck,
  Trash2,
  X,
} from 'lucide-vue-next'
import Avatar from './Avatar.vue'
import type { Member, Rule, Policy, Stage } from './types'
import { canRead, cellLabel, graphAudience, graphPreset, graphSummary, link } from './supervision.js'

const props = defineProps<{
  members: Member[]
  rules: Rule[]
  member: number
  revision: number
  needsReview: boolean
  disabled: boolean
  limit: number
}>()
const emit = defineEmits<{ close: []; save: [rules: Rule[], revision: number] }>()
const initialRevision = props.revision
const stale = computed(() => props.revision !== initialRevision)
const list = ref<Rule[]>(props.rules.map((r) => ({ ...r, stages: [...r.stages] })))
const primary =
  props.member ||
  list.value[0]?.supervisor ||
  props.members.find((m) => m.role.includes('产品经理'))?.id ||
  props.members[0]?.id
const a = ref(primary)
const b = ref(
  list.value.find((r) => r.supervisor === primary)?.executor ||
    props.members.find((m) => m.id !== primary)?.id ||
    0,
)
const table = ref<HTMLElement>()
function reveal() {
  nextTick(() => {
    const box = table.value
    const button = box?.querySelector<HTMLElement>('.cell.current')
    if (!box || !button) return
    const el = button.getBoundingClientRect()
    const frame = box.getBoundingClientRect()
    const top = frame.top + (box.querySelector('thead')?.clientHeight || 0)
    const left = frame.left + (box.querySelector('tbody th')?.clientWidth || 0)
    if (el.bottom > frame.bottom) box.scrollTop += el.bottom - frame.bottom + 5
    else if (el.top < top) box.scrollTop -= top - el.top + 5
    if (el.right > frame.right) box.scrollLeft += el.right - frame.right + 5
    else if (el.left < left) box.scrollLeft -= left - el.left + 5
  })
}
watch([a, b], reveal)
onMounted(reveal)
const lead = computed(() => props.members.find((m) => m.id === a.value))
const target = computed(() => props.members.find((m) => m.id === b.value))
const graph = computed(() => new Map(list.value.map((r) => [r.supervisor + '-' + r.executor, r])))
const cell = (from: number, to: number) => graph.value.get(from + '-' + to)
const active = computed(() => cell(a.value, b.value))
const summary = computed(() => graphSummary(list.value))
const validation = computed(() => {
  if (stale.value) return '其他页面已更新关系，请关闭后重新打开。'
  if (props.disabled) return '执行期间不能修改本轮关系。'
  if (props.members.length < 2) return '请先在群里添加至少两位成员。'
  if (!list.value.length) return ''
  return graphAudience(props.members, list.value, '').problem
})
const presets = [
  { key: 'many', name: '一对多' },
  { key: 'dual', name: '产品与测试双审' },
  { key: 'mutual', name: '双审 + 前后端互审' },
]
const stages: { key: Stage; label: string }[] = [
  { key: 'progress', label: '每段进度' },
  { key: 'write', label: '操作前' },
  { key: 'test', label: '测试后' },
  { key: 'final', label: '答复片段' },
]
const policies: { key: Policy; label: string; description: string }[] = [
  { key: 'block', label: '打断纠偏', description: '发现偏离就打断该执行人，在新线程按意见重做。' },
  { key: 'notify', label: '仅提醒', description: '意见展示在群中，不拦截操作，也不自动重做。' },
  { key: 'confirm', label: '我来裁决', description: '发现偏离就停下该执行人，等你下一轮给出决定。' },
]
const pairDisabled = computed(() => !lead.value || !target.value || a.value === b.value)
const dualReady = computed(() => graphPreset('dual', props.members, a.value).length > 0)
const notice = ref('')
function select(from: number, to: number, activate = false) {
  if (from === to) return
  a.value = from
  b.value = to
  notice.value = ''
  if (activate && !cell(from, to)) list.value.push(link(from, to))
}
function chooseLeader(id: number) {
  a.value = id
  changeLead()
}
function clearRules() {
  list.value = []
  notice.value = ''
}
function changeLead() {
  b.value =
    list.value.find((r) => r.supervisor === a.value)?.executor ||
    (a.value === b.value ? props.members.find((p) => p.id !== a.value)?.id || 0 : b.value)
  notice.value = ''
}
function remove() {
  list.value = list.value.filter((r) => r.supervisor !== a.value || r.executor !== b.value)
  notice.value = ''
}
function preset(kind: string) {
  const next = graphPreset(kind, props.members, a.value)
  if (!next.length) return
  list.value = next
  a.value = next[0].supervisor
  b.value = next[0].executor
  notice.value =
    kind === 'many'
      ? '已将当前监督人分配给其他成员。'
      : next.some((r) => r.code)
        ? '测试工程师将查看待写入的代码差异。'
        : '测试工程师没有读取权限，将检查操作摘要与测试结果。'
}
function swap() {
  const previous = active.value
  if (!previous) return
  const opposite = cell(b.value, a.value)
  if (opposite) {
    select(b.value, a.value)
    return
  }
  remove()
  const reversed = {
    ...previous,
    supervisor: b.value,
    executor: a.value,
    code: previous.code && canRead(target.value),
  }
  list.value.push(reversed)
  select(reversed.supervisor, reversed.executor)
}
function updateStages() {
  const edge = active.value
  if (edge && !edge.stages.includes('write')) edge.code = false
}
function name(id: number) {
  return props.members.find((m) => m.id === id)?.name || '成员已移除'
}
function applyToRow() {
  const rule = active.value
  if (!rule) return
  list.value = list.value.map((r) =>
    r.supervisor === a.value ? { ...rule, executor: r.executor, stages: [...rule.stages] } : r,
  )
  notice.value = '已将当前设置应用到本行已开启的关系。'
}
</script>

<template>
  <section class="relation-editor">
    <header class="modal-head">
      <h2><ShieldCheck :size="21" />监督关系</h2>
      <button class="icon" aria-label="关闭监督关系" @click="emit('close')"><X /></button>
    </header>
    <div class="topline">
      <span>每行是监督人，每列是执行人。点击交叉格开启或编辑。</span>
      <b>{{ summary.people }} / 10 位成员 · {{ list.length }} 条关系</b>
    </div>
    <div class="shortcuts">
      <span>快速设置</span>
      <button
        v-for="p in presets"
        :key="p.key"
        type="button"
        class="shortcut"
        :disabled="p.key === 'many' ? members.length < 2 || members.length > 10 : !dualReady"
        :title="
          p.key === 'many'
            ? '让 ' + name(a) + ' 监督其他所有人'
            : '群里需要产品经理、测试或质量负责人、前端和后端各一位'
        "
        @click="preset(p.key)"
      >
        {{ p.name }}
      </button>
      <button class="plain reset" :disabled="!list.length" @click="clearRules">清空关系</button>
    </div>
    <div class="workbench">
      <div class="left-pane">
        <div class="scroll-table" ref="table" :class="{ compact: members.length >= 7 }">
          <table aria-label="监督关系矩阵">
            <thead>
              <tr>
                <th class="cross"><span>执行人 →</span>监督人 ↓</th>
                <th
                  scope="col"
                  v-for="person in members"
                  :key="person.id"
                  :class="{ lit: b === person.id }"
                  :title="person.name + ' · ' + person.role"
                >
                  <Avatar :index="person.avatar" /><b>{{ person.name }}</b>
                </th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="from in members" :key="from.id">
                <th scope="row" :class="{ lit: a === from.id }">
                  <button
                    class="row-label"
                    :aria-label="'选择监督人 ' + from.name"
                    @click="chooseLeader(from.id)"
                  >
                    <Avatar :index="from.avatar" />
                    <span
                      ><b>{{ from.name }}</b
                      ><small>{{ from.role }}</small></span
                    >
                  </button>
                </th>
                <td v-for="to in members" :key="to.id">
                  <span v-if="from.id === to.id" class="diagonal" aria-label="不能监督自己">—</span>
                  <button
                    v-else
                    type="button"
                    class="cell"
                    :class="[
                      cell(from.id, to.id)?.policy,
                      { current: a === from.id && b === to.id, code: cell(from.id, to.id)?.code },
                    ]"
                    :aria-label="
                      from.name + ' 监督 ' + to.name + ' · ' + cellLabel(cell(from.id, to.id))
                    "
                    :title="from.name + ' → ' + to.name + ' · ' + cellLabel(cell(from.id, to.id))"
                    :aria-pressed="!!cell(from.id, to.id)"
                    @click="select(from.id, to.id, true)"
                  >
                    <template v-if="cell(from.id, to.id)">{{
                      cellLabel(cell(from.id, to.id))
                    }}</template>
                    <Plus v-else :size="15" />
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="legend">
          <span>打断纠偏</span><span>代码审查</span><span>仅提醒</span><span>我来裁决</span>
        </div>
        <p v-if="!dualReady" class="tip">
          双审模板需要产品经理、测试或质量负责人、前端、后端各一位。也可以自行选择任意成员。
        </p>
        <p v-if="!notice" class="tip">
          每位执行人最多检查 16 个节点、重做 2 次。多人核对会额外使用会员额度，冲突时只暂停相关执行人。
        </p>
        <p v-else class="tip feedback" role="status">{{ notice }}</p>
      </div>
      <div class="inspector">
        <div class="chooser">
          <label
            >监督人
            <select aria-label="监督人" v-model.number="a" @change="changeLead">
              <option v-for="m in members" :value="m.id" :key="m.id">{{ m.name }}</option>
            </select>
          </label>
          <button
            class="icon"
            v-if="active"
            @click="swap"
            :aria-label="cell(b, a) ? '查看反向关系' : '交换监督人与执行人'"
            :title="cell(b, a) ? '查看反向关系' : '交换监督人与执行人'"
          >
            <ArrowRightLeft :size="15" />
          </button>
          <ArrowRight v-else :size="15" />
          <label
            >执行人
            <select aria-label="执行人" v-model.number="b" @change="notice = ''">
              <option v-for="m in members" :value="m.id" :key="m.id" :disabled="m.id === a">
                {{ m.name }}
              </option>
            </select>
          </label>
        </div>
        <template v-if="active">
          <div class="section-title">发现问题时</div>
          <div class="policy">
            <button
              v-for="p in policies"
              :key="p.key"
              type="button"
              :aria-pressed="active.policy === p.key"
              @click="active.policy = p.key"
            >
              {{ p.label }}
            </button>
          </div>
          <p>{{ policies.find((p) => p.key === active?.policy)?.description }}</p>
          <div class="section-title">检查时机</div>
          <div class="stages">
            <label v-for="s in stages" :key="s.key"
              ><input type="checkbox" v-model="active.stages" :value="s.key" @change="updateStages" />{{
                s.label
              }}</label
            >
          </div>
          <label class="code-access"
            ><input
              type="checkbox"
              v-model="active.code"
              :disabled="!active.code && (!canRead(lead) || !active.stages.includes('write'))"
            />查看待写入的代码差异</label
          >
          <p v-if="!canRead(lead)">需先在成员设置中授予项目读取权限。</p>
          <p v-else-if="!active.stages.includes('write')">勾选操作前检查即可开启。</p>
          <p v-else>
            {{ active.code ? '只读检查变更内容，不新增写入权限。' : '只传路径和操作摘要，不传代码。' }}
          </p>
          <label class="focus-label"
            >监督重点
            <textarea
              v-model="active.focus"
              rows="2"
              maxlength="500"
              placeholder="例如检查接口字段、边界条件和验收标准"
            />
          </label>
          <div class="rule-actions">
            <button
              v-if="list.filter((r) => r.supervisor === a).length > 1"
              class="plain"
              @click="applyToRow"
            >
              应用到本行
            </button>
            <button class="plain remove-rule" @click="remove"><Trash2 :size="14" />关闭此关系</button>
          </div>
        </template>
        <div v-else class="empty-edge">
          <ShieldCheck :size="33" />
          <strong>这条关系尚未开启</strong>
          <p>选择两位成员，设置检查时机与纠偏方式。</p>
          <button class="btn" :disabled="pairDisabled" @click="select(a, b, true)">
            <Plus :size="16" />开启监督
          </button>
        </div>
      </div>
    </div>
    <p v-if="validation || needsReview" role="alert" class="warning">
      <CircleAlert :size="15" />{{ validation || '成员已变动，请核对剩余关系后保存。' }}
    </p>
    <footer class="modal-foot">
      <span
        >{{ summary.reviewers }} 位监督人 · {{ summary.workers }} 位执行人 · 最多并行
        {{ limit }} 人</span
      >
      <button class="btn" @click="emit('close')">取消</button>
      <button class="btn save" :disabled="!!validation" @click="emit('save', list, initialRevision)">
        <Check :size="16" />{{ list.length ? '保存并使用' : '保存空配置' }}
      </button>
    </footer>
  </section>
</template>

<style scoped>
.relation-editor {
  --pink: #b3286d;
  --sub: #696572;
  --rule: #e9e6ea;
  color: #28232c;
}
.modal-head {
  margin-bottom: 6px;
}
.modal-head h2,
.topline,
.shortcuts,
.legend,
.rule-actions,
.warning {
  display: flex;
  align-items: center;
  gap: 8px;
}
.modal-head h2 svg {
  color: var(--pink);
}
.topline {
  justify-content: space-between;
  color: var(--sub);
  font-size: 13px;
  flex-wrap: wrap;
}
.topline b {
  color: var(--pink);
  font-size: 12px;
}
.shortcuts {
  flex-wrap: wrap;
  margin: 16px 0 14px;
  font-size: 12px;
  color: var(--sub);
}
.shortcut {
  border: 1px solid var(--rule);
  color: #403747;
  border-radius: 9px;
  padding: 6px 10px;
  font-weight: 500;
  background: #fff;
}
.shortcut:hover:not(:disabled) {
  border-color: #eebbd2;
  background: #fff5f9;
  color: var(--pink);
}
.reset {
  margin-left: auto;
}
.workbench {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 304px;
  gap: 20px;
  align-items: start;
}
.left-pane {
  min-width: 0;
}
.scroll-table {
  border: 1px solid var(--rule);
  border-radius: 14px;
  overflow: auto;
  max-height: min(56vh, 438px);
  scrollbar-width: thin;
  overscroll-behavior: contain;
}
table {
  border-spacing: 0;
  min-width: 100%;
  font-size: 12px;
  table-layout: fixed;
}
th,
td {
  padding: 6px 5px;
  text-align: center;
  border-bottom: 1px solid #f0edf2;
  background: white;
}
th {
  font-weight: 500;
  font-size: 12px;
}
thead th {
  position: sticky;
  z-index: 2;
  top: 0;
  min-width: 66px;
  background: #fbfafb;
  max-width: 95px;
  color: #544d59;
}
th:first-child {
  position: sticky;
  left: 0;
  z-index: 1;
  border-right: 1px solid #f0edf2;
  min-width: 126px;
}
.cross {
  z-index: 3 !important;
  color: #817885;
  font-size: 11px;
  text-align: left;
  padding: 10px 14px;
}
.cross span {
  display: block;
  text-align: right;
  margin-bottom: 4px;
}
thead .bot {
  width: 25px;
  height: 25px;
}
th.lit {
  background: #fff1f7;
  color: var(--pink);
}
th b,
.row-label small {
  display: block;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
thead th b {
  max-width: 80px;
  margin: 2px auto 0;
}
.row-label {
  width: 100%;
  text-align: left;
  justify-content: start;
  padding: 3px 5px;
  gap: 6px;
}
.row-label .bot {
  width: 26px;
  height: 26px;
}
.row-label span {
  max-width: 84px;
}
.row-label small {
  font-size: 10px;
  color: var(--sub);
}
tbody tr:last-child > * {
  border-bottom: 0;
}
.diagonal,
.cell {
  width: 100%;
  min-height: 36px;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: 9px;
  color: #aaa2ac;
  font-size: 12px;
}
.diagonal {
  color: #d2ccd3;
  background: repeating-linear-gradient(135deg, #fbfafc, #fbfafc 4px, #f6f4f7 4px, #f6f4f7 6px);
}
.cell {
  background: #f8f7f9;
  font-weight: 600;
  border: 1px solid transparent;
}
.cell.block {
  background: #fde5f0;
  color: #a51f62;
}
.cell.code {
  background: #ede9ff;
  color: #6543b3;
}
.cell.notify {
  background: #e0f4ec;
  color: #156b53;
}
.cell.confirm {
  background: #fff0d5;
  color: #95531a;
}
.cell.current,
.cell:hover {
  box-shadow: inset 0 0 0 1.5px var(--pink);
}
.legend {
  gap: 15px;
  margin: 12px 0;
  flex-wrap: wrap;
  font-size: 11px;
  color: var(--sub);
}
.legend span:before {
  display: inline-block;
  content: '';
  width: 9px;
  height: 9px;
  border-radius: 3px;
  background: #ed8aba;
  margin-right: 5px;
}
.legend span:nth-child(2):before {
  background: #ac96e7;
}
.legend span:nth-child(3):before {
  background: #66c8a8;
}
.legend span:nth-child(4):before {
  background: #f3bb68;
}
p.tip,
.inspector p {
  font-size: 12px;
  line-height: 1.55;
  color: var(--sub);
}
p.tip {
  margin-top: 6px;
}
p.feedback {
  color: var(--pink);
}
.inspector {
  padding: 15px 16px;
  border: 1px solid var(--rule);
  border-radius: 14px;
  background: #fcfbfc;
  min-width: 0;
}
.chooser {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 26px minmax(0, 1fr);
  align-items: end;
  gap: 5px;
}
.chooser label,
.stages label,
label.code-access {
  margin: 0;
}
.chooser label,
.section-title,
label.focus-label {
  font-size: 13px;
  font-weight: 600;
}
.chooser select {
  margin-top: 4px;
  padding: 6px 8px;
  text-overflow: ellipsis;
  font-size: 13px;
  background: white;
}
.chooser > svg,
.chooser .icon {
  align-self: end;
  justify-self: center;
  margin-bottom: 4px;
  color: var(--sub);
}
.chooser > svg {
  margin-bottom: 10px;
}
.section-title {
  margin: 14px 0 6px;
}
.policy {
  display: grid;
  grid-template-columns: 1fr 1fr 1fr;
  gap: 3px;
  background: #eeecef;
  border-radius: 9px;
  padding: 3px;
  margin-bottom: 6px;
  font-size: 12px;
}
.policy button {
  padding: 5px 0;
  border-radius: 7px;
}
.policy button[aria-pressed='true'] {
  background: white;
  box-shadow: 0 1px 4px #40143212;
  color: var(--pink);
  font-weight: 600;
}
.stages {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 7px;
  margin-bottom: 9px;
}
.stages label,
label.code-access {
  display: flex;
  align-items: center;
  gap: 6px;
  font-weight: 400;
  cursor: pointer;
}
input[type='checkbox'] {
  accent-color: var(--pink);
  width: 15px;
  height: 15px;
  margin: 0;
}
label.code-access {
  border-top: 1px solid var(--rule);
  padding: 10px 0 5px;
}
label.focus-label {
  margin: 12px 0 5px;
}
.focus-label textarea {
  background: white;
  font-size: 13px;
  font-weight: 400;
  min-height: 60px;
  max-height: 140px;
  resize: vertical;
  line-height: 1.45;
  margin-top: 4px;
}
.rule-actions {
  font-size: 12px;
}
.remove-rule {
  margin-left: auto;
  color: #b14150;
}
.empty-edge {
  display: grid;
  justify-items: center;
  text-align: center;
  gap: 9px;
  padding: 45px 6px;
  color: var(--sub);
}
.empty-edge svg {
  color: var(--pink);
}
.empty-edge .btn {
  margin-top: 6px;
}
p.warning {
  color: #984622;
  margin-top: 12px;
}
.modal-foot {
  border-top: 1px solid var(--rule);
  margin-top: 16px;
  padding-top: 15px;
  flex-wrap: wrap;
}
.modal-foot span {
  margin-right: auto;
  color: var(--sub);
  font-size: 12px;
}
.btn.save {
  background: var(--pink);
  color: white;
  border: 1px solid var(--pink);
}
.btn.save:hover:not(:disabled) {
  background: #971b57;
}

.compact th:not(:first-child) {
  min-width: 52px;
  max-width: 54px;
}
.compact thead th b {
  max-width: 50px;
}
.compact th:first-child {
  min-width: 110px;
  max-width: 110px;
}
.compact th,
.compact td {
  padding: 3px 2px;
}
.compact .cell,
.compact .diagonal {
  min-height: 31px;
}
.compact .row-label {
  padding: 0 4px;
  gap: 5px;
}
.compact .row-label span {
  max-width: 68px;
}
.compact .row-label small {
  line-height: 1.2;
}
.compact thead .bot {
  width: 21px;
  height: 21px;
}
.compact .cross {
  padding: 5px 8px;
}
.modal-foot {
  position: sticky;
  bottom: -1px;
  background: white;
  z-index: 5;
  padding-bottom: 10px;
}
@media (min-width: 811px) and (max-height: 780px) {
  .shortcuts {
    margin: 9px 0 10px;
  }
  .scroll-table {
    max-height: min(59dvh, 425px);
  }
  .inspector {
    padding: 10px 14px;
  }
  .section-title {
    margin: 10px 0 4px;
  }
  label.focus-label {
    margin: 8px 0 2px;
  }
  .modal-foot {
    margin-top: 9px;
    padding: 10px 0;
  }
  .legend {
    margin: 8px 0;
  }
  .compact .row-label b {
    line-height: 1.35;
  }
  .compact th,
  .compact td {
    padding: 2px;
  }
  .compact .cell,
  .compact .diagonal {
    min-height: 28px;
  }
}
@media (max-width: 810px) {
  .workbench {
    grid-template-columns: 1fr;
    gap: 12px;
  }
  .scroll-table {
    max-height: 37dvh;
  }
  .shortcuts {
    gap: 5px;
  }
  .shortcut {
    padding: 5px 7px;
  }
  .modal-foot span {
    width: 100%;
  }
  th:first-child {
    min-width: 88px;
  }
  .row-label span {
    max-width: 74px;
  }
  .row-label .bot {
    display: none;
  }
  .legend {
    gap: 8px;
  }
  .inspector {
    padding: 12px;
  }
}
</style>
