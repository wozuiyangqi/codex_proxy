import { test } from 'node:test'
import assert from 'node:assert/strict'
import { oneLine, excerpt } from '../src/presentation.js'

const member = { status: 'done', step: 1, name: '小屿', content: '建议分两批发布。' }
test('批量精简保留总指挥、异常和待审阅操作', () => {
  assert.equal(oneLine(member, true, true), true)
  assert.equal(oneLine(member, true, false), false)
  assert.equal(oneLine(member, false, true), false)
  for (const delta of [
    { step: 3 },
    { name: '总指挥' },
    { status: 'running' },
    { status: 'failed' },
    { detail: '仍需确认' },
    { steps: [{ status: 'done', action: 'id' }] },
    { steps: [{ status: 'skipped' }] },
  ])
    assert.equal(oneLine({ ...member, ...delta }, true, true), false)
})
test('精简时保留原文字段，并将已提取的问题仅显示在下载卡片', () => {
  const q = { name: '小屿', text: '先上线哪个版本？' }
  const m = { ...member, content: '**先发 beta_v2**\n\n想问你：先上线哪个版本？' }
  assert.deepEqual(excerpt(m, [q]), { text: '先发 beta_v2', followup: true })
  assert.equal(excerpt(m, []).followup, false)
  assert.ok(m.content.endsWith(q.text))
  const m2 = { ...member, content: '笑'.repeat(159) + '🍑新' }
  assert.ok(excerpt(m2).text.endsWith('🍑…'))
})

test('有自动写入或冲突的消息保留修改入口', () => {
  assert.equal(oneLine({ ...member, steps: [{ status: 'done', change: 'one' }] }, true, true), false)
})

test('只有原项目仍绑定、已生效的修改允许回滚，提示明确区分删除和恢复', async () => {
  const { undoHint } = await import('../src/presentation.js')
  const row = { status: 'applied', bound: true, kind: 'modify' }
  assert.match(undoHint(row), /恢复.*文件/)
  assert.match(undoHint({ ...row, kind: 'create' }), /移除.*文件/)
  assert.match(undoHint({ ...row, kind: 'mkdir' }), /空目录/)
  for (const status of ['conflict', 'reverted', 'interrupted', 'failed', 'rolling_back', 'writing'])
    assert.equal(undoHint({ ...row, status }), '')
  assert.equal(undoHint({ ...row, bound: false }), '')
})

test('局部修改可恢复原文件，差异中的大量连续行按块渲染', async () => {
  const { undoHint, diffBlocks } = await import('../src/presentation.js')
  const row = { status: 'applied', bound: true, kind: 'patch' }
  assert.match(undoHint(row), /恢复.*文件/)
  assert.equal(undoHint({ ...row, bound: false }), '')
  assert.equal(undoHint({ ...row, status: 'reverted' }), '')
  const many = '-旧行\n'.repeat(20000) + '-尾行'
  const preview = '@@ -3 +3 @@\n' + many + '\n+新行\n+下一行'
  const blocks = diffBlocks(preview)
  assert.deepEqual(
    blocks.map((b) => b.style),
    ['range', 'minus', 'plus'],
  )
  assert.equal(blocks.map((b) => b.text).join('\n'), preview)
})

test('把排队、等待连接、Codex 重试、工具运行和监督检查分开展示', async () => {
  const { liveLabel } = await import('../src/presentation.js')
  const waiting = { status: 'running', content: '', detail: '', steps: [] }
  assert.match(liveLabel({ ...waiting, status: 'queued' }, 60), /排队/)
  assert.match(liveLabel(waiting, 1), /等待 Codex/)
  assert.match(liveLabel(waiting, 30), /网络/)
  assert.match(liveLabel({ ...waiting, detail: 'Codex 请求超时，正在重试（第 2 次）' }, 60), /重试/)
  assert.match(
    liveLabel({ ...waiting, steps: [{ title: '创建目录', status: 'running' }] }, 60),
    /创建目录/,
  )
  assert.match(liveLabel({ ...waiting, step: 7, detail: '正在核对公开进度' }, 20), /核对公开进度/)
  assert.match(
    liveLabel({ ...waiting, step: 5, steps: [{ title: '汇报进度', status: 'running' }] }, 20),
    /监督人/,
  )
  for (const step of [4, 5, 6, 7]) assert.equal(oneLine({ ...member, step }, true, true), false)
})
