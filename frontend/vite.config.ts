import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import tsConfigPaths from "vite-tsconfig-paths";

/** 开发服代理到 traceview 后端（9411）。旧系统在 9400，两套可并存。 */
const BACKEND = "http://127.0.0.1:9411";

export default defineConfig({
  plugins: [react(), tailwindcss(), tsConfigPaths()],
  server: {
    // 显式 127.0.0.1：默认只监听 ::1，浏览器输 127.0.0.1 会连不上
    host: "127.0.0.1",
    port: 5273,
    strictPort: true,
    proxy: {
      "/api": BACKEND,
    },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
  },
});
