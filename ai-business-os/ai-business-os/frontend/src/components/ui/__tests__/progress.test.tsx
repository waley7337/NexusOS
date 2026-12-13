import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Progress } from "../progress";

function mockMatchMedia(matches: boolean) {
  Object.defineProperty(window, "matchMedia", {
    writable: true,
    configurable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches, media: query, addEventListener: vi.fn(), removeEventListener: vi.fn(),
    })),
  });
}
const fill = () => screen.getByRole("progressbar").firstElementChild as HTMLElement;

describe("Progress", () => {
  afterEach(() => vi.restoreAllMocks());

  it("renders the real value immediately under reduced motion, and follows changes", () => {
    mockMatchMedia(true);
    const { rerender } = render(<Progress value={40} />);
    expect(fill().style.width).toBe("40%");
    rerender(<Progress value={75} />);
    expect(fill().style.width).toBe("75%");
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "75");
  });

  it("fills from zero to the value when motion is allowed", async () => {
    mockMatchMedia(false);
    render(<Progress value={60} />);
    expect(fill().style.width).toBe("0%");
    await waitFor(() => expect(fill().style.width).toBe("60%"));
  });

  it("clamps out-of-range values", () => {
    mockMatchMedia(true);
    render(<Progress value={140} />);
    expect(fill().style.width).toBe("100%");
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "100");
  });
});
