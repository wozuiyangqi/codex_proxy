// Keep completed answers short without hiding anything that still needs attention.
export function oneLine(m, compact, many) {
  return !!(
    compact &&
    many &&
    m.step > 0 &&
    m.step < 3 &&
    m.name !== '总指挥' &&
    m.status === 'done' &&
    m.content &&
    !m.detail &&
    !m.steps?.some(
      (step) => step.action || step.change || step.shot || step.preview || step.status !== 'done',
    )
  )
}

// Offer copies of closed, explicitly labelled code fences only. Chat text cannot start a tool.
export function sqlBlocks(message, md) {
  if (
    !message.step ||
    message.status !== 'done' ||
    !/(?:~{3,}|\x60{3,})\s*(?:my)?sql\b/i.test(message.content)
  )
    return []
  const lines = message.content.split(/\r?\n/)
  return md
    .parse(message.content, {})
    .filter((t) => {
      if (t.type !== 'fence' || !/^(?:my)?sql(?:\s|$)/i.test(t.info.trim()) || !t.content.trim())
        return false
      const close = lines[t.map[1] - 1]?.trim()
      return close && close.length >= t.markup.length && close === t.markup[0].repeat(close.length)
    })
    .map((t) => t.content)
}

export function liveAction(steps) {
  const active = steps?.filter((s) => s.status === 'running') || []
  return active.find((s) => s.command_request || s.browser_request || s.awaiting_screen) || active[0]
}

export function undoHint(change) {
  if (!change.bound || change.status !== 'applied') return ''
  if (change.kind === 'mkdir') return '只移除由这次操作创建的空目录。已有其他内容时会停止。'
  if (change.kind === 'create') return '移除本次新建的文件，清理本次创建且仍为空的父目录。'
  if (change.kind === 'modify' || change.kind === 'patch')
    return '恢复备份中的原文件内容和读写、执行权限。'
  return ''
}

// Render consecutive additions or removals as a single node, even for thousands of lines.
export function diffBlocks(preview) {
  const blocks = []
  for (const line of preview.split('\n')) {
    const style = line.startsWith('@@')
      ? 'range'
      : line.startsWith('+')
        ? 'plus'
        : line.startsWith('-')
          ? 'minus'
          : ''
    const last = blocks.at(-1)
    if (last?.style === style) last.text += '\n' + line
    else blocks.push({ style, text: line })
  }
  return blocks
}

export function excerpt(message, questions) {
  const lines = message.content.trim().split(/\r?\n/)
  const last = lines.at(-1)
  const followup =
    lines.length > 1 && questions?.some((q) => q.name === message.name && last.includes(q.text))
  if (followup) lines.pop()
  const text = lines
    .join('\n')
    .replace(/^#+\s*/gm, '')
    .replace(/[*\x60]/g, '')
    .trim()
  const first = text.split('\n').find((x) => x.trim().length >= 18) || text || last
  const characters = Array.from(first.trim())
  return {
    text: characters.slice(0, 160).join('') + (characters.length > 160 ? '…' : ''),
    followup: !!followup,
  }
}

export function liveLabel(message, elapsed) {
  if (message.status === 'queued') return '排队中'
  if (message.model === 'Maven' && message.detail) return message.detail
  if (
    message.step === 7 ||
    message.detail?.includes('正在重试') ||
    message.detail?.startsWith('等待监督人') ||
    /^等待 \d+ 人核对/.test(message.detail || '')
  )
    return message.detail || '正在核对'
  const action = liveAction(message.steps)
  if (action?.awaiting_screen) return '等待你确认窗口操作'
  if (action?.command_request && action.operation === 'ssh') return '等待你审批 SSH 命令'
  if (action?.command_request)
    return action.operation === 'shell' ? '等待你批准受限命令' : '等待你审批数据库操作'
  if (action?.browser_request)
    return action.handoff === 'active' ? '等待你交还浏览器' : '等待你确认浏览器操作'
  if (action?.title === '汇报进度') return '等待监督人核对进度'
  if (action) return '正在处理 · ' + action.title
  if (message.detail) return message.detail
  if (message.content) return '正在回复'
  if (message.steps?.length || message.chunks) return '等待 Codex 继续回复'
  return elapsed >= 20 ? '仍在等待 Codex 首段回复，若长时间无响应请检查网络' : '等待 Codex 首段回复'
}
