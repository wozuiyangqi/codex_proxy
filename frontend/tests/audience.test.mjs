import { test } from 'node:test'
import assert from 'node:assert/strict'
import { resolveAudience, stripMentions } from '../src/audience.js'
const members = [
  { id: 7, name: '阿拓' },
  { id: 4, name: '小栈' },
  { id: 5, name: '阿梨' },
]
const choose = (text, chosen = [], stale = false) => resolveAudience(members, chosen, text, stale)
test('收件人与输入一致，重复点名只算一次', () => {
  assert.deepEqual(choose('@阿拓 @小栈，检查一下', [7]).ids, [7, 4])
  assert.deepEqual(choose('提问 @小栈、@阿梨').ids, [4, 5])
  assert.deepEqual(choose('hi@example.com').ids, [7, 4, 5])
  assert.deepEqual(choose('@全员 你好').ids, [7, 4, 5])
})
test('移除、拼错和冲突时不自动群发', () => {
  for (const r of [
    choose('@测试 hello'),
    choose('草稿', [1]),
    choose('草稿', [], true),
    choose('@所有人', [7]),
    choose('@'),
  ]) {
    assert.deepEqual(r.ids, [])
    assert.ok(r.problem)
  }
})
test('点选与直接粘贴昵称可组合', () => {
  assert.equal(stripMentions('@阿拓 @小栈 请核对', '阿拓'), '@小栈 请核对')
  assert.equal(stripMentions('请核对 @', '阿拓'), '请核对 ')
})
test('原生模式区分默认临时专家和显式点名全员', () => {
  const list = Array.from({ length: 10 }, (_, i) => ({ id: i + 1, name: '成员' + (i + 1) }))
  const native = (s, names = []) => resolveAudience(list, names, s, false, true)
  assert.equal(native('如何验收？').all, true)
  const all = native('@全员 如何验收？')
  assert.equal(all.all, false)
  assert.equal(all.namedAll, true)
  assert.deepEqual(
    all.ids,
    list.map((m) => m.id),
  )
  assert.equal(native('@所有人').namedAll, true)
  assert.ok(native('@全员', [1]).problem)
  assert.deepEqual(native('@成员1 @成员10', [1, 2]).ids, [1, 2, 10])
  assert.ok(resolveAudience([], [], '@全员', false, true).problem)
})

const team = [
  { id: 7, name: '阿拓', role: '后端工程师' },
  { id: 4, name: '小栈', role: '产品经理' },
  { id: 5, name: '阿梨', role: '测试工程师' },
]
test('监督关系优先恢复已选顺序，已删除的成员须手动补选', async () => {
  const { supervisionPair } = await import('../src/audience.js')
  assert.deepEqual(supervisionPair(team, null), [4, 7])
  assert.deepEqual(supervisionPair(team, null, [5, 4]), [4, 5])
  assert.deepEqual(supervisionPair(team, '[7,4]'), [7, 4])
  assert.deepEqual(supervisionPair(team, '[7,9]'), [7, 0])
  assert.deepEqual(supervisionPair(team, '[4,4]'), [4, 0])
  assert.deepEqual(supervisionPair(team, 'bad'), [0, 0])
  assert.deepEqual(supervisionPair(members, null), [0, 0])
  assert.deepEqual(
    supervisionPair(team.concat({ id: 8, name: '小六', role: '前端工程师' }), null),
    [4, 0],
  )
})
test('实时监督只发给指定两人，不允许用点名拉入第三人或失效后群发', async () => {
  const { supervisionAudience } = await import('../src/audience.js')
  const who = (text, pair = [4, 7]) => supervisionAudience(team, pair, text)
  assert.deepEqual(who('请检查').ids, [4, 7])
  assert.deepEqual(who('@阿拓 @小栈，检查一下').ids, [4, 7])
  for (const result of [
    who('@全员 继续'),
    who('@阿梨 继续'),
    who('@不存在 继续'),
    who('你好', [4, 4]),
    who('继续', [4, 9]),
    who('继续', [0, 7]),
    who('继续', [4, 7, 5]),
  ]) {
    assert.ok(result.problem)
    assert.deepEqual(result.ids, [])
  }
})
