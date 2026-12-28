import { spawn } from 'node:child_process'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'

const repo = resolve(process.cwd(), '..')
const testRoot = mkdtempSync(join(tmpdir(), 'researchos-browser-'))
const binary = process.env.RESEARCHOS_BIN || (process.platform === 'win32'
  ? join(repo, '.venv', 'Scripts', 'researchos.exe')
  : join(repo, '.venv', 'bin', 'researchos'))
const env = {
  ...process.env,
  RESEARCHOS_MODE: 'offline',
  ENABLE_REMOTE_TRACING: 'false',
  ENABLE_LONG_TERM_MEMORY: 'false',
  LLM_API_KEY: '',
  OPENALEX_API_KEY: '',
  TAVILY_API_KEY: '',
  RESEARCHOS_DATA_DIR: join(testRoot, 'data'),
}
const runs = join(testRoot, 'runs')
delete env.EMBEDDING_MODEL_DIR
delete env.RERANKER_MODEL_DIR
if (process.env.RESEARCHOS_E2E_MODELS) {
  const root = resolve(process.env.RESEARCHOS_E2E_MODELS)
  env.EMBEDDING_MODEL_DIR = join(root, 'multilingual-e5-small')
  env.RERANKER_MODEL_DIR = join(root, 'mmarco-minilm')
}
// Use the disposable profile as the working directory so Settings cannot load a developer's .env.
const server = spawn(binary, [
  'serve', '--port', process.env.RESEARCHOS_E2E_PORT || '8795',
  '--runs-dir', runs, '--web-dir', process.env.RESEARCHOS_E2E_WEB_DIR || join(repo, 'web', 'dist'),
], { cwd: testRoot, env, stdio: 'inherit' })
process.on('SIGTERM', () => server.kill('SIGTERM'))
process.on('SIGINT', () => server.kill('SIGINT'))
server.on('exit', code => {
  rmSync(testRoot, { force: true, recursive: true })
  process.exit(code ?? 0)
})
