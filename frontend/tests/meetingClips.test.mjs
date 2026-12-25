import test from 'node:test'
import assert from 'node:assert/strict'
import { readTime, showTime, cutPlan, chooseRows, wholePlan, clipName } from '../src/meetingClips.js'

const record = {
  id: 'abc',
  title: '周五例会',
  revision: 3,
  duration: 100000,
  status: 'ready',
  segments: [
    { id: 1, start: 100, end: 2200 },
    { id: 2, start: 1800, end: 3300 },
    { id: 3, start: 5100, end: 6400 },
    { id: 4, start: 7600, end: 9000 },
  ],
}

test('精确时刻支持秒、分秒、时分秒和小数，不自动调整越界时间', () => {
  for (const [input, ms] of [
    ['0', 0],
    [' 5.2 ', 5200],
    ['01:03.023', 63023],
    ['95:20', 5720000],
    ['01:02:03.4', 3723400],
    ['1：20.53', 80530],
    ['06:00:00', 21600000],
  ]) {
    assert.equal(readTime(input), ms)
    assert.equal(readTime(showTime(ms)), ms)
  }
  for (const s of ['', '-1', '21e3', '0:60', '1:60:00', '1::00', '1.2234', '::2', '6:00:01', 'NaN']) {
    assert.throws(() => readTime(s))
  }
})

test('筛选时只切换命中项，跨页保留已选，乱序勾选仍按录音顺序', () => {
  const rows = Array.from({ length: 85 }, (_, i) => ({ id: i + 1 }))
  const keep = new Set([81, 2])
  const first = chooseRows(keep, rows.slice(0, 40))
  assert.equal(first.size, 41)
  const rest = chooseRows(first, rows.slice(0, 40))
  assert.deepEqual([...rest], [81])
  assert.deepEqual([...keep], [81, 2])
  const p = cutPlan(record, new Set([3, 1]), [])
  assert.equal(p.count, 2)
  assert.equal(p.ms, 3400)
  assert.deepEqual(p.items, [{ key: 'abc', revision: 3, segments: [1, 3], ranges: [] }])
})

test('手动时间与发言重叠时只计一次，空选区不会导出整段', () => {
  const p = cutPlan(record, new Set([2, 1]), [
    { start: 200, end: 500 },
    { start: 2700, end: 4100 },
  ])
  assert.equal(p.count, 4)
  assert.equal(p.ms, 4000)
  assert.equal(p.overlap, true)
  assert.equal(cutPlan(record, new Set(), []).items.length, 0)
  assert.throws(() => cutPlan(record, new Set([73]), []))
  assert.throws(() => cutPlan(record, new Set(), [{ start: 50, end: 101000 }]))
  assert.throws(() => cutPlan(record, new Set(), [{ start: 30, end: 20 }]))
})

test('整份录音使用勾选顺序，不会遗漏找不到的记录或夹入未选的文件', () => {
  const others = [
    { ...record, id: 'def', revision: 2 },
    { ...record, id: 'ghi' },
  ]
  const p = wholePlan([record, ...others], ['ghi', 'abc'])
  assert.equal(p.ms, 200000)
  assert.deepEqual(p.items, [
    { key: 'ghi', revision: 3, whole: true },
    { key: 'abc', revision: 3, whole: true },
  ])
  assert.throws(() => wholePlan([record], ['abc', 'missing']))
  assert.throws(() => wholePlan([record], ['abc', 'abc']))
  assert.throws(() => wholePlan([{ ...record, status: 'processing' }], ['abc']))
  assert.equal(wholePlan([record], []).items.length, 0)
})

test('下载名称携带片段数量和扩展名，兼容超长中文标题', () => {
  assert.equal(clipName('周会', 1, 'wav'), '周会 · 录音片段.wav')
  const name = clipName('🙂/文字'.repeat(32), 3, 'm4a')
  assert.ok(name.endsWith(' · 合并3段.m4a'))
  assert.ok(!name.includes('/') && Buffer.byteLength(name) < 255)
})
