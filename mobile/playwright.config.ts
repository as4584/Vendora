import { existsSync } from 'node:fs';
import path from 'node:path';
import { defineConfig, devices } from '@playwright/test';

// The backend's own Python where there is one (this PC), else the one on PATH (CI).
const venv = ['Scripts/python.exe', 'bin/python'].map((p) => path.resolve(__dirname, '../backend/.venv', p)).find(existsSync);

const localExecutablePath = process.env.PLAYWRIGHT_EXECUTABLE_PATH;
const launchOptions = localExecutablePath ? { executablePath: localExecutablePath } : undefined;

export default defineConfig({
  testDir: './e2e',
  timeout: 30_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  workers: 1,
  reporter: [['html', { open: 'never', outputFolder: 'playwright-report' }]],
  use: {
    baseURL: 'http://localhost:3001',
    trace: 'on-first-retry',
  },
  projects: [
    {
      name: 'iPhone 12',
      use: { ...devices['iPhone 12'], defaultBrowserType: 'chromium', launchOptions },
    },
    {
      name: 'iPhone SE',
      testIgnore: '**/visual/**', // the layout tests go through every size themselves
      use: { ...devices['iPhone SE'], defaultBrowserType: 'chromium', launchOptions },
    },
  ],
  webServer: [
    {
      command: 'npx serve dist-web -p 3001 --no-clipboard',
      port: 3001,
      timeout: 30_000,
      reuseExistingServer: !process.env.CI,
    },
    {
      command: `"${venv ?? 'python'}" -m uvicorn scripts.reset_page:app --port 18765`,
      cwd: path.resolve(__dirname, '../backend'),
      port: 18765,
      timeout: 30_000,
      reuseExistingServer: !process.env.CI,
    },
  ],
});
