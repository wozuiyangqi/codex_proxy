<script setup lang="ts">
import { ref, onMounted, onBeforeUnmount } from 'vue'
import { ArrowRight, Eye, EyeOff, LockKeyhole, Sparkles, MessageCircleMore } from 'lucide-vue-next'
import App from './App.vue'
import Avatar from './Avatar.vue'
import { api, nativeHost, setIdentity, type User } from './types'

const user = ref<User | null>(null)
const loading = ref(true),
  failed = ref(false),
  pending = ref(false),
  setup = ref(false),
  setupPath = ref('')
const username = ref(''),
  password = ref(''),
  code = ref(''),
  error = ref(''),
  reveal = ref(false)
const profiles = [
  { avatar: 0, label: '架构师', x: 20, y: 27, tilt: -8 },
  { avatar: 1, label: '产品经理', x: 76, y: 21, tilt: 9 },
  { avatar: 2, label: '测试工程师', x: 81, y: 74, tilt: 6 },
  { avatar: 3, label: '设计师', x: 25, y: 81, tilt: -7 },
]
function setUser(next: User | null) {
  setIdentity(next?.id || 0)
  user.value = next
  username.value = ''
  password.value = ''
  code.value = ''
  reveal.value = false
  error.value = ''
}
function clearUser() {
  setUser(null)
}
async function load() {
  loading.value = true
  failed.value = false
  try {
    const result = await api('/auth/status')
    setUser(result.user)
    setup.value = result.setup
    setupPath.value = result.setup_path || '.runtime/owner-setup.txt'
  } catch {
    failed.value = true
  } finally {
    loading.value = false
  }
}
async function submit() {
  if (pending.value) return
  error.value = ''
  pending.value = true
  try {
    const next = await api(setup.value ? '/auth/setup' : '/auth/login', 'POST', {
      username: username.value.trim(),
      password: password.value,
      ...(setup.value ? { code: code.value.trim() } : {}),
    })
    setup.value = false
    setUser(next)
  } catch (e) {
    error.value = (e as Error).message
    if (error.value.includes('已完成首次设置')) setup.value = false
  } finally {
    pending.value = false
  }
}
function fillSetup(e: Event) {
  if (setup.value) code.value = (e as CustomEvent<string>).detail
}
onMounted(() => {
  window.addEventListener('swarm-setup', fillSetup)
  window.addEventListener('swarm-logout', clearUser)
  load()
})
onBeforeUnmount(() => {
  window.removeEventListener('swarm-logout', clearUser)
  window.removeEventListener('swarm-setup', fillSetup)
})
</script>

<template>
  <App v-if="user" :key="user.id" :user="user" @logout="clearUser" />
  <div class="login-page" v-else>
    <div class="login-panel">
      <section class="intro">
        <header><img src="/gptbot.png" width="38" alt="" /><strong>GPTBot</strong></header>
        <div class="constellation" aria-hidden="true">
          <svg viewBox="0 0 360 280" fill="none">
            <ellipse
              cx="180"
              cy="140"
              rx="139"
              ry="99"
              transform="rotate(-21 180 140)"
              stroke="#e494ba"
              stroke-dasharray="4 6"
            />
            <path
              d="M72 75Q180 156 274 59 M90 227Q180 130 292 207"
              stroke="#c9ac58"
              stroke-width="1.6"
              stroke-dasharray="4 5"
            />
            <circle cx="180" cy="140" r="65" fill="#fff" fill-opacity=".45" />
            <circle cx="180" cy="140" r="52" fill="#fff" />
          </svg>
          <img class="hub" src="/gptbot.png" alt="" />
          <div
            class="satellite"
            v-for="bot in profiles"
            :key="bot.label"
            :style="{
              left: bot.x + '%',
              top: bot.y + '%',
              transform: 'translate(-50%,-50%) rotate(' + bot.tilt + 'deg)',
            }"
          >
            <Avatar :index="bot.avatar" />
            <span>{{ bot.label }}</span>
          </div>
          <Sparkles class="glint" :size="19" />
          <MessageCircleMore class="speech" :size="25" />
        </div>
        <div class="intro-text">
          <h2>把不同的观点，放进同一个群聊。</h2>
          <p>7 个岗位场景 · 最多 10 位原生子代理</p>
        </div>
      </section>
      <section class="entry">
        <p v-if="loading" role="status">正在连接本机服务…</p>
        <div v-else-if="failed">
          <h1>暂时无法连接</h1>
          <p>请确认本机服务正在运行。</p>
          <button class="login-action" @click="load">重新连接</button>
        </div>
        <form v-else @submit.prevent="submit">
          <h1>{{ setup ? '设置管理员' : '登录 GPTBot' }}</h1>
          <p>
            {{ setup ? '首次使用，创建你的本地账号并接收已有群聊。' : '使用本地账号，继续你的群聊。' }}
          </p>
          <label v-if="setup"
            >初始化码
            <input
              v-model.trim="code"
              required
              type="password"
              maxlength="100"
              autocomplete="off"
              placeholder="粘贴一次性初始化码"
            />
            <button
              v-if="nativeHost()"
              class="fill-setup"
              type="button"
              @click="nativeHost().postMessage('setup')"
            >
              填入本机初始化码
            </button>
            <small v-else
              >打开项目目录中的 <code>{{ setupPath }}</code> 获取。</small
            >
          </label>
          <label
            >用户名<input
              v-model="username"
              required
              maxlength="32"
              autocomplete="username"
              :placeholder="setup ? '中文、字母、数字或 _ . -' : '输入用户名'"
              spellcheck="false"
          /></label>
          <label
            >密码
            <span class="password-field">
              <input
                v-model="password"
                required
                minlength="8"
                maxlength="128"
                :type="reveal ? 'text' : 'password'"
                :autocomplete="setup ? 'new-password' : 'current-password'"
                :placeholder="setup ? '设置至少 8 位密码' : '输入密码'"
              />
              <button
                class="icon"
                type="button"
                :aria-label="reveal ? '隐藏密码' : '显示密码'"
                @click="reveal = !reveal"
              >
                <EyeOff v-if="reveal" /><Eye v-else />
              </button>
            </span>
          </label>
          <div class="login-error" v-if="error" role="alert">{{ error }}</div>
          <button class="login-action" :disabled="pending">
            {{ pending ? '请稍候…' : setup ? '创建账号并进入' : '登录' }}<ArrowRight :size="17" />
          </button>
          <small v-if="!setup" class="get-account">没有账号？请联系本机管理员添加。</small>
        </form>
      </section>
    </div>
    <div class="login-foot"><LockKeyhole :size="13" />本机服务 · 每个账号拥有独立的会话记录</div>
  </div>
</template>
<style scoped>
.login-page {
  min-height: 100dvh;
  background: #f9f7f9;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-direction: column;
  padding: 36px 24px 20px;
}
.login-panel {
  width: min(960px, 100%);
  min-height: 558px;
  border: 1px solid #e9e2e6;
  border-radius: 28px;
  display: grid;
  grid-template-columns: 1fr 1.02fr;
  overflow: hidden;
  background: white;
  box-shadow:
    0 16px 55px #3c3e2b0b,
    0 3px 12px #3c3e2b04;
}
.intro {
  padding: 38px 40px 50px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 20px;
  background:
    radial-gradient(#e5a8c565 0.9px, transparent 1px) 50% 0/18px 18px,
    linear-gradient(150deg, #fff4f9, #ffe6f0 72%, #ffdeed);
  color: #372435;
}
.intro header {
  display: flex;
  align-items: center;
  gap: 10px;
}
.intro header strong {
  font-size: 22px;
  letter-spacing: 0.02em;
  font-weight: 700;
}
.constellation {
  width: 100%;
  max-width: 385px;
  aspect-ratio: 360/280;
  position: relative;
  align-self: center;
}
.constellation > svg:first-child {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
}
.hub,
.satellite,
.glint,
.speech {
  position: absolute;
}
.hub {
  left: 50%;
  top: 50%;
  transform: translate(-50%, -50%);
  width: 26%;
  filter: drop-shadow(0 6px 7px #84295624);
}
.satellite {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  width: 18%;
}
.satellite :deep(svg) {
  width: 100%;
  border: 4px solid white;
  border-radius: 33%;
  filter: drop-shadow(0 5px 6px #67531f10);
}
.satellite span {
  font-size: 12px;
  color: #614655;
  font-weight: 500;
  white-space: nowrap;
}
.glint {
  left: 43%;
  top: 11%;
  color: #d94988;
}
.speech {
  left: 52%;
  bottom: 10%;
  color: #b74781;
}
.intro-text {
  text-align: center;
}
.intro-text h2 {
  font-size: clamp(18px, 2vw, 22px);
  font-weight: 650;
  letter-spacing: -0.02em;
}
.intro-text p {
  color: #82546d;
  font-size: 13px;
  margin-top: 9px;
}
.entry {
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 48px clamp(30px, 5vw, 70px);
}
.entry form,
.entry > div {
  width: 100%;
  max-width: 340px;
}
.entry h1 {
  font-size: 27px;
  font-weight: 680;
  letter-spacing: -0.025em;
}
.entry p {
  font-size: 14px;
  color: #757870;
  margin: 6px 0 28px;
}
.entry label {
  display: block;
  font-weight: 550;
  margin: 18px 0 0;
  font-size: 14px;
}
.entry input {
  width: 100%;
  height: 45px;
  border-radius: 11px;
  border: 1px solid #dddeda;
  display: block;
  padding: 0 13px;
  font-size: 14px;
  font-weight: 400;
  background: #fdfdfc;
  outline: none;
  margin-top: 7px;
}
.entry input:focus {
  border-color: #ce5991;
  box-shadow: 0 0 0 3px #f9c4dea6;
}
.entry label small {
  display: block;
  font-weight: 400;
  color: #74766f;
  margin-top: 7px;
  line-height: 1.6;
}
.entry code {
  font-size: 11px;
  word-break: break-all;
  color: #4d5049;
}
.password-field {
  display: block;
  position: relative;
}
.password-field .icon {
  position: absolute;
  right: 6px;
  top: 6px;
}
.password-field input {
  padding-right: 44px;
}
.login-action {
  height: 46px;
  background: #242521;
  color: #fff;
  width: 100%;
  border-radius: 11px;
  font-size: 15px;
  font-weight: 550;
  margin-top: 26px;
  gap: 9px;
}
.login-action:hover {
  background: #41433f;
}
.login-error {
  font-size: 13px;
  color: #b53825;
  margin: 13px 0 -10px;
}
.get-account {
  display: block;
  text-align: center;
  margin-top: 20px;
  color: #777b72;
}
.login-foot {
  display: flex;
  align-items: center;
  gap: 6px;
  color: #787c74;
  font-size: 12px;
  margin-top: 26px;
}
@media (max-width: 760px) {
  .login-page {
    padding: 22px 15px;
    background: white;
  }
  .login-panel {
    max-width: 420px;
    grid-template-columns: 1fr;
    min-height: auto;
    box-shadow: none;
    border: none;
    border-radius: 0;
  }
  .intro {
    background: none;
    padding: 0 22px 20px;
    gap: 0;
  }
  .intro header {
    justify-content: center;
  }
  .intro-text,
  .constellation {
    display: none;
  }
  .entry {
    padding: 10px 16px 26px;
  }
  .entry h1 {
    font-size: 23px;
  }
  .entry input {
    font-size: 16px;
  }
  .login-foot {
    margin-top: 8px;
  }
}
</style>

<style scoped>
.fill-setup {
  display: block;
  margin: 5px 0 0;
  color: #9e305d;
  text-decoration: underline;
  text-underline-offset: 3px;
  font-size: 13px;
}
</style>
