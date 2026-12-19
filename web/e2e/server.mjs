import { spawn, spawnSync } from 'node:child_process'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'

const repo = resolve(process.cwd(), '..')
const testRoot = mkdtempSync(join(tmpdir(), 'researchos-browser-'))
const binary = process.env.RESEARCHOS_BIN || join(repo, '.venv', 'bin', 'researchos')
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
const archived = spawnSync(binary, [
  'eval', '--suite', 'dev', '--mode', 'offline', '--strategy', 'F', '--case-id', 'dev-01',
  '--out-dir', join(runs, 'evaluations'),
], { cwd: repo, env, stdio: 'inherit' })
if (archived.status !== 0) {
  rmSync(testRoot, { force: true, recursive: true })
  process.exit(1)
}
const server = spawn(binary, [
  'serve', '--port', process.env.RESEARCHOS_E2E_PORT || '8795',
  '--runs-dir', runs, '--web-dir', join(repo, 'web', 'dist'),
], { cwd: repo, env, stdio: 'inherit' })
process.on('SIGTERM', () => server.kill('SIGTERM'))
process.on('SIGINT', () => server.kill('SIGINT'))
server.on('exit', code => {
  rmSync(testRoot, { force: true, recursive: true })
  process.exit(code ?? 0)
})
