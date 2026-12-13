/**
 * The single entry point for zod in this app. Import `z` from here, not from
 * "zod", so the message configuration below is always applied before any
 * schema is used.
 *
 * zod 4 changed the wording of its built-in messages (for example
 * "Too big: expected string to have <=200 characters"). Forms show these
 * messages directly when a field has no custom message, so this restores the
 * zod 3 wording users already see. Messages written on a schema still take
 * precedence over this map.
 */
import { z } from "zod";

const quote = (v: unknown) => `'${String(v)}'`;

z.config({
  customError: (issue) => {
    if (issue.code === "too_big" && issue.origin === "string") {
      return `String must contain at most ${issue.maximum} character(s)`;
    }
    if (issue.code === "too_small" && issue.origin === "string") {
      return `String must contain at least ${issue.minimum} character(s)`;
    }
    if (issue.code === "invalid_value") {
      return `Invalid enum value. Expected ${issue.values.map(quote).join(" | ")}, received ${quote(issue.input)}`;
    }
    if (issue.code === "invalid_format" && issue.format === "uuid") {
      return "Invalid uuid";
    }
    return undefined;
  },
});

export { z };
