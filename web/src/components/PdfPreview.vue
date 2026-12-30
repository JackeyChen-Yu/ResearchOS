<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref } from 'vue'
import { X } from 'lucide-vue-next'
import type { PdfLocation } from '../api'
import LiteralExcerpt from './LiteralExcerpt.vue'
import { excerptDisplay } from '../formulaMetadata'
import { displayTitle } from '../libraryIdentity'

const props = defineProps<{ location: PdfLocation; fileLabel?: string }>()
const folded = computed(() => excerptDisplay(props.location).folded)
const original = ref(false)
const selecting = ref(false)
function checkSelection() {
  const selection = window.getSelection()
  selecting.value = !!selection && !selection.isCollapsed && !!dialog.value && selection.containsNode(dialog.value, true)
}
function toggleOriginal() {
  checkSelection()
  if (!selecting.value) original.value = !original.value
}
const emit = defineEmits<{ close: [] }>()
const dialog = ref<HTMLDialogElement>()
const PdfReader = defineAsyncComponent(() => import('./PdfReader.vue'))
onMounted(() => {
  dialog.value?.showModal()
  if (folded.value) document.addEventListener('selectionchange', checkSelection)
})
onBeforeUnmount(() => document.removeEventListener('selectionchange', checkSelection))
</script>

<template>
  <dialog ref="dialog" aria-label="查看 PDF 原页" @close="emit('close')">
    <header>
      <h2>{{ displayTitle(location.title) }}</h2>
      <span v-if="fileLabel" class="muted">{{ fileLabel }}</span>
      <button class="icon-button" autofocus aria-label="关闭原页" @click="dialog?.close()"><X :size="20" /></button>
    </header>
    <details>
      <summary>原文片段 · 第 {{ location.page }} 页<template v-if="location.section"> · {{ location.section }}</template></summary>
      <button v-if="folded" type="button" class="text-button" :disabled="selecting" :aria-pressed="original"
        @mousedown.prevent @click="toggleOriginal">{{ original ? '折叠公式编码' : '显示原始片段' }}（{{ folded }} 段）</button>
      <p><LiteralExcerpt :location="location" :original="original" /></p>
    </details>
    <PdfReader :paper-id="location.paper_id" :initial-page="location.page" :expected-digest="location.sha256"
      :citation="location.excerpt" />
  </dialog>
</template>

<style scoped>
dialog { width: min(1040px, 96vw); max-height: 94dvh; border: 1px solid var(--edge); background: var(--surface); color: var(--text); border-radius: 16px; padding: 16px; }
dialog::backdrop { background: #10182880; }
header { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
h2 { font-size: 16px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
header .muted { flex-shrink: 0; max-width: 46%; overflow-wrap: anywhere; margin-right: auto; }
details { margin: 6px 0 12px; font-size: 13px; overflow-wrap: anywhere; }
summary { cursor: pointer; color: var(--accent); }
p { padding: 10px; background: var(--field); border-radius: 8px; white-space: pre-wrap; max-height: 18dvh; overflow: auto; margin-top: 8px; }
</style>
