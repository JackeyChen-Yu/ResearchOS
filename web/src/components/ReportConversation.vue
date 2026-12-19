<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { ArrowUp, ChevronDown, MessageCircle, Pin, PinOff, Trash2 } from 'lucide-vue-next'
import { api, ApiError, post, type Conversation, type Report } from '../api'

const props = defineProps<{ runId: string; report: Report }>()
const emit = defineEmits<{ evidence: [id: string] }>()
// ReportView keys this component by run so drafts and consent stay with one report.
const path = `/api/runs/${props.runId}/conversation`
const online = computed(() => props.report.mode !== 'offline')
const references = computed(() => new Map(props.report.references.map(item => [item.number, item])))
const expanded = ref(false)
const conversation = ref<Conversation>()
const pinned = computed(() => conversation.value?.pinned_turn)
const draft = ref('')
const historyLimit = ref<0 | 3 | 6>(6)
const consent = ref(false)
type Action = 'send' | 'clear' | 'pin'
const pending = ref<'load' | Action | null>(null)
const error = ref('')
const transcript = ref<HTMLOListElement>()
const confirmation = ref<HTMLDialogElement>()
const canSend = computed(() =>
  !pending.value && !!conversation.value && !!draft.value.trim() && (!online.value || consent.value),
)

function sources(numbers: number[]) {
  return numbers.map(number => references.value.get(number)).filter(item => item !== undefined)
}

async function showTurn(number?: number) {
  await nextTick()
  const list = transcript.value
  if (!list) return
  const item = number ? list.children.item(number - 1) : list.lastElementChild
  if (item instanceof HTMLElement) {
    list.scrollTop = item.offsetTop
    if (number) item.focus({ preventScroll: true })
  }
}

async function load() {
  pending.value = 'load'
  error.value = ''
  try {
    conversation.value = await api<Conversation>(path, { cache: 'no-store' })
    await showTurn()
  } catch (reason) {
    conversation.value = undefined
    error.value = (reason as Error).message
  } finally { pending.value = null }
}

function toggle() {
  expanded.value = !expanded.value
  if (!expanded.value) return
  if (conversation.value) void showTurn()
  else if (!pending.value) void load()
}

async function update(action: Action, pinnedTurn: number | null = null) {
  if (pending.value || !conversation.value || (action === 'send' && !canSend.value)) return
  const { revision } = conversation.value
  pending.value = action
  error.value = ''
  confirmation.value?.close()
  try {
    if (action === 'send') {
      conversation.value = await post<Conversation>(path, {
        question: draft.value.trim(), revision, history_limit: historyLimit.value,
        allow_external: online.value && consent.value,
      })
      draft.value = ''
      await showTurn()
    } else if (action === 'pin') {
      conversation.value = await api<Conversation>(path, {
        method: 'PATCH', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ revision, pinned_turn: pinnedTurn }),
      })
    } else {
      conversation.value = await api<Conversation>(`${path}?revision=${encodeURIComponent(revision)}`, { method: 'DELETE' })
      consent.value = false
    }
  } catch (reason) {
    if (reason instanceof ApiError && reason.status === 409) {
      await load()
      if (!conversation.value) return
    }
    error.value = (reason as Error).message
  } finally { pending.value = null }
}

function sendShortcut(event: KeyboardEvent) {
  if (!event.isComposing && (event.ctrlKey || event.metaKey)) {
    event.preventDefault()
    void update('send')
  }
}
</script>

<template>
  <section class="conversation" aria-label="报告对话">
    <button class="toggle" aria-label="追问报告" :aria-expanded="expanded" aria-controls="conversation-panel" @click="toggle">
      <MessageCircle :size="17" />追问报告
      <span class="muted">{{ online ? '基于已有证据，不重新检索' : '离线 · 仅摘录本地报告' }}</span>
      <span v-if="conversation?.turns.length" class="tag">{{ conversation.turns.length }} 轮</span>
      <ChevronDown :size="16" class="chevron" />
    </button>
    <div v-show="expanded" id="conversation-panel">
      <p v-if="pending === 'load'" class="muted" role="status">正在读取对话…</p>
      <ol v-if="conversation?.turns.length" ref="transcript" aria-live="polite" aria-label="对话记录" tabindex="0">
        <li v-for="(turn, i) in conversation.turns" :key="i" tabindex="-1">
          <p class="question">{{ turn.question }}</p>
          <div class="controls-head muted">
            <span>第 {{ i + 1 }} 轮 · {{ turn.model ?? '本地摘录' }} · {{ turn.context_turns ? `参考 ${turn.context_turns} 轮` : '仅参考报告' }}</span>
            <button class="text-button pin" :disabled="!!pending"
              :aria-label="`${pinned === i + 1 ? '取消固定' : '固定'}第 ${i + 1} 轮`"
              @click="update('pin', pinned === i + 1 ? null : i + 1)">
              <template v-if="pinned === i + 1"><PinOff :size="14" />取消固定</template>
              <template v-else><Pin :size="14" />固定</template>
            </button>
          </div>
          <p>{{ turn.answer }}</p>
          <div v-if="turn.citations.length" class="sources muted">引用
            <button v-for="item in sources(turn.citations)" :key="item.number" class="cite" :title="item.source.title"
              :aria-label="`查看追问引用 ${item.number}`"
              @click="emit('evidence', item.evidence.evidence_id)">[{{ item.number }}]</button>
          </div>
        </li>
      </ol>
      <div v-if="error" class="notice danger" role="alert">
        {{ error }}
        <button v-if="!conversation" class="text-button" @click="load">重新加载</button>
      </div>
      <form v-if="conversation" @submit.prevent="update('send')">
        <div class="controls-head">
          <label>对话上下文
            <select v-model="historyLimit" aria-label="对话上下文" :disabled="!!pending"
              :aria-describedby="conversation.turns.length ? 'context-hint' : undefined">
              <option :value="6">最多 6 轮</option>
              <option :value="3">最多 3 轮</option>
              <option :value="0">仅参考报告</option>
            </select>
          </label>
          <button v-if="conversation.turns.length" type="button" class="text-button" :disabled="!!pending"
            @click="confirmation?.showModal()"><Trash2 :size="14" />清空对话</button>
        </div>
        <div v-if="conversation.turns.length" id="context-hint" class="muted" aria-live="polite">
          <button v-if="pinned" class="text-button" type="button" :aria-label="`查看固定的第 ${pinned} 轮`"
            @click="showTurn(pinned)"><Pin :size="13" />已固定第 {{ pinned }} 轮</button>
          <span v-if="!historyLimit">本次不使用任何历史对话{{ pinned ? '，包括固定轮' : '' }}。</span>
          <span v-else-if="pinned">固定内容占 1 轮，另选最近的 {{ historyLimit - 1 }} 轮。长问答会截短。</span>
          <span v-else>优先参考最近的对话，长问答会截短。可固定 1 轮，保留关键问答。</span>
        </div>
        <textarea v-model="draft" aria-label="追问内容" rows="2" maxlength="2000" required :readonly="!!pending"
          placeholder="例如，哪些证据最能支持这个结论？" @keydown.enter="sendShortcut"></textarea>
        <label v-if="online" class="check-row">
          <input v-model="consent" type="checkbox" :disabled="!!pending">
          允许发送问题、报告摘录、证据和所选对话给当前模型，可能产生费用。
        </label>
        <div class="controls-head">
          <span v-if="pending === 'send'" class="muted" role="status">正在整理回答…</span>
          <span v-else-if="pending === 'clear'" class="muted" role="status">正在清空对话…</span>
          <span v-else-if="pending === 'pin'" class="muted" role="status">正在更新上下文…</span>
          <span v-else class="muted">{{ draft.length }} / 2000 <span class="shortcut"> · ⌘ / Ctrl + Enter 发送</span></span>
          <button class="button primary compact" type="submit" :disabled="!canSend"><ArrowUp :size="16" />发送追问</button>
        </div>
      </form>
    </div>
    <dialog ref="confirmation" class="confirm-dialog" aria-labelledby="clear-heading">
      <h2 id="clear-heading">清空本报告的对话？</h2>
      <p>将永久删除全部 {{ conversation?.turns.length }} 轮问答，保留原报告和引用。</p>
      <div class="control-actions">
        <button class="button secondary" autofocus @click="confirmation?.close()">取消</button>
        <button class="button danger" @click="update('clear')">确认清空</button>
      </div>
    </dialog>
  </section>
</template>

<style scoped>
.conversation { padding-inline: clamp(14px, 2vw, 24px); border-bottom: 1px solid var(--line); }
.toggle { display: flex; align-items: center; gap: 8px; width: 100%; padding: 14px 0; color: var(--accent); font-size: 14px; font-weight: 680; border: 0; background: transparent; }
.toggle .muted { text-align: left; font-weight: 450; flex: 1; }
.toggle svg { flex-shrink: 0; }
.toggle[aria-expanded=true] .chevron { transform: rotate(180deg); }
#conversation-panel, form { display: grid; gap: 12px; min-width: 0; }
#conversation-panel { padding-bottom: 16px; }
ol { position: relative; list-style: none; max-height: min(440px, 46dvh); margin: 0; padding: 0 8px 4px 0; overflow-y: auto; }
li { padding-top: 12px; overflow-wrap: anywhere; font-size: 14px; }
li + li { margin-top: 14px; border-top: 1px solid var(--line); }
li:focus-visible { outline-offset: -2px; }
li p { margin-top: 5px; white-space: pre-wrap; }
.question { width: fit-content; max-width: 88%; margin: 0 0 12px auto; padding: 8px 12px; border-radius: 12px 12px 2px; background: var(--tint); }
.sources { margin-top: 6px; }
.cite { padding: 4px 7px; font-size: 12px; }
.pin { min-height: 26px; }
#context-hint { line-height: 1.5; }
#context-hint button { margin-right: 8px; }
select { width: auto; min-height: 32px; font-weight: 450; padding-inline: 6px; margin-left: 6px; }
textarea { min-height: 68px; }
.check-row { font-weight: 450; line-height: 1.5; }
@media (max-width: 520px) {
  .shortcut { display: none; }
  .toggle { font-size: 13px; gap: 5px; }
  .toggle .muted { font-size: 11px; }
}
</style>
