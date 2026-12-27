<script setup lang="ts">
import type { Claim } from '../api'

defineProps<{
  claim: Claim
  indexes: Record<string, number>
  pages: Record<string, number | null | undefined>
}>()
const emit = defineEmits<{ evidence: [id: string, jump?: boolean] }>()
</script>

<template>
  <span>{{ claim.text }}</span>
  <span v-for="id in claim.evidence_ids" :key="id" class="citation">
    <button class="cite" :aria-label="`查看引用 ${indexes[id] ?? id}`" @click="emit('evidence', id)">[{{ indexes[id] ?? '·' }}]</button>
    <button v-if="pages[id]" class="text-button" :aria-label="'打开引用 ' + indexes[id] + ' 第 ' + pages[id] + ' 页'"
      @click="emit('evidence', id, true)">第 {{ pages[id] }} 页</button>
  </span>
</template>

<style scoped>
.citation { white-space: nowrap; margin-right: 3px; }
</style>
