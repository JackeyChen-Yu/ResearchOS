<script setup lang="ts">
import { computed, ref } from 'vue'
import { api } from '../api'
import { displayTitle } from '../libraryIdentity'
import { submissionLocked, submitRun } from '../submission'

interface Candidate {
  identifier: string
  library_id: string
  title: string
  sha256: string | null
  version: string | null
  version_matches: boolean
}

const props = defineProps<{ runId: string; model?: string }>()
const emit = defineEmits<{ openLibrary: [id: string, expectedPdf?: string]; started: [id: string] }>()
const dialog = ref<HTMLDialogElement>()
const candidates = ref<Candidate[]>([])
let reviewed: string | undefined
const selected = ref<string[]>([])
const busy = ref(false)
const error = ref('')
const eligible = computed(() => candidates.value.filter(paper =>
  paper.sha256 && (paper.version_matches || selected.value.includes(paper.library_id)),
))

async function review() {
  if (busy.value || dialog.value?.open) return
  busy.value = true
  candidates.value = []
  reviewed = undefined
  selected.value = []
  error.value = ''
  dialog.value?.showModal()
  try {
    candidates.value = await api<Candidate[]>(`/api/runs/${props.runId}/study-sources`, { cache: 'no-store' }, async response => {
      const stamp = response.headers.get('X-ResearchOS-Study-Selection')
      if (stamp !== null && !/^[0-9a-f]{64}$/.test(stamp)) throw new Error('无法核对待补论文，请重新选择。')
      reviewed = stamp ?? undefined
      return response.json()
    })
  } catch (reason) {
    error.value = (reason as Error).message
  } finally { busy.value = false }
}

function openLibrary(paper?: Candidate) {
  dialog.value?.close()
  emit('openLibrary', paper?.library_id ?? '', paper?.sha256 ?? undefined)
}

async function start() {
  if (busy.value || submissionLocked.value || !eligible.value.length || !props.model || !dialog.value?.open) return
  busy.value = true
  error.value = ''
  try {
    const choices = Object.fromEntries(eligible.value.map(paper => [paper.library_id, paper.sha256]))
    const run = await submitRun(`/api/runs/${props.runId}/continue-study`, {
      allow_external: true, choices, reviewed_sha256: reviewed,
    })
    if (!run) return
    dialog.value?.close()
    emit('started', run.run_id)
  } catch (reason) {
    error.value = (reason as Error).message
  } finally { busy.value = false }
}
</script>

<template>
  <button class="button secondary compact" type="button" :disabled="busy || submissionLocked"
    aria-haspopup="dialog" @click="review">补入原文并继续</button>
  <dialog ref="dialog" class="confirm-dialog" aria-labelledby="study-sources-title">
    <form @submit.prevent="start">
      <h2 id="study-sources-title">继续原研究</h2>
      <p>沿用原问题、已取得的证据和剩余额度。相关正文和表格片段将发送至原模型服务，可能产生费用。</p>
      <ul v-if="candidates.length">
        <li v-for="paper in candidates" :key="paper.identifier">
          <p>{{ displayTitle(paper.title) }} · {{ paper.identifier }}</p>
          <label v-if="paper.sha256 && !paper.version_matches" class="check-row">
            <input v-model="selected" type="checkbox" :value="paper.library_id" :disabled="busy">
            使用库中版本 {{ paper.version || '（版本未标注）' }}
          </label>
          <p v-else-if="paper.sha256">已找到匹配的本机 PDF</p>
          <button type="button" class="text-button" :disabled="busy" @click="openLibrary(paper)">
            打开论文条目
          </button>
        </li>
      </ul>
      <p v-else-if="!busy && !error">请先在论文库按报告中的标识添加论文并导入 PDF。</p>
      <p v-if="error" class="notice danger" role="alert">{{ error }}</p>
      <div class="control-actions">
        <button type="button" class="button secondary" :disabled="busy" @click="openLibrary()">打开论文库</button>
        <button type="button" class="button secondary" :disabled="busy" @click="dialog?.close()">关闭</button>
        <button type="submit" class="button primary" :disabled="busy || !eligible.length || !model || submissionLocked">确认并继续</button>
      </div>
    </form>
  </dialog>
</template>
