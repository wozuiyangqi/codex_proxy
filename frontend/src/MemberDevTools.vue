<script setup lang="ts">
import { Boxes, Coffee, Server } from 'lucide-vue-next'
import { ref, watch } from 'vue'
import { api, type DevelopmentGrants } from './types'

const props = defineProps<{
  room: number
  config: DevelopmentGrants
  ready: boolean
  writable: boolean
}>()
const pending = ref(false)
const issue = ref('')
const preview = ref<{ modules: string[]; executable: string; java_home: string; repository: string }>()
let revision = 0
watch(
  () => [props.room, props.config.maven],
  () => {
    revision++
    preview.value = undefined
    issue.value = ''
  },
  { deep: true },
)

async function check() {
  const current = revision
  pending.value = true
  issue.value = ''
  preview.value = undefined
  try {
    const data = await api('/rooms/' + props.room + '/maven/check', 'POST', props.config.maven)
    if (current === revision) preview.value = data
  } catch (e) {
    if (current === revision) issue.value = (e as Error).message
  } finally {
    pending.value = false
  }
}
</script>
<template>
  <section class="dev-tools" aria-label="开发工具权限">
    <label>
      <span><Coffee :size="15" />Maven</span>
      <select v-model="config.maven.mode" aria-label="Maven 权限" :disabled="!ready">
        <option value="none">关闭 Maven</option>
        <option value="verify">允许编译和测试</option>
        <option value="auto" :disabled="!writable">允许无人值守修复和逐模块验收</option>
      </select>
    </label>
    <p v-if="!writable">开启无人值守前，请先绑定项目并选择自动读写或完整开发。</p>
    <template v-if="ready && config.maven.mode !== 'none'">
      <p>
        在离线副本执行 clean verify。项目会运行构建插件和测试，请只授权可信项目。失败日志会发给 Codex。
      </p>
      <label v-if="config.maven.mode === 'auto'" class="retries">
        每个模块最多自动修复
        <input type="number" v-model.number="config.maven.retries" required min="1" max="10" />
        次
      </label>
      <details>
        <summary>本机 Maven、JDK 和依赖仓库路径</summary>
        <label
          >mvn 可执行文件<input
            v-model.trim="config.maven.executable"
            placeholder="自动查找，或填写 /安装目录/bin/mvn"
            spellcheck="false"
        /></label>
        <label
          >JAVA_HOME<input
            v-model.trim="config.maven.java_home"
            placeholder="使用系统默认 JDK"
            spellcheck="false"
        /></label>
        <label
          >本地仓库<input
            v-model.trim="config.maven.repository"
            placeholder="~/.m2/repository"
            spellcheck="false"
        /></label>
        <p>从访达打开应用时，如果找不到 mvn，请填写绝对路径。请预先缓存项目依赖。</p>
      </details>
      <button class="btn inspect" type="button" @click="check" :disabled="pending">
        {{ pending ? '正在检查…' : '检查环境和模块顺序' }}
      </button>
      <p v-if="issue" class="failed" role="alert">{{ issue }}</p>
      <div v-if="preview" class="preview" role="status">
        <b>{{ preview.modules.length }} 个模块 · 尚未构建</b>
        <p>{{ preview.modules.map((path) => (path === '.' ? '根项目' : path)).join(' → ') }}</p>
        <p>
          Maven · {{ preview.executable }}<br />JDK · {{ preview.java_home }}<br />仓库 ·
          {{ preview.repository }}
        </p>
      </div>
    </template>
    <label>
      <span><Boxes :size="15" />Conda</span>
      <select v-model="config.conda.mode" aria-label="Conda 权限" :disabled="!ready">
        <option value="none">关闭 Conda</option>
        <option value="read">查看包清单和 Python 版本</option>
        <option value="run">允许查看并运行隔离检查</option>
      </select>
    </label>
    <template v-if="ready && config.conda.mode !== 'none'">
      <label
        >环境名称<input
          v-model.trim="config.conda.environment"
          maxlength="80"
          required
          spellcheck="false"
          autocapitalize="off"
      /></label>
      <label
        >conda 可执行文件<input
          v-model.trim="config.conda.executable"
          placeholder="自动查找，或填写 /安装目录/bin/conda"
          spellcheck="false"
      /></label>
      <p v-if="config.conda.mode === 'run'">
        在临时项目副本运行 pytest、unittest 或 compileall。不会安装包或改动环境。
      </p>
    </template>
    <label>
      <span><Server :size="15" />SSH</span>
      <select v-model="config.ssh.mode" aria-label="SSH 权限">
        <option value="none">关闭 SSH</option>
        <option value="confirm">远程只读检查，每次审批</option>
        <option value="read">自动运行远程只读检查</option>
      </select>
    </label>
    <template v-if="config.ssh.mode !== 'none'">
      <label
        >SSH 主机<input
          v-model.trim="config.ssh.host"
          required
          maxlength="253"
          placeholder="主机名或 IP 地址"
          spellcheck="false"
          autocapitalize="off"
      /></label>
      <div class="target">
        <label
          >SSH 用户名<input
            v-model.trim="config.ssh.user"
            required
            maxlength="64"
            placeholder="只读账号"
            spellcheck="false"
            autocapitalize="off"
            autocomplete="off"
        /></label>
        <label
          >端口<input v-model.number="config.ssh.port" type="number" required min="1" max="65535"
        /></label>
      </div>
      <p>
        仅连接本机已信任的主机，使用公钥登录。允许查看目录、磁盘、系统和工具版本，检查结果会发给 Codex。
      </p>
    </template>
  </section>
</template>
<style scoped>
.dev-tools {
  margin-top: 15px;
  border-top: 1px solid var(--line);
}
.dev-tools span,
.dev-tools .retries {
  display: flex;
  gap: 7px;
  align-items: center;
}
.dev-tools p {
  font-size: 12px;
  line-height: 1.5;
}
.dev-tools details {
  margin-top: 12px;
  font-size: 13px;
}
.dev-tools summary {
  color: #8c2959;
  cursor: pointer;
}
.inspect {
  margin-top: 12px;
}
.preview {
  background: var(--mist);
  border-radius: 10px;
  padding: 12px;
  margin-top: 8px;
  font-size: 12px;
  overflow-wrap: anywhere;
  max-height: 190px;
  overflow: auto;
}
.dev-tools .retries input[type='number'] {
  width: 68px;
  margin: 0;
}
.target {
  display: grid;
  grid-template-columns: 2fr 1fr;
  gap: 12px;
}
.target label {
  min-width: 0;
}
</style>
