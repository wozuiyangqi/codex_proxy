// The recording's original acoustic labels stay separate from editable speaker IDs.
export const KEEP = -2
export const BACKGROUND = -1
export const REVIEW = 0
export const isPerson = (p) => !p.kind || p.kind === 'person'
const voice = (s) => s.voice ?? s.speaker
const CHECK = '核对讲话人'

export function setSpeaker(row, person) {
  row.voice ??= row.speaker
  if (row.speaker === person.id) return
  row.speaker = person.id
  row.flags = row.flags.filter((f) => f !== CHECK)
  if (person.kind === 'review') row.flags.push(CHECK)
}

export function groupVoices(record) {
  const speakers = new Map(record.speakers.map((s) => [s.id, s]))
  const groups = new Map()
  // Prefer a complete solo turn for the preview. Actual reference samples
  // are built on the server, after removing overlap down to the millisecond.
  const quality = (s) =>
    (s.flags.includes('重叠') ? 0 : 100000) +
    (s.text.trim() ? 30000 : 0) +
    Math.min(12000, s.end - s.start)
  for (const row of record.segments) {
    const id = voice(row)
    if (!groups.has(id)) {
      groups.set(id, {
        id,
        person: speakers.get(row.speaker),
        mixed: false,
        ms: 0,
        count: 0,
        clip: row,
      })
    }
    const g = groups.get(id)
    if (g.person.id !== row.speaker) g.mixed = true
    g.ms += row.end - row.start
    g.count++
    if (quality(row) > quality(g.clip)) g.clip = row
  }
  return [...groups.values()]
}

export const canSample = (g) => !g.mixed && g.person.kind !== 'background' && g.ms >= 800

export function newSpeaker(speakers, kind = 'person') {
  const ids = new Set(speakers.map((s) => s.id))
  const names = new Set(speakers.map((s) => s.name.trim()))
  let id = 1
  while (ids.has(id) || names.has('讲话人 ' + id)) id++
  if (kind === 'person') return { id, name: '讲话人 ' + id, role: '' }
  const label = kind === 'background' ? '背景声音' : '待确认'
  return { id, kind, name: names.has(label) ? label + ' ' + id : label, role: '' }
}

export function calibrationPlan(record, refs, mapping) {
  const groups = groupVoices(record)
  const byId = new Map(groups.map((g) => [g.id, g]))
  const selected = new Set(refs)
  if (
    !refs.length ||
    selected.size !== refs.length ||
    refs.some((id) => !byId.has(id) || !canSample(byId.get(id)) || mapping?.[id] !== id)
  )
    throw new Error('请为每位讲话人选一个清晰且独立的样本')
  const used = new Set()
  const speakers = record.speakers.slice()
  const targets = refs.map((id) => {
    let person = byId.get(id).person
    if (!isPerson(person) || used.has(person.id)) {
      person = newSpeaker(speakers)
      speakers.push(person)
    }
    used.add(person.id)
    return { id, person }
  })
  /** @type {Record<number,number>} */
  const choices = {}
  for (const group of groups) {
    const id = group.id
    const matched = mapping[id]
    if (matched !== REVIEW && !selected.has(matched)) throw new Error('匹配结果已失效，请重新选择样本')
    const p = group.person
    const protectedName = isPerson(p) && (p.role?.trim() || p.name.trim() !== '讲话人 ' + p.id)
    const preserve =
      group.mixed ||
      p.kind === 'background' ||
      (protectedName && !targets.some((t) => t.id === matched && t.person.id === p.id))
    choices[id] = !selected.has(id) && preserve ? KEEP : matched
  }
  return { choices, targets }
}

// Build a new draft only. No audio, transcript or server-side state changes.
export function applyCalibration(record, plan) {
  const targets = new Map(plan.targets.map((t) => [t.id, t.person]))
  const people = record.speakers.slice()
  for (const p of targets.values()) if (!people.some((s) => s.id === p.id)) people.push(p)
  function special(kind) {
    const found = people.find((p) => p.kind === kind)
    if (found) return found
    const p = newSpeaker(people, kind)
    people.push(p)
    return p
  }
  const segments = record.segments.map((s) => {
    const id = voice(s)
    const target = plan.choices[id]
    if (targets.has(id) && id !== target) throw new Error('请重新选择声音样本')
    const row = { ...s, voice: id }
    if (target === KEEP) return row
    const person =
      target === BACKGROUND
        ? special('background')
        : target === REVIEW
          ? special('review')
          : targets.get(target)
    if (!person) throw new Error('匹配结果已失效，请重新选择样本')
    setSpeaker(row, person)
    return row
  })
  const used = new Set(segments.map((s) => s.speaker))
  const speakers = people.filter((p) => used.has(p.id)).map((p) => ({ ...p }))
  if (speakers.length > 64) throw new Error('超过 64 个分组，请先合并部分分组')
  return { ...record, segments, speakers }
}
