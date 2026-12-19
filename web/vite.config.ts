import { defineConfig } from 'vitest/config'
import vue from '@vitejs/plugin-vue'
import { cpSync } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

// PDF.js resolves these resources by filename, including CJK character maps.
const pdfjs = fileURLToPath(new URL('./node_modules/pdfjs-dist/', import.meta.url))
const resources = ['cmaps', 'standard_fonts', 'wasm', 'iccs']

export default defineConfig({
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
    writeBundle(options) {
      for (const dir of resources) {
        cpSync(resolve(pdfjs, dir), resolve(options.dir!, 'assets/pdfjs', dir), { recursive: true })
      }
    },
  }],
  server: {
    host: '127.0.0.1',
    proxy: { '/api': 'http://127.0.0.1:8000' },
  },
  test: { include: ['src/**/*.test.ts'] },
})
