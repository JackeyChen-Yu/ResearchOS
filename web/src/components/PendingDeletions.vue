<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { api } from '../api'

const remaining = ref<string[]>([])
const selected = ref('')
const error = ref('')
const failed = ref(false)
const busy = ref(false)
const dialog = ref<HTMLDialogElement>()
let loading: AbortController | undefined

async function check() {
  loading?.abort()
  const controller = new AbortController()
  loading = controller
  try {
    const keys = await api<string[]>('/api/pending-deletions', { cache: 'no-store', signal: controller.signal })
    if (controller.signal.aborted) return
    remaining.value = keys
    failed.value = false
  } catch {
    if (!controller.signal.aborted) failed.value = true
  }
}
function ask(id: string) {
  if (busy.value || dialog.value?.open) return
  selected.value = id
  error.value = ''
  dialog.value?.showModal()
}
async function clean() {
  if (busy.value || !dialog.value?.open || !remaining.value.includes(selected.value)) return
  busy.value = true
  error.value = ''
  try {
    await api<void>('/api/pending-deletions/' + encodeURIComponent(selected.value), { method: 'DELETE' })
    dialog.value.close()
    remaining.value = remaining.value.filter(id => id !== selected.value)
    await check()
  } catch (reason) { error.value = (reason as Error).message }
  finally { busy.value = false }
}
onMounted(check)
onUnmounted(() => loading?.abort())
defineExpose({ check })
</script>

<template>
  <p v-if="failed" class="notice" role="status">
    无法检查待清理文件。<button class="text-button" @click="check">重新检查</button>
  </p>
  <section v-else-if="remaining.length" class="notice pending-files" aria-label="待清理文件">
    <p>以下记录已从研究历史移除。部分本地文件可能仍包含报告、证据或对话。</p>
    <div v-for="id in remaining" :key="id" class="control-actions">
      <code>{{ id }}</code>
      <button class="text-button" :disabled="busy" @click="ask(id)">重试清理</button>
    </div>
  </section>
  <dialog ref="dialog" class="confirm-dialog" aria-labelledby="cleanup-title" @cancel="busy && $event.preventDefault()">
    <h2 id="cleanup-title">永久清理剩余文件？</h2>
    <p>仅清理这条已删除记录的残留文件。完成后无法恢复。</p>
    <p><code>{{ selected }}</code></p>
    <p v-if="error" class="notice danger" role="alert">{{ error }}</p>
    <div class="control-actions">
      <button class="button secondary" autofocus :disabled="busy" @click="dialog?.close()">取消</button>
      <button class="button danger" :disabled="busy" @click="clean">确认清理</button>
    </div>
  </dialog>
</template>

<style scoped>
.pending-files { margin-block: 12px; display: grid; gap: 8px; }
.pending-files .control-actions { flex-wrap: wrap; justify-content: space-between; }
code { overflow-wrap: anywhere; font-size: 12px; }
</style>
