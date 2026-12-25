<script setup lang="ts">
import { computed, ref } from 'vue'
import {
  ArrowLeft,
  Check,
  FileText,
  ListChecks,
  MessageCircleQuestion,
  Mic2,
  PenLine,
  ShieldCheck,
  Sparkles,
} from 'lucide-vue-next'
import type { Member } from './types'
import type { Meeting, Mode, Selection } from './meetingTypes'
import { modeKeys, modes } from './meetingTypes'
import { isPerson } from './voiceGroups.js'
import Avatar from './Avatar.vue'

const props = defineProps<{ record: Meeting; members: Member[]; initial?: Selection; busy: boolean }>()
const emit = defineEmits<{ back: []; generate: [data: Selection] }>()
const icons = { minutes: FileText, actions: ListChecks, question: MessageCircleQuestion }
const mode = ref<Mode>(props.initial?.mode ?? 'minutes')
const prompt = ref(props.initial?.question || '')
const people = props.record.speakers.filter(isPerson)
const speakerIds = people.map((s) => s.id)
const ignored = props.record.segments.filter((s) => !speakerIds.includes(s.speaker)).length
const writerIds = props.members.map((s) => s.id)
const speakers = ref<number[]>(
  props.initial?.speakers.filter((i) => speakerIds.includes(i)) ?? speakerIds.slice(),
)
const writers = ref<number[]>(props.initial?.writers.filter((i) => writerIds.includes(i)) ?? [])
const counts = computed(() => {
  const map = new Map<number, number>()
  for (const s of props.record.segments) if (s.text) map.set(s.speaker, (map.get(s.speaker) ?? 0) + 1)
  return map
})
const lines = computed(() => speakers.value.reduce((s, id) => s + (counts.value.get(id) ?? 0), 0))
const invalid = computed(
  () =>
    !lines.value ||
    !writers.value.length ||
    writers.value.length > 10 ||
    (mode.value === 'question' && !prompt.value.trim()),
)
function toggle(list: number[], id: number, event: Event) {
  const checked = (event.target as HTMLInputElement).checked
  const index = list.indexOf(id)
  if (checked && index < 0) list.push(id)
  if (!checked && index >= 0) list.splice(index, 1)
}
function submit() {
  if (invalid.value || props.busy) return
  emit('generate', {
    mode: mode.value,
    speakers: speakers.value,
    writers: writers.value,
    question: prompt.value.trim(),
    revision: props.record.revision,
  })
}
</script>

<template>
  <div class="mw">
    <div class="mw-top">
      <h2>{{ record.title }}</h2>
      <div class="mt-tabs" aria-label="整理方式">
        <button v-for="m of modeKeys" :key="m" :aria-pressed="mode === m" @click="mode = m">
          <component :is="icons[m]" :size="15" />{{ modes[m] }}
        </button>
      </div>
    </div>
    <div class="mw-layout">
      <section>
        <div class="mw-title">
          <Mic2 :size="18" />
          <h3>采用谁的发言</h3>
          <button
            class="mt-text"
            @click="speakers = speakers.length === speakerIds.length ? [] : speakerIds.slice()"
          >
            {{ speakers.length === speakerIds.length ? '清空' : '全选' }}
          </button>
        </div>
        <p>
          {{ ignored ? '已排除待确认及背景声音，共 ' + ignored + ' 段' : '只使用勾选者已经校对的文字' }}
        </p>
        <div class="mw-list">
          <label v-for="s in people" :key="s.id" :class="{ active: speakers.includes(s.id) }">
            <input
              type="checkbox"
              :checked="speakers.includes(s.id)"
              @change="toggle(speakers, s.id, $event)"
              :value="s.id"
              :aria-label="'采用' + s.name + '的发言'"
            />
            <i class="mw-person">{{ s.name.slice(0, 1) }}</i>
            <span
              ><b>{{ s.name }}</b
              ><small v-if="s.role">{{ s.role }}</small></span
            >
            <small>{{ counts.get(s.id) || 0 }} 段</small>
            <i class="mw-check"><Check v-if="speakers.includes(s.id)" :size="13" /></i>
          </label>
        </div>
      </section>
      <section>
        <div class="mw-title">
          <PenLine :size="18" />
          <h3>请哪位成员整理</h3>
          <button
            v-if="writerIds.length <= 10 && writerIds.length"
            class="mt-text"
            @click="writers = writers.length === writerIds.length ? [] : writerIds.slice()"
          >
            {{ writers.length === writerIds.length ? '清空' : '全选' }}
          </button>
        </div>
        <p>可以选多位成员，各自独立整理</p>
        <div class="mw-list">
          <label v-for="m in members" :key="m.id" :class="{ active: writers.includes(m.id) }">
            <input
              type="checkbox"
              :checked="writers.includes(m.id)"
              @change="toggle(writers, m.id, $event)"
              :value="m.id"
              :aria-label="'请' + m.name + '整理'"
            />
            <Avatar :index="m.avatar" />
            <span
              ><b>{{ m.name }}</b
              ><small>{{ m.role }}</small></span
            >
            <i class="mw-check"><Check v-if="writers.includes(m.id)" :size="13" /></i>
          </label>
          <p v-if="!members.length" class="mt-empty">请回到群聊，添加至少一位成员后再整理。</p>
        </div>
      </section>
    </div>
    <div class="mw-ask">
      <textarea
        v-model="prompt"
        maxlength="1500"
        rows="2"
        :aria-label="mode === 'question' ? '会议问题' : '整理偏好'"
        :placeholder="
          mode === 'question'
            ? '想了解什么？例如，谁负责验收，什么时候交付？'
            : mode === 'actions'
              ? '选填，例如只列小林负责的事项和截止时间'
              : '选填，例如重点整理技术方案、最终决定和未解决的分歧'
        "
      ></textarea>
      <small
        ><ShieldCheck :size="14" />仅将所选发言、标注和你的要求发给
        Codex。原声留在本机，整理期间不调用操作工具。</small
      >
    </div>
    <footer class="mt-footer">
      <button class="mt-btn" @click="emit('back')" :disabled="busy">
        <ArrowLeft :size="15" />返回校对
      </button>
      <span class="mw-summary"
        >{{ speakers.length }} 位讲话人 · {{ lines }} 段发言 · {{ writers.length }} 位成员</span
      >
      <button class="mt-primary" :disabled="busy || invalid" @click="submit">
        <Sparkles :size="15" />{{ mode === 'question' ? '发送问题' : '开始整理' }}
      </button>
    </footer>
  </div>
</template>

<style scoped>
.mw {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
}
.mw-top,
.mw-title,
.mw-list label,
.mw-ask small {
  display: flex;
  align-items: center;
  gap: 10px;
}
.mw-top {
  padding: 18px 26px 12px;
  justify-content: space-between;
}
.mw-top h2 {
  font-size: 18px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.mw-layout {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 16px;
  padding: 4px 26px 14px;
  min-height: 0;
  flex: 1;
}
.mw-layout section {
  border: 1px solid #ece7ea;
  border-radius: 14px;
  padding: 16px 14px 7px;
  min-height: 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
}
.mw-title {
  padding: 0 3px;
}
.mw-title > svg {
  color: var(--accent);
}
.mw-title button {
  margin-left: auto;
}
.mw-layout section > p {
  font-size: 12px;
  color: #80767c;
  margin: 3px 0 12px;
  padding-left: 3px;
}
.mw-list {
  overflow: auto;
}
.mw-list label {
  position: relative;
  cursor: pointer;
  border: 1px solid #efe9ec;
  border-radius: 11px;
  padding: 10px 12px;
  margin-bottom: 8px;
  background: white;
}
.mw-list label:hover {
  border-color: #eec5d8;
}
.mw-list label:focus-within {
  outline: 2px solid var(--accent);
  outline-offset: -2px;
}
.mw-list label.active {
  background: #fff6fa;
  border-color: #f0c3d9;
}
.mw-list input {
  position: absolute;
  opacity: 0;
  inset: 0;
  cursor: pointer;
  width: 100%;
  height: 100%;
  margin: 0;
}
.mw-list span {
  display: grid;
  flex: 1;
  min-width: 0;
}
.mw-list span > * {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.mw-person,
.mw-list .bot,
.mw-check {
  display: inline-grid;
  place-items: center;
  width: 34px;
  height: 34px;
  border-radius: 50%;
  font-style: normal;
  flex-shrink: 0;
}
.mw-person {
  background: #f4ebf3;
  color: #99476e;
  font-weight: 600;
}
.mw-list label:nth-child(2n) .mw-person {
  background: #e7eefc;
  color: #506fa9;
}
.mw-check {
  width: 18px;
  height: 18px;
  border: 1px solid #dcd6d9;
  border-radius: 5px;
}
.active .mw-check {
  color: white;
  background: var(--accent);
  border-color: var(--accent);
}
.mw-ask {
  padding: 0 26px 14px;
}
.mw-ask textarea {
  display: block;
  width: 100%;
  border: 1px solid #e6dfe3;
  border-radius: 10px;
  padding: 9px 12px;
  resize: vertical;
  max-height: 115px;
}
.mw-ask small {
  gap: 5px;
  margin-top: 7px;
}
.mw-summary {
  flex: 1;
  text-align: right;
  font-size: 12px;
  color: #726771;
}
@media (max-width: 820px), (max-height: 660px) {
  .mw-layout {
    padding: 2px 14px 8px;
    gap: 10px;
  }
  .mw-top {
    padding: 10px 14px;
  }
  .mw-layout section {
    padding: 10px;
  }
  .mw-layout section > p {
    margin: 2px 0 6px;
  }
  .mw-list label {
    padding: 6px 10px;
  }
  .mw-ask {
    padding: 0 14px 10px;
  }
  .mw-ask small {
    font-size: 11px;
  }
}
</style>
