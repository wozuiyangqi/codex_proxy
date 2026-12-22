// Treat only standalone mentions as routing instructions (never email addresses).
const mention = /(^|[\s，,、])@([^@\s，。！？、,!?;；：:]*)/gu
export function resolveAudience(members, chosen, text, needsChoice = false, native = false) {
  const ids = new Set(chosen)
  const typed = [...text.matchAll(mention)].map((m) => m[2])
  const problem = (message) => ({ ids: [], problem: message, all: false, namedAll: false })
  if (needsChoice || chosen.some((id) => !members.some((m) => m.id === id)))
    return problem('请重新选择收件人')
  const all = typed.some((n) => n === '所有人' || n === '全员')
  if (all && (ids.size || typed.length > 1)) return problem('请单独使用 @全员')
  if (native && all && members.length === 0) return problem('本群暂无成员')
  for (const n of typed) {
    if (all) break
    const member = members.find((m) => m.name === n)
    if (!member) return problem(n ? '未找到成员，请在昵称后留空格' : '请选择成员')
    ids.add(member.id)
  }
  return {
    ids: ids.size ? [...ids] : members.map((m) => m.id),
    all: !ids.size && !(native && all),
    problem: '',
    namedAll: native && all,
  }
}
// An empty audience requests selection only in modes that have a dispatcher.
export function recipientIds(mode, audience) {
  return (mode === 'native' || mode === 'auto') && audience.all ? [] : audience.ids
}
export function stripMentions(text, name) {
  return text
    .replace(mention, (full, space, n) =>
      !name || n === name || !n || n === '全员' || n === '所有人' ? space : full,
    )
    .trimStart()
}

// Persist only IDs. Never silently reassign the executor when a member disappears.
export function supervisionPair(members, saved, selection = []) {
  if (saved !== null) {
    try {
      const ids = JSON.parse(saved)
      if (Array.isArray(ids) && ids.length === 2)
        return ids.map((id, i) =>
          members.some((m) => m.id === id) && (!i || ids[0] !== id) ? id : 0,
        )
    } catch {
      /* A corrupted preference requires an explicit selection. */
    }
    return [0, 0]
  }
  const people =
    selection.length === 2
      ? selection.map((id) => members.find((m) => m.id === id)).filter(Boolean)
      : members
  const leads = people.filter((m) => /产品经理|产品负责人|产品总监/.test(m.role))
  const workers = people.filter((m) => /研发工程师|开发工程师|后端|前端|开发者|程序员/.test(m.role))
  const lead = leads.length === 1 ? leads[0].id : 0
  const worker = workers.length === 1 ? workers[0].id : 0
  if (people.length === 2) {
    const first = lead || people.find((m) => m.id !== worker).id
    return [first, people.find((m) => m.id !== first).id]
  }
  return [lead, worker === lead ? 0 : worker]
}

export function supervisionAudience(members, pair, text) {
  const problem = (message) => ({ ids: [], problem: message, all: false, namedAll: false })
  if (members.length < 2) return problem('请先在群里添加至少两位成员')
  if (
    pair.length !== 2 ||
    pair[0] === pair[1] ||
    pair.some((id) => !members.some((m) => m.id === id))
  )
    return problem('请分别选择监督人和执行人')
  const parsed = resolveAudience(members, pair, text)
  if (parsed.problem || parsed.ids.length !== 2) return problem('实时监督只支持点名这两位成员')
  return parsed
}
