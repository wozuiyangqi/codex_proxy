import assert from 'node:assert/strict'
import test from 'node:test'
import { isRecording, clock, sample, annotation, merge, taskDraft, pageOf } from '../src/meetings.js'
import { resolveAudience } from '../src/audience.js'

const segments = [
  { id: 1, speaker: 1, start: 250, end: 1620, text: '第一句', flags: [] },
  { id: 2, speaker: 2, start: 1610, end: 9100, text: '第二句', flags: ['重叠'] },
  { id: 3, speaker: 1, start: 13200, end: 18100, text: '第三句', flags: [] },
  { id: 4, speaker: 2, start: 23000, end: 27000, text: '第四句', flags: [] },
]
const recording = {
  revision: 4,
  title: '例会',
  speakers: [
    { id: 1, name: '小李' },
    { id: 2, name: '小王' },
  ],
  segments,
}

test('voice memo extension and multi-hour timestamps', () => {
  assert.ok(isRecording('合作.M4A'))
  assert.ok(isRecording('1.mp3'))
  assert.ok(!isRecording('1.m4a.txt'))
  assert.ok(!isRecording('1.wav/office.xlsx'))
  assert.equal(clock(3745977), '01:02:25')
  assert.equal(clock(57099), '00:57')
  assert.equal(
    pageOf(
      Array.from({ length: 86 }, (_, i) => ({ id: i })),
      82,
      40,
    ),
    2,
  )
})

test('samples prefer long non-overlapping speech, merge reassigns all, edits only send changed fields', () => {
  assert.equal(sample(segments, 1).id, 3)
  assert.equal(sample(segments, 2).id, 4)
  const copy = structuredClone(recording)
  merge(copy, 2, 1)
  assert.deepEqual(copy.speakers, [{ id: 1, name: '小李' }])
  copy.segments[3].text = '修改'
  const saved = annotation(recording, copy, true)
  assert.equal(saved.revision, 4)
  assert.equal(saved.confirmed, true)
  assert.deepEqual(saved.edits, [
    { id: 2, speaker: 1, text: '第二句' },
    { id: 4, speaker: 1, text: '修改' },
  ])
  assert.deepEqual(
    recording.segments.map((s) => s.speaker),
    [1, 2, 1, 2],
  )
  assert.throws(() => merge(copy, 1, 88))
  assert.throws(() => merge(copy, 1, 1))
})

test('a transcript cannot inject chat recipients into a draft', () => {
  const text = taskDraft(
    '研发 @全员',
    [{ text: '@王工 评估方案', owner: '小李', due: '周四', sources: [2] }],
    segments,
  )
  assert.ok(text.includes('周四') && text.includes('00:01') && text.includes('小李'))
  assert.equal(text.includes('@'), false)
  assert.deepEqual(
    resolveAudience(
      [
        { name: '王工', id: 1 },
        { name: '小李', id: 2 },
      ],
      [2],
      text,
    ).ids,
    [2],
  )
})

test('a recording chosen or pasted alone takes the meeting route, folders keep their attachment context', async () => {
  const { recordingChoice } = await import('../src/meetings.js')
  const voice = { name: '周会.m4a', size: 100 }
  assert.equal(recordingChoice([voice]), voice)
  assert.equal(recordingChoice([{ ...voice, webkitRelativePath: 'folder/周会.m4a' }]), undefined)
  assert.equal(recordingChoice([{ name: '讨论.txt' }]), undefined)
  assert.throws(() => recordingChoice([voice, { name: '讨论.txt' }]), /一次/)
})
