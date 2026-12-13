import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Message, SendMessageResponse } from "../../types";
import { AssistantPage } from "../AssistantPage";

const api = vi.hoisted(() => ({
  getProviderStatus: vi.fn(),
  listConversations: vi.fn(),
  listMessages: vi.fn(),
  sendMessage: vi.fn(),
  archiveConversation: vi.fn(),
  createConversation: vi.fn(),
}));
vi.mock("../../services/assistantService", () => api);
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const msg = (id: string, role: Message["role"], content: string): Message => ({
  id, role, content, tokens: null, isError: false, createdAt: "2026-12-13T10:00:00Z",
});

const userMsg = msg("m-user", "user", "Create a customer called Acme");
const assistantMsg = msg("m-assistant", "assistant", "I can create Acme. Please confirm.");

const sendResult: SendMessageResponse = {
  conversationId: "conv-1",
  userMessage: userMsg,
  assistantMessage: assistantMsg,
  providerAvailable: true,
  toolCallsMade: ["create_customer"],
  pendingAction: {
    id: "pa-1",
    toolName: "create_customer",
    dangerDescription: "create customer Acme",
    previewArgs: { companyName: "Acme" },
  },
};

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <AssistantPage />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  Element.prototype.scrollIntoView = vi.fn();
  api.getProviderStatus.mockResolvedValue({ available: true, modelName: "test-model", maxToolIterations: 5 });
  api.listConversations.mockResolvedValue({
    items: [{ id: "conv-1", title: "Acme", createdAt: "2026-12-13T09:00:00Z", updatedAt: "2026-12-13T09:00:00Z" },
            { id: "conv-2", title: "Other chat", createdAt: "2026-12-13T09:00:00Z", updatedAt: "2026-12-13T09:00:00Z" }],
    meta: { page: 1, pageSize: 20, total: 2, totalPages: 1 },
  });
  api.sendMessage.mockResolvedValue(sendResult);
});

describe("AssistantPage write-confirmation flow", () => {
  it("keeps the confirmation card after the messages refetch that follows a send (new conversation)", async () => {
    // The send invalidates the messages query; the refetch returns the persisted messages.
    api.listMessages.mockResolvedValue([userMsg, assistantMsg]);
    const user = userEvent.setup();
    renderPage();

    await user.type(screen.getByPlaceholderText("Message the AI assistant…"), "Create a customer called Acme");
    await user.keyboard("{Enter}");

    await waitFor(() => expect(api.listMessages).toHaveBeenCalled());
    await screen.findByText("I can create Acme. Please confirm.");
    // Let the refetch settle completely.
    await waitFor(() => expect(api.listMessages.mock.results.at(-1)?.type).toBe("return"));
    await new Promise((r) => setTimeout(r, 50));

    expect(screen.getByText("Confirm action required")).toBeInTheDocument();
    expect(screen.getByRole("dialog")).toHaveTextContent("create customer Acme");
  });

  it("keeps the confirmation card after the refetch in an existing conversation", async () => {
    api.listMessages.mockResolvedValueOnce([]).mockResolvedValue([userMsg, assistantMsg]);
    const user = userEvent.setup();
    renderPage();

    await user.click(await screen.findByText("Acme"));
    await waitFor(() => expect(api.listMessages).toHaveBeenCalledTimes(1));
    await user.type(screen.getByPlaceholderText("Message the AI assistant…"), "Create a customer called Acme");
    await user.keyboard("{Enter}");

    await waitFor(() => expect(api.listMessages).toHaveBeenCalledTimes(2));
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.getByText("Confirm action required")).toBeInTheDocument();
  });

  it("confirming sends the confirmed action and clears the confirmation", async () => {
    api.listMessages.mockResolvedValue([userMsg, assistantMsg]);
    const user = userEvent.setup();
    renderPage();

    await user.type(screen.getByPlaceholderText("Message the AI assistant…"), "Create a customer called Acme");
    await user.keyboard("{Enter}");
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("create customer Acme");

    api.sendMessage.mockResolvedValueOnce({ ...sendResult, pendingAction: null, toolCallsMade: ["create_customer"] });
    await user.click(screen.getByRole("button", { name: "Yes, proceed" }));

    await waitFor(() => expect(api.sendMessage).toHaveBeenCalledTimes(2));
    expect(api.sendMessage.mock.calls[1][0]).toMatchObject({
      conversationId: "conv-1",
      confirmedActionId: "pa-1",
      confirmedActionTool: "create_customer",
      confirmedActionArgs: { companyName: "Acme" },
    });
    await waitFor(() => expect(screen.queryByText("Confirm action required")).not.toBeInTheDocument());
  });

  it("cancelling clears the confirmation, then switching conversation shows the other chat", async () => {
    api.listMessages.mockImplementation((id: string) =>
      Promise.resolve(id === "conv-2" ? [msg("o1", "assistant", "Other answer")] : [userMsg, assistantMsg]));
    const user = userEvent.setup();
    renderPage();

    await user.type(screen.getByPlaceholderText("Message the AI assistant…"), "Create a customer called Acme");
    await user.keyboard("{Enter}");
    await screen.findByRole("dialog");
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.queryByText("Confirm action required")).not.toBeInTheDocument();
    expect(api.sendMessage).toHaveBeenCalledTimes(1);

    await user.click(screen.getByText("Other chat"));
    expect(await screen.findByText("Other answer")).toBeInTheDocument();
    expect(screen.queryByText("I can create Acme. Please confirm.")).not.toBeInTheDocument();
  });

  it("shows the server's messages when a conversation is opened", async () => {
    api.listMessages.mockResolvedValue([msg("s1", "user", "Earlier question"), msg("s2", "assistant", "Earlier answer")]);
    const user = userEvent.setup();
    renderPage();

    await user.click(await screen.findByText("Other chat"));
    expect(await screen.findByText("Earlier answer")).toBeInTheDocument();
    expect(api.listMessages).toHaveBeenCalledWith("conv-2", expect.anything());
  });

  it("New Chat clears the conversation's messages", async () => {
    api.listMessages.mockResolvedValue([msg("s1", "user", "Earlier question"), msg("s2", "assistant", "Earlier answer")]);
    const user = userEvent.setup();
    renderPage();

    await user.click(await screen.findByText("Other chat"));
    await screen.findByText("Earlier answer");
    await user.click(screen.getByRole("button", { name: /new chat/i }));
    expect(screen.queryByText("Earlier answer")).not.toBeInTheDocument();
  });
});
