import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

export default defineConfig({
  server: {
    host: "0.0.0.0",
    port: 8080,
    strictPort: true,
    proxy: { "/api": "http://127.0.0.1:8765", "/music": "http://127.0.0.1:8765" },
  },
  preview: {
    host: "127.0.0.1",
    port: 8081,
    strictPort: true,
    proxy: { "/api": "http://127.0.0.1:8765", "/music": "http://127.0.0.1:8765" },
  },
  plugins: [tailwindcss(), react()],
});
