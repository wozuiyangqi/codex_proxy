import { isPerson, setSpeaker } from './voiceGroups.js'

export const isRecording = (name) => /\.(m4a|mp3|wav)$/i.test(name)
export function clock(ms) {
  const s = Math.max(0, Math.floor(ms / 1000))
  const pad = (n) => String(n).padStart(2, '0')
  return (
    (s >= 3600 ? pad(Math.floor(s / 3600)) + ':' : '') +
    pad(Math.floor(s / 60) % 60) +
    ':' +
    pad(s % 60)
  )
}

export function sample(segments, id) {
  const quality = (s) =>
    (s.text.trim() ? 1e6 : 0) + (!s.flags.length ? 1e5 : 0) + Math.min(10000, s.end - s.start)
  return segments
    .filter((s) => s.speaker === id)
    .reduce((best, s) => (!best || quality(s) > quality(best) ? s : best), null)
}
export function merge(draft, from, to) {
  if (from === to || ![from, to].every((id) => draft.speakers.some((s) => s.id === id)))
    throw new Error('请选择另一位讲话人')
  const target = draft.speakers.find((s) => s.id === to)
  for (const row of draft.segments) if (row.speaker === from) setSpeaker(row, target)
  draft.speakers = draft.speakers.filter((s) => s.id !== from)
}
export function annotation(record, draft, confirmed) {
  const used = new Set(draft.segments.map((s) => s.speaker))
  const speakers = draft.speakers.filter((s) => used.has(s.id))
  if (confirmed && !speakers.some(isPerson)) throw new Error('请至少确认一位讲话人，再进入整理范围')
  if (!draft.title.trim() || speakers.some((s) => !s.name.trim()))
    throw new Error('请填写会议名称和讲话人姓名，可保留编号')
  if (confirmed && new Set(speakers.map((s) => s.name.trim().toLowerCase())).size !== speakers.length)
    throw new Error('有重名的讲话人。请合并分组或使用不同的名字。')
  const edits = draft.segments
    .filter((s, i) => s.text !== record.segments[i].text || s.speaker !== record.segments[i].speaker)
    .map(({ id, speaker, text }) => ({ id, speaker, text }))
  return { revision: record.revision, title: draft.title.trim(), speakers, edits, confirmed }
}
export function taskDraft(title, tasks, evidence) {
  const items = tasks.map((item, i) => {
    const row = evidence.find((s) => s.id === item.sources[0])
    const details = [
      item.owner && '负责人 ' + item.owner,
      item.due && '期限 ' + item.due,
      row && '录音 ' + clock(row.start),
    ].filter(Boolean)
    return String(i + 1) + '. ' + item.text + (details.length ? '（' + details.join(' · ') + '）' : '')
  })
  return (
    '请跟进《' +
    title +
    '》中的以下待办，先核对目标和必要的权限。\n' +
    items.join('\n')
  ).replaceAll('@', '＠')
}
export function pageOf(rows, id, limit) {
  return Math.max(0, Math.floor(rows.findIndex((s) => s.id === id) / limit))
}

export function recordingChoice(files) {
  const audio = Array.from(files).find((f) => isRecording(f.name) && !f.webkitRelativePath && f.size)
  if (audio && files.length > 1) throw new Error('一次请只导入一段录音，其他附件可另行发送。')
  return audio
}
