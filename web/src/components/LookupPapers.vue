<script setup lang="ts">
import { X } from 'lucide-vue-next'
import type { LibraryPaper } from '../api'
import { displayName, displayTitle, type FileLabels } from '../libraryIdentity'

defineProps<{ papers: LibraryPaper[]; fileLabels: FileLabels; disabled?: boolean; lookupOnly?: boolean }>()
const emit = defineEmits<{ remove: [id: string] }>()
</script>

<template>
  <div class="selection" aria-live="polite">
    <button v-for="item in papers" :key="item.id" type="button" :disabled="disabled" :title="displayName(item, fileLabels)"
      :aria-label="'取消选择 ' + displayName(item, fileLabels)" @click="emit('remove', item.id)">
      <span>{{ displayTitle(item.title) }}</span>
      <small v-if="fileLabels.has(item.id)">{{ fileLabels.get(item.id) }}</small>
      <X :size="14" aria-hidden="true" />
    </button>
    <p v-if="!papers.length" class="muted">从论文列表选择带 PDF 的条目。<template v-if="!lookupOnly">选择多篇即可对比研究。</template></p>
  </div>
</template>

<style scoped>
.selection, button { display: flex; align-items: center; gap: 8px; }
.selection { flex-wrap: wrap; }
button { min-width: 0; max-width: 100%; color: var(--accent); background: var(--tint); border-radius: 8px; border: none; padding: 7px 10px; font-size: 13px; }
span { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
small { flex-shrink: 0; max-width: 58%; overflow-wrap: anywhere; font-size: 12px; }
svg { flex-shrink: 0; }
</style>
