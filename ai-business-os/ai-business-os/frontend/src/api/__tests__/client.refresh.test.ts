import axios, {
  AxiosError,
  type AxiosAdapter,
  type AxiosResponse,
  type InternalAxiosRequestConfig,
} from "axios";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../client";
import { STORAGE_KEYS } from "@/constants/storage";
import { useAuthStore } from "@/stores/auth";

const originalAdapter = api.defaults.adapter;

/** First call → 401, later calls → 200 echoing the Authorization header. */
function expiringThenOk(): { seen: string[] } {
  const seen: string[] = [];
  let calls = 0;
  const adapter: AxiosAdapter = (config) => {
    calls += 1;
    seen.push(String(config.headers?.Authorization ?? ""));
    const status = calls === 1 ? 401 : 200;
    const response: AxiosResponse = {
      config: config as InternalAxiosRequestConfig,
      data: { success: status === 200, data: { ok: true }, message: "", errors: null },
      headers: {},
      status,
      statusText: String(status),
    };
    return status === 200
      ? Promise.resolve(response)
      : Promise.reject(new AxiosError("Unauthorized", "ERR_BAD_REQUEST", config, undefined, response));
  };
  api.defaults.adapter = adapter;
  return { seen };
}

/** What another tab's `setTokens` leaves in the shared localStorage. */
function anotherTabStored(accessToken: string, refreshToken: string) {
  localStorage.setItem(
    STORAGE_KEYS.auth,
    JSON.stringify({ state: { accessToken, refreshToken, user: null }, version: 0 }),
  );
}

describe("refresh coordination across tabs (SEC-1)", () => {
  beforeEach(() => {
    localStorage.clear();
    useAuthStore.setState({ accessToken: "old-access", refreshToken: "old-refresh", user: null });
  });

  afterEach(() => {
    api.defaults.adapter = originalAdapter;
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("uses tokens another tab already rotated instead of presenting the retired refresh token", async () => {
    const { seen } = expiringThenOk();
    const post = vi.spyOn(axios, "post");
    // The other tab rotated after this tab sent its request but before the
    // 401 came back.
    anotherTabStored("tab-b-access", "tab-b-refresh");

    await api.get("/dashboard/metrics");

    expect(post).not.toHaveBeenCalled();
    expect(seen.at(-1)).toBe("Bearer tab-b-access");
    expect(useAuthStore.getState().refreshToken).toBe("tab-b-refresh");
  });

  it("refreshes normally when no other tab rotated", async () => {
    const { seen } = expiringThenOk();
    const post = vi.spyOn(axios, "post").mockResolvedValue({
      data: { success: true, data: { accessToken: "new-access", refreshToken: "new-refresh" } },
    });

    await api.get("/dashboard/metrics");

    expect(post).toHaveBeenCalledTimes(1);
    expect(post.mock.calls[0][1]).toEqual({ refreshToken: "old-refresh" });
    expect(seen.at(-1)).toBe("Bearer new-access");
  });

  it("adopts a newer token written by another tab after losing the refresh race", async () => {
    const { seen } = expiringThenOk();
    vi.spyOn(axios, "post").mockImplementation(async () => {
      // The other tab won: it stored its pair, and the server rejects ours.
      anotherTabStored("winner-access", "winner-refresh");
      throw new AxiosError("Invalid or expired refresh token.", "ERR_BAD_REQUEST");
    });

    await api.get("/dashboard/metrics");

    expect(seen.at(-1)).toBe("Bearer winner-access");
    expect(useAuthStore.getState().refreshToken).toBe("winner-refresh");
  });

  it("serialises refreshes through the Web Locks API when the browser has it", async () => {
    expiringThenOk();
    vi.spyOn(axios, "post").mockResolvedValue({
      data: { success: true, data: { accessToken: "new-access", refreshToken: "new-refresh" } },
    });
    const request = vi.fn((_name: string, cb: () => Promise<unknown>) => cb());
    vi.stubGlobal("navigator", { ...navigator, locks: { request } });

    await api.get("/dashboard/metrics");

    expect(request).toHaveBeenCalledWith("nexus-auth-refresh", expect.any(Function));
  });
});
