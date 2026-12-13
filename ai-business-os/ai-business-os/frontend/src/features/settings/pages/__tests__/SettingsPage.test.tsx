import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { queryKeys } from "@/constants/queryKeys";
import { SettingsPage } from "../SettingsPage";

const api = vi.hoisted(() => ({ request: vi.fn() }));
vi.mock("@/api/client", async () => ({
  ...(await vi.importActual<object>("@/api/client")),
  request: api.request,
}));
vi.mock("../../components/BillingSection", () => ({ BillingSection: () => null }));
vi.mock("../../components/StripeConnectSection", () => ({ StripeConnectSection: () => null }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const company = {
  id: "c1", name: "Acme GmbH", slug: "acme", industry: null, website: "https://acme.test",
  phone: null, email: null, timezone: "Europe/Vienna", currency: "EUR", logoUrl: null,
};

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <SettingsPage />
    </QueryClientProvider>,
  );
  return qc;
}

const nameInput = () => screen.getByDisplayValue(/Acme/);
const nameInputEmpty = () => screen.getAllByRole("textbox")[0];
const saveButton = () => screen.getByRole("button", { name: /save changes/i });

beforeEach(() => {
  vi.clearAllMocks();
  api.request.mockImplementation(({ method, data }: { method: string; data?: object }) =>
    Promise.resolve(method === "GET" ? company : { ...company, ...data }));
});

describe("SettingsPage company profile form", () => {
  it("fills the form from the server and starts with Save disabled", async () => {
    renderPage();
    expect(await screen.findByDisplayValue("Acme GmbH")).toBeInTheDocument();
    expect(screen.getByDisplayValue("Europe/Vienna")).toBeInTheDocument();
    expect(saveButton()).toBeDisabled();
  });

  it("enables Save after an edit and sends empty fields as null", async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByDisplayValue("Acme GmbH");

    await user.clear(nameInput());
    await user.type(nameInputEmpty(), "Acme AG");
    expect(saveButton()).toBeEnabled();
    await user.click(saveButton());

    await waitFor(() => expect(api.request).toHaveBeenCalledWith(expect.objectContaining({ method: "PATCH" })));
    const patch = api.request.mock.calls.find(([a]) => a.method === "PATCH")![0];
    expect(patch.data).toMatchObject({ name: "Acme AG", industry: null, phone: null, email: null, website: "https://acme.test" });
    await waitFor(() => expect(saveButton()).toBeDisabled());
    expect(screen.getByDisplayValue("Acme AG")).toBeInTheDocument();
  });

  it("starts again from the server values when they change", async () => {
    const qc = renderPage();
    await screen.findByDisplayValue("Acme GmbH");
    act(() => {
      qc.setQueryData(queryKeys.settings.company, { ...company, name: "Acme Holding" });
    });
    expect(await screen.findByDisplayValue("Acme Holding")).toBeInTheDocument();
    expect(saveButton()).toBeDisabled();
  });
});
