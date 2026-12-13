/**
 * Strongly typed public environment variables (Vite `import.meta.env`).
 * Only `VITE_*` keys are safe here — they are embedded in client bundles.
 * Private API keys and DB/Redis/JWT secrets must stay on the FastAPI backend.
 */
export const env = {
  apiBaseUrl: import.meta.env.VITE_API_BASE_URL ?? "/api/v1",
  appEnv: import.meta.env.MODE as "development" | "production" | "test",
  isDev: import.meta.env.DEV,
} as const;
