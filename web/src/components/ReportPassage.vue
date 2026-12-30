<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, useId } from 'vue'

defineProps<{ kind: 'question' | 'excerpt'; text: string; original?: boolean }>()
const id = useId()
const passage = ref<HTMLElement>()
const expanded = ref(false)
const clipped = ref(false)
let observer: ResizeObserver | undefined

// Detect visual wrapping at the actual width and font scale. Keep the string
// intact for assistive technologies, selection, and original PDF navigation.
onMounted(() => {
  const element = passage.value!
  observer = new ResizeObserver(() => {
    if (!expanded.value) clipped.value = element.scrollHeight > element.clientHeight + 1
  })
  observer.observe(element)
})
onBeforeUnmount(() => observer?.disconnect())

async function toggle() {
  expanded.value = !expanded.value
  await nextTick()
  const element = passage.value
  if (!expanded.value && element && element.getBoundingClientRect().top < 0) {
    element.scrollIntoView({ block: 'start' })
  }
}
</script>

<template>
  <component :is="kind === 'question' ? 'p' : 'blockquote'" :id="id" :class="[kind, { original }]">
    <span ref="passage" :class="{ folded: !expanded && !original }">{{ text }}</span>
  </component>
  <button v-if="!original && (clipped || expanded)" class="text-button" type="button"
    :aria-controls="id" :aria-expanded="expanded" @click="toggle">
    {{ expanded ? '收起' : '展开完整' }}{{ kind === 'question' ? '问题' : '片段' }}
  </button>
</template>

<style scoped>
.question, .excerpt { font-size: 13px; line-height: 1.62; overflow-wrap: anywhere; }
.question { margin-top: 6px; white-space: pre-wrap; }
.excerpt { margin: 5px 0 0; padding: 9px 12px; background: var(--field); border-radius: 7px; white-space: normal; }
.original { white-space: pre-wrap; }
span { display: block; scroll-margin-top: 10px; }
.folded { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 4; overflow: hidden; }
.excerpt .folded { -webkit-line-clamp: 6; }
button { min-height: 28px; }
</style>
