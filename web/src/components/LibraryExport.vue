<script setup lang="ts">
import { onBeforeUnmount, ref, shallowRef } from 'vue'
import { FileDown, NotebookText } from 'lucide-vue-next'
import { api, type LibraryPaper } from '../api'
import { exportRevision } from '../libraryExport'

const props = defineProps<{ papers: LibraryPaper[]; disabled: boolean; settle: () => Promise<boolean> }>()
const emit = defineEmits<{ refresh: [] }>()
const dialog = ref<HTMLDialogElement>()
const link = ref<HTMLAnchorElement>()
const format = ref<'ris' | 'md'>('ris')
const error = ref('')
const checking = shallowRef<AbortController>()

function review(value: 'ris' | 'md') {
  if (dialog.value?.open || props.disabled) return
  format.value = value
  error.value = ''
  dialog.value?.showModal()
}
function close() {
  checking.value?.abort()
  checking.value = undefined
  dialog.value?.close()
}
onBeforeUnmount(close)

async function download() {
  if (!dialog.value?.open || props.disabled || checking.value || error.value) return
  const controller = new AbortController()
  checking.value = controller
  const { signal } = controller
  try {
    // Include a final scroll position which may still be saving after leaving the reader.
    if (!await props.settle() || props.disabled) throw new Error('请先核对论文和未保存的修改。')
    if (signal.aborted) return
    const revision = await exportRevision(props.papers)
    const result = await api<{ papers: number }>('/api/library/export/preview?revision=' + revision, {
      signal, cache: 'no-store',
    })
    if (signal.aborted || !dialog.value?.open || !link.value) return
    if (props.disabled || result.papers !== props.papers.length) throw new Error('论文库已变化，请刷新后重新确认。')
    // Keep the original same-origin download route for the native save panel.
    link.value.href = '/api/library/export?format=' + format.value + '&revision=' + revision
    link.value.click()
    link.value.removeAttribute('href')
    close()
  } catch (reason) {
    if (!signal.aborted) error.value = (reason as Error).message
  } finally {
    if (checking.value === controller) checking.value = undefined
  }
}
</script>

<template>
  <button class="text-button" type="button" :disabled="disabled" aria-haspopup="dialog" @click="review('ris')">
    <FileDown :size="15" />导出清单
  </button>
  <button class="text-button" type="button" :disabled="disabled" aria-haspopup="dialog" @click="review('md')">
    <NotebookText :size="15" />导出笔记
  </button>
  <dialog ref="dialog" class="confirm-dialog" aria-labelledby="export-title" aria-describedby="export-scope"
    @cancel.prevent="close">
    <h2 id="export-title">{{ format === 'ris' ? '导出 RIS 清单' : '导出 Markdown 笔记' }}</h2>
    <p id="export-scope">将导出<strong>全部 {{ papers.length }} 篇论文</strong>的资料和<strong>已保存的阅读笔记</strong>，包括筛选范围外的论文。</p>
    <p class="muted">{{ format === 'ris' ? '清单还包含标签和摘要摘录。' : '文件还包含标签和阅读进度。' }}不含 PDF 文件。分享前请检查私人内容。</p>
    <p v-if="error" class="notice danger" role="alert">{{ error }}</p>
    <div class="control-actions">
      <button class="button secondary" type="button" autofocus @click="close">取消</button>
      <button v-if="error" class="button secondary" type="button" :disabled="disabled"
        @click="close(); emit('refresh')">刷新论文库</button>
      <button v-else class="button primary" type="button" :disabled="disabled || !!checking" @click="download">
        {{ checking ? '正在核对版本…' : '确认导出' }}
      </button>
    </div>
    <a ref="link" hidden download></a>
  </dialog>
</template>
