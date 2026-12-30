<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { useDrafts } from '../drafts'
import { ArrowUp, ChevronDown, MessageCircle, Pin, PinOff, Trash2 } from 'lucide-vue-next'
import { api, ApiError, connectionLoaded, type Conversation, type Report } from '../api'
import { count } from '../runUsage'
import { labeledTitle, type FileLabels } from '../libraryIdentity'

const props = defineProps<{ runId: string; report: Report; fileLabels: FileLabels; noTopicEvidence?: boolean }>()
const emit = defineEmits<{ evidence: [id: string] }>()
// ReportView keys this component by run so drafts stay with one report.
const runId = props.runId
const path = `/api/runs/${encodeURIComponent(runId)}/conversation`
let attached = true
onBeforeUnmount(() => { attached = false })
const current = () => attached && props.runId === runId
const online = computed(() => props.report.mode !== 'offline')
const hasGaps = computed(() => props.report.comparison?.papers.some(
  paper => Object.values(paper.cells).filter(Boolean).length < 6,
))
const references = computed(() => new Map(props.report.references.map(item => [item.number, item])))
const expanded = ref(false)
const conversation = ref<Conversation>()
const pinned = computed(() => conversation.value?.pinned_turn)
const drafts = useDrafts()
drafts.restoreReceipt(runId)
const prior = drafts.state.followups.get(runId)
const draft = ref(prior?.text ?? '')
const historyLimit = ref<0 | 3 | 6>(prior?.limit ?? 6)
const sending = computed(() => drafts.state.sending.has(runId))
const uncertain = computed(() => drafts.state.uncertain.get(runId))
const recoveredTurn = ref<number>()
watch([draft, historyLimit], ([text, limit]) => drafts.saveFollowup(runId, { text, limit }))
const historyCount = computed(() => Math.min(historyLimit.value, conversation.value?.turns.length ?? 0))
type Action = 'send' | 'clear' | 'pin'
const localAction = ref<'load' | Action | null>(null)
const pending = computed(() => sending.value ? 'send' : localAction.value)
const error = ref('')
const transcript = ref<HTMLOListElement>()
const confirmation = ref<HTMLDialogElement>()
const canSend = computed(() =>
  expanded.value && (!online.value || connectionLoaded.value) && !pending.value &&
    !uncertain.value && !!conversation.value && !!draft.value.trim(),
)

function sources(numbers: number[]) {
  return numbers.map(number => references.value.get(number)).filter(item => item !== undefined)
}

function usage(turn: Conversation['turns'][number]) {
  const input = count(turn.input_tokens), output = count(turn.output_tokens)
  return input != null && output != null
    ? '输入 ' + input + ' · 输出 ' + output + ' Token' : 'Token 用量未知'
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
  if (!current()) return
  localAction.value = 'load'
  error.value = ''
  try {
    const result = await api<Conversation>(path, { cache: 'no-store' })
    if (!current()) return
    conversation.value = result
    const receipt = uncertain.value
    const index = receipt ? result.turns.findIndex(turn => turn.receipt === receipt) : -1
    if (index >= 0) {
      drafts.clearReceipt(runId)
      drafts.state.followups.delete(runId)
      draft.value = ''
      recoveredTurn.value = index + 1
    }
    await showTurn(recoveredTurn.value)
  } catch (reason) {
    conversation.value = undefined
    error.value = (reason as Error).message
  } finally { localAction.value = null }
}

// A prior instance may finish sending after the user revisits this report.
if (sending.value) {
  watch(sending, async () => {
    const unresolved = drafts.state.followups.has(runId)
    if (!unresolved) draft.value = ''
    if (expanded.value) await load()
    if (unresolved && !uncertain.value && !recoveredTurn.value && !error.value) {
      error.value = '未能确认追问结果。请核对对话记录后再决定是否重试。'
    }
  }, { once: true })
}

function toggle() {
  expanded.value = !expanded.value
  if (!expanded.value) return
  if (conversation.value) void showTurn()
  else if (!pending.value) void load()
}

async function update(action: Action, pinnedTurn: number | null = null) {
  if (!current() || pending.value || uncertain.value || !conversation.value || (action === 'send' && !canSend.value)) return
  const { revision } = conversation.value
  const receipt = action === 'send' && online.value ? crypto.randomUUID().replaceAll('-', '') : ''
  recoveredTurn.value = undefined
  localAction.value = action
  error.value = ''
  confirmation.value?.close()
  try {
    if (action === 'send') {
      drafts.state.sending.add(runId)
      if (receipt) drafts.rememberReceipt(runId, receipt)
      const result = await api<Conversation>(path, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...(receipt ? { 'X-ResearchOS-Followup': receipt } : {}),
        },
        body: JSON.stringify({
          question: draft.value.trim(), revision, history_limit: historyLimit.value,
          allow_external: online.value,
        }),
      })
      const returned = result?.turns?.at(-1)
      if (!result?.revision || revision === result.revision || !returned?.answer?.trim() ||
          (receipt && returned.receipt !== undefined && returned.receipt !== receipt)) {
        throw new Error('未收到有效的追问回执')
      }
      if (receipt) drafts.clearReceipt(runId)
      drafts.state.followups.delete(runId)
      if (!current()) return
      conversation.value = result
      draft.value = ''
      await showTurn()
    } else if (action === 'pin') {
      conversation.value = await api<Conversation>(path, {
        method: 'PATCH', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ revision, pinned_turn: pinnedTurn }),
      })
    } else {
      conversation.value = await api<Conversation>(`${path}?revision=${encodeURIComponent(revision)}`, { method: 'DELETE' })
    }
  } catch (reason) {
    if (receipt && !(reason instanceof ApiError && [400, 403, 404, 409, 422].includes(reason.status))) {
      if (current()) await load()
      return
    }
    if (receipt) drafts.clearReceipt(runId)
    if (!current()) return
    if (reason instanceof ApiError && reason.status === 409) {
      await load()
      if (!current() || !conversation.value) return
    }
    error.value = (reason as Error).message
  } finally {
    if (action === 'send') drafts.state.sending.delete(runId)
    localAction.value = null
  }
}

function sendShortcut(event: KeyboardEvent) {
  if (!event.isComposing && (event.ctrlKey || event.metaKey)) {
    event.preventDefault()
    if (!event.repeat) void update('send')
  }
}
</script>

<template>
  <section class="conversation" aria-label="报告对话">
    <button class="toggle" aria-label="追问报告" :aria-expanded="expanded" aria-controls="conversation-panel" @click="toggle">
      <MessageCircle :size="17" />追问报告
      <span v-if="!expanded && (draft.trim() || uncertain)" class="tag">{{ sending ? '发送中' : uncertain ? '待核对' : '草稿' }}</span>
      <span v-if="noTopicEvidence" class="muted">没有可引用的摘要，追问不会补检</span>
      <span v-else class="muted">{{ online ? '基于已有证据，不重新检索' : '离线 · 仅摘录本地报告' }}</span>
      <span v-if="conversation?.turns.length" class="tag">{{ conversation.turns.length }} 轮</span>
      <ChevronDown :size="16" class="chevron" />
    </button>
    <div v-show="expanded" id="conversation-panel">
      <p v-if="pending === 'load'" class="muted" role="status">正在读取对话…</p>
      <ol v-if="conversation?.turns.length" ref="transcript" aria-live="polite" aria-label="对话记录" tabindex="0">
        <li v-for="(turn, i) in conversation.turns" :key="i" tabindex="-1">
          <p class="question">{{ turn.question }}</p>
          <div class="controls-head muted">
            <span>第 {{ i + 1 }} 轮 · {{ turn.model ?? '本地摘录' }} · {{ turn.context_turns ? `参考 ${turn.context_turns} 轮` : '仅参考报告' }}<template v-if="online"> · {{ usage(turn) }}</template></span>
            <button class="text-button pin" :disabled="!!pending || !!uncertain"
              :aria-label="`${pinned === i + 1 ? '取消固定' : '固定'}第 ${i + 1} 轮`"
              @click="update('pin', pinned === i + 1 ? null : i + 1)">
              <template v-if="pinned === i + 1"><PinOff :size="14" />取消固定</template>
              <template v-else><Pin :size="14" />固定</template>
            </button>
          </div>
          <p>{{ turn.answer }}</p>
          <div v-if="turn.citations.length" class="sources muted">引用
            <button v-for="item in sources(turn.citations)" :key="item.number" class="cite"
              :title="labeledTitle(item.source.title, item.source.library_id ? fileLabels.get(item.source.content_hash) : undefined)"
              :aria-label="`查看追问引用 ${item.number}`"
              @click="emit('evidence', item.evidence.evidence_id)">[{{ item.number }}]</button>
          </div>
        </li>
      </ol>
      <div v-if="error" class="notice danger" role="alert">
        {{ error }}
        <button v-if="!conversation && !uncertain" class="text-button" @click="load">重新加载</button>
      </div>
      <p v-if="!conversation && sending" class="muted" role="status">追问正在发送，返回本页不会再次提交。</p>
      <div v-if="uncertain && !sending" class="notice followup-warning" role="alert">
        <p>尚未确认上次追问是否保存，可能已计费。请先刷新对话并核对账单，再决定是否重新发送。</p>
        <div class="control-actions">
          <button class="text-button" :disabled="!!pending" @click="load">只刷新对话</button>
          <button v-if="conversation" class="button secondary compact" :disabled="!!pending"
            @click="drafts.clearReceipt(runId)">已了解，继续编辑</button>
        </div>
      </div>
      <p v-if="recoveredTurn" class="muted" role="status">已从本机找回第 {{ recoveredTurn }} 轮回答，未重复发送。</p>
      <form v-if="conversation" @submit.prevent="update('send')">
        <div class="controls-head">
          <label>对话上下文
            <select v-model="historyLimit" aria-label="对话上下文" :disabled="!!pending || !!uncertain"
              :aria-describedby="conversation.turns.length ? 'context-hint' : undefined">
              <option :value="6">最多 6 轮</option>
              <option :value="3">最多 3 轮</option>
              <option :value="0">仅参考报告</option>
            </select>
          </label>
          <button v-if="conversation.turns.length" type="button" class="text-button" :disabled="!!pending || !!uncertain"
            @click="confirmation?.showModal()"><Trash2 :size="14" />清空对话</button>
        </div>
        <div v-if="conversation.turns.length" id="context-hint" class="muted" aria-live="polite">
          <button v-if="pinned" class="text-button" type="button" :aria-label="`查看固定的第 ${pinned} 轮`"
            @click="showTurn(pinned)"><Pin :size="13" />已固定第 {{ pinned }} 轮</button>
          <span v-if="!historyLimit">本次不使用任何历史对话{{ pinned ? '，包括固定轮' : '' }}。</span>
          <span v-else-if="pinned">固定内容占 1 轮，另选最近的 {{ historyLimit - 1 }} 轮。长问答会截短。</span>
          <span v-else>优先参考最近的对话，长问答会截短。可固定 1 轮，保留关键问答。</span>
        </div>
        <div v-if="online" class="cost-hint muted">
          <p id="follow-up-cost"><strong>每次追问最多 1 次模型请求，可能单独计费。</strong>追问用量与原研究分开记录。当前模型会收到本次追问、原问题、报告要点、证据来源与摘录<template
            v-if="historyCount">，以及最多 {{ historyCount }} 轮历史对话</template>。不会重新检索。</p>
          <p v-if="hasGaps">对比表中的「补查」需另行确认。每次补查最多 4 次模型请求、2 次本机检索，发送原问题、补查目标、对应论文的标题、片段和研究上下文。</p>
        </div>
        <textarea v-model="draft" aria-label="追问内容" rows="2" maxlength="2000" required :readonly="!!pending || !!uncertain"
          :aria-describedby="online ? 'follow-up-cost' : undefined"
          :placeholder="noTopicEvidence ? '例如，下次可以怎样调整检索词？' : '例如，哪些证据最能支持这个结论？'"
          @keydown.enter="sendShortcut"></textarea>
        <div class="controls-head">
          <span v-if="pending === 'send'" class="muted" role="status">正在整理回答…</span>
          <span v-else-if="pending === 'clear'" class="muted" role="status">正在清空对话…</span>
          <span v-else-if="pending === 'pin'" class="muted" role="status">正在更新上下文…</span>
          <span v-else class="muted">{{ draft.length }} / 2000 <span class="shortcut"> · ⌘ / Ctrl + Enter 发送</span></span>
          <button class="button primary compact" type="submit" :disabled="!canSend"
            :aria-describedby="online ? 'follow-up-cost' : undefined" @click="$event.detail > 1 && $event.preventDefault()">
            <ArrowUp :size="16" />发送追问
          </button>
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
.cost-hint { line-height: 1.55; overflow-wrap: anywhere; }
.cost-hint strong { color: var(--text); }
.followup-warning { display: grid; gap: 8px; background: var(--warning-bg); color: var(--warning); }
.followup-warning .control-actions { flex-wrap: wrap; }
.cost-hint p + p { margin-top: 5px; }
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
