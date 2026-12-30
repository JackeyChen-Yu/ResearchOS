import { describe, expect, it } from 'vitest'
import { composerIssue } from './composerBudget'

const limits = { max_tools: 12, max_model_calls: 8, round_limit: 6 }
const draft = { tools: 12, models: 8, rounds: 6 }

describe('new study limits', () => {
  it('does not replace a reused budget or treat the server default as a round cap', () => {
    const config = { ...limits, max_rounds: 3 }
    expect(composerIssue(config, draft)).toBeNull()
    const earlier = Object.freeze({ ...draft, models: 12 })
    expect(composerIssue(config, earlier)?.field).toBe('models')
    expect(earlier.models).toBe(12)
    expect(composerIssue(null, earlier)).toBeNull()
  })

  it('distinguishes an impossible service limit from an editable value', () => {
    for (const max_model_calls of [1, 2, 3]) {
      expect(composerIssue({ ...limits, max_model_calls }, draft)?.field).toBe('service')
    }
    expect(composerIssue({ ...limits, max_model_calls: 4 }, { ...draft, models: 4 })).toBeNull()
    expect(composerIssue(limits, { ...draft, tools: 1, rounds: 1, models: 4 })).toBeNull()
  })

  it.each([
    ['tools', 0], ['tools', 13], ['models', 3], ['models', 8.1], ['models', NaN],
    ['rounds', 0], ['rounds', 7], ['rounds', 1.5],
  ])('identifies the field %s with invalid value %s', (field, value) => {
    expect(composerIssue(limits, { ...draft, [field]: value })?.field).toBe(field)
  })

  it('validates paired publication dates including equal days and inclusive year bounds', () => {
    const issue = (from: string, until: string) => composerIssue(limits, { ...draft, from, until })?.field
    expect(issue('', '')).toBeUndefined()
    expect(issue('1800-01-01', '2100-12-31')).toBeUndefined()
    expect(issue('2024-03-12', '2024-03-12')).toBeUndefined()
    expect(issue('2024-03-12', '')).toBe('until')
    expect(issue('', '2024-03-12')).toBe('from')
    expect(issue('2024-03-12', '2024-03-11')).toBe('until')
    expect(issue('1799-12-31', '2000-01-01')).toBe('from')
    expect(issue('2020-01-01', '2101-01-01')).toBe('until')
  })
})
