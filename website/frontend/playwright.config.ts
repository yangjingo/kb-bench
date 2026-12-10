import { defineConfig } from "@playwright/test";
import { existsSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const backend = fileURLToPath(new URL("../backend/", import.meta.url));
const localPython = join(backend, ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
const python = process.env.KB_TEST_PYTHON || (existsSync(localPython) ? localPython : "python");
const baseURL = process.env.KB_TEST_SITE || "http://127.0.0.1:8000";

export default defineConfig({
  testDir: "./tests",
  timeout: 30000,
  retries: 1,
  webServer: process.env.KB_TEST_SITE ? undefined : {
    command: `"${python}" -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log`,
    cwd: backend,
    url: `${baseURL}/healthz`,
    reuseExistingServer: true,
    timeout: 60_000,
  },
  use: {
    baseURL,
    headless: true,
    channel: process.env.KB_TEST_BROWSER_CHANNEL,
  },
});
