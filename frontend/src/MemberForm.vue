<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { Check, ShieldCheck, Trash2, X } from 'lucide-vue-next'
import type { Account, Member, Catalog } from './types'
import Avatar from './Avatar.vue'

const props = defineProps<{
  person: Member | null
  account: Account | null
  count: number
  catalog: Catalog
  workspace: string
  owner: boolean
}>()
const emit = defineEmits<{
  close: []
  supervise: [id: number]
  save: [member: Member]
  remove: [member: Member]
}>()
const who = reactive<Member>(
  props.person
    ? { ...props.person, skills: [...props.person.skills] }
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
      },
)
const agent = computed(() => props.catalog.agents.find((p) => p.name === who.agent))
const missing = computed(() =>
  who.skills.filter((k) => !props.catalog.skills.some((s) => s.name === k)),
)
const choices = computed(
  () => props.account?.models.find((m) => (who.model ? m.id === who.model : m.default))?.efforts || [],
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
  <form v-else @submit.prevent="emit('save', who)">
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
              agent?.effort ? '跟随 Agent · ' + (labels[agent.effort] || agent.effort) : '跟随 Codex'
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
        保存后，这位成员可直接创建目录、新建或修改文本文件，无需逐次确认。修改前自动备份，可在「工作区 →
        修改记录」回滚。
        <strong v-if="who.access === 'develop'"
          >还可以在无网络的临时副本中直接编译 Python、运行 Python 或 Node
          测试。仅对可信项目开启。</strong
        >
        <template v-else>不授予删除文件或运行命令的权限。</template>
      </p>
      <label class="check" v-if="workspace && !['none', 'develop'].includes(who.access)"
        ><input type="checkbox" v-model="who.tests" />允许申请隔离测试，每次运行前确认</label
      >
    </div>
    <button
      v-if="person && who.id"
      type="button"
      class="plain relation-link"
      :disabled="JSON.stringify(who) !== JSON.stringify(person)"
      :title="JSON.stringify(who) !== JSON.stringify(person) ? '请先保存成员修改' : '设置本成员监督谁'"
      @click="emit('supervise', who.id)"
    >
      <ShieldCheck :size="16" />设置{{ person.name }}的监督关系
    </button>
    <div class="modal-foot">
      <button v-if="who.id" type="button" class="warn plain" @click="confirmRemove = true">
        <Trash2 :size="15" />移出群聊
      </button>
      <span class="space"></span><button type="button" class="btn" @click="emit('close')">取消</button>
      <button type="submit" class="btn dark" :disabled="!!missing.length || (!!who.agent && !agent)">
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
</style>
