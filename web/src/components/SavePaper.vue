<script setup lang="ts">
import { ref } from 'vue'
import { BookOpen, BookmarkPlus } from 'lucide-vue-next'
import { post, type LibraryPaper } from '../api'

const props = defineProps<{ runId: string; sourceId: string; paperId?: string }>()
const emit = defineEmits<{ saved: [id: string]; open: [id: string] }>()
const busy = ref(false)
const error = ref('')

async function save() {
  if (busy.value) return
  if (props.paperId) return emit('open', props.paperId)
  busy.value = true
  error.value = ''
  try {
    const paper = await post<LibraryPaper>('/api/library', { run_id: props.runId, source_id: props.sourceId })
    emit('saved', paper.id)
  } catch (reason) {
    error.value = (reason as Error).message
  } finally { busy.value = false }
}
</script>

<template>
  <div class="save-paper">
    <button type="button" class="text-button" :disabled="busy" @click="save">
      <template v-if="paperId"><BookOpen :size="15" />在论文库中打开</template>
      <template v-else><BookmarkPlus :size="15" />{{ busy ? '保存中…' : '加入论文库' }}</template>
    </button>
    <p v-if="error" class="notice danger" role="alert">{{ error }}</p>
  </div>
</template>

<style scoped>
.save-paper { max-width: 160px; }
.save-paper button { min-height: 34px; }
</style>
