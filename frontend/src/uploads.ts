import { reactive, computed, ref, type Ref } from 'vue'
import { api, type Attachment } from './types'
type Source = { file: File; path: string }
const MiB = 1024 * 1024
const blocked =
  /^(?:\.|(?:node_modules|__pycache__|venv|dist|target|vendor|build|coverage|pods|deriveddata)$)/i
const eligible = (path: string) => !path.split('/').some((part) => blocked.test(part))
async function walk(entry: FileSystemEntry, files: Source[], prefix = '') {
  const path = prefix + entry.name
  if (!eligible(path)) return
  if (files.length > 100) return
  if (entry.isFile) {
    const file = await new Promise<File>((resolve, reject) =>
      (entry as FileSystemFileEntry).file(resolve, reject),
    )
    files.push({ file, path })
  } else if (entry.isDirectory) {
    const reader = (entry as FileSystemDirectoryEntry).createReader()
    while (files.length <= 100) {
      const items = await new Promise<FileSystemEntry[]>((res, rej) => reader.readEntries(res, rej))
      if (!items.length) break
      for (const item of items) await walk(item, files, path + '/')
    }
  }
}
export function useUploads(room: Ref<number>, pending: Ref<boolean>, error: (e: unknown) => void) {
  const drafts = reactive<Record<number, Attachment[]>>({})
  const staged = computed(() => drafts[room.value] || [])
  const progress = reactive<Record<number, string>>({})
  const uploading = computed(() => progress[room.value] || '')
  const drag = ref(false)
  const photos = ref<HTMLInputElement>(),
    documents = ref<HTMLInputElement>(),
    folders = ref<HTMLInputElement>()
  async function add(id: number, items: Source[]) {
    if (!id || pending.value || progress[id]) return
    const accepted = items.filter(({ path }) => eligible(path))
    if (!accepted.length) {
      error('没有可以上传的文件，已跳过隐藏文件和依赖目录')
      return
    }
    if (!drafts[id]) drafts[id] = []
    const list = drafts[id]
    if (accepted.length + list.length > 100) {
      error('每条消息最多 100 个文件，请缩小范围后重试')
      return
    }
    if (
      accepted.some((i) => i.file.size > 20 * MiB) ||
      accepted.reduce((n, i) => n + i.file.size, 0) + list.reduce((n, f) => n + f.size, 0) > 64 * MiB
    ) {
      error('单个文件最大 20 MB，本轮合计最大 64 MB')
      return
    }
    let failures = items.length - accepted.length,
      reason = ''
    try {
      for (const [index, { file, path }] of accepted.entries()) {
        progress[id] = '正在上传 ' + (index + 1) + ' / ' + accepted.length
        const form = new FormData()
        form.append('file', file, file.name)
        form.append('path', path)
        try {
          list.push(await api('/rooms/' + id + '/attachments', 'POST', form))
        } catch (e) {
          failures++
          reason = (e as Error).message
          if (reason.includes('登录')) break
        }
      }
      if (failures) error('已跳过 ' + failures + ' 项。' + (reason || '隐藏文件和依赖目录不上传'))
    } finally {
      delete progress[id]
    }
  }
  async function pick(e: Event) {
    const input = e.target as HTMLInputElement
    const files = Array.from(input.files || [], (file) => ({
      file,
      path: file.webkitRelativePath || file.name,
    }))
    input.value = ''
    if (files.length) await add(room.value, files)
  }
  async function paste(e: ClipboardEvent) {
    const files = Array.from(e.clipboardData?.files || [])
    if (files.length) {
      e.preventDefault()
      await add(
        room.value,
        files.map((file) => ({ file, path: file.name })),
      )
    }
  }
  async function drop(e: DragEvent) {
    drag.value = false
    const data = e.dataTransfer
    const id = room.value
    if (!data || !id || pending.value || progress[id]) return
    const list: Source[] = []
    const entries = Array.from(data.items || [], (item) => item.webkitGetAsEntry?.()).filter(
      (i): i is FileSystemEntry => !!i,
    )
    const plain = Array.from(data.files || [])
    try {
      if (entries.length) {
        progress[id] = '正在检查文件夹…'
        for (const entry of entries) await walk(entry, list)
        delete progress[id]
      } else for (const file of plain) list.push({ file, path: file.webkitRelativePath || file.name })
      await add(id, list)
    } catch (e) {
      delete progress[id]
      error(e)
    }
  }
  async function remove(f: Attachment) {
    const id = room.value
    if (pending.value || progress[id]) return
    try {
      await api('/rooms/' + id + '/attachments/' + f.id, 'DELETE')
      drafts[id] = drafts[id].filter((item) => item.id !== f.id)
    } catch (e) {
      error(e)
    }
  }
  function sent(id: number) {
    delete drafts[id]
  }
  return { staged, uploading, photos, documents, folders, drag, pick, paste, drop, remove, sent }
}
