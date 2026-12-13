import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { DealForm } from "../DealForm";

function renderForm() {
  render(
    <DealForm
      mode="create"
      leadChoices={[]}
      customerNameById={new Map()}
      submitLabel="Create deal"
      onSubmit={vi.fn()}
      onCancel={vi.fn()}
    />,
  );
}
const statusSelect = () =>
  screen.getAllByRole("combobox").find((s) => s.querySelector('option[value="won"]')) as HTMLSelectElement;

describe("DealForm status-dependent fields", () => {
  it("shows 'Won at' only for won and 'Lost reason' only for lost", async () => {
    const user = userEvent.setup();
    renderForm();
    expect(screen.queryByText("Won at")).not.toBeInTheDocument();
    expect(screen.queryByText("Lost reason")).not.toBeInTheDocument();

    await user.selectOptions(statusSelect(), "won");
    expect(screen.getByText("Won at")).toBeInTheDocument();
    expect(screen.queryByText("Lost reason")).not.toBeInTheDocument();

    await user.selectOptions(statusSelect(), "lost");
    expect(screen.getByText("Lost reason")).toBeInTheDocument();
    expect(screen.queryByText("Won at")).not.toBeInTheDocument();
  });
});
