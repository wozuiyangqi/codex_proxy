export type Room = {
  id: number
  scenario: string
  name: string
  updated: number
  size: number
  preview: string | null
  busy: boolean
}
export type Output = 'auto' | 'inline' | 'word'
export type Stage = 'progress' | 'write' | 'test' | 'final'
export type Policy = 'block' | 'notify' | 'confirm'
export type Rule = {
  supervisor: number
  executor: number
  stages: Stage[]
  policy: Policy
  code: boolean
  focus: string
}
export type Supervision = { revision: number; rules: Rule[]; needs_review: boolean }
export type Dependency = { before: number; after: number }
export type Flow = { rules: Rule[]; dependencies: Dependency[] }
export type Chain = {
  mode: Mode
  selecting?: boolean
  why?: string
  primary?: number
  people: { id: number | null; name: string; role: string; avatar: number }[]
  workers: (number | null)[]
  rules: Pick<Rule, 'supervisor' | 'executor' | 'policy' | 'stages'>[]
  dependencies: Dependency[]
  limit: number
}
export type ExportKind = 'pptx' | 'xlsx'
export type ExportInfo = {
  status: 'waiting' | 'preparing' | 'ready' | 'error' | 'stopped'
  size?: number
  count?: number
  title?: string
  detail?: string
  outline?: string[]
}
export type BrowserGrant = {
  mode: 'none' | 'read' | 'confirm' | 'auto'
  window: boolean
  sites: string[]
  actions: ('click' | 'fill' | 'submit')[]
}
export type Question = { member: number | null; name: string; text: string }
export type Report = {
  meeting?: import('./meetingTypes').Card
  revision?: number
  chain?: Chain
  exports?: Partial<Record<ExportKind, ExportInfo>>
  output: Output
  predicted: boolean
  status: 'planning' | 'inline' | 'preparing' | 'ready' | 'error'
  chars: number
  replies: number
  questions: Question[]
  partial: boolean
  size: number
  single: number
  total: number
}
export type Attachment = {
  id: string
  path: string
  size: number
  kind: 'image' | 'text' | 'binary'
  note: string
  chars?: number
}
export type Step = {
  awaiting_screen?: boolean
  screen_uncertain?: boolean
  tool?: string
  command_request?: string
  recovered?: boolean
  operation?: 'shell' | 'metadata' | 'ddl' | 'maven' | 'conda' | 'ssh'
  impact?: string
  preview?: string
  scope?: string
  source_path?: string
  approved?: boolean
  dispatched?: boolean
  site?: string
  shot?: string
  browser_request?: string
  expires?: number
  handoff?: 'pending' | 'active'
  time: number
  kind: 'agent' | 'skill' | 'tool' | 'supervision'
  executor?: string
  target?: number
  policy?: Policy
  code?: boolean
  source?: number
  number?: number
  decision?: 'pass' | 'correct' | 'pause'
  title: string
  detail: string
  duration?: number
  status: 'running' | 'done' | 'skipped' | 'failed'
  action?: string
  change?: string
  automatic?: boolean
  blocked?: boolean
  call?: string
  receipt?: string
  revision?: string
}
export type Profile = {
  name: string
  description: string
  revision: string
  shared: boolean
  model: string
  effort: string
  instructions?: string
  source?: string
}
export type Catalog = {
  agents: Profile[]
  skills: Profile[]
  editable: boolean
  warnings: string[]
}
export type RestrictedMode = 'none' | 'read' | 'confirm'
export type ScreenMode = 'read' | 'confirm' | 'auto'
export type ScreenGrant = ScreenMode | 'none'
export type WindowShare = {
  available: true
  id: string
  app: string
  member: number
  mode: ScreenMode
  seconds: number
  expires: number | null
  started: boolean
  reads: number
  actions: number
  pending: null | {
    token: string
    expires: number
    message: number
    kind: 'click' | 'fill' | 'scroll'
    label: string
    value: string
    rect: number[]
  }
}
export type DatabaseTarget = { host?: string; name: string; user: string; port: number }
export type DevelopmentGrants = {
  maven: {
    mode: 'none' | 'verify' | 'auto'
    executable: string
    java_home: string
    repository: string
    retries: number
  }
  conda: { mode: 'none' | 'read' | 'run'; environment: string; executable: string }
  ssh: { mode: RestrictedMode; host: string; port: number; user: string }
}
export type DatabaseState =
  { connected: false } | (DatabaseTarget & { connected: true; version: string })
export type DatabaseGrant = DatabaseTarget & { mode: RestrictedMode }
export type Member = Partial<DevelopmentGrants> & {
  screen?: ScreenGrant
  browser?: BrowserGrant
  shell?: RestrictedMode
  database?: DatabaseGrant
  room?: number
  agent: string
  skills: string[]
  access: 'none' | 'read' | 'propose' | 'auto' | 'develop'
  tests: boolean
  id: number
  name: string
  role: string
  prompt: string
  avatar: number
  model: string
  effort: string
}
export type Message = {
  steps?: Step[]
  attachments?: Attachment[]
  report?: Report
  id: number
  room: number
  batch: string
  step: number
  member: number | null
  name: string
  role: string
  avatar: number
  content: string
  status: 'queued' | 'running' | 'done' | 'stopped' | 'failed' | 'skipped' | 'interrupted'
  detail: string
  created: number
  model: string
  thread_id: string | null
  turn_id: string | null
  chunks: number
}
export type Account = {
  plan: string
  models: { id: string; label: string; default: boolean; efforts: string[] }[]
  limits: { usedPercent: number; windowDurationMins: number; resetsAt: number }[]
}
export type Mode =
  'auto' | 'parallel' | 'review' | 'debate' | 'native' | 'supervise' | 'workflow' | 'maven'
export type User = { id: number; username: string; owner: boolean }
export type Scenario = {
  key: string
  name: string
  role: string
  roles: string[]
  examples: { text: string; ask: string }[]
}
let identity = 0
export function setIdentity(id: number) {
  identity = id
}
async function request(
  path: string,
  method = 'GET',
  body?: unknown,
  binary = false,
  signal?: AbortSignal,
) {
  const viewer = identity
  const res = await fetch('/api' + path, {
    method,
    signal,
    headers: {
      'X-Swarm-Local': '1',
      ...(body instanceof FormData || body instanceof Blob
        ? {}
        : { 'Content-Type': 'application/json' }),
      ...(viewer ? { 'X-Swarm-User': String(viewer) } : {}),
    },
    body:
      body instanceof FormData || body instanceof Blob ? body : body ? JSON.stringify(body) : undefined,
  })
  if (viewer !== identity) throw new Error('登录用户已变更')
  if (!res.ok) {
    if (res.status === 401 && viewer) window.dispatchEvent(new Event('swarm-logout'))
    const detail = (await res.json().catch(() => ({}))).detail
    throw new Error(
      typeof detail === 'string'
        ? detail
        : res.status === 422
          ? '请检查输入长度、昵称和选项'
          : '连接异常，请检查本机服务',
    )
  }
  const result = await (binary ? res.blob() : res.json())
  if (viewer !== identity) throw new Error('登录用户已变更')
  return result
}
export const api = (path: string, method = 'GET', body?: unknown, signal?: AbortSignal) =>
  request(path, method, body, false, signal)
export const blob = (path: string): Promise<Blob> => request(path, 'GET', undefined, true)
export const postBlob = (path: string, body: unknown, signal?: AbortSignal): Promise<Blob> =>
  request(path, 'POST', body, true, signal)
export async function download(path: string, filename: string) {
  const data = await blob(path)
  saveBlob(data, filename)
}
export function saveBlob(data: Blob, filename: string) {
  const url = URL.createObjectURL(data)
  const link = document.createElement('a')
  link.download = filename.replace(/[\\/:*?"<>|]/g, '_')
  link.href = url
  document.body.appendChild(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(url), 60000)
}
export function bytes(length: number) {
  return length >= 1048576
    ? (length / 1048576).toFixed(1) + ' MB'
    : length >= 1024
      ? (length / 1024).toFixed(1) + ' KB'
      : length + ' B'
}
export function nativeHost() {
  return (window as any).webkit?.messageHandlers?.swarm
}
