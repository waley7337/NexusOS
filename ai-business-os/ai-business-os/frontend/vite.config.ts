import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";
import path from "node:path";

export default defineConfig(({ mode }) => {
  const { VITE_API_BASE_URL: apiBaseUrl } = loadEnv(mode, process.cwd(), "VITE_");
  if (apiBaseUrl) {
    const url = new URL(apiBaseUrl, "https://nexusos.invalid");
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password || url.search || url.hash) {
      throw new Error("VITE_API_BASE_URL must be an HTTP(S) base URL without credentials, query, or fragment.");
    }
  }

  return {
    // Publish only the public API origin. Other VITE_ variables stay server-side.
    envPrefix: [],
    define: {
      "import.meta.env.VITE_API_BASE_URL": apiBaseUrl === undefined ? "undefined" : JSON.stringify(apiBaseUrl),
    },
    plugins: [react()],
    resolve: {
      alias: { "@": path.resolve(__dirname, "./src") },
    },
    server: {
      port: 5173,
      proxy: {
        "/api": { target: "http://localhost:8000", changeOrigin: true },
      },
    },
    build: {
      rollupOptions: {
        output: {
          manualChunks: {
            react: ["react", "react-dom", "react-router-dom"],
            motion: ["framer-motion"],
            table: ["@tanstack/react-table"],
          },
        },
      },
    },
  };
});
