import { defineConfig } from '@playwright/test';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { join } from 'node:path';

const repo = fileURLToPath(new URL('..', import.meta.url));
const frontend = fileURLToPath(new URL('.', import.meta.url));
const api = 'http://127.0.0.1:28180';
const site = 'http://127.0.0.1:25173';
const sqlite = join(tmpdir(), `twiggy-browser-${process.pid}.db`).replaceAll('\\', '/');

export default defineConfig({
  testDir: 'e2e',
  use: {
    baseURL: site,
    browserName: 'chromium',
    launchOptions: { executablePath: process.env.TWIGGY_CHROMIUM_EXECUTABLE },
  },
  webServer: process.env.TWIGGY_EXTERNAL_TEST_SERVERS === '1' ? undefined : [
    {
      command: `"${process.env.TWIGGY_PYTHON ?? 'python'}" -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 28180`,
      cwd: repo,
      env: {
        APP_ENV: 'test',
        ENABLE_EVAL_TOKENS: 'true',
        ENFORCE_OPEN_HOURS: 'false',
        SIMULATOR_STEP_SECONDS: '0.3',
        DATABASE_URL: process.env.TWIGGY_TEST_DATABASE_URL ?? `sqlite+aiosqlite:///${sqlite}`,
      },
      url: `${api}/health`,
      timeout: 60_000,
    },
    {
      command: 'npm run dev -- --host 127.0.0.1 --port 25173 --strictPort',
      cwd: frontend,
      env: { VITE_API_BASE_URL: api },
      url: site,
      timeout: 45_000,
    },
  ],
});
