import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import GoToTop from "./GoToTop.jsx";

function scrollTo(y, headerBottom) {
  const header = { getBoundingClientRect: () => ({ bottom: headerBottom }) };
  window.scrollY = y;
  render(<GoToTop headerRef={{ current: header }} />);
  fireEvent.scroll(window);
}

afterEach(() => {
  window.scrollY = 0;
  vi.unstubAllGlobals();
});

describe("GoToTop", () => {
  it("is absent while the header is in view", () => {
    scrollTo(20, 40);
    expect(screen.queryByRole("button", { name: "Go to Top" })).toBeNull();
  });

  it("only scrolls to the top, without reloading, so filters are kept", () => {
    const reload = vi.fn();
    const scroll = vi.fn();
    vi.stubGlobal("location", { reload });
    vi.stubGlobal("scrollTo", scroll);
    scrollTo(500, -400);
    fireEvent.click(screen.getByRole("button", { name: "Go to Top" }));
    expect(scroll).toHaveBeenCalledWith(0, 0);
    expect(reload).not.toHaveBeenCalled();
  });
});
