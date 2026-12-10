import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { existsSync, readdirSync } from "node:fs";
import { defineConfig } from "vite";
import { fileURLToPath, URL } from "node:url";

const downloads = fileURLToPath(new URL("./public/downloads/", import.meta.url));
const cliWheels = existsSync(downloads)
  ? readdirSync(downloads, { withFileTypes: true })
      .filter((file) => file.isFile() && /^kb_bench-\d+\.\d+\.\d+-py3-none-any\.whl$/.test(file.name))
      .map((file) => file.name)
      .sort((left, right) => right.localeCompare(left, "en", { numeric: true }))
  : [];

export default defineConfig({
  plugins: [react(), tailwindcss()],
  define: { __KB_CLI_WHEEL__: JSON.stringify(cliWheels[0] ?? "") },
  resolve: {
    alias: {
      "@": fileURLToPath(new URL("./src", import.meta.url)),
    },
  },
  server: {
    proxy: {
      "/api": "http://127.0.0.1:8000",
      "/healthz": "http://127.0.0.1:8000",
    },
  },
});
