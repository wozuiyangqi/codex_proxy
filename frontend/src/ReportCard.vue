<script setup lang="ts">
import { ref, computed } from 'vue'
import { Download, LoaderCircle, ChevronDown, CornerUpRight, FileText } from 'lucide-vue-next'
import { download, bytes, type Message, type Question } from './types'
const props = defineProps<{ origin: Message }>()
const emit = defineEmits<{ error: [e: unknown]; answer: [q: Question] }>()
const pending = ref(false),
  show = ref(false)
const report = computed(() => props.origin.report!)
const preparing = computed(() => ['preparing', 'planning'].includes(report.value.status))
async function save() {
  if (pending.value) return
  pending.value = true
  try {
    const m = props.origin
    const title = m.content.trim().replace(/\s+/g, ' ').slice(0, 30)
    await download(
      '/rooms/' + m.room + '/reports/' + m.batch + '.docx',
      (title || 'GPTBot-讨论') + '-' + m.batch.slice(0, 6) + '.docx',
    )
  } catch (e) {
    emit('error', e)
  } finally {
    pending.value = false
  }
}
</script>
<template>
  <section
    class="report"
    v-if="
      report &&
      report.status !== 'inline' &&
      (!preparing || report.predicted || report.status === 'preparing')
    "
  >
    <div class="paper">
      <div class="sheet"><FileText :size="23" stroke-width="1.7" /></div>
      <div class="caption">
        <b>{{
          report.status === 'planning'
            ? report.output === 'word'
              ? '本轮将整理为 Word'
              : '预计回复较长，已开启精简预览'
            : report.status === 'preparing'
              ? '正在整理 Word 文档'
              : report.status === 'error'
                ? '文档生成失败，可重新下载'
                : '本轮讨论记录.docx'
        }}</b>
        <small v-if="report.status === 'planning'">{{
          report.output === 'word' ? '全部成员完成后即可下载' : '回复结束后按实际长度决定是否生成 Word'
        }}</small>
        <small v-else
          >{{ report.replies }} 份回复 · {{ report.chars }} 字{{
            report.size ? ' · ' + bytes(report.size) : ''
          }}{{ report.partial ? ' · 含未完成回复' : '' }}</small
        >
      </div>
      <LoaderCircle v-if="preparing" class="loading-doc" :size="18" />
      <button
        v-else
        class="download"
        title="下载 Word"
        aria-label="下载 Word"
        :disabled="pending"
        @click="save"
      >
        <Download :size="15" /><span>{{ pending ? '下载中' : '下载 Word' }}</span>
      </button>
    </div>
    <div v-if="!preparing && report.questions?.length" class="follow">
      <div class="follow-head">
        <b>想问你</b>
        <button v-if="report.questions.length > 1" @click="show = !show" class="plain">
          {{ show ? '收起' : '还有 ' + (report.questions.length - 1) + ' 个问题'
          }}<ChevronDown :size="14" />
        </button>
      </div>
      <button
        v-for="q in report.questions.slice(0, show ? undefined : 1)"
        :key="q.name + q.text"
        class="question"
        @click="emit('answer', q)"
        title="引用问题并继续回答"
      >
        <span
          ><small>{{ q.name }}</small> {{ q.text }}</span
        ><CornerUpRight :size="15" />
      </button>
    </div>
  </section>
</template>
<style scoped>
.report {
  margin: 10px 0 27px 46px;
  border: 1px solid #dfe4ea;
  border-radius: 15px;
  overflow: hidden;
  background: #fbfcfe;
}
.paper {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 14px;
}
.sheet {
  width: 40px;
  height: 45px;
  display: grid;
  place-items: center;
  background: #e2edff;
  color: #2960ad;
  border-radius: 10px;
  flex-shrink: 0;
}
.caption {
  flex: 1;
  min-width: 0;
}
.caption b {
  font-size: 14px;
}
.caption small {
  display: block;
  font-size: 12px;
  color: #707883;
  margin-top: 2px;
}
.download {
  background: #285fad;
  color: white;
  padding: 8px 12px;
  font-size: 13px;
  border-radius: 9px;
  white-space: nowrap;
}
.download:hover {
  background: #225199;
}
.loading-doc {
  animation: rotating 1s linear infinite;
  color: #5281b8;
}
@keyframes rotating {
  to {
    transform: rotate(360deg);
  }
}
.follow {
  border-top: 1px solid #e7ebf0;
  background: white;
  padding: 12px 16px;
}
.follow-head,
.question {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
}
.follow-head b {
  font-size: 13px;
}
.question {
  font-size: 13px;
  line-height: 1.7;
  text-align: left;
  padding: 7px 0 2px;
  width: 100%;
  overflow-wrap: anywhere;
}
.question small {
  color: #526884;
}
.question svg {
  color: var(--muted);
}
.question:hover {
  color: #285fad;
}
@media (max-width: 580px) {
  .report {
    margin-left: 0;
  }
  .download span {
    display: none;
  }
  .paper {
    gap: 8px;
    padding: 12px;
  }
  .caption b {
    font-size: 13px;
  }
}
</style>
