<script setup lang="ts">
import { defineAsyncComponent, onMounted, ref } from 'vue'
import { X } from 'lucide-vue-next'
import type { PdfLocation } from '../api'

defineProps<{ location: PdfLocation }>()
const emit = defineEmits<{ close: [] }>()
const dialog = ref<HTMLDialogElement>()
const PdfReader = defineAsyncComponent(() => import('./PdfReader.vue'))
onMounted(() => dialog.value?.showModal())
</script>

<template>
  <dialog ref="dialog" aria-label="查看 PDF 原页" @close="emit('close')">
    <header>
      <h2>{{ location.title }}</h2>
      <button class="icon-button" autofocus aria-label="关闭原页" @click="dialog?.close()"><X :size="20" /></button>
    </header>
    <details>
      <summary>原文片段 · 第 {{ location.page }} 页<template v-if="location.section"> · {{ location.section }}</template></summary>
      <p>{{ location.excerpt }}</p>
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
details { margin: 6px 0 12px; font-size: 13px; overflow-wrap: anywhere; }
summary { cursor: pointer; color: var(--accent); }
p { padding: 10px; background: var(--field); border-radius: 8px; white-space: pre-wrap; max-height: 18dvh; overflow: auto; margin-top: 8px; }
</style>
