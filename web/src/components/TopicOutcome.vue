<script setup lang="ts">
import { FileSearch, TriangleAlert } from 'lucide-vue-next'
import type { topicOutcome } from '../topicOutcome'

defineProps<{ outcome: NonNullable<ReturnType<typeof topicOutcome>> }>()
</script>

<template>
  <section class="outcome" aria-label="主题检索结果">
    <component :is="outcome.failed ? TriangleAlert : FileSearch" :size="17" aria-hidden="true" />
    <div>
      <h3>{{ outcome.title }}</h3>
      <p v-if="outcome.reasons.length" class="causes">{{ outcome.reasons.join('、') }}</p>
      <p>{{ outcome.note }}<template v-if="outcome.skipped">已跳过模型写作和核验。</template></p>
      <p>{{ outcome.next }}提交前请核对新任务的预算。</p>
    </div>
  </section>
</template>

<style scoped>
.outcome {
  display: flex; gap: 9px; margin: 12px 20px; padding: 12px 14px; border-radius: 10px;
  font-size: 13px; line-height: 1.55; background: var(--field); overflow-wrap: anywhere;
}
svg { color: var(--accent); flex: none; margin-top: 2px; }
h3 { font-size: 14px; }
p { color: var(--muted); margin-top: 3px; }
.causes { color: var(--warning); }
@media (max-width: 700px) { .outcome { margin-inline: 14px; } }
</style>
