<script setup lang="ts">
import { computed, ref, useId } from 'vue'
import { ChevronDown, Copy } from 'lucide-vue-next'
import type { Card, Report } from '../api'
import { citationLocations, citationText } from '../citationActions'

const props = defineProps<{ card: Card; sections: Report['sections']; fileLabel?: string }>()
const emit = defineEmits<{ jump: [position: string] }>()
const locations = computed(() => citationLocations(props.sections, props.card.evidence.evidence_id))
const text = computed(() => citationText(props.card, props.fileLabel))
const state = ref<'busy' | 'copied' | 'manual'>()
const expanded = ref(false)
const linksId = useId()

async function copyCitation() {
  if (!text.value || state.value === 'busy') return
  state.value = 'busy'
  try {
    await navigator.clipboard.writeText(text.value)
    state.value = 'copied'
  } catch {
    state.value = 'manual'
  }
}
</script>

<template>
  <div v-if="locations.length || text" class="citation-actions">
    <div class="control-actions">
      <button v-if="text" type="button" class="text-button" :disabled="state === 'busy'"
        @mousedown.prevent @click="copyCitation">
        <Copy :size="14" aria-hidden="true" />复制引文及出处
      </button>
      <button v-if="locations.length" type="button" class="text-button" :aria-expanded="expanded"
        :aria-controls="linksId" @click="expanded = !expanded">
        正文引用位置 · {{ locations.length }} <ChevronDown :size="14" aria-hidden="true" />
      </button>
    </div>
    <p v-if="state === 'copied'" class="muted" role="status">已复制引文及出处，未包含上下文。</p>
    <template v-else-if="state === 'manual'">
      <p class="muted" role="status">无法直接写入剪贴板。请在下框选取引文并手动复制。</p>
      <textarea readonly :value="text" aria-label="手动复制引文及出处" rows="4" />
    </template>
    <ol v-show="expanded" :id="linksId" aria-label="引用这条证据的正文主张">
      <li v-for="row in locations" :key="row.position">
        <button type="button" @click="emit('jump', row.position)">
          <span>{{ row.title }} · 回到正文</span>
          {{ row.text }}
        </button>
      </li>
    </ol>
  </div>
</template>

<style scoped>
.citation-actions { margin: 8px 0; overflow-wrap: anywhere; }
.control-actions { gap: 4px 14px; }
[aria-expanded=true] svg { transform: rotate(180deg); }
textarea { width: 100%; resize: vertical; margin-top: 5px; padding: 8px; background: var(--field); border: 1px solid var(--edge); border-radius: 8px; font-size: 13px; }
ol { list-style: none; display: grid; margin: 8px 0; padding: 0; gap: 4px; }
li { min-width: 0; }
li button { width: 100%; text-align: left; padding: 9px 11px; background: var(--field); border-radius: 8px; border: 0; font-size: 13px; line-height: 1.6; overflow-wrap: anywhere; }
li button:hover { background: var(--tint); }
li span { color: var(--accent); display: block; font-weight: 600; font-size: 12px; }
</style>
