import { describe, expect, it } from "vitest";
import { employeeFormSchema } from "../employeeSchema";

type Issue = { path: PropertyKey[]; message: string };
const issues = (result: { success: boolean; error?: { issues: Issue[] } }) =>
  result.success ? [] : result.error!.issues.map((i) => `${i.path.join(".")}: ${i.message}`).sort();

const base = {
  mode: "linked" as const,
  employeeNumber: "E-001",
  employmentType: "full_time" as const,
  status: "active" as const,
};

describe("employeeFormSchema", () => {
  it("accepts a linked employee without names", () => {
    expect(employeeFormSchema.safeParse(base).success).toBe(true);
  });

  it("requires first and last name for HR-only employees", () => {
    expect(issues(employeeFormSchema.safeParse({ ...base, mode: "hr_only", firstName: " ", lastName: "" }))).toEqual([
      "firstName: First name is required for HR-only employees.",
      "lastName: Last name is required for HR-only employees.",
    ]);
  });

  it("requires an employee number and limits its length", () => {
    expect(issues(employeeFormSchema.safeParse({ ...base, employeeNumber: "" }))).toEqual([
      "employeeNumber: Employee number is required.",
    ]);
    expect(issues(employeeFormSchema.safeParse({ ...base, employeeNumber: "x".repeat(41) }))).toEqual([
      "employeeNumber: String must contain at most 40 character(s)",
    ]);
  });

  it("allows an empty work email but rejects an invalid one", () => {
    expect(employeeFormSchema.safeParse({ ...base, workEmail: "" }).success).toBe(true);
    expect(issues(employeeFormSchema.safeParse({ ...base, workEmail: "anna@" }))).toEqual([
      "workEmail: Enter a valid email.",
    ]);
  });

  it("accepts an empty or UUIDv7 manager and rejects anything else", () => {
    expect(employeeFormSchema.safeParse({ ...base, managerId: "" }).success).toBe(true);
    expect(employeeFormSchema.safeParse({ ...base, managerId: "0190f5b2-7c3e-7a1b-8c2d-1e2f3a4b5c6d" }).success).toBe(true);
    expect(employeeFormSchema.safeParse({ ...base, managerId: "manager-1" }).success).toBe(false);
  });

  it("rejects an unknown status with the enum message", () => {
    expect(issues(employeeFormSchema.safeParse({ ...base, status: "fired" }))).toEqual([
      "status: Invalid enum value. Expected 'active' | 'on_leave' | 'terminated', received 'fired'",
    ]);
  });
});
