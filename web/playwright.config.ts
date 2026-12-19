import { defineConfig } from '@playwright/test'

const port = Number(process.env.RESEARCHOS_E2E_PORT || 8795)
const origin = `http://127.0.0.1:${port}`
export default defineConfig({
  testDir: './e2e',
  fullyParallel: false,
  workers: 1,
  timeout: 50_000,
  reporter: 'list',
  use: {
    baseURL: origin,
    acceptDownloads: true,
    screenshot: 'only-on-failure',
    launchOptions: { executablePath: process.env.RESEARCHOS_E2E_BROWSER },
  },
  webServer: {
    command: 'node e2e/server.mjs',
    url: `${origin}/api/config`,
    timeout: 30_000,
    reuseExistingServer: false,
  },
})
