<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { FullTextResult, LibraryPaper, PdfLocation } from '../api'
import { coverageNote, rankExplanation, visibleHits } from '../searchRanks'
import LiteralExcerpt from './LiteralExcerpt.vue'
import { displayName, displayTitle, labeledTitle, type FileLabels } from '../libraryIdentity'

const props = defineProps<{ result: FullTextResult; papers: LibraryPaper[]; fileLabels: FileLabels }>()
const emit = defineEmits<{ preview: [location: PdfLocation] }>()
const selected = ref('')
const explain = ref(false)
const ranking = computed(() => props.result.ranking)
const shown = computed(() => visibleHits(props.result.hits, selected.value))
const filters = computed(() => props.papers.map((p, i) => ({
  id: p.id, title: displayTitle(p.title), label: displayName(p, props.fileLabels),
  number: i + 1, count: visibleHits(props.result.hits, p.id).length,
})))
watch(() => props.result, () => { selected.value = ''; explain.value = false })
</script>

<template>
  <div v-if="ranking || result.hits.length" class="results">
    <div v-if="filters.length > 1 && result.hits.length" class="filters" role="group" aria-label="筛选本次片段">
      <button type="button" :aria-pressed="!selected" @click="selected = ''">{{ result.literal_page ? '本批' : '全部' }} {{ result.hits.length }}</button>
      <button v-for="item in filters" :key="item.id" type="button" :title="item.label"
        :aria-label="'只看第 ' + item.number + ' 篇 ' + item.label + '，' + item.count + ' 个片段'"
        :aria-pressed="selected === item.id" @click="selected = item.id">
        <span>{{ item.title }}</span>
        <small v-if="fileLabels.has(item.id)">{{ fileLabels.get(item.id) }}</small>
        <b>{{ item.count }}</b>
      </button>
    </div>
    <div v-if="ranking" class="guide">
      <button type="button" class="text-button" :aria-expanded="explain" aria-controls="rank-guide" @click="explain = !explain">
        {{ explain ? '收起排名依据' : '查看排名依据' }}
      </button>
      <div v-show="explain" id="rank-guide">
        <strong>{{ ranking.pool }} 段候选 · 最多返回 {{ ranking.limit }} 段</strong>
        <p v-if="ranking.rrf_k !== null">关键词 {{ ranking.bm25_pool }} 段，向量 {{ ranking.embedding_pool }} 段，重合 {{ ranking.shared_pool }} 段。RRF 常数 {{ ranking.rrf_k }}，分别按通道名次融合。</p>
        <p v-if="ranking.rerank_ms !== null && ranking.pool">重排耗时 {{ ranking.rerank_ms.toFixed(1) }} 毫秒。重排前展示名次来自融合列表。</p>
        <p v-if="ranking.coverage">优先展示每篇进入候选池的首个片段。相关性名次保留调整前的次序，展示名次按跨论文覆盖调整后计算。<template v-if="ranking.method === 'rerank'">重排前的展示也按论文覆盖调整。</template></p>
        <p>名次只反映本次查找。筛选不重新排序，片段是否支持结论需查看原页。</p>
      </div>
    </div>
    <div v-if="selected" aria-live="polite" class="empty muted">
      <template v-if="result.literal_page">本批有 {{ shown.length }} 页来自这篇论文。翻页后将显示新一批的全部匹配页。</template>
      <template v-else-if="shown.length">已筛选出 {{ shown.length }} 个片段，保留本次查找的名次。</template>
      <template v-else>本次返回中没有这篇论文的片段。可换用原文关键词，或单独选择该论文查找。</template>
    </div>
    <button v-for="hit in shown" :key="hit.paper_id + '-' + hit.page + '-' + hit.start"
      type="button" class="hit" @click="emit('preview', hit)">
      <strong>{{ labeledTitle(hit.title, fileLabels.get(hit.paper_id)) }} · 第 {{ hit.page }} 页<template v-if="hit.literal_match"> · {{ hit.literal_match.occurrences }} 处</template></strong>
      <span v-if="explain && ranking && hit.ranks" class="rank-info">
        <span>{{ rankExplanation(ranking, hit.ranks).join(' · ') }}</span>
        <b v-if="coverageNote(ranking, hit.ranks)">{{ coverageNote(ranking, hit.ranks) }}</b>
      </span>
      <span v-if="hit.section" class="muted">{{ hit.section }}</span>
      <span v-if="hit.literal_match" class="exact"><LiteralExcerpt :location="hit" /></span>
      <span v-else class="excerpt"><LiteralExcerpt :location="hit" /></span>
    </button>
  </div>
</template>

<style scoped>
.results { display: grid; grid-template-columns: minmax(0, 1fr); gap: 12px; }
.filters { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
.filters button {
  min-width: 0; max-width: 100%; padding: 6px 10px; background: var(--field); border: 1px solid var(--line);
  font-size: 12px; border-radius: 9px; display: inline-flex; align-items: center; gap: 7px; min-height: 30px;
}
.filters button[aria-pressed=true] { background: var(--tint); color: var(--accent); border-color: currentColor; }
.filters button span { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; max-width: 160px; }
.filters small { flex-shrink: 0; max-width: 58%; overflow-wrap: anywhere; font-size: 12px; }
.filters b { font-variant-numeric: tabular-nums; font-weight: 600; }
.guide { font-size: 12px; }
#rank-guide { background: var(--field); border: 1px solid var(--line); border-radius: 10px; padding: 12px; margin-top: 8px; line-height: 1.6; }
#rank-guide p { color: var(--muted); margin-top: 4px; }
.empty { line-height: 1.6; }
.hit { display: grid; grid-template-columns: minmax(0, 1fr); gap: 4px; text-align: left; background: transparent; border: none; border-top: 1px solid var(--line); padding: 12px 0 0; font-size: 13px; overflow-wrap: anywhere; }
.hit strong { color: var(--accent); }
.hit:hover strong { text-decoration: underline; }
.rank-info { font-size: 12px; line-height: 1.7; font-variant-numeric: tabular-nums; color: var(--muted); }
.rank-info b { display: inline-block; background: var(--tint); border-radius: 5px; color: var(--accent); padding: 0 5px; font-weight: 500; margin-left: 4px; }
.excerpt { display: -webkit-box; -webkit-line-clamp: 4; -webkit-box-orient: vertical; line-height: 1.58; overflow: hidden; }
.exact { line-height: 1.58; white-space: pre-wrap; }
</style>
