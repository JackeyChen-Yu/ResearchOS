import { defineConfig } from 'vitest/config'
import vue from '@vitejs/plugin-vue'
import { createHash } from 'node:crypto'
import { cpSync, lstatSync, readdirSync, readFileSync, writeFileSync } from 'node:fs'
import { relative, resolve, sep } from 'node:path'
import { fileURLToPath } from 'node:url'

// PDF.js resolves these resources by filename, including CJK character maps.
const pdfjs = fileURLToPath(new URL('./node_modules/pdfjs-dist/', import.meta.url))
const resources = ['cmaps', 'standard_fonts', 'wasm', 'iccs']

const root = fileURLToPath(new URL('./', import.meta.url))
const stamp = 'workbench-build.json'

// Match scripts/audit_package.py byte for byte, including across OS line endings.
// Hash paths as well as bytes, and keep local paths and source text out of the build.
function files(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap(entry => {
    const path = resolve(dir, entry.name)
    if (entry.isDirectory()) return files(path)
    if (!entry.isFile()) throw new Error('Unexpected link or special file in workbench')
    return [path]
  })
}
function fingerprint(base: string, paths: string[], { source = false, mode = '' } = {}) {
  const rows = paths.map(path => {
    if (!lstatSync(path).isFile()) throw new Error('Expected regular workbench input')
    const name = relative(base, path).split(sep).join('/')
    const data = source ? readFileSync(path, 'utf8').replaceAll('\r\n', '\n') : readFileSync(path)
    const hash = createHash('sha256').update(data).digest('hex')
    return Buffer.from(name + '\0' + hash + '\n')
  }).sort(Buffer.compare)
  const hash = createHash('sha256')
  // Identical source trees can produce the benchmark UI. Bind the actual Vite
  // mode to the asset digest so relabelling the stamp alone fails verification.
  if (!source) hash.update('mode\0' + mode + '\n')
  return hash.update(Buffer.concat(rows)).digest('hex')
}
function sourceHash() {
  const fixed = ['package.json', 'package-lock.json', 'tsconfig.json', 'vite.config.ts', 'index.html']
  const inputs = files(resolve(root, 'src')).filter(p => /\.(?:vue|ts|css)$/.test(p) && !p.endsWith('.test.ts'))
  return fingerprint(root, [...fixed.map(name => resolve(root, name)), ...inputs], { source: true })
}
let started = ''

export default defineConfig(({ mode }) => ({
  plugins: [vue(), {
    name: 'local-pdf-resources',
    configureServer(server) {
      server.middlewares.use((request, _response, next) => {
        if (resources.some(dir => request.url?.startsWith(`/assets/pdfjs/${dir}/`))) {
          request.url = request.url!.replace('/assets/pdfjs/', '/node_modules/pdfjs-dist/')
        }
        next()
      })
    },
  }, {
    name: 'verified-workbench',
    apply: 'build',
    enforce: 'post',
    buildStart() { started = sourceHash() },
    writeBundle: {
      order: 'post',
      sequential: true,
      handler(options) {
        const dist = options.dir!
        for (const dir of resources) {
          cpSync(resolve(pdfjs, dir), resolve(dist, 'assets/pdfjs', dir), { recursive: true })
        }
        if (started !== sourceHash()) throw new Error('Workbench inputs changed during build')
        const assets = files(dist).filter(p => p !== resolve(dist, stamp))
        const version = JSON.parse(readFileSync(resolve(root, 'package.json'), 'utf8')).version
        const record = { schema: 2, mode, version, inputs_sha256: started,
          files: assets.length, assets_sha256: fingerprint(dist, assets, { mode }) }
        writeFileSync(resolve(dist, stamp), JSON.stringify(record) + '\n', { flag: 'wx' })
      },
    },
  }],
  server: {
    host: '127.0.0.1',
    proxy: { '/api': 'http://127.0.0.1:8000' },
  },
  test: { include: ['src/**/*.test.ts'] },
}))
