<script setup lang="ts">
import { onMounted, onBeforeUnmount, ref } from 'vue'
import { FolderOpen, X, ShieldCheck, History, ChevronRight } from 'lucide-vue-next'
import { api, nativeHost, type Member } from './types'
const props = defineProps<{ room: number; workspace: string; members: Member[] }>()
const emit = defineEmits<{
  close: []
  saved: [value: string]
  error: [e: unknown]
  history: []
  edit: [member: Member]
}>()
const access = {
  none: '未授权',
  read: '只读',
  propose: '确认后写入',
  auto: '自动读写',
  develop: '完整开发',
}
const path = ref(props.workspace)
const busy = ref(false)
async function save(value: string) {
  if (busy.value) return
  busy.value = true
  try {
    const data = await api('/rooms/' + props.room + '/workspace', 'PUT', { path: value })
    emit('saved', data.path)
  } catch (e) {
    emit('error', e)
  } finally {
    busy.value = false
  }
}
function selected(ev: Event) {
  path.value = (ev as CustomEvent<string>).detail
}
onMounted(() => window.addEventListener('swarm-folder', selected))
onBeforeUnmount(() => window.removeEventListener('swarm-folder', selected))
</script>
<template>
  <div class="modal-head">
    <h2>项目工作区</h2>
    <span class="space"></span>
    <button class="plain history" @click="emit('history')"><History :size="15" />修改记录</button>
    <button class="icon" @click="emit('close')" aria-label="关闭"><X /></button>
  </div>
  <form @submit.prevent="save(path)">
    <p>绑定后可按成员授权，自动读写会直接修改项目。聊天中上传的文件夹只分享一份快照。</p>
    <p>项目内的 UTF-8 文本支持搜索和局部修改，单个文件最大 256 MiB。新建或整份替换限 128 KiB。</p>
    <label
      >项目目录<input
        required
        v-model.trim="path"
        placeholder="/Users/用户名/项目目录"
        maxlength="1600"
    /></label>
    <button
      type="button"
      class="plain"
      v-if="nativeHost()"
      @click="nativeHost().postMessage('folder')"
    >
      <FolderOpen :size="16" />从访达选择目录
    </button>
    <section v-if="workspace && members.length" class="grants">
      <h3>成员权限</h3>
      <div class="people">
        <button
          type="button"
          v-for="m in members"
          :key="m.id"
          @click="emit('edit', m)"
          :disabled="busy || path !== workspace"
        >
          <strong>{{ m.name }}</strong>
          <small>{{ m.role }}</small>
          <span class="space"></span>
          <span :class="{ auto: m.access === 'auto' || m.access === 'develop' }">{{
            access[m.access]
          }}</span>
          <ChevronRight :size="14" />
        </button>
      </div>
    </section>
    <div class="guard">
      <ShieldCheck :size="18" />
      <p>
        成员默认没有权限。修改前自动备份，遇到冲突会停止写入。更换或解绑目录会撤销项目、受限
        Shell、Maven、Conda 和 SSH 权限，待处理的文件申请会过期。数据库权限单独管理。
      </p>
    </div>
    <div class="modal-foot">
      <button type="button" class="plain warn" @click="save('')" v-if="workspace">解除绑定</button
      ><span class="space"></span>
      <button type="button" class="btn" @click="emit('close')">取消</button
      ><button class="btn dark" :disabled="busy || !path || path === workspace">绑定目录</button>
    </div>
  </form>
</template>
<style scoped>
.guard {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  margin-top: 15px;
  padding: 12px 14px;
  border-radius: 10px;
  background: #f6f8f5;
  color: var(--green);
}
.guard svg {
  margin-top: 3px;
  flex: none;
}
.history,
.people .auto {
  color: #a42b65;
}
.grants {
  margin-top: 16px;
}
h3 {
  font-size: 13px;
  font-weight: 600;
  margin-bottom: 7px;
}
.people {
  max-height: min(225px, 27vh);
  overflow: auto;
  border-radius: 12px;
  border: 1px solid var(--line);
}
.people button {
  width: 100%;
  padding: 10px 12px;
  font-size: 13px;
}
.people button + button {
  border-top: 1px solid var(--line);
}
.people button:hover {
  background: var(--mist);
}
.people strong,
.people small {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.people small {
  color: var(--muted);
}
.people span,
.people svg {
  flex-shrink: 0;
}
</style>
