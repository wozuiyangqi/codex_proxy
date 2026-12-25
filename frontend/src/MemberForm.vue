<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { Check, ShieldCheck, Trash2, X, Globe2, Terminal, Database, MonitorUp } from 'lucide-vue-next'
import type {
  Account,
  Member,
  Catalog,
  BrowserGrant,
  DatabaseState,
  DatabaseGrant,
  RestrictedMode,
} from './types'
import Avatar from './Avatar.vue'
import MemberDevTools from './MemberDevTools.vue'
import { developmentGrants, sameDatabase } from './development.js'

const props = defineProps<{
  room: number
  person: Member | null
  account: Account | null
  count: number
  catalog: Catalog
  workspace: string
  database: DatabaseState
  owner: boolean
  canShare: boolean
}>()
const emit = defineEmits<{
  close: []
  supervise: [id: number]
  save: [member: Member]
  remove: [member: Member]
}>()
const noDatabase = (): DatabaseGrant => ({
  mode: 'none',
  host: '127.0.0.1',
  name: '',
  port: 3306,
  user: '',
})
const development = reactive(developmentGrants(props.person))
const developmentChanged = computed(
  () => JSON.stringify(development) !== JSON.stringify(developmentGrants(props.person)),
)
const who = reactive<Member>(
  props.person
    ? {
        ...props.person,
        skills: [...props.person.skills],
        browser: JSON.parse(JSON.stringify(props.person.browser || {})),
        shell: props.person.shell || 'none',
        screen: props.person.screen || 'none',
        database: props.person.database ? { ...props.person.database } : noDatabase(),
      }
    : {
        id: 0,
        name: '',
        role: '',
        avatar: props.count % 8,
        prompt: '',
        model: '',
        effort: '',
        agent: '',
        skills: [],
        access: 'none',
        tests: false,
        shell: 'none',
        screen: 'none',
        database: noDatabase(),
        browser: { mode: 'none', window: false, sites: [], actions: [] },
      },
)
watch(
  () => who.access,
  (access) => {
    if (access === 'none') {
      who.shell = 'none'
      development.maven.mode = 'none'
      development.conda.mode = 'none'
    }
    if (!['auto', 'develop'].includes(access) && development.maven.mode === 'auto')
      development.maven.mode = 'verify'
  },
)
const dbChoice = computed<RestrictedMode | 'keep'>({
  get() {
    const g = who.database,
      link = props.database
    if (!g || g.mode === 'none') return 'none'
    if (!link.connected || !sameDatabase(g, link)) return 'keep'
    return g.mode
  },
  set(mode) {
    const target = props.database
    if (mode === 'none') who.database = noDatabase()
    else if (target.connected && mode !== 'keep')
      who.database = {
        mode,
        host: target.host,
        name: target.name,
        port: target.port,
        user: target.user,
      }
  },
})
if (!who.browser?.mode) who.browser = { mode: 'none', window: false, sites: [], actions: [] }
const browser = who.browser as BrowserGrant
const sites = ref(browser.sites.join('\n'))
const origins = computed(() => [...new Set(sites.value.split(/[\s,，、]+/).filter(Boolean))])
const browserIssue = computed(() => {
  if (browser.mode === 'none') return ''
  if (!origins.value.length || origins.value.length > 16) return '请填写 1 至 16 个授权网站'
  for (const site of origins.value) {
    try {
      const u = new URL(site)
      if (!/^https?:\/\/[^\\/?#\s]+\/?$/i.test(site) || u.username || u.password)
        return '只填写协议、完整域名和端口，不含路径、账号或参数'
      if (['127.0.0.1', 'localhost'].includes(u.hostname) && (!props.owner || Number(u.port) < 1024))
        return '本机站点仅管理员可配置，请指定 1024 以上端口'
    } catch {
      return '请输入完整网址，如 https://example.com'
    }
  }
  return browser.mode === 'auto' && !browser.actions.length ? '请勾选可自动执行的操作' : ''
})
function saveMember() {
  if (browserIssue.value) return
  const grant: BrowserGrant = {
    mode: browser.mode,
    sites: browser.mode === 'none' ? [] : origins.value,
    actions: browser.mode === 'auto' ? browser.actions : [],
    window: browser.mode !== 'none' && browser.window,
  }
  emit('save', { ...who, ...development, browser: grant })
}
const agent = computed(() => props.catalog.agents.find((p) => p.name === who.agent))
const missing = computed(() =>
  who.skills.filter((k) => !props.catalog.skills.some((s) => s.name === k)),
)
const choices = computed(
  () =>
    props.account?.models.find((m) => (who.model ? m.id === who.model : m.default))?.efforts || [],
)
const confirmRemove = ref(false)
const labels: Record<string, string> = {
  none: '无',
  minimal: '极低',
  low: '低',
  medium: '中',
  high: '高',
  xhigh: '极高',
  ultra: '超高',
}
const presets = [
  ['产品经理', '晓禾', '从用户需求、产品定位和优先级给出清晰的建议，考虑实际使用体验。', 3],
  ['前端工程师', '可可', '关注界面交互、性能、可访问性和工程实现。', 4],
  ['反方专家', '云杉', '质疑未经验证的假设，给出有依据的反例和替代方案。', 6],
  ['数据库专家', '小数', '从 SQL、索引、事务和容量的角度识别问题并提出建议。', 7],
] as const
function preset(i: number) {
  const [role, name, prompt, avatar] = presets[i]
  Object.assign(who, { name, role, prompt, avatar })
}
</script>
<template>
  <div class="modal-head">
    <h2>{{ confirmRemove ? '移除成员' : who.id ? '编辑成员' : '添加成员' }}</h2>
    <button class="icon" aria-label="关闭" @click="$emit('close')"><X /></button>
  </div>
  <template v-if="confirmRemove">
    <p>将「{{ who.name }}」移出本群，停止该成员的当前任务。已发出的消息会保留。</p>
    <div class="modal-foot">
      <button class="btn" @click="confirmRemove = false">取消</button
      ><button class="btn danger" @click="emit('remove', who)">确认移除</button>
    </div>
  </template>
  <form v-else @submit.prevent="saveMember">
    <div class="presets" v-if="!who.id">
      <button type="button" class="tag" v-for="(p, i) in presets" :key="i" @click="preset(i)">
        {{ p[0] }}
      </button>
    </div>
    <div class="avatars">
      <button
        v-for="i in 8"
        type="button"
        :key="i"
        :aria-label="'头像' + i"
        :class="{ chosen: who.avatar === i - 1 }"
        @click="who.avatar = i - 1"
      >
        <Avatar :index="i - 1" /><Check v-if="who.avatar === i - 1" :size="13" />
      </button>
    </div>
    <div class="pair">
      <label
        >昵称<input
          v-model.trim="who.name"
          required
          maxlength="32"
          placeholder="如 晓禾"
          pattern="[^\s@,，]+"
          title="不能包含空格、逗号或 @"
      /></label>
      <label
        >角色<input v-model.trim="who.role" required maxlength="48" placeholder="如 产品经理"
      /></label>
    </div>
    <label
      >角色提示词<textarea
        rows="3"
        maxlength="4000"
        v-model="who.prompt"
        placeholder="描述成员的专长和回答方式"
      ></textarea>
    </label>
    <div class="pair">
      <label
        >模型<select v-model="who.model" @change="who.effort = ''">
          <option value="">跟随 Codex</option>
          <option v-for="m in account?.models" :key="m.id" :value="m.id">{{ m.label }}</option>
        </select></label
      >
      <label
        >推理强度<select v-model="who.effort">
          <option value="">
            {{
              agent?.effort
                ? '跟随 Agent · ' + (labels[agent.effort] || agent.effort)
                : '跟随 Codex'
            }}
          </option>
          <option v-for="e in choices" :key="e" :value="e">{{ labels[e] || e }}</option>
        </select></label
      >
    </div>
    <div class="binding-block">
      <label
        >Agent
        <select v-model="who.agent" aria-label="绑定 Agent">
          <option value="">仅使用角色提示词</option>
          <option v-if="who.agent && !agent" :value="who.agent" disabled>
            {{ who.agent }}（不可用）
          </option>
          <option v-for="p in catalog.agents" :key="p.name" :value="p.name">{{ p.name }}</option>
        </select>
      </label>
      <p v-if="agent" class="agent-info">{{ agent.description }}</p>
      <span class="skill-title"
        >Skill <small>可多选，已选 {{ who.skills.length }} 项</small></span
      >
      <div class="skills">
        <label
          v-for="s in catalog.skills"
          :key="s.name"
          class="flag"
          :title="s.description"
          :class="{ selected: who.skills.includes(s.name) }"
        >
          <input
            type="checkbox"
            v-model="who.skills"
            :value="s.name"
            :disabled="who.skills.length >= 12 && !who.skills.includes(s.name)"
          />{{ s.name }}
        </label>
        <button
          v-for="name in missing"
          :key="name"
          type="button"
          class="flag warn"
          @click="who.skills = who.skills.filter((k) => k !== name)"
        >
          {{ name }} 不可用 <X :size="13" />
        </button>
      </div>
      <p v-if="!catalog.skills.length">
        {{ owner ? '能力库中暂时没有可用的本地 Skill' : '管理员尚未共享 Skill' }}
      </p>
    </div>
    <div class="permissions" v-if="owner && canShare">
      <label>
        <span><MonitorUp :size="15" />屏幕权限</span>
        <select aria-label="屏幕权限" v-model="who.screen">
          <option value="none">关闭</option>
          <option value="read">仅识别共享窗口</option>
          <option value="confirm">允许操作，每次都需确认</option>
          <option value="auto">允许本轮自动操作，可随时停止</option>
        </select>
      </label>
      <p>这里设置该成员的权限上限。每轮都由你在群顶部点「共享窗口」，选定一个窗口后才生效。</p>
      <p v-if="who.screen === 'auto'" class="auto-note">
        允许点击、滚动、填写普通文本。覆盖已有文字需确认，应用内操作不享受项目文件回滚保护。
      </p>
    </div>
    <div class="permissions" v-if="owner">
      <label
        >项目权限<select
          aria-label="项目权限"
          v-model="who.access"
          :disabled="!workspace"
          @change="who.tests = ['none', 'develop'].includes(who.access) ? false : who.tests"
        >
          <option value="none">不访问项目</option>
          <option value="read">只读</option>
          <option value="propose">读取并提交修改建议，确认后写入</option>
          <option value="auto">自动读写，直接创建目录和写入文件</option>
          <option value="develop">完整开发，自动读写并运行隔离编译和测试</option>
        </select></label
      >
      <p>{{ workspace || '可先从群聊顶部绑定项目目录。' }}</p>
      <p v-if="who.access === 'auto' || who.access === 'develop'" class="auto-note">
        保存后，这位成员可直接创建目录、新建或修改文本文件，无需逐次确认。修改前自动备份，可在「工作区
        → 修改记录」回滚。
        <strong v-if="who.access === 'develop'"
          >还可以在无网络的临时副本中直接编译 Python、运行 Python 或 Node
          测试。仅对可信项目开启。</strong
        >
        <template v-else>删除文件不在授权范围内，受限命令需另外开启。</template>
      </p>
      <label class="check" v-if="workspace && !['none', 'develop'].includes(who.access)"
        ><input type="checkbox" v-model="who.tests" />允许申请隔离测试，每次运行前确认</label
      >
    </div>
    <MemberDevTools
      v-if="owner"
      :room="room"
      :config="development"
      :ready="!!workspace && who.access !== 'none'"
      :writable="['auto', 'develop'].includes(who.access)"
    />
    <div class="permissions browser-grant" v-if="owner">
      <label>
        <span><Terminal :size="15" />受限 Shell</span>
        <select
          v-model="who.shell"
          aria-label="受限 Shell"
          :disabled="!workspace || who.access === 'none'"
        >
          <option value="none">关闭受限命令</option>
          <option value="confirm">运行前逐次审批</option>
          <option value="read">自动运行只读命令</option>
        </select>
      </label>
      <p v-if="!workspace || who.access === 'none'">先绑定工作区，并给该成员至少只读的项目权限。</p>
      <p v-else>
        支持 pwd、ls、cat、head、tail、wc -l 和 grep -n。输出会发给 Codex。数据库操作另行授权。
      </p>
      <label>
        <span><Database :size="15" />数据库权限</span>
        <select
          v-model="dbChoice"
          aria-label="数据库权限"
          :disabled="!database.connected && dbChoice === 'none'"
        >
          <option value="none">关闭数据库</option>
          <option v-if="dbChoice === 'keep'" disabled value="keep">
            保留原权限 · 当前未连接该目标
          </option>
          <template v-if="database.connected">
            <option value="read">只读表结构、索引和行数</option>
            <option value="confirm">允许只读，结构变更逐条审批</option>
          </template>
        </select>
      </label>
      <p v-if="database.connected">
        当前授权目标为 {{ database.user }}@{{ database.host || '127.0.0.1' }}:{{ database.port }}/{{
          database.name
        }}
      </p>
      <p v-else>从群顶部的「数据库」连接 MySQL 后可授权。直接执行 SQL 可单独授权。</p>
      <p v-if="dbChoice === 'keep'" class="auto-note">
        原授权为 {{ who.database?.user }}@{{ who.database?.host || '127.0.0.1' }}:{{
          who.database?.port
        }}/{{ who.database?.name }}，{{
          who.database?.mode === 'read' ? '只读' : '结构变更需审批'
        }}。请重新连接原目标，或手动选择新授权。
      </p>
      <p v-if="dbChoice === 'read' || dbChoice === 'confirm'">
        成员可以直接查询表结构、索引和行数，结果会发给 Codex。
      </p>
      <p v-if="dbChoice === 'confirm'" class="auto-note">
        新建表、增加可空列或普通索引都要逐条批准。文件备份与回滚不覆盖数据库。
      </p>
      <p v-if="who.shell !== 'none' && (dbChoice === 'read' || dbChoice === 'confirm')">
        可用 mysql &lt; 文件.sql 提交单条语句，同时受命令和数据库权限约束。
      </p>
    </div>
    <div class="permissions browser-grant">
      <label
        ><span><Globe2 :size="15" />浏览器权限</span>
        <select aria-label="浏览器权限" v-model="browser.mode">
          <option value="none">关闭浏览器</option>
          <option value="read">只读 · 打开、读取和截图</option>
          <option value="confirm">交互前逐次确认</option>
          <option value="auto">按授权自动操作</option>
        </select>
      </label>
      <template v-if="browser.mode !== 'none'">
        <label
          >授权网站 · 每行一个
          <textarea
            aria-label="授权网站"
            v-model="sites"
            rows="2"
            placeholder="https://example.com"
            autocapitalize="off"
            spellcheck="false"
          ></textarea>
        </label>
        <p>仅限填写的网站，跳转域名需单独列出。{{ owner ? '本机测试站要写明端口。' : '' }}</p>
        <template v-if="browser.mode === 'auto'">
          <div class="auto-actions">
            <label class="check"
              ><input type="checkbox" v-model="browser.actions" value="click" />点击</label
            >
            <label class="check"
              ><input type="checkbox" v-model="browser.actions" value="fill" />填写文本</label
            >
            <label class="check"
              ><input type="checkbox" v-model="browser.actions" value="submit" />提交表单</label
            >
          </div>
          <p class="auto-note">
            选中的操作可直接执行，其他交互仍需你确认。只授权可信站点。系统会拦截识别出的支付、删除等高风险操作。
          </p>
        </template>
        <label class="check"
          ><input type="checkbox" v-model="browser.window" />显示独立 Chrome 窗口{{
            browser.mode === 'read' ? '' : '，允许请求我手动登录'
          }}</label
        >
        <p>
          需要 Chrome、Chromium 或 Edge。每次发言独立，结束后清除会话。页面内容与成员截图会交给
          Codex，截图保存在本群。请勿输入敏感资料。
        </p>
        <p class="failed" v-if="browserIssue" role="alert">{{ browserIssue }}</p>
      </template>
    </div>
    <button
      v-if="person && who.id"
      type="button"
      class="plain relation-link"
      :disabled="
        developmentChanged ||
        JSON.stringify(who) !== JSON.stringify(person) ||
        sites !== browser.sites.join('\n')
      "
      :title="
        developmentChanged || JSON.stringify(who) !== JSON.stringify(person)
          ? '请先保存成员修改'
          : '设置本成员监督谁'
      "
      @click="emit('supervise', who.id)"
    >
      <ShieldCheck :size="16" />设置{{ person.name }}的监督关系
    </button>
    <div class="modal-foot">
      <button v-if="who.id" type="button" class="warn plain" @click="confirmRemove = true">
        <Trash2 :size="15" />移出群聊
      </button>
      <span class="space"></span
      ><button type="button" class="btn" @click="emit('close')">取消</button>
      <button
        type="submit"
        class="btn dark"
        :disabled="!!browserIssue || !!missing.length || (!!who.agent && !agent)"
      >
        {{ who.id ? '保存' : '加入群聊' }}
      </button>
    </div>
  </form>
</template>

<style scoped>
.relation-link {
  margin-top: 16px;
  color: var(--accent);
}
.binding-block {
  border-top: 1px solid var(--line);
  margin-top: 16px;
}
.skills {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
  max-height: 148px;
  overflow: auto;
}
.skills .flag {
  display: flex;
  align-items: center;
  gap: 7px;
  margin: 0;
  border: 1px solid var(--line);
  background: white;
  padding: 6px 9px;
  border-radius: 9px;
  font-size: 12px;
  cursor: pointer;
  overflow-wrap: anywhere;
}
.skills .selected {
  background: #fffae8;
  border-color: #e6cb7a;
}
.flag input {
  margin: 0;
  accent-color: #836013;
}
.skill-title {
  display: block;
  margin: 13px 0 8px;
  font-size: 13px;
}
.skill-title small {
  color: #7b7c76;
}
.permissions p,
.agent-info {
  font-size: 12px;
  line-height: 1.5;
}
.permissions p.auto-note {
  border-radius: 10px;
  padding: 10px 12px;
  margin-top: 8px;
  color: #8c2959;
  background: #fff1f7;
  line-height: 1.65;
}
.browser-grant {
  margin-top: 15px;
  border-top: 1px solid var(--line);
}
.browser-grant span,
.auto-actions {
  display: flex;
  align-items: center;
  gap: 7px;
}
.auto-actions {
  gap: 16px;
  flex-wrap: wrap;
}
</style>
