import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5174,
    proxy: {
      "/api": "http://127.0.0.1:6101",
      "/source.json": "http://127.0.0.1:6101",
      "/dl": "http://127.0.0.1:6101",
      "/icon": "http://127.0.0.1:6101",
    },
  },
  build: { outDir: "dist" },
});
