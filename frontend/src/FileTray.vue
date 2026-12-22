<script setup lang="ts">
import { computed, ref, onBeforeUnmount, watch } from 'vue'
import {
  X,
  Download,
  Files,
  FileText,
  FolderDown,
  Image as ImageIcon,
  ChevronDown,
} from 'lucide-vue-next'
import { bytes, download, blob, type Attachment } from './types'
const props = defineProps<{ room: number; files: Attachment[]; mid?: number; disabled?: boolean }>()
const emit = defineEmits<{ remove: [f: Attachment]; error: [e: unknown] }>()
const base = computed(() => '/rooms/' + props.room)
const previews = ref<Record<string, string>>({})
const queue = new Set<string>()
const opened = ref<Attachment | null>(null),
  previewText = ref(''),
  expanded = ref(false)
const dialog = ref<HTMLDialogElement>()
const count = computed(() => (props.mid ? 6 : 5))
const visible = computed(() => (expanded.value ? props.files : props.files.slice(0, count.value)))
let unmounted = false
const fileUrl = (f: Attachment) => base.value + '/attachments/' + f.id
async function image(f: Attachment) {
  if (previews.value[f.id] || queue.has(f.id)) return
  queue.add(f.id)
  try {
    const data = await blob(fileUrl(f) + '?preview=true')
    if (!unmounted && props.files.some((item) => item.id === f.id))
      previews.value[f.id] = URL.createObjectURL(data)
  } catch {
    /* An unavailable preview must not prevent another download. */
  } finally {
    queue.delete(f.id)
  }
}
watch(
  () => visible.value.map((f) => f.id).join(','),
  () => {
    for (const f of visible.value) if (f.kind === 'image') void image(f)
    for (const id in previews.value)
      if (!props.files.some((f) => f.id === id)) {
        URL.revokeObjectURL(previews.value[id])
        delete previews.value[id]
      }
  },
  { immediate: true },
)
onBeforeUnmount(() => {
  unmounted = true
  Object.values(previews.value).forEach((url) => URL.revokeObjectURL(url))
})
async function open(f: Attachment) {
  if (f.kind === 'binary') return save(f)
  opened.value = f
  previewText.value = '正在读取…'
  dialog.value?.showModal()
  try {
    if (f.kind === 'text') {
      const result = await (await blob(fileUrl(f) + '?preview=true')).text()
      if (opened.value?.id === f.id) previewText.value = result
    } else {
      await image(f)
      previewText.value = '图片预览暂不可用'
    }
  } catch (e) {
    previewText.value = (e as Error).message
  }
}
function save(f: Attachment) {
  return download(fileUrl(f), f.path.split('/').at(-1) || '附件').catch((e) => emit('error', e))
}
function zip() {
  download(
    base.value + '/messages/' + props.mid + '/files.zip',
    'GPTBot-附件-' + props.mid + '.zip',
  ).catch((e) => emit('error', e))
}
</script>
<template>
  <div class="filetray" v-if="files.length" :class="{ staged: !mid }">
    <div class="file-list">
      <div class="fileitem" v-for="file in visible" :key="file.id">
        <button
          type="button"
          class="openfile"
          @click="open(file)"
          :title="file.path + ' · ' + file.note"
        >
          <img v-if="previews[file.id]" :src="previews[file.id]" alt="" />
          <span class="filetype" v-else
            ><component
              :is="file.kind === 'text' ? FileText : file.kind === 'image' ? ImageIcon : Files"
              :size="18"
          /></span>
          <span class="description"
            ><span>{{ file.path.split('/').at(-1) }}</span
            ><small
              >{{ bytes(file.size) }}
              {{ file.kind === 'binary' ? '仅保存' : file.note.startsWith('仅提取') ? '已截断' : ''
              }}{{
                file.path.includes('/') ? ' · ' + file.path.slice(0, file.path.lastIndexOf('/')) : ''
              }}</small
            ></span
          >
        </button>
        <button
          v-if="!mid"
          type="button"
          :disabled="disabled"
          :aria-label="'移除 ' + file.path"
          @click="emit('remove', file)"
        >
          <X :size="15" />
        </button>
        <button
          type="button"
          v-else
          :aria-label="'下载 ' + file.path"
          title="下载原件"
          @click="save(file)"
        >
          <Download :size="15" />
        </button>
      </div>
    </div>
    <div
      class="summary"
      v-if="files.length > count || (mid && (files.length > 1 || files[0].path.includes('/')))"
    >
      <button type="button" v-if="files.length > count" @click="expanded = !expanded">
        <ChevronDown :size="14" />{{ expanded ? '收起' : '查看全部 ' + files.length + ' 个文件' }}
      </button>
      <button type="button" @click="zip" v-if="mid"><FolderDown :size="15" />打包下载</button>
    </div>
    <dialog ref="dialog" @click.self="dialog?.close()" @close="opened = null">
      <section v-if="opened">
        <div class="modal-head">
          <b>{{ opened.path }}</b><span class="space"></span
          ><button class="icon" @click="save(opened)" aria-label="下载原件"><Download /></button
          ><button class="icon" @click="dialog?.close()" aria-label="关闭预览"><X /></button>
        </div>
        <img class="full" v-if="previews[opened.id]" :src="previews[opened.id]" :alt="opened.path" />
        <pre v-else>{{ previewText }}</pre>
      </section>
    </dialog>
  </div>
</template>
<style scoped>
.filetray {
  margin-top: 9px;
  white-space: normal;
  min-width: 0;
}
.file-list {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
  max-height: 220px;
  overflow: auto;
}
.staged .file-list {
  max-height: 124px;
}
.fileitem {
  display: flex;
  align-items: center;
  gap: 4px;
  width: 210px;
  max-width: 100%;
  border: 1px solid #d4d7cf90;
  border-radius: 11px;
  background: #ffffffed;
  padding: 6px 8px;
}
.staged .fileitem {
  background: var(--mist);
  width: 185px;
}
.fileitem:hover {
  border-color: #c4c6be;
}
.openfile {
  flex: 1;
  min-width: 0;
  text-align: left;
}
.openfile img,
.filetype {
  width: 37px;
  height: 37px;
  object-fit: cover;
  border-radius: 7px;
  flex: none;
}
.filetype {
  display: grid;
  place-items: center;
  color: #5273a1;
  background: #e8eff9;
}
.description {
  display: grid;
  min-width: 0;
  flex: 1;
  line-height: 1.5;
  font-size: 12px;
  color: #30352e;
}
.description span,
.description small {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  text-align: left;
  unicode-bidi: plaintext;
}
.description small {
  font-size: 11px;
  color: var(--muted);
}
.summary {
  margin: 7px 2px 0;
  display: flex;
  justify-content: flex-end;
  gap: 12px;
  color: #795815;
  font-size: 12px;
}
dialog {
  width: min(820px, 94vw);
  padding: 0;
}
dialog section {
  padding: 20px;
  min-width: 0;
  text-align: left;
}
dialog b {
  overflow-wrap: anywhere;
}
pre {
  font:
    13px/1.75 ui-monospace,
    monospace;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  max-height: 65vh;
  overflow: auto;
}
.full {
  display: block;
  max-width: 100%;
  max-height: 68vh;
  margin: auto;
  border-radius: 10px;
}
</style>
