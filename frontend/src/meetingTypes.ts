export type Speaker = {
  id: number
  name: string
  role: string
  kind?: 'person' | 'review' | 'background'
}
export type Segment = {
  id: number
  speaker: number
  voice?: number
  start: number
  end: number
  flags: string[]
  text: string
}
export type Header = {
  id: string
  title: string
  created: number
  revision: number
  hint: number
  duration: number
  progress: number
  phase: string
  status: 'processing' | 'queued' | 'paused' | 'failed' | 'ready'
  error: string
  size: number
  ext: string
  confirmed: boolean
}
export type Meeting = Header & { speakers: Speaker[]; segments: Segment[]; notes: Summary[] }
export type TimeSpan = { start: number; end: number }
export type ClipPlan = {
  items: {
    key: string
    revision: number
    segments?: number[]
    ranges?: TimeSpan[]
    whole?: boolean
  }[]
  ms: number
  count: number
  title: string
  overlap: boolean
}
export type ClipJob = { plan: ClipPlan; format: 'wav' | 'm4a'; preview: boolean }
export type ClipState = 'preview' | 'saving' | ''
export type Mode = 'minutes' | 'actions' | 'question'
export type Selection = {
  speakers: number[]
  writers: number[]
  mode: Mode
  question: string
  revision: number
}
export type Summary = {
  id: string
  mode: Mode
  created: number
  question: string
  status: string
  people: string[]
  scope: string[]
  revision: number
}
export type Fact = { text: string; sources: number[] }
export type Action = Fact & { owner: string; due: string }
export type Result = {
  summary: string
  sources: number[]
  points: Fact[]
  decisions: Fact[]
  actions: Action[]
  questions: Fact[]
}
export type Writer = {
  id: number
  name: string
  role: string
  avatar: number
  status: string
  phase: string
  chunks: number
  completed: number
  total: number
  model?: string
  result?: Result
}
export type Note = {
  id: string
  title: string
  mode: Mode
  created: number
  revision: number
  status: string
  speakers: Speaker[]
  evidence: Segment[]
  segment_count: number
  question: string
  writers: Writer[]
}
export type NativeFile = { id: string; name: string; size: number }
export type Card = {
  id: string
  note: string
  title: string
  label: string
  writers: string[]
  count: number
}
export const modes = { minutes: '会议纪要', actions: '行动清单', question: '会议问答' }
export const modeKeys: Mode[] = ['minutes', 'actions', 'question']
export function meetingHost() {
  return (window as any).webkit?.messageHandlers?.meeting as
    { postMessage: (body: Record<string, string | number>) => Promise<any> } | undefined
}
export const localDate = (value: number) =>
  new Date(value).toLocaleString('zh-CN', {
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
export function message(e: unknown) {
  return e instanceof Error ? e.message : String(e)
}
