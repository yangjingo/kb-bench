import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./tests",
  timeout: 30000,
  retries: 1,
  webServer: {
    // 测试期间自动拉起后端（SPA + API 单端口），结束后关闭
    command:
      "C:\\Users\\y00842095\\Desktop\\kb-bench-kit\\website\\backend\\.venv\\Scripts\\python.exe -m uvicorn app.main:app --port 8000 --no-access-log",
    cwd: "C:\\Users\\y00842095\\Desktop\\kb-bench-kit\\website\\backend",
    url: "http://localhost:8000/healthz",
    reuseExistingServer: true,
    timeout: 60_000,
  },
  use: {
    baseURL: "http://localhost:8000",
    headless: true,
  },
});
