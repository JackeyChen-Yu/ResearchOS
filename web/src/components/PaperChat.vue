<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { ArrowUp, MessagesSquare, NotebookPen, Trash2 } from 'lucide-vue-next'
import { readerConnection } from '../api'
import { usePaperChat } from '../paperChat'
import { usableKey } from '../findKeys'

const props = defineProps<{ paperId: string; digest: string; paperTitle: string; appendNote: (text: string) => boolean }>()
const emit = defineEmits<{ jump: [page: number]; settings: [] }>()
const { session, send } = usePaperChat(props.paperId, props.digest, props.paperTitle)
const log = ref<HTMLElement>()
const input = ref<HTMLTextAreaElement>()
const confirm = ref<HTMLDialogElement>()
const ready = computed(() => readerConnection.value?.has_key && readerConnection.value.model && readerConnection.value.revision && props.digest)
const service = computed(() => {
  try { return new URL(readerConnection.value!.base_url).host } catch { return '' }
})
const suggestions = ['这篇论文解决了什么问题？', '概括研究方法和主要结果', '实验有哪些局限？']
function suggest(text: string) {
  session.draft = text
  input.value?.focus()
}
function shortcut(event: KeyboardEvent) {
  if (!usableKey(event) || event.shiftKey || event.altKey) return
  event.preventDefault()
  if (ready.value) void send()
}
function parts(answer: string, pages: number[]) {
  return answer.split(/(\[p\.\d+\])/g).map(text => {
    const page = Number(/^\[p\.(\d+)\]$/.exec(text)?.[1])
    return pages.includes(page) ? page : text
  })
}
function clear() {
  session.turns = []
  session.error = ''
  confirm.value?.close()
  input.value?.focus()
}
async function showLatest() {
  await nextTick()
  if (log.value) log.value.scrollTop = log.value.scrollHeight
}
watch(() => session.pending, showLatest)
onMounted(showLatest)
</script>

<template>
  <section class="chat" aria-label="论文对话">
    <div class="controls-head">
      <span class="muted" :title="service">{{ ready ? readerConnection?.model : '未连接模型' }}</span>
      <button v-if="session.turns.length" class="icon-button" :disabled="!!session.pending" aria-label="清空论文对话"
        title="清空本窗口对话" @click="confirm?.showModal()"><Trash2 :size="15" /></button>
    </div>
    <div ref="log" class="transcript" role="log" aria-label="问答记录">
      <div v-if="!session.turns.length && !session.pending" class="suggestions">
        <MessagesSquare :size="25" />
        <h3>询问整篇论文</h3>
        <button v-for="item in suggestions" :key="item" :disabled="!!session.draft" @click="suggest(item)">{{ item }}</button>
      </div>
      <article v-for="(turn, index) in session.turns" :key="index">
        <p class="question">{{ turn.question }}</p>
        <p><template v-for="(part, i) in parts(turn.answer, turn.pages)" :key="i"><button v-if="typeof part === 'number'"
          type="button" class="cite" :aria-label="'查看第 ' + part + ' 页'" @click="emit('jump', part)">第 {{ part }} 页</button><template v-else>{{ part }}</template></template></p>
        <div class="controls-head">
          <span class="muted" :title="turn.model">{{ turn.sampled ? '全文检索节选' : '可提取正文' }} · {{ turn.readable_pages }}/{{ turn.total_pages }} 页</span>
          <button class="text-button" @click="appendNote(turn.question + '\n' + turn.answer)"><NotebookPen :size="14" />加入笔记</button>
        </div>
      </article>
      <template v-if="session.pending">
        <p class="question">{{ session.pending }}</p>
        <p class="muted" role="status">正在阅读论文…</p>
      </template>
      <p v-if="session.error" class="notice danger" role="alert">{{ session.error }}</p>
    </div>
    <form @submit.prevent="ready && send()">
      <div class="compose">
        <textarea ref="input" v-model="session.draft" rows="3" maxlength="2000" :readonly="!!session.pending"
          aria-label="论文提问" aria-describedby="chat-privacy" placeholder="针对全文提问…" @keydown.enter="shortcut"></textarea>
        <button v-if="ready" class="button primary" aria-label="发送问题" title="发送（Enter）"
          :disabled="!session.draft.trim() || !!session.pending" aria-describedby="chat-privacy"><ArrowUp :size="18" /></button>
        <button v-else class="text-button" type="button" @click="emit('settings')">连接模型</button>
      </div>
      <p v-show="ready" id="chat-privacy" class="muted">问题、正文或节选及最近 3 轮对话将发给 {{ service || '模型服务' }}，可能计费。</p>
    </form>
    <dialog ref="confirm" class="confirm-dialog" aria-label="清空论文对话">
      <h2>清空本窗口的论文对话？</h2>
      <form method="dialog" class="control-actions">
        <button class="button secondary" autofocus>取消</button>
        <button class="button danger" type="button" @click="clear">确认清空</button>
      </form>
    </dialog>
  </section>
</template>

<style scoped>
.chat { display: flex; flex-direction: column; min-height: 0; flex: 1; padding: 8px 14px 12px; gap: 10px; overflow-wrap: anywhere; }
.chat > .controls-head { min-height: 32px; flex-wrap: nowrap; }
.chat > .controls-head span { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.transcript { overflow: auto; flex: 1; padding-right: 3px; font-size: 14px; }
.transcript p { white-space: pre-wrap; line-height: 1.75; }
.question { padding: 8px 12px; background: var(--tint); border-radius: 12px 12px 2px 12px; margin: 0 0 12px auto; width: fit-content; max-width: 92%; }
article { margin-bottom: 22px; }
article .controls-head { margin-top: 8px; }
.suggestions { display: grid; justify-items: start; gap: 9px; padding: 12% 2px 5px; }
.suggestions svg { color: var(--accent); }
.suggestions h3 { font-size: 16px; margin-bottom: 6px; }
.suggestions button { color: var(--text); border-radius: 8px; padding: 9px 12px; font-size: 13px; text-align: left; border: 1px solid var(--edge); background: var(--surface); }
.suggestions button:hover { background: var(--tint); }
.compose { display: grid; padding: 8px; gap: 4px; border: 1px solid var(--edge); border-radius: 12px; }
.compose:focus-within { border-color: var(--accent); }
.compose textarea { background: transparent; resize: none; border: 0; min-height: 60px; padding: 4px; outline: none; }
.compose button { justify-self: end; min-height: 32px; padding: 6px; }
#chat-privacy { margin-top: 8px; font-size: 11px; }
</style>
