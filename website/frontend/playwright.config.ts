import { defineConfig } from "@playwright/test";
import { existsSync, mkdtempSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { fileURLToPath } from "node:url";

const backend = fileURLToPath(new URL("../backend/", import.meta.url));
const localPython = join(backend, ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
const python = process.env.KB_TEST_PYTHON || (existsSync(localPython) ? localPython : "python");
const baseURL = process.env.KB_TEST_SITE || "http://127.0.0.1:8000";
// 自起服务时用隔离临时库，避免共享库中的历史数据影响 UI 断言的可复现性。
const isolatedDir = process.env.KB_TEST_SITE ? undefined : mkdtempSync(join(tmpdir(), "kb-ui-"));

export default defineConfig({
  testDir: "./tests",
  timeout: 30000,
  retries: 1,
  webServer: process.env.KB_TEST_SITE ? undefined : {
    command: `"${python}" seed.py && "${python}" -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log`,
    cwd: backend,
    url: `${baseURL}/healthz`,
    reuseExistingServer: true,
    timeout: 60_000,
    env: isolatedDir ? {
      KB_DB: join(isolatedDir, "kb.db"),
      KB_ARTIFACT_ROOT: join(isolatedDir, "objects"),
    } : undefined,
  },
  use: {
    baseURL,
    headless: true,
    channel: process.env.KB_TEST_BROWSER_CHANNEL,
  },
});
