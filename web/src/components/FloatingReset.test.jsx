import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import FloatingReset from "./FloatingReset.jsx";

function scrollTo(y, headerBottom) {
  const header = { getBoundingClientRect: () => ({ bottom: headerBottom }) };
  window.scrollY = y;
  render(<FloatingReset headerRef={{ current: header }} />);
  fireEvent.scroll(window);
}

afterEach(() => {
  window.scrollY = 0;
  vi.unstubAllGlobals();
});

describe("FloatingReset", () => {
  it("is absent while the header is in view", () => {
    scrollTo(20, 40);
    expect(screen.queryByRole("button", { name: "Reset" })).toBeNull();
  });

  it("reloads the page from the top once the header has scrolled away", () => {
    const reload = vi.fn();
    const scroll = vi.fn();
    vi.stubGlobal("location", { reload });
    vi.stubGlobal("scrollTo", scroll);
    scrollTo(500, -400);
    fireEvent.click(screen.getByRole("button", { name: "Reset" }));
    expect(scroll).toHaveBeenCalledWith(0, 0);
    expect(reload).toHaveBeenCalled();
  });
});
