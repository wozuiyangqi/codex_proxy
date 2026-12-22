<script setup lang="ts">
import { ref } from 'vue'
import { ChevronRight, KeyRound, LogOut, UserPlus, X } from 'lucide-vue-next'
import { api, type User } from './types'
defineProps<{ user: User }>()
const emit = defineEmits<{ close: []; logout: [] }>()
const section = ref('profile'),
  name = ref(''),
  password = ref(''),
  previous = ref('')
const notice = ref(''),
  error = ref(''),
  pending = ref(false)
function open(view: string) {
  section.value = view
  notice.value = ''
  error.value = ''
  password.value = ''
  previous.value = ''
  name.value = ''
}
async function submit(action: string) {
  if (pending.value) return
  pending.value = true
  error.value = ''
  try {
    if (action === 'create') {
      const data = await api('/auth/create', 'POST', {
        username: name.value.trim(),
        password: password.value,
      })
      open('profile')
      notice.value = '已创建用户 ' + data.username + '，可在登录页使用新账号。'
    } else {
      await api(
        '/auth/' + action,
        'POST',
        action === 'password' ? { previous: previous.value, password: password.value } : undefined,
      )
      emit('logout')
    }
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    pending.value = false
  }
}
</script>
<template>
  <div class="modal-head">
    <h2>{{ section === 'create' ? '添加用户' : section === 'password' ? '修改密码' : '本地账号' }}</h2>
    <button class="icon" @click="emit('close')" aria-label="关闭"><X /></button>
  </div>
  <template v-if="section === 'profile'">
    <div class="who">
      <span class="user-symbol">{{ user.username[0] }}</span>
      <div class="col">
        <strong>{{ user.username }}</strong><small>{{ user.owner ? '本机管理员' : '本地用户' }}</small>
      </div>
    </div>
    <p>群聊与成员按账号隔离。所有本地用户共用本机 Codex 的会员额度。</p>
    <button class="action" v-if="user.owner" @click="open('create')">
      <UserPlus />添加用户<ChevronRight class="push" />
    </button>
    <button class="action" @click="open('password')">
      <KeyRound />修改密码<ChevronRight class="push" />
    </button>
    <button class="action logout" :disabled="pending" @click="submit('logout')">
      <LogOut />退出登录
    </button>
    <p v-if="notice" role="status" class="success">{{ notice }}</p>
  </template>
  <form v-else @submit.prevent="submit(section)">
    <p v-if="section === 'create'">新用户会获得七个独立的岗位群聊。请只给可信的本机使用者开通账号。</p>
    <p v-else>修改成功后，所有已登录设备都需要重新登录。</p>
    <label v-if="section === 'create'"
      >用户名<input
        required
        maxlength="32"
        autocomplete="off"
        v-model.trim="name"
        placeholder="中文、字母、数字或 _ . -"
    /></label>
    <label v-else
      >当前密码<input
        type="password"
        required
        minlength="8"
        maxlength="128"
        v-model="previous"
        autocomplete="current-password"
    /></label>
    <label
      >{{ section === 'create' ? '初始密码' : '新密码'
      }}<input
        type="password"
        required
        minlength="8"
        maxlength="128"
        v-model="password"
        autocomplete="new-password"
        placeholder="至少 8 位"
    /></label>
    <div class="modal-foot">
      <button type="button" class="btn" @click="open('profile')">返回</button>
      <button class="btn dark" :disabled="pending">
        {{ section === 'create' ? '创建用户' : '保存密码' }}
      </button>
    </div>
  </form>
  <p class="failed" v-if="error" role="alert">{{ error }}</p>
</template>
<style scoped>
.who {
  display: flex;
  align-items: center;
  gap: 11px;
  margin-bottom: 16px;
  font-size: 16px;
}
.who .user-symbol {
  background: #ffde79;
  font-size: 17px;
  font-weight: 650;
}
.action {
  justify-content: flex-start;
  width: 100%;
  gap: 12px;
  padding: 14px 9px;
  border-radius: 9px;
}
.action:hover {
  background: var(--mist);
}
.action svg {
  width: 17px;
  height: 17px;
}
.action .push {
  color: var(--muted);
}
.logout {
  color: #b3402b;
}
.success {
  color: var(--green);
}
</style>
