<script setup lang="ts">
import { ref } from 'vue'
import { Database, X, ShieldCheck, ChevronRight, Unplug, LoaderCircle } from 'lucide-vue-next'
import { api, type Member, type DatabaseState } from './types'
import { sameDatabase } from './development.js'

const props = defineProps<{
  room: number
  state: DatabaseState
  members: Member[]
  busy: boolean
}>()
const emit = defineEmits<{
  saved: [state: DatabaseState, room: number]
  close: []
  edit: [member: Member]
}>()
const changing = ref(!props.state.connected)
const host = ref((props.state.connected && props.state.host) || '127.0.0.1')
const name = ref(props.state.connected ? props.state.name : '')
const user = ref(props.state.connected ? props.state.user : '')
const port = ref(props.state.connected ? props.state.port : 3306)
const password = ref('')
const working = ref(false),
  issue = ref('')
function permission(m: Member) {
  const g = m.database
  if (!g || g.mode === 'none') return '未授权'
  const link = props.state
  if (!link.connected || !sameDatabase(g, link)) return '其他目标 · 暂停'
  return g.mode === 'confirm' ? '变更需审批' : '只读'
}
function changeTarget() {
  changing.value = true
  issue.value = ''
}
async function save(connect: boolean) {
  if (working.value || (connect && props.busy)) return
  const room = props.room
  working.value = true
  issue.value = ''
  try {
    const updated = await api(
      '/rooms/' + room + '/database',
      connect ? 'PUT' : 'DELETE',
      connect
        ? {
            name: name.value,
            host: host.value,
            port: port.value,
            user: user.value,
            password: password.value,
          }
        : undefined,
    )
    emit('saved', updated, room)
  } catch (e) {
    issue.value = (e as Error).message
  } finally {
    password.value = ''
    working.value = false
  }
}
</script>
<template>
  <div class="modal-head">
    <h2>本群数据库</h2>
    <span class="space"></span>
    <button class="icon" @click="emit('close')" aria-label="关闭" :disabled="working"><X /></button>
  </div>
  <div class="connection" v-if="state.connected">
    <Database :size="18" />
    <div>
      <b>{{ state.user }}@{{ state.host || '127.0.0.1' }}:{{ state.port }}/{{ state.name }}</b>
      <small>已连接 · MySQL {{ state.version }}</small>
    </div>
  </div>
  <form v-if="changing" @submit.prevent="save(true)" autocomplete="off">
    <p>每次连接一个 MySQL 业务库。远程连接要求 TLS 和可信证书，请优先使用测试库的专用账号。</p>
    <div class="pair">
      <label
        >MySQL 主机<input
          v-model.trim="host"
          required
          maxlength="253"
          placeholder="主机名或 IP 地址"
          spellcheck="false"
          autocapitalize="off"
      /></label>
    </div>
    <label
      >数据库名<input
        v-model.trim="name"
        placeholder="例如 orders_dev"
        maxlength="64"
        required
        spellcheck="false"
        autocapitalize="off"
    /></label>
    <div class="pair">
      <label
        >MySQL 用户名<input
          v-model.trim="user"
          placeholder="业务库账号"
          maxlength="32"
          required
          spellcheck="false"
          autocapitalize="off"
          autocomplete="off"
      /></label>
      <label
        >密码<input
          type="password"
          v-model="password"
          maxlength="1024"
          autocomplete="off"
          placeholder="仅本次登录使用"
      /></label>
    </div>
    <p class="guard">
      <ShieldCheck
        :size="16"
      />连接密码仅在本次登录的应用内存里使用，不写入聊天记录，不发给模型。连接后请到成员设置里逐个授权。
    </p>
    <p v-if="busy" class="failed">请等本群任务结束后再连接。</p>
    <p v-if="issue" class="failed" role="alert">{{ issue }}</p>
    <div class="modal-foot">
      <button type="button" class="btn" @click="emit('close')" :disabled="working">取消</button>
      <button type="submit" class="btn dark" :disabled="working || busy">
        <LoaderCircle v-if="working" :size="15" />{{ working ? '正在验证…' : '验证并连接' }}
      </button>
    </div>
  </form>
  <template v-else-if="state.connected">
    <p>
      选择成员设置数据库权限。读操作仅返回结构、索引和行数，这些信息会交给
      Codex。建表、加列、建索引须逐条审批。
    </p>
    <div v-if="members.length" class="people">
      <button v-for="m in members" :key="m.id" :disabled="working" @click="emit('edit', m)">
        <strong>{{ m.name }}</strong><small>{{ m.role }}</small
        ><span class="space"></span> <span>{{ permission(m) }}</span><ChevronRight :size="14" />
      </button>
    </div>
    <p>
      断开后新请求和未提交的审批会失效。已经提交的操作请核对结果。重新连接相同目标后，原成员授权将恢复。
    </p>
    <p v-if="issue" class="failed" role="alert">{{ issue }}</p>
    <div class="modal-foot">
      <button class="plain warn" @click="save(false)" :disabled="working">
        <Unplug :size="15" />断开连接
      </button>
      <span class="space"></span>
      <button class="btn" :disabled="working || busy" @click="changeTarget">更换目标</button>
      <button class="btn dark" @click="emit('close')" :disabled="working">完成</button>
    </div>
  </template>
</template>
<style scoped>
.connection,
.guard {
  display: flex;
  gap: 9px;
  align-items: flex-start;
  background: #f3f7f5;
  color: #32654c;
  border-radius: 10px;
  padding: 12px;
  margin-top: 14px;
  font-size: 13px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}
.connection svg,
.guard svg {
  flex: none;
  margin-top: 2px;
}
.connection small {
  display: block;
  color: #54715e;
  margin-top: 2px;
}
p.guard {
  font-size: 12px;
  margin-top: 16px;
  background: #fcf4f8;
  color: #784461;
}
.people {
  overflow: auto;
  max-height: min(240px, 30vh);
  border: 1px solid var(--line);
  border-radius: 10px;
}
.people button {
  width: 100%;
  gap: 10px;
  justify-content: flex-start;
  text-align: left;
  padding: 10px 12px;
  font-size: 13px;
  overflow-wrap: anywhere;
}
.people button:hover {
  background: var(--mist);
}
.people span:not(.space) {
  white-space: nowrap;
  color: #784461;
  font-size: 12px;
}
</style>
