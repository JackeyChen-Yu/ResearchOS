import { expect, test } from 'vitest'
import { parse } from 'vue/compiler-sfc'

// External paper and model text must remain text even when it looks like markup.
function htmlBindings(source: string) {
  const { descriptor, errors } = parse(source)
  expect(errors).toEqual([])
  const pending = [...(descriptor.template?.ast?.children ?? [])]
  const found: string[] = []
  for (const node of pending) {
    if (!('props' in node)) continue
    pending.push(...node.children)
    for (const prop of node.props) {
      if (!('modifiers' in prop)) continue
      const key = prop.arg && 'content' in prop.arg ? prop.arg.content : ''
      if (prop.name === 'html' || (prop.name === 'bind' && /^(inner|outer)-?html$/i.test(key))) {
        found.push(prop.loc.source)
      }
    }
  }
  return found
}

test('Vue templates render paper and report content without raw HTML bindings', () => {
  const files = import.meta.glob<string>('./**/*.vue', { eager: true, query: '?raw', import: 'default' })
  expect(files).toHaveProperty(['./App.vue'])
  for (const [file, source] of Object.entries(files)) {
    expect(htmlBindings(source), file).toEqual([])
  }
})

test('the template check catches nested HTML directives but allows interpolation', () => {
  const template = '<template><div>{{ text }}<b v-html="text"/><i :innerHTML="text"/></div></template>'
  expect(htmlBindings(template)).toEqual(['v-html="text"', ':innerHTML="text"'])
})
