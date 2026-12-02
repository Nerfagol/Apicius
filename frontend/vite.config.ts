import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
export default defineConfig({
  plugins: [react(), tailwindcss()],
  base: "/static/react/",
  build: {
    outDir: "../app/web/static/react",
    emptyOutDir: true,
    manifest: true,
  },
  server: { proxy: { "/api": process.env.APICIUS_DEV_BACKEND ?? "http://127.0.0.1:8088" } },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test-setup.ts"],
    maxWorkers: 2,
    restoreMocks: true,
  },
});
