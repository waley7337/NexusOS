import { z } from "@/lib/zod";

export const customerNoteSchema = z.object({
  content: z.string().trim().min(1, "Note content is required"),
});

export type CustomerNoteFormValues = z.infer<typeof customerNoteSchema>;
