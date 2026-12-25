import { clock } from './meetings.js'

export const maxAudioMs = 6 * 3600000
export const maxRecordings = 64
export const maxCuts = 24000

export function readTime(value) {
  const fail = () => {
    throw new Error('请输入秒、分:秒或时:分:秒，小数最多 3 位')
  }
  const text = value.trim().replaceAll('：', ':')
  if (!/^\d+(?::\d{1,2}){0,2}(?:\.\d{1,3})?$/.test(text)) fail()
  const [integers, fraction = ''] = text.split('.')
  const parts = integers.split(':').map(Number)
  if (parts.some((v, i) => i && v >= 60)) fail()
  const ms = parts.reduce((s, v) => s * 60 + v, 0) * 1000 + Number(fraction.padEnd(3, '0'))
  if (ms > maxAudioMs) fail()
  return ms
}

export function showTime(ms) {
  const sub = String(ms % 1000)
    .padStart(3, '0')
    .replace(/0+$/, '')
  return clock(ms) + (sub ? '.' + sub : '')
}

/** @param {Set<number>} current @param {{id:number}[]} rows */
export function chooseRows(current, rows) {
  const result = new Set(current)
  const all = rows.every((s) => current.has(s.id))
  for (const { id } of rows) {
    if (all) result.delete(id)
    else result.add(id)
  }
  return result
}

/** @param {import('./meetingTypes').Meeting} record
 * @param {Set<number>} selected
 * @param {{start:number,end:number}[]} ranges */
export function cutPlan(record, selected, ranges) {
  const chosen = record.segments.filter((r) => selected.has(r.id))
  if (chosen.length !== selected.size) throw new Error('录音已更新，请重新选择片段')
  const sorted = [...chosen, ...ranges].sort((a, b) => a.start - b.start)
  let ms = 0,
    through = 0,
    overlap = false
  for (const { start, end } of sorted) {
    if (
      !Number.isInteger(start) ||
      !Number.isInteger(end) ||
      start < 0 ||
      end <= start ||
      end > record.duration
    )
      throw new Error('片段时间超出范围')
    if (start < through) overlap = true
    ms += Math.max(0, end - Math.max(start, through))
    through = Math.max(end, through)
  }
  return {
    count: sorted.length,
    ms,
    overlap,
    title: record.title,
    items: !sorted.length
      ? []
      : [
          {
            key: record.id,
            revision: record.revision,
            segments: chosen.map((r) => r.id),
            ranges: ranges.map(({ start, end }) => ({ start, end })),
          },
        ],
  }
}

/** @param {import('./meetingTypes').Header[]} records @param {string[]} keys */
export function wholePlan(records, keys) {
  if (new Set(keys).size !== keys.length) throw new Error('请勿重复选择录音')
  const byKey = new Map(records.map((r) => [r.id, r]))
  let ms = 0
  const items = keys.map((key) => {
    const row = byKey.get(key)
    if (!row || row.status !== 'ready') throw new Error('录音列表已变化，请重新选择')
    ms += row.duration
    return { key, revision: row.revision, whole: true }
  })
  const title = byKey.get(keys[0])?.title || '会议录音'
  return { items, count: keys.length, ms, title, overlap: false }
}

export function clipName(title, count, format, whole = false) {
  const clean = title
    .replace(/[\\/:*?"<>|\u0000-\u001f]/g, '_')
    .trim()
    .replace(/^\.+/, '')
  const stem = Array.from(clean || '会议')
    .slice(0, 52)
    .join('')
  const label = count === 1 ? (whole ? '录音' : '录音片段') : '合并' + count + (whole ? '份录音' : '段')
  return stem + ' · ' + label + '.' + format
}
