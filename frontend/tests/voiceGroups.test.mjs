import assert from 'node:assert/strict'
import test from 'node:test'
import {
  BACKGROUND,
  KEEP,
  REVIEW,
  applyCalibration,
  calibrationPlan,
  groupVoices,
  isPerson,
  setSpeaker,
} from '../src/voiceGroups.js'
import { annotation, merge } from '../src/meetings.js'

const group = (id, name, kind, role = '') => ({ id, name, role, ...(kind ? { kind } : {}) })
const row = (id, speaker, voice, flags = []) => ({
  id,
  speaker,
  ...(voice ? { voice } : {}),
  start: id * 10000,
  end: id * 10000 + 2000,
  text: '第' + id + '句话',
  flags,
})
const record = {
  revision: 2,
  title: '测试会议',
  speakers: [
    group(1, '小赵', undefined, '产品'),
    group(2, '小何'),
    group(3, '待确认', 'review'),
    group(4, '背景声音', 'background'),
    group(5, '讲话人 5'),
  ],
  segments: [
    row(1, 1, 8),
    row(2, 2, 4),
    row(3, 3, 7, ['短句', '核对讲话人']),
    row(4, 4, 6),
    row(5, 5, 5),
    row(6, 1, 8, ['重叠']),
    row(7, 3, 9, ['核对讲话人']),
  ],
}
const matches = { 8: 8, 4: 4, 7: 8, 6: 8, 5: 4, 9: 0 }
test('local preview keeps the source, chooses a clean sample and protects background', () => {
  const frozen = structuredClone(record)
  const groups = groupVoices(record)
  assert.deepEqual(
    groups.map((g) => g.id),
    [8, 4, 7, 6, 5, 9],
  )
  assert.equal(groups[0].clip.id, 1)
  assert.equal(groups[0].count, 2)
  assert.equal(groups[0].ms, 4000)
  const plan = calibrationPlan(record, [8, 4], matches)
  assert.equal(plan.choices[6], KEEP)
  assert.equal(plan.choices[9], REVIEW)
  const draft = applyCalibration(record, plan)
  assert.deepEqual(draft.speakers.filter(isPerson), record.speakers.slice(0, 2))
  assert.deepEqual(
    draft.segments.map((s) => s.speaker),
    [1, 2, 1, 4, 2, 1, 3],
  )
  assert.deepEqual(draft.segments[2].flags, ['短句'])
  assert.deepEqual(draft.segments[5].flags, ['重叠'])
  assert.deepEqual(
    draft.segments.map((s) => s.voice),
    [8, 4, 7, 6, 5, 8, 9],
  )
  assert.deepEqual(
    annotation(record, draft, true).edits.map((s) => s.id),
    [3, 5],
  )
  assert.deepEqual(record, frozen)
})

test('different reference groups can split one label and keep prior corrections intact', () => {
  const r = structuredClone(record)
  r.segments[1].speaker = 1
  r.segments[5].speaker = 2
  const plan = calibrationPlan(r, [4, 7], { ...matches, 8: 4, 7: 7, 6: 4 })
  assert.equal(plan.choices[8], KEEP)
  assert.equal(plan.choices[6], KEEP)
  plan.choices[5] = BACKGROUND
  const edited = applyCalibration(r, plan)
  assert.equal(edited.segments[0].speaker, 1)
  assert.equal(edited.segments[5].speaker, 2)
  assert.equal(edited.segments[4].speaker, 4)
  assert.notEqual(edited.segments[1].speaker, edited.segments[2].speaker)
  assert.equal(new Set(edited.speakers.map((s) => s.name)).size, edited.speakers.length)
  assert.equal(edited.speakers.find((s) => s.id === edited.segments[1].speaker).role, '产品')
  assert.throws(() => calibrationPlan(r, [4, 8], matches), /样本/)
  assert.throws(() => calibrationPlan(r, [6, 8], matches), /样本/)
})

test('legacy records keep original labels across edits, preview and save', () => {
  const legacy = {
    title: '例会',
    revision: 2,
    speakers: [group(1, '甲'), group(2, '乙'), group(3, '讲话人 3')],
    segments: [row(1, 1), row(2, 2), row(3, 3)],
  }
  const d = structuredClone(legacy)
  merge(d, 3, 1)
  assert.equal(d.segments[2].voice, 3)
  const plan = calibrationPlan(d, [1, 2], { 1: 1, 2: 2, 3: 0 })
  plan.choices[3] = REVIEW
  const draft = applyCalibration(d, plan)
  assert.equal(draft.speakers.at(-1).kind, 'review')
  assert.deepEqual(draft.segments[2].flags, ['核对讲话人'])
  setSpeaker(draft.segments[2], draft.speakers[1])
  assert.deepEqual(draft.segments[2].flags, [])
  assert.equal(draft.segments[2].voice, 3)
  assert.deepEqual(annotation(legacy, draft, true).edits, [{ id: 3, speaker: 2, text: '第3句话' }])
})

test('invalid mappings cannot silently edit a draft or include a nonparticipant in notes', () => {
  for (const bad of [
    { ...matches, 8: 4 },
    { ...matches, 9: 999 },
    { 8: 8, 4: 4 },
  ])
    assert.throws(() => calibrationPlan(record, [8, 4], bad))
  const plan = calibrationPlan(record, [8, 4], matches)
  plan.choices[5] = 99
  assert.throws(() => applyCalibration(record, plan))
  const pending = {
    ...record,
    speakers: record.speakers.slice(2, 4),
    segments: record.segments.slice(2, 4),
  }
  assert.throws(() => annotation(pending, pending, true), /至少/)
  assert.equal(annotation(pending, pending, false).confirmed, false)
})
