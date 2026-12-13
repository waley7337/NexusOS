/**
 * Central HTTP client.
 *
 * Responsibilities:
 *  - attach the access token to every request
 *  - transparently refresh on 401 (single-flight: concurrent 401s in a tab
 *    share one refresh call; tabs coordinate through a Web Lock and the
 *    shared token store), then retry the original request
 *  - unwrap the standard envelope so callers work with `data` directly
 */
import axios, { AxiosError, type AxiosRequestConfig } from "axios";
import { env } from "@/config/env";
import { queryClient } from "@/lib/query-client";
import { ROUTES } from "@/constants/routes";
import { useAuthStore } from "@/stores/auth";
import type { ApiError, ApiResponse } from "@/types/api";

export const api = axios.create({
  baseURL: env.apiBaseUrl,
  timeout: 30_000,
});

api.interceptors.request.use((config) => {
  const token = useAuthStore.getState().accessToken;

  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }

  return config;
});
let refreshPromise: Promise<string | null> | null = null;

/** Session expiration teardown — §5.11: tenant data must not survive logout. */
function expireSession() {
  useAuthStore.getState().clear();
  queryClient.clear();
  if (!window.location.pathname.startsWith(ROUTES.login)) {
    window.location.href = `${ROUTES.login}?sessionExpired=1`;
  }
}

/**
 * Runs `fn` while holding a cross-tab lock where the browser supports the Web
 * Locks API, so two tabs never present the same refresh token at once.
 * Tokens live in localStorage, which all tabs share; without this, tabs whose
 * access tokens expire together race on one refresh token, and the backend
 * (correctly) lets only one of them rotate it.
 */
async function withRefreshLock<T>(fn: () => Promise<T>): Promise<T> {
  const locks = typeof navigator !== "undefined" ? navigator.locks : undefined;
  if (locks?.request) {
    return locks.request("nexus-auth-refresh", fn);
  }
  return fn();
}

/** Pulls tokens another tab may have written to localStorage meanwhile. */
async function rehydrateTokens(): Promise<void> {
  await useAuthStore.persist?.rehydrate();
}

async function refreshAccessToken(): Promise<string | null> {
  const sentWith = useAuthStore.getState().refreshToken;
  return withRefreshLock(async () => {
    await rehydrateTokens();
    const { accessToken, refreshToken, setTokens } = useAuthStore.getState();
    if (!refreshToken) return null;
    // Another tab already rotated the token while this one waited: use its
    // result instead of presenting a token the server has retired (which
    // reuse detection would treat as theft and revoke every session).
    if (refreshToken !== sentWith && accessToken) return accessToken;
    try {
      const res = await axios.post<ApiResponse<{ accessToken: string; refreshToken: string }>>(
        `${env.apiBaseUrl}/auth/refresh`,
        { refreshToken },
      );
      const tokens = res.data.data;
      if (!tokens) throw new Error("No tokens in refresh response");
      setTokens(tokens.accessToken, tokens.refreshToken);
      return tokens.accessToken;
    } catch {
      // A browser without Web Locks can still lose a race to another tab;
      // if that tab stored a newer pair, adopt it rather than logging out.
      await rehydrateTokens();
      const latest = useAuthStore.getState();
      if (latest.refreshToken && latest.refreshToken !== refreshToken && latest.accessToken) {
        return latest.accessToken;
      }
      expireSession();
      return null;
    }
  });
}

api.interceptors.response.use(
  (response) => response,
  async (error: AxiosError) => {
    const original = error.config as (AxiosRequestConfig & { _retried?: boolean }) | undefined;
    if (error.response?.status === 401 && original && !original._retried) {
      original._retried = true;
      refreshPromise ??= refreshAccessToken().finally(() => (refreshPromise = null));
      const newToken = await refreshPromise;
      if (newToken) {
        original.headers = { ...original.headers, Authorization: `Bearer ${newToken}` };
        return api(original);
      }
    }
    const body = error.response?.data;
    if (isApiErrorResponse(body)) {
      return Promise.reject(
        new ApiRequestError(body.message, body.errors ?? [], error.response?.status),
      );
    }
    // Non-envelope HTTP failures (e.g. HTML 404 from a proxy/stale deploy)
    // still become ApiRequestError so UI can classify status accurately.
    if (error.response?.status) {
      const status = error.response.status;
      const fallback =
        status === 404
          ? "Not Found"
          : status === 503
            ? "Service unavailable"
            : error.message || `Request failed (${status})`;
      return Promise.reject(new ApiRequestError(fallback, [], status));
    }
    // CORS blocks, DNS failures, and offline browsers surface as ERR_NETWORK
    // with no response. Normalize so pages show a readable message instead of
    // raw "AxiosError: Network Error".
    if (error.code === "ERR_NETWORK" || error.message === "Network Error") {
      return Promise.reject(
        new ApiRequestError(
          "Network error — the API is unreachable or blocked by CORS. Check VITE_API_BASE_URL and backend CORS_ORIGINS.",
          [{ code: "network_error" }],
        ),
      );
    }
    return Promise.reject(error);
  },
);

function isApiErrorResponse(value: unknown): value is ApiResponse<unknown> {
  if (!value || typeof value !== "object") return false;
  const body = value as Partial<ApiResponse<unknown>>;
  return body.success === false && typeof body.message === "string" &&
    (body.errors === null || Array.isArray(body.errors));
}

/** Typed request helper: unwraps the envelope, throws on business failure. */
export async function request<T>(config: AxiosRequestConfig): Promise<T> {
  const res = await api.request<ApiResponse<T>>(config);
  const body = res.data;
  if (!body.success) {
    throw new ApiRequestError(body.message, body.errors ?? []);
  }
  return body.data as T;
}

export class ApiRequestError extends Error {
  constructor(
    message: string,
    public readonly errors: ApiError[],
    public readonly status?: number,
  ) {
    super(message);
    this.name = "ApiRequestError";
  }
}
