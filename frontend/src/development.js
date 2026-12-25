// Clone nested settings so cancelling the form leaves the current member untouched.
/** @returns {import('./types').DevelopmentGrants} */
export function developmentGrants(person) {
  return {
    maven: {
      mode: 'none',
      retries: 3,
      executable: '',
      java_home: '',
      repository: '',
      ...person?.maven,
    },
    conda: { mode: 'none', environment: 'base', executable: '', ...person?.conda },
    ssh: { mode: 'none', host: '', user: '', port: 22, ...person?.ssh },
  }
}

export function sameDatabase(a, b) {
  return (
    (a.host || '127.0.0.1') === (b.host || '127.0.0.1') &&
    a.port === b.port &&
    a.name === b.name &&
    a.user === b.user
  )
}

export function mavenIssue(workspace, selected, share) {
  if (!workspace) return '请先绑定含根 pom.xml 的项目目录'
  if (share) return '请先结束窗口共享'
  if (selected.length !== 1) return '请点名一位执行成员'
  const [person] = selected
  if (!['auto', 'develop'].includes(person.access)) return '请为该成员开启项目自动读写'
  if (person.maven?.mode !== 'auto') return '请在成员设置里开启 Maven 无人值守'
  return ''
}
