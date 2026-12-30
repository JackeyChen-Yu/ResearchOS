import type { Comparison, Dimension, Report } from './api'

export const dimensions: Record<Dimension, string> = {
  method: '研究方法', dataset: '数据集', metric: '指标',
  budget: '实验预算', result: '主要结果', limitation: '局限',
}

export function hasUnlisted(comparison: Comparison) {
  const fields = Object.keys(dimensions) as Dimension[]
  return !comparison.conditions || comparison.papers.some(p => fields.some(field => !p.cells[field]))
}

type Link = { id: string; number: number; page: number }

// These are the paper's existing references, not proposed evidence for a missing dimension.
export function paperCitations(papers: Comparison['papers'], references: Report['references']) {
  const result = new Map<string, Link[]>()
  const numbers = new Map<number, number>()
  const ids = new Map<string, number>()
  for (const { number, evidence } of references) {
    numbers.set(number, (numbers.get(number) ?? 0) + 1)
    ids.set(evidence.evidence_id, (ids.get(evidence.evidence_id) ?? 0) + 1)
  }
  for (const paper of papers) {
    const key = paper.library_id
    if (!key?.trim() || !/^[a-f0-9]{64}$/.test(paper.sha256) ||
        papers.filter(p => p.library_id === key || p.sha256 === paper.sha256).length !== 1) continue
    const links: Link[] = []
    references.forEach(({ number, source, evidence }, index) => {
      const { page, start, end } = evidence.locator
      const id = evidence.evidence_id
      if (source.library_id !== key || source.content_hash !== paper.sha256 ||
          source.source_type !== 'paper' || source.title !== paper.title || !source.source_id?.trim() ||
          (evidence.source_id != null && evidence.source_id !== source.source_id) ||
          evidence.scope !== 'full_text' || !evidence.snapshot_id?.trim() || !id?.trim() ||
          ids.get(id) !== 1 || number !== index + 1 || numbers.get(number) !== 1 ||
          !page || !Number.isSafeInteger(page) || page < 1 ||
          !Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start < 0 ||
          !evidence.exact_span?.trim() || [...evidence.exact_span].length !== end - start) return
      links.push({ id, number, page })
    })
    if (links.length) result.set(key, links)
  }
  return result
}
