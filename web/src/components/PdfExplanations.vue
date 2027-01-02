<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { BookOpen, X } from 'lucide-vue-next'
import type { LibraryPaper } from '../api'
import { discardExplanation, explanationList } from '../pdfExplanation'
import { activeChats, discardChat, transcript } from '../paperChat'
import { displayTitle } from '../libraryIdentity'

const props = defineProps<{ papers: LibraryPaper[] }>()
// Keep chats for vanished editions accessible here without attaching them to a new PDF.
const records = computed(() => [
  ...explanationList.value,
  ...activeChats().filter(chat => !props.papers.some(p => p.id === chat.paper && p.pdf_sha256 === chat.digest))
    .map(chat => ({
      id: -chat.id, paperId: chat.paper, title: chat.title, digest: chat.digest,
      state: chat.pending ? 'pending' : 'chat', page: null, text: transcript(chat),
    })),
])
const emit = defineEmits<{ empty: [] }>()
const dialog = ref<HTMLDialogElement>()
const closeButton = ref<HTMLButtonElement>()
const opened = ref(false)
const confirming = ref<number>()
let trigger: HTMLButtonElement | undefined

function open() {
  opened.value = true
  void nextTick(() => dialog.value?.showModal())
}
function reset() {
  opened.value = false
  confirming.value = undefined
  trigger = undefined
}
function ask(id: number, event: MouseEvent) {
  trigger = event.currentTarget as HTMLButtonElement
  confirming.value = id
  void nextTick(() => dialog.value?.querySelector<HTMLButtonElement>('.keep')?.focus())
}
function cancel() {
  if (confirming.value === undefined) return dialog.value?.close()
  confirming.value = undefined
  void nextTick(() => trigger?.focus())
}
function discard(id: number) {
  if (confirming.value !== id || !(id < 0 ? discardChat(-id) : discardExplanation(id))) return
  confirming.value = undefined
  if (records.value.length) closeButton.value?.focus()
  else {
    dialog.value?.close()
    reset()
    void nextTick(() => emit('empty'))
  }
}
</script>

<template>
  <template v-if="records.length">
    <button class="text-button inbox" type="button" aria-haspopup="dialog" @click="open">
      <BookOpen :size="15" />本窗口解读 · {{ records.length }}
    </button>
    <dialog v-if="opened" ref="dialog" class="confirm-dialog" aria-labelledby="explanations-heading"
      @cancel.prevent="cancel" @close="reset">
      <div class="controls-head">
        <h2 id="explanations-heading">本窗口的 PDF 解读</h2>
        <button ref="closeButton" autofocus class="icon-button" aria-label="关闭解读列表" @click="dialog?.close()">
          <X :size="18" />
        </button>
      </div>
      <p class="muted">仅在当前窗口保留。请在退出前复制需要的内容，或回到原版 PDF 将回答加入笔记并保存。</p>
      <section v-for="(item, index) in records" :key="item.id">
        <h3>{{ displayTitle(item.title || 'PDF 解读') }} · {{ item.page ? '第 ' + item.page + ' 页' : '全文对话' }}</h3>
        <p v-if="!papers.some(p => p.id === item.paperId && p.pdf_sha256 === item.digest)" class="muted">
          当前列表未找到原版 PDF。页码和回答仅对应原版。
        </p>
        <p v-if="item.state !== 'chat'" role="status" class="muted">{{ item.state === 'pending' ? '正在解读，关闭列表不会取消请求。' :
          item.state === 'done' ? '已收到回答' : item.state === 'uncertain' ? '结果未确认' : '请求未完成' }}</p>
        <textarea :aria-label="'解读记录 ' + (index + 1)" readonly :value="item.text"
          :rows="item.text.length > 150 ? 7 : 4" @focus="($event.target as HTMLTextAreaElement).select()"></textarea>
        <template v-if="item.state !== 'pending'">
          <button v-show="confirming !== item.id" type="button" class="text-button cancel"
            :disabled="confirming !== undefined" @click="ask(item.id, $event)">清除这条解读</button>
          <template v-if="confirming === item.id">
            <p class="muted" role="alert">清除后无法恢复，不会撤销已发出的请求或费用。</p>
            <div class="control-actions">
              <button class="button compact secondary keep" type="button" @click="cancel">保留</button>
              <button class="button compact danger" type="button" @click="discard(item.id)">确认清除</button>
            </div>
          </template>
        </template>
      </section>
    </dialog>
  </template>
</template>

<style scoped>
.inbox { justify-self: start; }
dialog.confirm-dialog { width: min(530px, calc(100vw - 28px)); max-height: 86dvh; overflow-wrap: anywhere; }
section { border-top: 1px solid var(--edge); margin-top: 16px; padding-top: 16px; }
h3 { font-size: 15px; }
textarea { display: block; width: 100%; margin: 8px 0; padding: 10px; line-height: 1.6; font-size: 14px;
  background: var(--field); border: 1px solid var(--line); border-radius: 9px; resize: vertical; user-select: text; }
</style>
