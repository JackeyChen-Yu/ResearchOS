<script setup lang="ts">
import { ref } from 'vue'
import { clearReceipt, readReceipt } from '../submission'

defineEmits<{ open: [id: string]; history: [] }>()
const checking = ref(false)
const accepted = ref('')
const pending = ref(false)
const confirm = ref<HTMLDialogElement>()
const message = ref('未收到研究回执。任务可能已创建，请先查询，避免重复计费。')

async function check() {
  if (checking.value) return
  checking.value = true
  try {
    const result = await readReceipt()
    pending.value = result.status === 'pending'
    if (result.status === 'accepted') {
      accepted.value = result.run_id
      message.value = '研究已创建，未重复提交。已保留的问题请勿再次发送。'
    } else if (result.status === 'pending') {
      message.value = '本机服务仍在处理这次提交，请稍后再查。'
    } else if (result.status === 'unavailable') {
      message.value = '研究已创建，但记录已删除或暂时无法打开。'
    } else message.value = '暂时查不到回执。服务重启会清除回执，请核对研究历史。'
  } catch {
    pending.value = false
    message.value = '查询失败，无法确认是否创建。请稍后再查或核对研究历史。'
  } finally { checking.value = false }
}
</script>

<template>
  <section class="notice global-notice receipt" aria-label="研究提交结果">
    <span role="status">{{ message }}</span>
    <div class="control-actions">
      <button v-if="accepted" class="button primary compact" @click="$emit('open', accepted)">打开已创建的研究</button>
      <button v-else class="button secondary compact" :disabled="checking" @click="check">
        {{ checking ? '查询中…' : '查询提交结果' }}
      </button>
      <button class="text-button" @click="$emit('history')">核对研究历史</button>
      <button v-if="!pending" class="text-button" :disabled="checking" @click="confirm?.showModal()">解除提交限制</button>
    </div>
    <dialog ref="confirm" class="confirm-dialog" aria-labelledby="receipt-title">
      <h2 id="receipt-title">已核对研究历史？</h2>
      <p>解除限制不会取消之前的任务，也不会自动重试。再次提交相同问题可能重复计费。</p>
      <div class="control-actions">
        <button class="button secondary" autofocus @click="confirm?.close()">返回核对</button>
        <button class="button danger" @click="clearReceipt">已核对，解除限制</button>
      </div>
    </dialog>
  </section>
</template>

<style scoped>
.receipt { display: grid; gap: 9px; }
.receipt .control-actions { flex-wrap: wrap; }
</style>
