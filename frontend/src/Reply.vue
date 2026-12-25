<script setup lang="ts">
import { computed, ref } from 'vue'
import { Check, Copy, Info, Square, Reply, ChevronDown, Download } from 'lucide-vue-next'
import MarkdownIt from 'markdown-it'
import hljs from 'highlight.js/lib/common'
import DOMPurify from 'dompurify'
import type { Message, Question } from './types'
import { saveBlob } from './types'
import { oneLine, excerpt, sqlBlocks } from './presentation.js'
import Avatar from './Avatar.vue'
import Execution from './Execution.vue'
import SupervisionCheck from './SupervisionCheck.vue'
import LiveStatus from './LiveStatus.vue'
import FileTray from './FileTray.vue'

const props = defineProps<{
  message: Message
  compact?: boolean
  many?: boolean
  questions?: Question[]
}>()
defineEmits<{ stop: []; quote: []; error: [e: unknown]; history: [id: string] }>()
const copied = ref(false)
const more = ref(false)
const m = computed(() => props.message)
const mavenGate = computed(() => m.value.model === 'Maven' && m.value.role === '无人值守验收')
const expanded = ref(false)
const dense = computed(() => !mavenGate.value && oneLine(m.value, props.compact, props.many))
const snippet = computed(() => excerpt(m.value, props.questions))
const fold = computed(
  () =>
    !mavenGate.value &&
    (dense.value || (!!props.compact && (m.value.content.length > 180 || snippet.value.followup))),
)
const time = computed(() =>
  new Date(m.value.created).toLocaleTimeString('zh-CN', {
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }),
)
const md = new MarkdownIt({
  html: false,
  linkify: false,
  breaks: true,
  highlight: (s, lang) => {
    if (lang && hljs.getLanguage(lang) && s.length < 50000)
      return hljs.highlight(s, { language: lang, ignoreIllegals: true }).value
    return ''
  },
}).disable('image')
md.renderer.rules.link_open = (tokens, index, options, env, self) => {
  tokens[index].attrSet('target', '_blank')
  tokens[index].attrSet('rel', 'noopener noreferrer')
  return self.renderToken(tokens, index, options)
}
const html = computed(() =>
  DOMPurify.sanitize(md.render(m.value.content), {
    ADD_ATTR: ['target', 'rel'],
    FORBID_TAGS: ['img', 'svg', 'form', 'style'],
  }),
)
const scripts = computed<string[]>(() => sqlBlocks(m.value, md))
function saveSql(sql: string, index: number) {
  saveBlob(
    new Blob([sql], { type: 'text/plain;charset=utf-8' }),
    m.value.name + '-' + m.value.id + '-' + (index + 1) + '.sql',
  )
}
async function copy() {
  try {
    await navigator.clipboard.writeText(m.value.content)
    copied.value = true
    setTimeout(() => (copied.value = false), 1600)
  } catch {
    window.prompt('复制以下内容', m.value.content)
  }
}
</script>
<template>
  <article v-if="!m.step" class="mine">
    <div class="from">
      <small>{{ m.role }} · {{ time }}</small
      ><b>我</b>
    </div>
    <div class="mine-text">
      <div class="to">{{ m.detail }}</div>
      {{ m.content }}
      <FileTray
        v-if="m.attachments?.length"
        :room="m.room"
        :files="m.attachments"
        :mid="m.id"
        @error="$emit('error', $event)"
      />
    </div>
  </article>
  <SupervisionCheck v-else-if="m.step === 7" :message="m" @stop="$emit('stop')" />
  <article v-else-if="dense && !expanded" class="mini" :id="'reply-' + m.id" tabindex="-1">
    <button
      type="button"
      @click="expanded = true"
      :aria-label="'展开' + m.name + '的回复与执行过程'"
      :aria-expanded="false"
    >
      <Avatar :index="m.avatar" />
      <b>{{ m.name }}{{ m.step === 2 ? ' · 复议' : '' }}</b>
      <span>{{ snippet.text }}</span>
      <small v-if="m.steps?.length">{{ m.steps.length }} 步</small>
      <ChevronDown :size="14" />
    </button>
  </article>
  <article
    v-else
    class="reply"
    :id="'reply-' + m.id"
    tabindex="-1"
    :class="{ working: m.status === 'running' }"
  >
    <Avatar :index="m.avatar" />
    <section>
      <div class="from">
        <b>{{ m.name }}</b><span class="role">{{ m.role }}</span>
        <span v-if="m.step === 2" class="role">复议</span>
        <span v-else-if="m.step === 4" class="role">监督 · 定方向</span>
        <span v-else-if="m.step === 5 || m.step === 6" class="role">
          {{ m.status === 'stopped' ? '已打断' : m.step === 6 ? '纠偏后执行' : '执行' }}
        </span>
        <small>{{ time }}</small>
        <button
          class="plain"
          v-if="m.status === 'running' || m.status === 'queued'"
          @click="$emit('stop')"
          :aria-label="m.step === 4 ? '停止' + m.name + '的监督及依赖执行' : '停止' + m.name"
        >
          <Square :size="12" />{{
            m.step === 4
              ? '停止监督'
              : m.step === 8
                ? '停止本轮'
                : m.step >= 5
                  ? '停止该成员'
                  : '停止'
          }}
        </button>
      </div>
      <Execution
        v-if="m.steps?.length"
        :steps="m.steps"
        :message="m.id"
        :live="m.status === 'running'"
        :room="m.room"
        @history="$emit('history', $event)"
        @error="$emit('error', $event)"
      />
      <div v-if="mavenGate && m.content" class="maven-result" :class="m.status">{{ m.content }}</div>
      <div v-else-if="fold && !expanded" class="answer fold-preview">
        {{ snippet.text }}<span v-if="m.status === 'running'"> …</span>
      </div>
      <div class="answer" v-else-if="m.content">
        <div v-if="m.status === 'running'" class="stream">{{ m.content }}<i></i></div>
        <div v-else class="markdown" v-html="html"></div>
      </div>
      <button
        v-if="fold"
        class="plain expand-answer"
        :aria-expanded="expanded"
        @click="expanded = !expanded"
      >
        {{ expanded ? '收起回复' : '展开原文' }} · {{ m.content.length }} 字{{
          m.status === 'running' ? '，生成中' : ''
        }}
      </button>
      <LiveStatus
        v-if="m.status === 'queued' || (m.status === 'running' && (!m.content || !!m.detail))"
        :message="m"
      />
      <div
        v-else-if="m.detail && (!mavenGate || !m.content.includes(m.detail))"
        class="note"
        :class="{ failed: m.status === 'failed' }"
      >
        {{ m.detail }}
      </div>
      <div class="actions" v-if="m.status !== 'queued' && m.status !== 'running'">
        <button
          class="plain"
          v-for="(sql, i) in scripts"
          :key="i"
          @click="saveSql(sql, i)"
          title="只保存 SQL 文件，不执行"
        >
          <Download :size="14" />保存 SQL{{ scripts.length > 1 ? ' ' + (i + 1) : '' }}
        </button>
        <button
          v-if="m.content"
          @click="copy"
          :aria-label="copied ? '复制成功' : '复制回复'"
          title="复制回复"
        >
          <Check v-if="copied" /><Copy v-else />
        </button>
        <button v-if="m.content" @click="$emit('quote')" aria-label="引用回复" title="引用回复">
          <Reply />
        </button>
        <button
          v-if="m.thread_id"
          @click="more = !more"
          :aria-expanded="more"
          aria-label="查看回复详情"
          title="回复详情"
        >
          <Info />{{ m.chunks }} 段
        </button>
      </div>
      <div class="metadata" v-if="more">
        {{ m.model }}<br />Thread · {{ m.thread_id }}<br />Turn · {{ m.turn_id }}
      </div>
    </section>
  </article>
</template>

<style scoped>
.maven-result {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  overflow: auto;
  max-height: 330px;
  border-radius: 12px;
  padding: 12px 15px;
  margin-top: 12px;
  line-height: 1.75;
  font-size: 14px;
  background: var(--mist);
}
.maven-result.done {
  background: #eef8f2;
  color: #236448;
}
.maven-result.done::first-line {
  font-weight: 650;
}
.maven-result.failed {
  background: #fff2ed;
  color: #963f2c;
}
.mini button {
  width: 100%;
  padding: 7px 8px;
  gap: 10px;
  min-width: 0;
  border-radius: 10px;
  font-size: 13px;
  text-align: left;
  color: #646961;
}
.mini button:hover,
.mini:focus {
  background: var(--mist);
}
.mini .bot {
  flex: none;
  width: 29px;
  height: 29px;
}
.mini b,
.mini span {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.mini b {
  color: #323630;
  max-width: 30%;
  font-weight: 600;
}
.mini span {
  flex: 1;
  min-width: 0;
}
.mini small {
  white-space: nowrap;
  color: var(--muted);
}
.mini + .reply {
  margin-top: 18px;
}
.fold-preview {
  line-height: 1.75;
  color: #424742;
  overflow-wrap: anywhere;
}
.expand-answer {
  margin: 5px 0;
  color: #4a6c99;
  font-size: 12px;
}
</style>
