<script setup lang="ts">
import { computed, ref, onMounted, onBeforeUnmount, nextTick, watch } from 'vue'
import {
  CircleUserRound,
  BookOpen,
  FolderOpen,
  Paperclip,
  Image as ImageIcon,
  FolderUp,
  FileText,
  Files,
  ArrowUp,
  ArrowDown,
  ArrowUpRight,
  ShieldCheck,
  AtSign,
  Check,
  ChevronDown,
  ChevronRight,
  CircleAlert,
  Ellipsis,
  Layers3,
  Lightbulb,
  MessagesSquare,
  Network,
  PanelLeft,
  PenLine,
  Plus,
  RefreshCw,
  Scale,
  Settings2,
  Sparkles,
  Square,
  UserPlus,
  UsersRound,
  X,
  Workflow,
  CodeXml,
} from 'lucide-vue-next'
import type {
  Catalog,
  Output,
  Question,
  Room,
  Member,
  Message,
  Account,
  Mode,
  User,
  Scenario,
  Rule,
  Supervision,
} from './types'
import { api } from './types'
import { resolveAudience, stripMentions } from './audience.js'
import {
  initialGraph,
  graphAudience,
  graphSummary,
  roleFor,
  orderedReplies,
  passedChecks,
} from './supervision.js'
import SupervisionEditor from './SupervisionEditor.vue'
import Avatar from './Avatar.vue'
import Reply from './Reply.vue'
import MemberForm from './MemberForm.vue'
import UserSettings from './UserSettings.vue'
import FileTray from './FileTray.vue'
import Library from './Library.vue'
import Project from './Project.vue'
import Changes from './Changes.vue'
import ReportCard from './ReportCard.vue'
import { useUploads } from './uploads'

const props = defineProps<{ user: User }>()
const emit = defineEmits<{ logout: [] }>()
const pref = 'swarm.' + props.user.id + '.'
const scenarios = ref<Scenario[]>([])
const scenarioKey = ref('')
const template = computed(() => scenarios.value.find((s) => s.key === scenarioKey.value))
function useTemplate() {
  roomName.value = template.value?.name || ''
}
function getCount(field: string) {
  const value = Number(localStorage.getItem(pref + field))
  return value >= 1 && value <= 10 && Number.isInteger(value) ? value : 3
}
const nativeCount = ref(getCount('nativeCount'))
watch(nativeCount, (n) => localStorage.setItem(pref + 'nativeCount', String(n)))

const rooms = ref<Room[]>([]),
  members = ref<Member[]>([]),
  messages = ref<Message[]>([])
const rid = ref(0),
  account = ref<Account | null>(null),
  loadingAccount = ref(false),
  accountError = ref('')
const current = computed(() => rooms.value.find((r) => r.id === rid.value))
const base = computed(() => '/rooms/' + rid.value)
const draft = ref(''),
  chosen = ref<number[]>([]),
  mode = ref<Mode>('parallel')
const busy = ref(false),
  online = ref(false),
  pending = ref(false),
  loading = ref(false)
const workspace = ref('')
const changes = ref<InstanceType<typeof Changes>>()
const catalog = ref<Catalog>({ agents: [], skills: [], warnings: [], editable: false })
async function loadCatalog() {
  try {
    catalog.value = await api('/library')
  } catch (e) {
    error(e)
  }
}
async function projectSaved(path: string) {
  workspace.value = path
  close()
  await selectRoom(rid.value, false)
}
const { staged, uploading, photos, documents, folders, drag, pick, paste, drop, remove, sent } =
  useUploads(rid, pending, error)
const limits = ref({ limit: getCount('limit'), single_limit: 900, round_limit: 2400 })
const editLimits = ref({ ...limits.value })
const deliveries = computed(
  () =>
    [
      {
        id: 'auto',
        label: '自动整理',
        hint:
          '单条达到 ' +
          limits.value.single_limit +
          ' 字或整轮达到 ' +
          limits.value.round_limit +
          ' 字时，合并为一份 Word',
      },
      { id: 'inline', label: '群内全文', hint: '所有回复直接展示，保留流式内容' },
      { id: 'word', label: '生成 Word', hint: '只对本轮生效，结束后生成一份文档' },
    ] as const,
)
const output = ref<Output>(localStorage.getItem(pref + 'delivery') === 'inline' ? 'inline' : 'auto')
const delivery = computed(() => deliveries.value.find((x) => x.id === output.value)!)
watch(output, (v) => {
  if (v !== 'word') localStorage.setItem(pref + 'delivery', v)
})
const modal = ref(''),
  menu = ref(''),
  roomName = ref(''),
  seed = ref(true),
  editing = ref<Member | null>(null)
const left = ref(innerWidth >= 860),
  right = ref(innerWidth >= 1120)
const notice = ref('')
const pane = ref<HTMLElement>(),
  input = ref<HTMLTextAreaElement>(),
  dialog = ref<HTMLDialogElement>()
const pinned = ref(true),
  hasOlder = ref(false)
const quote = ref<Message | null>(null)
const name = computed(() => account.value?.models.find((m) => m.default)?.label || 'Codex')
const modelName = (id: string) =>
  account.value?.models.find((m) => m.id === id)?.label || id || name.value
const plan = computed(() =>
  account.value
    ? 'ChatGPT ' + (account.value.plan || '').replace(/^./, (s) => s.toUpperCase())
    : accountError.value
      ? '未连接 Codex'
      : '正在连接 Codex',
)
const defaults = [
  {
    icon: Lightbulb,
    text: '设计一款多人协作的 AI 应用',
    ask: '设计一款多人协作的 AI 应用，第一版最值得做哪些功能？',
  },
  {
    icon: CodeXml,
    text: '评审高并发系统设计',
    ask: '设计一个支持每秒一万次请求的下单接口，请给出技术方案和验证方法。',
  },
  {
    icon: Workflow,
    text: '拆解项目实施计划',
    ask: '把开发本地 AI 群聊工具拆成一周内可交付的任务，指出依赖和验收标准。',
  },
]
const scenario = computed(() => scenarios.value.find((s) => s.key === current.value?.scenario))
const presets = computed(
  () =>
    scenario.value?.examples.map((example, i) => ({
      ...example,
      icon: defaults[i % defaults.length].icon,
    })) ?? defaults,
)
const modes = [
  { id: 'parallel', name: '并行回答', icon: Layers3, note: '选中的成员分别独立回答' },
  {
    id: 'supervise',
    name: '实时监督',
    icon: ShieldCheck,
    note: '自定义多人监督，逐段检查，单独打断纠偏',
  },
  { id: 'review', name: '交叉讨论', icon: MessagesSquare, note: '独立回答、交叉复议、汇总' },
  { id: 'debate', name: '正反辩论', icon: Scale, note: '轮流分配立场，辩论两轮后总结' },
  { id: 'native', name: '原生蜂群', icon: Network, note: '1–10 位原生子代理，可自动分配或点名' },
] as const
const activeMode = computed(() => modes.find((m) => m.id === mode.value)!)
const supervised = computed(() => mode.value === 'supervise')
const settings = ref<Supervision>({ rules: [], revision: 0, needs_review: false })
const reviewMember = ref(0)
const rules = computed<Rule[]>(() =>
  initialGraph(
    members.value,
    settings.value,
    localStorage.getItem(pref + 'pair.' + rid.value),
    chosen.value,
  ),
)
const stats = computed(() => graphSummary(rules.value))
const savingRules = ref(false)
const relationSummary = computed(() =>
  members.value
    .map((p) => {
      const targets = members.value.filter((m) =>
        rules.value.some((r) => r.supervisor === p.id && r.executor === m.id),
      )
      return targets.length ? p.name + ' → ' + targets.map((m) => m.name).join('、') : ''
    })
    .filter(Boolean)
    .join('   ·   '),
)
function openSupervision(id = 0) {
  if (!rid.value || loading.value || pending.value || savingRules.value) return
  reviewMember.value = id
  show('supervision')
}
async function saveSupervision(edges: Rule[], revision: number) {
  if (savingRules.value || busy.value || pending.value) return
  const room = rid.value
  savingRules.value = true
  try {
    const saved = await api(base.value + '/supervision', 'PUT', { rules: edges, revision })
    if (rid.value !== room) return
    settings.value = saved
    if (modal.value === 'supervision') {
      close()
      changeMode('supervise')
    }
  } catch (e) {
    error(e)
    if (room === rid.value) await selectRoom(room, false)
  } finally {
    savingRules.value = false
  }
}
const needsChoice = ref(false)
const audience = computed(() =>
  supervised.value
    ? graphAudience(members.value, rules.value, draft.value, settings.value.needs_review)
    : resolveAudience(
        members.value,
        chosen.value,
        draft.value,
        needsChoice.value,
        mode.value === 'native',
      ),
)
const targets = computed(() => members.value.filter((m) => audience.value.ids.includes(m.id)))
const selected = computed(() => (audience.value.all ? [] : targets.value))
function isSelected(id: number) {
  if (supervised.value) return !!roleFor(id, rules.value)
  return chosen.value.includes(id) || selected.value.some((m) => m.id === id)
}
const native = computed(() => mode.value === 'native')
const count = computed(() =>
  mode.value === 'parallel' ? targets.value.length : targets.value.length * 2 + 1,
)
const valid = computed(() =>
  native.value
    ? !audience.value.problem && selected.value.length <= 10
    : targets.value.length >= (mode.value === 'parallel' ? 1 : 2),
)
const canSend = computed(
  () =>
    !!(
      (draft.value.trim() || staged.value.length) &&
      !uploading.value &&
      valid.value &&
      online.value &&
      !pending.value &&
      !loading.value &&
      rid.value &&
      account.value
    ),
)
let timer: number
function error(e: unknown) {
  notice.value = e instanceof Error ? e.message : String(e)
  clearTimeout(timer)
  timer = window.setTimeout(() => (notice.value = ''), 5500)
}
async function refreshAccount() {
  if (loadingAccount.value) return
  loadingAccount.value = true
  try {
    account.value = await api('/account')
    accountError.value = ''
  } catch (e) {
    accountError.value = (e as Error).message
    account.value = null
  } finally {
    loadingAccount.value = false
  }
}
function toggleMember(id: number) {
  if (supervised.value) {
    openSupervision(id)
    return
  }
  if (audience.value.namedAll) {
    draft.value = stripMentions(draft.value)
    chosen.value = members.value.filter((m) => m.id !== id).map((m) => m.id)
    input.value?.focus()
    return
  }
  const wasSelected = isSelected(id)
  draft.value = stripMentions(draft.value, members.value.find((m) => m.id === id)?.name)
  needsChoice.value = false
  chosen.value = wasSelected ? chosen.value.filter((i) => i !== id) : [...chosen.value, id]
  input.value?.focus()
}
function nameEveryone() {
  chooseAll()
  chosen.value = members.value.map((p) => p.id)
}
function finishMention() {
  menu.value = ''
  input.value?.focus()
}
function chooseAll() {
  chosen.value = []
  needsChoice.value = false
  draft.value = stripMentions(draft.value)
  menu.value = ''
  input.value?.focus()
}
function identify(m: Member) {
  const live = messages.value.find((x) => x.member === m.id && ['running', 'queued'].includes(x.status))
  if (live?.step === 7) return '正在核对'
  if (live?.step === 4) return '正在定方向'
  if (!live && supervised.value && roleFor(m.id, rules.value))
    return roleFor(m.id, rules.value) + ' · ' + m.role
  return live?.status === 'running' ? '正在回复' : live ? '排队中' : m.role
}
function replaceMembers(list: Member[]) {
  if (chosen.value.some((id) => !list.some((m) => m.id === id))) {
    chosen.value = chosen.value.filter((id) => list.some((m) => m.id === id))
    if (!chosen.value.length) needsChoice.value = true
  }
  members.value = list
}
function bottom() {
  nextTick(() => {
    if (pane.value) pane.value.scrollTop = pane.value.scrollHeight
  })
}
function onscroll() {
  const el = pane.value
  if (el) pinned.value = el.scrollHeight - el.scrollTop - el.clientHeight < 70
}
async function listRooms() {
  rooms.value = await api('/rooms')
}
let refreshing = 0
let backlog: any[] = []
const drafts = new Map<
  number,
  { text: string; selection: number[]; mode: Mode; quote: Message | null; needsChoice: boolean }
>()
async function selectRoom(id: number, reset = true) {
  const seq = ++refreshing
  loading.value = true
  backlog = []
  if (reset) {
    if (rid.value)
      drafts.set(rid.value, {
        text: draft.value,
        selection: chosen.value,
        mode: mode.value,
        quote: quote.value,
        needsChoice: needsChoice.value,
      })
    const saved = drafts.get(id)
    draft.value = saved?.text || ''
    chosen.value = saved?.selection || []
    const lastMode = localStorage.getItem(pref + 'mode.' + id)
    mode.value = saved?.mode || modes.find((m) => m.id === lastMode)?.id || 'parallel'
    quote.value = saved?.quote || null
    needsChoice.value = saved?.needsChoice || false
    members.value = []
    settings.value = { rules: [], revision: 0, needs_review: false }
    messages.value = []
    workspace.value = ''
    busy.value = false
    menu.value = ''
    pinned.value = true
    if (innerWidth < 860) left.value = false
  }
  rid.value = id
  localStorage.setItem(pref + 'room', String(id))
  try {
    const data = await api(base.value)
    if (seq !== refreshing) return
    settings.value = data.supervision || { rules: [], revision: 0, needs_review: false }
    replaceMembers(data.members)
    messages.value = data.messages
    workspace.value = data.workspace || ''
    busy.value = data.busy
    hasOlder.value = messages.value.length >= 100
    for (const e of backlog) receive(e)
    if (pinned.value) bottom()
  } catch (e) {
    error(e)
  } finally {
    if (seq === refreshing) loading.value = false
  }
}
async function more() {
  const id = rid.value
  const scroll = pane.value!,
    height = scroll.scrollHeight
  try {
    const result = await api(base.value + '/history?before=' + messages.value[0].id)
    if (rid.value !== id) return
    messages.value = [...result, ...messages.value]
    hasOlder.value = result.length >= 100
    await nextTick()
    scroll.scrollTop = scroll.scrollHeight - height
  } catch (e) {
    error(e)
  }
}
function receive(ev: any) {
  if (ev.room !== rid.value) return
  if (ev.type === 'message') {
    const m = ev.data as Message
    const ix = messages.value.findIndex((x) => x.id === m.id)
    if (ix < 0) messages.value.push(m)
    else messages.value[ix] = m
    if (pinned.value) bottom()
  } else if (ev.type === 'members') replaceMembers(ev.data)
  else if (ev.type === 'supervision' && ev.data.revision >= settings.value.revision)
    settings.value = ev.data
  else if (ev.type === 'workspace') workspace.value = ev.data
  else if (ev.type === 'busy') busy.value = ev.data
  else if (ev.type === 'error') error(ev.detail)
}
let retry = 500,
  reconnect = 0
let socket: WebSocket | undefined
const lifetime = new AbortController()
function connect() {
  if (lifetime.signal.aborted) return
  const ws = new WebSocket('ws://' + location.host + '/ws?user=' + props.user.id)
  socket = ws
  ws.onopen = async () => {
    online.value = true
    retry = 500
    try {
      const [templates] = await Promise.all([api('/scenarios'), listRooms()])
      scenarios.value = templates
      const prev = Number(localStorage.getItem(pref + 'room'))
      const id = rooms.value.find((r) => r.id === prev)?.id || rooms.value[0]?.id
      if (id) await selectRoom(id, rid.value !== id)
    } catch (e) {
      error(e)
    }
  }
  ws.onmessage = (e) => {
    const packet = JSON.parse(e.data)
    if (['busy', 'members', 'rooms'].includes(packet.type)) listRooms().catch(error)
    if (loading.value) backlog.push(packet)
    else receive(packet)
  }
  ws.onclose = async (event) => {
    online.value = false
    if (lifetime.signal.aborted) return
    if (event.code === 4401) return emit('logout')
    try {
      const status = await api('/auth/status')
      if (lifetime.signal.aborted) return
      if (status.user?.id !== props.user.id) return emit('logout')
    } catch {
      /* The server may be restarting. */
    }
    reconnect = window.setTimeout(connect, retry)
    retry = Math.min(8000, retry * 2)
  }
}
function show(kind: string) {
  menu.value = ''
  modal.value = kind
  if (kind === 'library' || kind === 'person') void loadCatalog()
  notice.value = ''
  if (kind === 'settings') editLimits.value = { ...limits.value }
  if (kind === 'new' || kind === 'rename') {
    roomName.value = kind === 'new' ? '' : current.value?.name || ''
    seed.value = true
    scenarioKey.value = ''
  }
  nextTick(() => {
    if (!dialog.value?.open) dialog.value?.showModal()
    dialog.value?.querySelector<HTMLInputElement>('input:not([type=checkbox])')?.focus()
  })
}
function close() {
  dialog.value?.close()
  modal.value = ''
  notice.value = ''
}
function edit(m: Member | null) {
  editing.value = m
  show('person')
}
async function saveRoom() {
  try {
    const res = await api(
      modal.value === 'rename' ? base.value : '/rooms',
      modal.value === 'rename' ? 'PUT' : 'POST',
      { name: roomName.value, seed: seed.value, scenario: scenarioKey.value },
    )
    const isNew = modal.value === 'new'
    close()
    await listRooms()
    if (isNew) await selectRoom(res.id)
  } catch (e) {
    error(e)
  }
}
async function savePerson(m: Member, remove = false) {
  try {
    const { id, room: _room, ...body } = m
    await api(
      base.value + '/members' + (id ? '/' + id : ''),
      remove ? 'DELETE' : id ? 'PUT' : 'POST',
      remove ? undefined : body,
    )
    close()
    if (!online.value) await selectRoom(rid.value, false)
  } catch (e) {
    error(e)
  }
}
function resize() {
  const el = input.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = Math.min(el.scrollHeight, 160) + 'px'
}
watch(draft, () => nextTick(resize))
function fill(text: string) {
  draft.value = text
  input.value?.focus()
}
function atInput() {
  if (!supervised.value && /(^|\s)@$/.test(draft.value)) menu.value = 'mention'
  else if (menu.value === 'mention') menu.value = ''
}
function changeMode(id: Mode) {
  mode.value = id
  if (rid.value) localStorage.setItem(pref + 'mode.' + rid.value, id)
  menu.value = ''
  input.value?.focus()
}
function quoteReply(m: Message) {
  quote.value = m
  if (!supervised.value && m.member && members.value.some((p) => p.id === m.member)) {
    mode.value = 'parallel'
    chosen.value = [m.member]
    needsChoice.value = false
  }
  input.value?.focus()
}
let previousRequest = { key: '', id: '' }
async function submit() {
  if (!canSend.value || busy.value) return
  let text = draft.value.trim()
  const ids = targets.value.map((m) => m.id)
  if (quote.value)
    text = '引用 ' + quote.value.name + '「' + quote.value.content.slice(0, 600) + '」\n\n' + text
  if (text.length > 12000) {
    error('连同引用内容不能超过 12000 字')
    return
  }
  if (
    !native.value &&
    !supervised.value &&
    count.value > 10 &&
    !window.confirm('本轮预计发起 ' + count.value + ' 次请求，继续吗？')
  )
    return
  const id = rid.value
  pending.value = true
  menu.value = ''
  pinned.value = true
  try {
    const args = {
      text,
      mode: mode.value,
      ...(supervised.value
        ? { rules: rules.value, supervision_revision: settings.value.revision }
        : {}),
      members: native.value && audience.value.all ? [] : ids,
      ...limits.value,
      native_count: nativeCount.value,
      attachments: staged.value.map((f) => f.id),
      output: output.value,
    }
    const key = JSON.stringify([id, args])
    if (previousRequest.key !== key) previousRequest = { key, id: crypto.randomUUID() }
    await api(base.value + '/messages', 'POST', { request_id: previousRequest.id, ...args })
    previousRequest = { key: '', id: '' }
    if (args.output === 'word' && output.value === 'word') {
      output.value = localStorage.getItem(pref + 'delivery') === 'inline' ? 'inline' : 'auto'
    }
    sent(id)
    if (id === rid.value) {
      draft.value = ''
      quote.value = null
      bottom()
    } else drafts.delete(id)
  } catch (e) {
    error(e)
  } finally {
    pending.value = false
  }
}
async function stop(m?: Message) {
  try {
    await api(base.value + '/stop' + (m ? '?message=' + m.id : ''), 'POST')
  } catch (e) {
    error(e)
  }
}
const visible = computed(() => orderedReplies(messages.value))
const passed = computed(() => passedChecks(messages.value))
const expandedChecks = ref(new Set<string>())
function toggleChecks(batch: string) {
  if (expandedChecks.value.has(batch)) expandedChecks.value.delete(batch)
  else expandedChecks.value.add(batch)
}
function showReply(m: Message) {
  return (
    m.step !== 7 ||
    m.status !== 'done' ||
    m.steps?.[0]?.decision !== 'pass' ||
    !passed.value.has(m.batch) ||
    expandedChecks.value.has(m.batch)
  )
}
// A stream update replaces just one message. Reuse lengths of the other visible replies.
const lengths = new WeakMap<Message, number>()
const presentations = computed(() => {
  const groups = new Map<string, { origin?: Message; chars: number; longest: number; count: number }>()
  for (const m of messages.value) {
    let group = groups.get(m.batch)
    if (!group) {
      group = { chars: 0, longest: 0, count: 0 }
      groups.set(m.batch, group)
    }
    if (!m.step) group.origin = m
    else if (m.step !== 7 && !(m.step >= 5 && m.status === 'stopped')) {
      group.count++
      let chars = lengths.get(m)
      if (chars === undefined) {
        chars = Array.from(m.content.trim()).length
        lengths.set(m, chars)
      }
      group.chars += chars
      group.longest = Math.max(group.longest, chars)
    }
  }
  return groups
})
function compact(m: Message) {
  if (!m.step || m.step === 4 || m.step === 7 || (m.step >= 5 && m.status !== 'done')) return false
  const group = presentations.value.get(m.batch)
  const r = group?.origin?.report
  if (!r || r.output === 'inline' || r.status === 'inline' || r.status === 'error') return false
  return (
    r.predicted ||
    r.status === 'ready' ||
    r.status === 'preparing' ||
    group!.chars >= r.total ||
    group!.longest >= r.single
  )
}
function answer(q: Question, batch: string) {
  const person = members.value.find((p) => p.id === q.member)
  if (!supervised.value && person) {
    mode.value = 'parallel'
    chosen.value = [person.id]
    needsChoice.value = false
  }
  const original = messages.value
    .slice()
    .reverse()
    .find((m) => m.batch === batch && m.name === q.name && m.content.includes(q.text))
  if (original) quote.value = { ...original, content: q.text }
  else draft.value = '关于“' + q.text + '”\n' + draft.value
  input.value?.focus()
}
const latestSwarm = computed(() => {
  const last = messages.value.at(-1)
  if (!last) return []
  const group = messages.value.filter((m) => m.batch === last.batch && m.step)
  if (!group.some((m) => !m.member && m.role === '原生蜂群')) return []
  return group
})
const stateNames: Record<Message['status'], string> = {
  queued: '排队中',
  running: '回复中',
  done: '已完成',
  stopped: '已停止',
  skipped: '未启动',
  failed: '失败',
}
function jumpToReply(id: number) {
  const reply = document.getElementById('reply-' + id)
  if (!reply) return
  pinned.value = false
  reply.scrollIntoView({ block: 'start' })
  reply.focus({ preventScroll: true })
}
function openNative() {
  changeMode('native')
  if (innerWidth < 1120) right.value = false
}
function toggleSide(side: 'left' | 'right') {
  if (side === 'left') {
    left.value = !left.value
    if (innerWidth < 1120) right.value = false
  } else {
    right.value = !right.value
    if (innerWidth < 860) left.value = false
  }
}
function timeOf(timestamp: number) {
  const date = new Date(timestamp)
  return date.toDateString() === new Date().toDateString()
    ? date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false })
    : date.toLocaleDateString('zh-CN', { month: 'numeric', day: 'numeric' })
}
async function saveLimit() {
  try {
    limits.value = await api('/preferences', 'PUT', editLimits.value)
    close()
  } catch (e) {
    error(e)
  }
}
onMounted(() => {
  api('/preferences')
    .then((saved) => {
      if (saved) limits.value = saved
    })
    .catch(error)
  connect()
  refreshAccount()
  const desktop = window.matchMedia('(min-width:1120px)')
  const tablet = window.matchMedia('(min-width:860px)')
  desktop.addEventListener('change', (event) => (right.value = event.matches), {
    signal: lifetime.signal,
  })
  tablet.addEventListener('change', (event) => (left.value = event.matches), {
    signal: lifetime.signal,
  })
  window.addEventListener(
    'keydown',
    (e) => {
      if (e.key === 'Escape') {
        menu.value = ''
        if (!modal.value) {
          if (innerWidth < 860) left.value = false
          if (innerWidth < 1120) right.value = false
        }
      }
    },
    { signal: lifetime.signal },
  )
})
onBeforeUnmount(() => {
  lifetime.abort()
  window.clearTimeout(timer)
  window.clearTimeout(reconnect)
  if (socket) {
    socket.onclose = null
    socket.onmessage = null
    socket.onopen = null
    socket.close()
  }
  drafts.clear()
  backlog = []
})
</script>
<template>
  <div class="shell" @click="menu = ''">
    <div v-if="left" class="shade shade-left" @click="left = false"></div>
    <aside class="nav" v-if="left">
      <header class="brand">
        <img src="/gptbot.png" alt="" width="40" /><b>GPTBot</b>
        <button
          class="icon push"
          @click="toggleSide('left')"
          aria-label="收起群聊列表"
          title="收起群聊列表"
        >
          <PanelLeft />
        </button>
      </header>
      <button class="new" @click="show('new')"><Plus :size="18" />新建群聊</button>
      <div class="nav-title">
        群聊列表 <span>{{ rooms.length }}</span>
      </div>
      <nav>
        <button
          class="room"
          v-for="r in rooms"
          :key="r.id"
          :title="r.name"
          @click="selectRoom(r.id)"
          :class="{ active: rid === r.id }"
          :aria-current="rid === r.id"
        >
          <div class="room-title">
            <MessagesSquare :size="16" /><strong>{{ r.name }}</strong
            ><i v-if="r.busy" class="pulse"></i><small v-if="r.preview">{{ timeOf(r.updated) }}</small>
          </div>
          <div class="preview">{{ r.preview || r.size + ' 位成员 · 暂无消息' }}</div>
        </button>
      </nav>
      <button class="account" @click="show('user')" aria-label="本地账号">
        <span class="user-symbol"><CircleUserRound :size="20" /></span>
        <span class="col"
          ><strong>{{ user.username }}</strong
          ><span class="connection"
            ><i :class="{ off: !online || !account }"></i
            >{{ !online ? '服务重连中' : account ? plan : '检查登录状态' }}</span
          ></span
        >
        <ChevronRight class="push" :size="17" />
      </button>
    </aside>
    <main
      @dragover.prevent="drag = true"
      @dragleave="
        (ev) => {
          if (!(ev.currentTarget as HTMLElement).contains(ev.relatedTarget as Node)) drag = false
        }
      "
      @drop.prevent="drop"
    >
      <div class="dropzone" v-if="drag"><FolderUp :size="32" />松开以添加图片、附件或文件夹</div>
      <header class="bar">
        <button v-if="!left" class="icon" aria-label="打开群聊列表" @click="toggleSide('left')">
          <PanelLeft />
        </button>
        <button class="roomname" @click="show('rename')" :disabled="!current" title="重命名群聊">
          <h1>{{ current?.name || 'GPTBot' }}</h1>
          <PenLine :size="15" />
        </button>
        <span v-if="busy" class="running"><i class="pulse"></i>回复中</span>
        <div class="space"></div>
        <button
          v-if="user.owner"
          :disabled="!current"
          class="plain header-tool"
          :class="{ bound: workspace }"
          @click="show('workspace')"
          aria-label="项目工作区"
          :title="workspace || '绑定项目目录'"
        >
          <FolderOpen :size="17" /><span>{{ workspace ? workspace.split('/').at(-1) : '工作区' }}</span>
        </button>
        <button
          class="plain header-tool"
          @click="show('library')"
          aria-label="能力库"
          title="管理 Agent 和 Skill"
        >
          <BookOpen :size="17" /><span>能力库</span>
        </button>
        <button
          class="plain members-control"
          @click="toggleSide('right')"
          aria-label="群成员"
          :aria-pressed="right"
        >
          <UsersRound :size="18" />{{ members.length }}
        </button>
        <button class="icon" @click="show('settings')" aria-label="群聊设置"><Settings2 /></button>
      </header>
      <div class="offline" v-if="!online || accountError">
        <CircleAlert :size="15" />{{ !online ? '正在重新连接本机服务…' : accountError }}
        <button v-if="online" class="plain" @click="refreshAccount">重试</button>
      </div>
      <div v-if="latestSwarm.length > 1" class="agent-strip" role="group" aria-label="本轮蜂群回复">
        <small>本轮回复</small>
        <button
          v-for="m in latestSwarm"
          :key="m.id"
          :class="m.status"
          :title="m.name + ' · ' + stateNames[m.status] + ' · ' + m.chunks + ' 段'"
          :aria-label="'定位' + m.name + '的回复，' + stateNames[m.status]"
          @click="jumpToReply(m.id)"
        >
          <Check v-if="m.status === 'done'" :size="12" />
          <CircleAlert v-else-if="m.status === 'failed'" :size="12" />
          <i v-else-if="m.status === 'running'" class="pulse"></i>
          <Square v-else :size="10" />
          {{ m.name }}
        </button>
      </div>
      <div class="pane" ref="pane" @scroll="onscroll">
        <div v-if="loading && !messages.length" class="wait">正在读取群聊…</div>
        <section v-else-if="!messages.length" class="welcome">
          <div class="cluster">
            <Avatar v-for="i in [1, 0, 2]" :key="i" :index="members[i]?.avatar ?? i" />
            <Sparkles class="stars" :size="19" />
          </div>
          <h2>
            {{
              !members.length
                ? '邀请第一位成员'
                : scenario
                  ? scenario.role + '，今天讨论什么？'
                  : '今天想讨论什么？'
            }}
          </h2>
          <p v-if="native">
            总指挥将派生 {{ selected.length || nativeCount }} 位{{
              selected.length ? '点名成员' : '临时专家'
            }}，并汇总回复。
          </p>
          <p v-else-if="supervised">按关系分配监督人。发现偏离时，可只打断对应的执行人。</p>
          <p v-else-if="members.length">让 {{ members.length }} 位成员一起回答，或用 <b>@</b> 点名。</p>
          <p v-else>配置你的专属成员，也可以直接开启原生蜂群。</p>
          <button v-if="!members.length" class="btn dark" @click="edit(null)">
            <UserPlus :size="16" />添加成员
          </button>
          <div v-else class="ideas">
            <button v-for="p in presets" :key="p.text" @click="fill(p.ask)">
              <component :is="p.icon" :size="18" />{{ p.text }}<ArrowUpRight :size="16" class="push" />
            </button>
          </div>
        </section>
        <div class="timeline" v-else>
          <button class="older" v-if="hasOlder" @click="more">加载更早的消息</button>
          <template v-for="(m, i) in visible" :key="m.id">
            <div
              class="day"
              v-if="
                !i ||
                new Date(m.created).toDateString() !== new Date(visible[i - 1].created).toDateString()
              "
            >
              {{ new Date(m.created).toLocaleDateString('zh-CN', { month: 'long', day: 'numeric' }) }}
            </div>
            <button
              v-if="passed.get(m.batch)?.[0] === m.id"
              type="button"
              class="show-checks"
              :aria-expanded="expandedChecks.has(m.batch)"
              @click="toggleChecks(m.batch)"
            >
              <ShieldCheck :size="16" />{{ passed.get(m.batch)?.length }} 次核对已通过
              <span>{{ expandedChecks.has(m.batch) ? '收起记录' : '展开记录' }}</span>
              <ChevronDown :size="14" />
            </button>
            <Reply
              v-if="showReply(m)"
              :message="m"
              :compact="compact(m)"
              :many="(presentations.get(m.batch)?.count || 0) >= 5"
              :questions="presentations.get(m.batch)?.origin?.report?.questions"
              @stop="stop(m)"
              @quote="quoteReply(m)"
              @history="changes?.open($event)"
              @error="error"
            />
            <ReportCard
              v-if="visible[i + 1]?.batch !== m.batch && presentations.get(m.batch)?.origin?.report"
              :origin="presentations.get(m.batch)!.origin!"
              @error="error"
              @answer="answer($event, m.batch)"
            />
          </template>
        </div>
      </div>
      <div class="dock">
        <button class="latest" v-if="!pinned" @click="bottom()">
          <ArrowDown :size="16" />最新消息
        </button>
        <div class="compose" @click.stop="menu = ''">
          <div v-if="quote" class="quoted">
            {{ quote.name }} · {{ quote.content.slice(0, 75)
            }}<button class="icon" @click="quote = null"><X /></button>
          </div>
          <div v-if="supervised" class="review-strip">
            <div>
              <button
                class="open-review"
                type="button"
                aria-label="设置监督关系"
                :disabled="pending || loading"
                @click="openSupervision()"
              >
                <ShieldCheck :size="16" />监督关系<ChevronDown :size="14" />
              </button>
              <b v-if="rules.length">{{ stats.people }} 位成员 · {{ rules.length }} 条关系</b>
              <span v-if="stats.workers > limits.limit" class="wait-info"
                >最多同时执行 {{ limits.limit }} 人</span
              >
            </div>
            <small :class="{ warning: audience.problem }" :title="relationSummary">{{
              audience.problem || relationSummary
            }}</small>
          </div>
          <div v-else class="recipients">
            <span v-if="native" class="to-tag"><Network :size="14" />总指挥</span>
            <label class="to-tag native-count" v-if="native && !selected.length && !audience.problem">
              <select
                aria-label="原生子代理数量"
                v-model.number="nativeCount"
                title="调整临时子代理数量"
              >
                <option v-for="num in 10" :key="num" :value="num">{{ num }} 位临时专家</option>
              </select>
              <ChevronDown :size="13" />
            </label>
            <button
              class="to-tag"
              @click.stop="menu = menu === 'mention' ? '' : 'mention'"
              v-if="!selected.length && (!native || members.length)"
            >
              {{ audience.problem ? '选择成员' : native ? '点名成员' : '@全员'
              }}<ChevronDown :size="13" />
            </button>
            <button class="to-tag" @click="toggleMember(p.id)" v-for="p in selected" :key="p.id">
              @{{ p.name }}<X :size="13" />
            </button>
            <button
              v-if="selected.length"
              class="plain"
              @click.stop="menu = menu === 'mention' ? '' : 'mention'"
            >
              <Plus :size="15" />
            </button>
            <small v-if="!valid">{{
              audience.problem ||
              (native
                ? '最多点名 10 位成员'
                : mode === 'parallel'
                  ? '请先添加成员'
                  : '至少选择两位成员')
            }}</small>
          </div>
          <FileTray
            v-if="staged.length"
            :room="rid"
            :files="staged"
            :disabled="!!uploading || pending"
            @remove="remove"
            @error="error"
          />
          <div class="uploading" v-if="uploading">{{ uploading }}</div>
          <input
            type="file"
            hidden
            ref="photos"
            accept="image/png,image/jpeg,image/webp,image/gif,image/bmp,image/tiff"
            multiple
            @change="pick"
          />
          <input type="file" hidden ref="documents" multiple @change="pick" />
          <input type="file" hidden ref="folders" webkitdirectory directory multiple @change="pick" />
          <textarea
            @paste="paste"
            aria-label="消息"
            ref="input"
            v-model="draft"
            rows="2"
            maxlength="12000"
            :readonly="pending"
            :placeholder="
              supervised
                ? '说明目标、不能做的事和验收要求…'
                : native
                  ? '输入议题，让总指挥分配任务…'
                  : '输入消息，按 @ 选择成员…'
            "
            @input="atInput"
            @keydown.enter.exact="
              (e) => {
                if (!e.isComposing) {
                  e.preventDefault()
                  submit()
                }
              }
            "
          ></textarea>
          <div class="toolbar">
            <button
              class="mode-btn"
              aria-label="选择讨论模式"
              @click.stop="menu = menu === 'mode' ? '' : 'mode'"
            >
              <component :is="activeMode.icon" :size="16" />{{ activeMode.name
              }}<ChevronDown :size="14" />
            </button>
            <button
              v-if="!supervised"
              class="icon"
              @click.stop="menu = menu === 'mention' ? '' : 'mention'"
              aria-label="选择发言成员"
            >
              <AtSign />
            </button>
            <button
              class="icon"
              aria-label="添加图片、附件或文件夹"
              title="添加图片、附件或文件夹"
              @click.stop="menu = menu === 'files' ? '' : 'files'"
              :disabled="!!uploading || pending || !rid"
            >
              <Paperclip />
            </button>
            <button
              class="plain delivery"
              aria-label="回复方式"
              :title="delivery.label + ' · ' + delivery.hint"
              @click.stop="menu = menu === 'delivery' ? '' : 'delivery'"
            >
              <FileText :size="16" /><span>{{ delivery.label }}</span
              ><ChevronDown :size="13" />
            </button>
            <div class="space"></div>
            <small class="cost" v-if="!busy && !supervised">{{
              native ? (selected.length || nativeCount) + ' 位子代理' : valid ? count + ' 次请求' : ''
            }}</small>
            <button
              class="send stop"
              v-if="busy"
              @click="stop()"
              aria-label="停止本轮"
              title="停止本轮"
            >
              <Square :size="15" fill="currentColor" />
            </button>
            <button
              class="send"
              v-else
              :disabled="!canSend"
              aria-label="发送"
              @click="submit"
              title="发送 (Enter)"
            >
              <ArrowUp :size="21" stroke-width="2.4" />
            </button>
          </div>
          <div v-if="menu === 'files'" class="popover filemenu">
            <button @click="photos?.click()"><ImageIcon :size="17" />图片</button>
            <button @click="documents?.click()"><Files :size="17" />附件</button>
            <button @click="folders?.click()"><FolderUp :size="17" />文件夹</button>
            <small>支持拖放、粘贴图片。每条最多 100 个文件，单个 20 MB，合计 64 MB。</small>
          </div>
          <div v-if="menu === 'delivery'" class="popover">
            <button
              v-for="opt in deliveries"
              :key="opt.id"
              :class="{ selected: output === opt.id }"
              @click="output = opt.id"
            >
              <span class="col"
                ><b>{{ opt.label }}</b
                ><small>{{ opt.hint }}</small></span
              ><Check :size="16" class="push" v-if="output === opt.id" />
            </button>
            <button @click="show('settings')"><Settings2 :size="15" />设置自动整理字数</button>
          </div>
          <div v-if="menu === 'mode'" class="popover">
            <button
              v-for="m in modes"
              :key="m.id"
              @click="changeMode(m.id)"
              :class="{ selected: m.id === mode }"
            >
              <component :is="m.icon" :size="18" /><span class="col"
                ><b>{{ m.name }}</b
                ><small>{{ m.note }}</small></span
              ><Check class="push" :size="17" v-if="mode === m.id" />
            </button>
          </div>
          <div v-if="menu === 'mention'" class="popover mentions" @click.stop>
            <button @click="chooseAll">
              <UsersRound :size="18" />{{ native ? '自动分配 ' + nativeCount + ' 位临时专家' : '全员'
              }}<Check v-if="audience.all" class="push" :size="16" />
            </button>
            <button v-if="native && members.length && members.length <= 10" @click="nameEveryone">
              <AtSign :size="18" />点名本群全员（{{ members.length }} 人）
            </button>
            <button
              v-for="p in members"
              :key="p.id"
              @click="toggleMember(p.id)"
              :class="{ selected: isSelected(p.id) }"
            >
              <Avatar :index="p.avatar" /><span>{{ p.name }}</span
              ><small>{{ p.role }}</small
              ><Check v-if="isSelected(p.id)" class="push" :size="16" />
            </button>
            <button class="mention-done" @click="finishMention">完成</button>
          </div>
        </div>
        <div class="footnote">
          <span>{{ name }} · 使用会员额度</span><span>Enter 发送　Shift + Enter 换行</span>
        </div>
      </div>
    </main>
    <div v-if="right" class="shade shade-right" @click="right = false"></div>
    <aside class="members" v-if="right">
      <header class="bar">
        <strong>群成员</strong><small>{{ members.length }}</small>
        <div class="space"></div>
        <button class="icon" aria-label="关闭成员栏" @click="right = false"><X /></button>
      </header>
      <div class="roster" :class="{ compact: members.length >= 8 }">
        <div class="person" v-for="p in members" :key="p.id" :class="{ picked: isSelected(p.id) }">
          <button
            class="pick"
            @click="toggleMember(p.id)"
            :aria-label="supervised ? '设置' + p.name + '的监督关系' : '点名' + p.name"
            :disabled="supervised && pending"
            :aria-pressed="isSelected(p.id)"
            :title="(supervised ? '设置监督关系 · ' : '@') + p.name + ' · ' + modelName(p.model)"
          >
            <Avatar :index="p.avatar" /><span class="col"
              ><b>{{ p.name }}</b
              ><small>{{ identify(p) }}</small>
              <small v-if="p.access === 'auto'" class="auto-badge">自动读写</small>
              <small v-else-if="p.access === 'develop'" class="auto-badge">完整开发</small>
              <small
                v-if="p.agent || p.skills?.length"
                class="cap-list"
                :title="[p.agent, ...p.skills].filter(Boolean).join(' / ')"
                >{{ p.agent || '角色指令'
                }}{{ p.skills.length ? ' + ' + p.skills.length + ' Skill' : '' }}</small
              ></span
            ><Check v-if="isSelected(p.id)" :size="15" class="push" />
          </button>
          <button class="icon" :aria-label="'编辑' + p.name" @click="edit(p)" title="编辑或移除成员">
            <Ellipsis />
          </button>
        </div>
        <button class="invite" @click="edit(null)"><UserPlus :size="16" />添加成员</button>
        <div class="aside-note">
          {{ supervised ? '点击成员，设置他要监督的人和检查方式。' : '点击成员可点名，支持多选。' }}
        </div>
      </div>
      <button class="how review-how" @click="openSupervision()" :disabled="pending || loading">
        <span class="how-top"
          ><ShieldCheck :size="17" />监督关系<ChevronRight class="push" :size="15"
        /></span>
        <span>{{
          rules.length
            ? stats.reviewers + ' 位监督人 · ' + stats.workers + ' 位执行人'
            : '为每位成员指定监督对象'
        }}</span>
      </button>
      <button class="how" @click="openNative">
        <span class="how-top"
          ><Network :size="17" />原生蜂群<ChevronRight class="push" :size="15"
        /></span>
        <span>自选 1–10 位临时专家，也可以直接点名群成员。</span>
      </button>
    </aside>
    <div v-if="notice && !modal" class="toast" role="alert">{{ notice }}</div>
    <dialog
      ref="dialog"
      :class="{ wide: modal === 'library' || modal === 'person', graph: modal === 'supervision' }"
      @cancel="close"
      @click.self="close"
    >
      <div class="modal-box">
        <SupervisionEditor
          v-if="modal === 'supervision'"
          :members="members"
          :rules="rules"
          :revision="settings.revision"
          :needs-review="settings.needs_review"
          :member="reviewMember"
          :disabled="busy || pending || savingRules"
          :limit="limits.limit"
          @save="saveSupervision"
          @close="close"
        />
        <MemberForm
          v-else-if="modal === 'person'"
          @supervise="openSupervision"
          :person="editing"
          :account="account"
          :count="members.length"
          :catalog="catalog"
          :workspace="workspace"
          :owner="user.owner"
          @close="close"
          @save="savePerson"
          @remove="(m) => savePerson(m, true)"
        />
        <Library
          v-else-if="modal === 'library'"
          :catalog="catalog"
          @error="error"
          @refresh="loadCatalog"
          @close="close"
        />
        <Project
          v-else-if="modal === 'workspace'"
          :room="rid"
          :workspace="workspace"
          :members="members"
          @history="changes?.open()"
          @edit="edit"
          @saved="projectSaved"
          @close="close"
          @error="error"
        />
        <UserSettings
          v-else-if="modal === 'user'"
          :user="user"
          @close="close"
          @logout="emit('logout')"
        />
        <template v-else-if="modal">
          <div class="modal-head">
            <h2>
              {{ modal === 'settings' ? '群聊设置' : modal === 'new' ? '新建群聊' : '重命名群聊' }}
            </h2>
            <button class="icon" @click="close" aria-label="关闭"><X /></button>
          </div>
          <form v-if="modal !== 'settings'" @submit.prevent="saveRoom">
            <label v-if="modal === 'new'"
              >岗位场景
              <select v-model="scenarioKey" @change="useTemplate">
                <option value="">自定义群聊</option>
                <option v-for="s in scenarios" :value="s.key" :key="s.key">
                  {{ s.name }} · {{ s.roles.length }} 人
                </option>
              </select>
            </label>
            <div v-if="template" class="scenario-roles">
              <span v-for="r in template.roles" :key="r">{{ r }}</span>
            </div>
            <label
              >群聊名称<input
                required
                maxlength="64"
                v-model.trim="roomName"
                placeholder="如 产品设计讨论"
            /></label>
            <label v-if="modal === 'new' && !template" class="check"
              ><input type="checkbox" v-model="seed" />加入架构、后端和测试三位默认成员</label
            >
            <div class="modal-foot">
              <button type="button" class="btn" @click="close">取消</button
              ><button class="btn dark" :disabled="!roomName">
                {{ modal === 'new' ? '创建群聊' : '保存' }}
              </button>
            </div>
          </form>
          <form v-else @submit.prevent="saveLimit">
            <div class="plan">
              <strong>{{ plan }}</strong><button
                class="plain push"
                type="button"
                :disabled="loadingAccount"
                @click="refreshAccount"
              >
                <RefreshCw :size="14" />{{ loadingAccount ? '读取中…' : '刷新用量' }}
              </button>
            </div>
            <p>
              {{ accountError || '复用本机 Codex 登录。聊天记录保存在本机，模型请求会发送至 OpenAI。' }}
            </p>
            <div class="quota" v-for="(q, i) in account?.limits" :key="i">
              <div>
                <span
                  >{{
                    q.windowDurationMins === 10080
                      ? '每周'
                      : q.windowDurationMins
                        ? q.windowDurationMins + ' 分钟'
                        : '当前'
                  }}额度</span
                ><strong>已用 {{ q.usedPercent }}%</strong>
              </div>
              <progress :max="100" :value="q.usedPercent"></progress>
              <small v-if="q.resetsAt"
                >{{ new Date(q.resetsAt * 1000).toLocaleString('zh-CN') }} 重置</small
              >
            </div>
            <p v-if="!account?.limits.length">未获取到额度窗口，请查看 ChatGPT 设置中的用量。</p>
            <label
              >常驻成员并发数（1–10）<input
                type="number"
                v-model.number="editLimits.limit"
                min="1"
                max="10"
                required
            /></label>
            <p>
              超出并发数的常驻成员会排队。原生蜂群单独设置，切换到该模式后可在输入框上方选择 1–10
              人。点名时以实际人数为准。
            </p>
            <div class="pair">
              <label
                >单条回复字数<input
                  type="number"
                  required
                  min="200"
                  max="20000"
                  v-model.number="editLimits.single_limit"
              /></label>
              <label
                >整轮回复字数<input
                  type="number"
                  required
                  min="400"
                  max="100000"
                  v-model.number="editLimits.round_limit"
              /></label>
            </div>
            <p>自动整理时，达到任一字数就生成一份 Word。仅对当前账号之后发送的问题生效。</p>
            <div class="modal-foot">
              <button type="button" class="plain" @click="show('user')">
                <CircleUserRound :size="16" />本地账号
              </button>
              <div class="space"></div>
              <button class="btn dark">保存</button>
            </div>
          </form>
        </template>
        <p class="failed" v-if="notice" role="alert">{{ notice }}</p>
      </div>
    </dialog>
    <Changes v-if="user.owner && rid" :key="rid" ref="changes" :room="rid" />
  </div>
</template>
