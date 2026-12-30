<script setup lang="ts">
import { computed, ref } from 'vue'
import { ArchiveRestore, Download, HardDrive, X } from 'lucide-vue-next'
import { api, ApiError } from '../api'
import { displayTitle } from '../libraryIdentity'

interface Summary { papers: number; pdfs: number; pdf_bytes: number; revision: string }
const reasons = {
  id: '同一条目有不同保存版本', pdf: '本机已有相同 PDF', doi: '相同 DOI', arxiv: '相同 arXiv 编号',
  url: '相同论文链接', damaged: '本机 PDF 损坏或缺失',
}
interface Plan extends Summary {
  new: number
  conflicts: number
  damaged: number
  identical: number
  approval: string
  conflict_titles?: { title: string; reason: keyof typeof reasons }[]
}
const props = defineProps<{ disabled: boolean }>()
const emit = defineEmits<{ restored: [] }>()
const dialog = ref<HTMLDialogElement>()
const picker = ref<HTMLInputElement>()
const library = ref<Summary>()
const archive = ref<File>()
const plan = ref<Plan>()
const phase = ref<'loading' | 'inspecting' | 'restoring' | ''>('')
const problem = ref('')
const result = ref('')
const download = computed(() => library.value?.papers
  ? '/api/library/export?format=backup&revision=' + encodeURIComponent(library.value.revision)
  : '')

function size(bytes: number) {
  if (!bytes) return '0 B'
  return bytes < 1024 ** 2 ? Math.ceil(bytes / 1024) + ' KiB' : (bytes / 1024 ** 2).toFixed(1) + ' MiB'
}
function clearFile() {
  archive.value = plan.value = undefined
  if (picker.value) picker.value.value = ''
}
function close() {
  if (phase.value) return
  dialog.value?.close()
  clearFile()
}
async function open() {
  if (dialog.value?.open || props.disabled || phase.value) return
  clearFile()
  library.value = undefined
  problem.value = result.value = ''
  dialog.value?.showModal()
  phase.value = 'loading'
  try {
    library.value = await api<Summary>('/api/library/backup', { cache: 'no-store' })
  } catch (reason) { problem.value = (reason as Error).message }
  finally { phase.value = '' }
}
async function inspect() {
  const file = picker.value?.files?.[0]
  if (!file || phase.value) return
  clearFile()
  problem.value = result.value = ''
  if (!file.size || file.size > 2 * 1024 ** 3) {
    problem.value = '请选择不超过 2 GiB 的非空备份 ZIP。'
    return
  }
  archive.value = file
  phase.value = 'inspecting'
  try {
    plan.value = await api<Plan>('/api/library/restore/preview?conflict_titles=true', {
      method: 'POST', body: file, headers: { 'Content-Type': 'application/zip' },
    })
  } catch (reason) { problem.value = (reason as Error).message }
  finally { phase.value = '' }
}
async function restore() {
  if (!dialog.value?.open || !plan.value?.new || !archive.value || phase.value || props.disabled) return
  phase.value = 'restoring'
  problem.value = ''
  try {
    const saved = await api<Plan>('/api/library/restore', {
      method: 'POST', body: archive.value,
      headers: { 'Content-Type': 'application/zip', 'X-ResearchOS-Backup': plan.value.approval },
    })
    result.value = '已恢复 ' + saved.new + ' 篇，跳过 ' + (saved.identical + saved.conflicts) + ' 篇。'
    library.value = undefined
    emit('restored')
  } catch (reason) {
    if (reason instanceof ApiError && reason.status === 409) library.value = undefined
    problem.value = reason instanceof ApiError && reason.status < 500 && reason.status > 0
      ? reason.message : '未能确认恢复结果。请刷新论文库，重新预览后再决定。'
  } finally {
    clearFile()
    phase.value = ''
  }
}
</script>

<template>
  <button type="button" class="text-button backup-trigger" :disabled="disabled" aria-haspopup="dialog" @click="open">
    <HardDrive :size="15" />备份与恢复
  </button>
  <dialog ref="dialog" class="confirm-dialog backup" aria-labelledby="backup-heading" @cancel.prevent="close">
    <div class="controls-head">
      <h2 id="backup-heading">备份与恢复</h2>
      <button class="icon-button" type="button" aria-label="关闭备份与恢复" :disabled="!!phase" autofocus @click="close">
        <X :size="17" />
      </button>
    </div>
    <p class="muted">仅在本机处理。备份是未加密的 ZIP，包含论文资料、PDF、已保存的笔记和阅读进度。请妥善保管。</p>
    <p v-if="phase === 'loading'" role="status">正在读取本机论文库…</p>
    <section v-if="library" aria-label="当前论文库备份">
      <h3>当前论文库</h3>
      <p>{{ library.papers }} 篇论文 · {{ library.pdfs }} 份 PDF（{{ size(library.pdf_bytes) }}）</p>
      <p class="muted">不包含研究历史、连接配置和缓存。只导出当前保存的版本。</p>
      <a v-if="download && !phase" class="button secondary compact" :href="download" download>
        <Download :size="15" />下载论文库备份
      </a>
    </section>
    <section aria-label="恢复备份">
      <h3>从备份恢复</h3>
      <p class="muted">只添加新条目。论文编号、原文件或记录冲突时，保留当前库的版本。</p>
      <input ref="picker" hidden type="file" aria-label="选择论文库备份" accept=".zip,application/zip" @change="inspect">
      <button class="button secondary compact" type="button" :disabled="!!phase || disabled" @click="picker?.click()">
        <ArchiveRestore :size="15" />选择备份文件
      </button>
      <p v-if="archive" class="file">{{ archive.name }} · {{ size(archive.size) }}</p>
      <p v-if="phase === 'inspecting'" role="status">正在检查清单和 PDF，尚未写入…</p>
      <div v-if="plan" class="restore-plan" role="status">
        <strong>将新增 {{ plan.new }} 篇</strong>
        <span>备份共 {{ plan.papers }} 篇，{{ plan.identical }} 篇相同，{{ plan.conflicts }} 篇冲突。</span>
        <span v-if="plan.damaged">其中 {{ plan.damaged }} 条涉及本机 PDF 损坏或缺失。请先核对原件，恢复会保留现有记录。</span>
      </div>
      <details v-if="plan?.conflict_titles?.length" class="conflicts">
        <summary>查看将跳过的冲突条目（{{ plan.conflict_titles.length }} / {{ plan.conflicts }}）</summary>
        <p class="muted">列出备份中的标题和一个冲突原因，最多显示前 50 条。</p>
        <ul>
          <li v-for="(row, index) in plan.conflict_titles" :key="index">
            <bdi>{{ displayTitle(row.title) }}</bdi>
            <span class="muted">{{ reasons[row.reason] }}</span>
          </li>
        </ul>
      </details>
      <p v-if="result" role="status" class="success">{{ result }}</p>
    </section>
    <p v-if="problem" class="notice danger" role="alert">{{ problem }}</p>
    <div class="control-actions">
      <button class="button secondary" type="button" :disabled="!!phase" @click="close">{{ plan?.new ? '取消' : '完成' }}</button>
      <button v-if="plan?.new" type="button" class="button primary" :disabled="!!phase || disabled" @click="restore">
        {{ phase === 'restoring' ? '正在恢复…' : '确认新增 ' + plan.new + ' 篇' }}
      </button>
    </div>
  </dialog>
</template>

<style scoped>
.backup-trigger { grid-column: 1 / -1; min-height: 24px; }
.backup { width: min(460px, calc(100% - 28px)); max-height: calc(100dvh - 32px); overflow: auto; }
.backup section { margin-top: 17px; padding-top: 15px; border-top: 1px solid var(--line); }
.backup h3 { font-size: 14px; }
.backup p { line-height: 1.6; font-size: 13px; margin-top: 6px; }
.backup section .button { margin-top: 11px; }
.backup .file { overflow-wrap: anywhere; }
.restore-plan { display: grid; gap: 4px; margin-top: 10px; font-size: 13px; padding: 12px; background: var(--tint); border-radius: 9px; }
.restore-plan strong { color: var(--accent); }
.conflicts { margin-top: 12px; font-size: 13px; }
.conflicts summary { color: var(--accent); cursor: pointer; }
.conflicts ul { list-style: none; margin: 7px 0 0; padding: 0; max-height: 175px; overflow: auto; }
.conflicts li { display: grid; gap: 3px; padding: 7px 0; border-top: 1px solid var(--line); overflow-wrap: anywhere; }
.success { color: var(--success); }
</style>
