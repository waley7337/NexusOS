import { describe, expect, it } from "vitest";
import { z } from "@/lib/zod";

const firstMessage = (schema: z.ZodType, value: unknown) => {
  const result = schema.safeParse(value);
  expect(result.success).toBe(false);
  return result.success ? "" : result.error.issues[0].message;
};

describe("zod message configuration (zod 3 wording kept under zod 4)", () => {
  it("keeps the zod 3 maximum-length message", () => {
    expect(firstMessage(z.string().max(3), "abcd")).toBe("String must contain at most 3 character(s)");
  });

  it("keeps the zod 3 minimum-length message", () => {
    expect(firstMessage(z.string().min(2), "a")).toBe("String must contain at least 2 character(s)");
  });

  it("keeps the zod 3 enum message", () => {
    expect(firstMessage(z.enum(["a", "b"]), "c")).toBe(
      "Invalid enum value. Expected 'a' | 'b', received 'c'",
    );
  });

  it("keeps the zod 3 uuid message", () => {
    expect(firstMessage(z.string().uuid(), "not-a-uuid")).toBe("Invalid uuid");
  });

  it("lets a message written on the schema take precedence", () => {
    expect(firstMessage(z.string().max(3, "Too long"), "abcd")).toBe("Too long");
    expect(firstMessage(z.string().uuid("Select a lead"), "x")).toBe("Select a lead");
  });

  it("accepts the UUIDv7 identifiers the backend issues", () => {
    expect(z.string().uuid().safeParse("0190f5b2-7c3e-7a1b-8c2d-1e2f3a4b5c6d").success).toBe(true);
    expect(z.string().uuid().safeParse("550e8400-e29b-41d4-a716-446655440000").success).toBe(true);
  });
});
