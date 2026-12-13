import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { EmployeeForm } from "../EmployeeForm";

vi.mock("@/hooks/usePermission", () => ({ usePermission: () => false }));

function renderForm() {
  render(
    <EmployeeForm
      currentUserId="user-1"
      managerOptions={[]}
      submitLabel="Create employee"
      onSubmit={vi.fn()}
      onCancel={vi.fn()}
    />,
  );
}
const modeSelect = () =>
  screen.getAllByRole("combobox").find((s) => s.querySelector('option[value="linked"]')) as HTMLSelectElement;

describe("EmployeeForm employee type", () => {
  it("starts as HR-only with name fields, and switching to linked shows the link notice instead", async () => {
    const user = userEvent.setup();
    renderForm();
    expect(modeSelect().value).toBe("hr_only");
    expect(screen.getByText("First name")).toBeInTheDocument();
    expect(screen.queryByText(/linked to your signed-in NexusOS account/)).not.toBeInTheDocument();

    await user.selectOptions(modeSelect(), "linked");
    expect(screen.getByText(/linked to your signed-in NexusOS account/)).toBeInTheDocument();
    expect(screen.queryByText("First name")).not.toBeInTheDocument();

    await user.selectOptions(modeSelect(), "hr_only");
    expect(screen.getByText("First name")).toBeInTheDocument();
  });
});
