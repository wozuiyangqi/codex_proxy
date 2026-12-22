import test from 'node:test'
import assert from 'node:assert/strict'
import * as audience from '../src/audience.js'
import * as presentation from '../src/presentation.js'
import { stagesFor } from '../src/flow.js'
import MarkdownIt from 'markdown-it'

const people = ['架构师', '后端', '前端', '产品经理'].map((name, i) => ({ id: i + 1, name }))
test('auto requests no fixed recipients unless the user named a person or everyone', () => {
  const ids = (mode, text, chosen = []) =>
    audience.recipientIds(
      mode,
      audience.resolveAudience(people, chosen, text, false, ['native', 'auto'].includes(mode)),
    )
  assert.deepEqual(ids('auto', '设计数据库'), [])
  assert.deepEqual(ids('auto', '@架构师 @后端 设计数据库'), [1, 2])
  assert.deepEqual(ids('auto', '@全员 一起做'), [1, 2, 3, 4])
  assert.deepEqual(ids('auto', '只需要你', [3]), [3])
  assert.deepEqual(ids('parallel', '一起做'), [1, 2, 3, 4])
  assert.deepEqual(ids('native', '安排两个人'), [])
  assert.deepEqual(ids('native', '@全员 一起做'), [1, 2, 3, 4])
})

test('selection is visible during routing, and a pending SQL action has priority even with concurrent tool calls', () => {
  const route = {
    mode: 'auto',
    people: [],
    rules: [],
    dependencies: [],
    workers: [],
    selecting: true,
  }
  const leader = { id: 10, member: null, name: '总指挥', step: 8, status: 'running' }
  let nodes = stagesFor(route, [leader], true).flatMap((s) => s.nodes)
  assert.equal(nodes.length, 1)
  assert.match(nodes[0].label, /匹配|选人/)
  const planned = {
    ...route,
    people: people.slice(0, 2),
    rules: [{ supervisor: 1, executor: 2 }],
    workers: [2],
    primary: 2,
    selecting: false,
  }
  const pending = {
    id: 11,
    member: 2,
    name: '后端',
    step: 5,
    status: 'running',
    steps: [
      { title: '读取项目', status: 'running' },
      { operation: 'ddl', command_request: 'abc', status: 'running' },
    ],
  }
  nodes = stagesFor(planned, [{ ...leader, status: 'done' }, pending], true).flatMap((s) => s.nodes)
  assert.deepEqual(
    nodes.map((n) => n.name),
    ['总指挥', '架构师', '后端'],
  )
  assert.ok(nodes[2].pending && nodes[2].primary)
  assert.match(nodes[2].label, /数据库|SQL/)
  assert.match(presentation.liveLabel(pending, 0), /数据库|SQL/)
  pending.steps[1].operation = 'shell'
  assert.match(presentation.liveLabel(pending, 0), /命令/)
  assert.equal(
    presentation.oneLine(
      {
        ...pending,
        step: 1,
        status: 'done',
        content: 'ok',
        steps: [{ preview: 'select', status: 'done' }],
      },
      true,
      true,
    ),
    false,
  )
})

test('only complete, labeled SQL responses can be downloaded, and never run from a chat message', () => {
  const text = [
    '~~~sql',
    'CREATE TABLE a(id INT);',
    '~~~',
    '~~~js',
    'DROP TABLE a;',
    '~~~',
    '~~~MySQL',
    'SHOW TABLES;',
    '~~~',
  ].join('\n')
  const answer = { status: 'done', step: 5, content: text }
  const md = new MarkdownIt()
  assert.deepEqual(presentation.sqlBlocks(answer, md), [
    'CREATE TABLE a(id INT);\n',
    'SHOW TABLES;\n',
  ])
  assert.deepEqual(presentation.sqlBlocks({ ...answer, status: 'running' }, md), [])
  assert.deepEqual(presentation.sqlBlocks({ ...answer, step: 0 }, md), [])
  assert.deepEqual(presentation.sqlBlocks({ ...answer, content: '~~~sql\nSELECT 1' }, md), [])
})
