/**
 * Guards the security headers in vercel.json (rework of b2a7d32 and 3853742
 * from security/frontend-hardening). The policy must keep Stripe Checkout
 * working: Stripe.js, its iframes and its API must stay allowed, and the
 * Permissions-Policy must not disable the Payment Request API for Stripe.
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

type Header = { key: string; value: string };
const config = JSON.parse(readFileSync(resolve(__dirname, "../../vercel.json"), "utf8")) as {
  rewrites: { source: string; destination: string }[];
  headers: { source: string; headers: Header[] }[];
};
const global = config.headers.find((h) => h.source === "/(.*)")!.headers;
const header = (key: string) => global.find((h) => h.key === key)?.value;
const csp = Object.fromEntries(
  header("Content-Security-Policy-Report-Only")!
    .split(";")
    .map((d) => d.trim().split(/\s+/))
    .map(([name, ...values]) => [name, values]),
);

describe("vercel.json security headers", () => {
  it("keeps the SPA rewrite that excludes /api", () => {
    expect(config.rewrites).toEqual([{ source: "/((?!api/).*)", destination: "/index.html" }]);
  });

  it("sets the baseline headers", () => {
    expect(header("X-Content-Type-Options")).toBe("nosniff");
    expect(header("X-Frame-Options")).toBe("DENY");
    expect(header("Referrer-Policy")).toBe("strict-origin-when-cross-origin");
    expect(header("Cross-Origin-Opener-Policy")).toBe("same-origin");
  });

  it("ships the CSP in report-only mode first", () => {
    expect(header("Content-Security-Policy")).toBeUndefined();
    expect(header("Content-Security-Policy-Report-Only")).toBeDefined();
  });

  it("allows what Stripe Checkout needs", () => {
    expect(csp["script-src"]).toContain("https://js.stripe.com");
    expect(csp["frame-src"]).toEqual(expect.arrayContaining(["https://js.stripe.com", "https://hooks.stripe.com"]));
    expect(csp["connect-src"]).toContain("https://api.stripe.com");
    expect(header("Permissions-Policy")).toContain('payment=(self "https://js.stripe.com")');
    expect(header("Permissions-Policy")).not.toMatch(/payment=\(\)/);
  });

  it("allows the production API origin and nothing unexpected", () => {
    expect(csp["connect-src"]).toEqual(["'self'", "https://nexusos-1-sngr.onrender.com", "https://api.stripe.com"]);
    expect(csp["script-src"]).toEqual(["'self'", "https://js.stripe.com"]);
    expect(csp["object-src"]).toEqual(["'none'"]);
    expect(csp["frame-ancestors"]).toEqual(["'none'"]);
    expect(csp["script-src"]).not.toContain("'unsafe-inline'");
    expect(csp["script-src"]).not.toContain("'unsafe-eval'");
  });
});
