import { describe, expect, it } from "vitest";
import { loginSchema } from "../loginSchema";
import { registerSchema } from "../registerSchema";
import { forgotPasswordSchema } from "../forgotPasswordSchema";
import { resetPasswordSchema } from "../resetPasswordSchema";

type Issue = { path: PropertyKey[]; message: string };
const issues = (result: { success: boolean; error?: { issues: Issue[] } }) =>
  result.success ? [] : result.error!.issues.map((i) => `${i.path.join(".")}: ${i.message}`).sort();

describe("loginSchema", () => {
  const valid = { companySlug: "acme-gmbh", email: "anna@example.com", password: "x" };

  it("accepts a valid sign-in", () => {
    expect(loginSchema.safeParse(valid).success).toBe(true);
  });

  it("reports every missing or invalid field with its own message", () => {
    expect(issues(loginSchema.safeParse({ companySlug: "", email: "anna", password: "" }))).toEqual([
      "companySlug: Company URL is required",
      "companySlug: Use lowercase letters, numbers, and hyphens only",
      "email: Enter a valid email address",
      "password: Password is required",
    ]);
  });

  it.each(["Acme", "acme_gmbh", "-acme", "acme--gmbh"])("rejects company URL %s", (slug) => {
    expect(issues(loginSchema.safeParse({ ...valid, companySlug: slug }))).toEqual([
      "companySlug: Use lowercase letters, numbers, and hyphens only",
    ]);
  });

  it("rejects a company URL longer than 80 characters", () => {
    expect(issues(loginSchema.safeParse({ ...valid, companySlug: "a".repeat(81) }))).toEqual([
      "companySlug: Company URL must not exceed 80 characters",
    ]);
  });

  it.each(["anna@localhost", "anna@example", "a..b@example.com", ".anna@example.com"])(
    "rejects email %s",
    (email) => {
      expect(issues(loginSchema.safeParse({ ...valid, email }))).toEqual([
        "email: Enter a valid email address",
      ]);
    },
  );

  it.each(["o'brien@example.ie", "anna.b+crm@example.co.uk"])("accepts email %s", (email) => {
    expect(loginSchema.safeParse({ ...valid, email }).success).toBe(true);
  });
});

describe("registerSchema", () => {
  const valid = {
    companyName: "Acme",
    firstName: "Anna",
    lastName: "Berg",
    email: "anna@example.com",
    password: "abc12345",
    confirmPassword: "abc12345",
  };

  it("accepts a valid registration", () => {
    expect(registerSchema.safeParse(valid).success).toBe(true);
  });

  it("requires names and a two-character company name", () => {
    expect(issues(registerSchema.safeParse({ ...valid, companyName: "A", firstName: "", lastName: "" }))).toEqual([
      "companyName: Company name must be at least 2 characters",
      "firstName: First name is required",
      "lastName: Last name is required",
    ]);
  });

  it.each([
    ["abc1234", "Password must be at least 8 characters"],
    ["12345678", "Password must contain both letters and numbers"],
    ["abcdefgh", "Password must contain both letters and numbers"],
  ])("rejects password %s", (password, message) => {
    expect(issues(registerSchema.safeParse({ ...valid, password, confirmPassword: password }))).toEqual([
      `password: ${message}`,
    ]);
  });

  it("reports a password mismatch on the confirmation field", () => {
    expect(issues(registerSchema.safeParse({ ...valid, confirmPassword: "abc123456" }))).toEqual([
      "confirmPassword: Passwords do not match",
    ]);
  });
});

describe("forgotPasswordSchema and resetPasswordSchema", () => {
  it("requires a valid email to request a reset", () => {
    expect(issues(forgotPasswordSchema.safeParse({ email: "" }))).toEqual(["email: Enter a valid email address"]);
    expect(forgotPasswordSchema.safeParse({ email: "anna@example.com" }).success).toBe(true);
  });

  it("applies the registration password rule and the match check", () => {
    expect(issues(resetPasswordSchema.safeParse({ password: "12345678", confirmPassword: "12345678" }))).toEqual([
      "password: Password must contain both letters and numbers",
    ]);
    expect(issues(resetPasswordSchema.safeParse({ password: "abc12345", confirmPassword: "abc12346" }))).toEqual([
      "confirmPassword: Passwords do not match",
    ]);
    expect(resetPasswordSchema.safeParse({ password: "abc12345", confirmPassword: "abc12345" }).success).toBe(true);
  });
});
