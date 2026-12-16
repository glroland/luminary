import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import ChatMarkdown from "./ChatMarkdown.jsx";

describe("ChatMarkdown", () => {
  it("renders paragraphs, bullets and bold", () => {
    const { container } = render(
      <ChatMarkdown text={"Found 53 photos.\nA few notes:\n- Top: **France**\n- Second\n\nJust ask."} />,
    );
    expect(container.querySelectorAll("p")).toHaveLength(2);
    expect(container.querySelectorAll("li")).toHaveLength(2);
    expect(screen.getByText("France").tagName).toBe("STRONG");
  });

  it("never turns text into markup", () => {
    const { container } = render(<ChatMarkdown text={"<img src=x onerror=alert(1)> **b**"} />);
    expect(container.querySelector("img")).toBeNull();
  });

  it("turns library links into buttons that navigate", () => {
    const onNavigate = vi.fn();
    render(<ChatMarkdown text="Try [Bermuda (2023)](luminary:trip/abc-1) next." onNavigate={onNavigate} />);
    fireEvent.click(screen.getByRole("button", { name: "Bermuda (2023)" }));
    expect(onNavigate).toHaveBeenCalledWith("trip", "abc-1");
  });

  it("shows just the name when navigation isn't available, and ignores other schemes", () => {
    const { container } = render(
      <ChatMarkdown text="[Beach](luminary:tag/t1) and [x](javascript:alert(1))" />,
    );
    expect(container.querySelector("button, a")).toBeNull();
    expect(container.textContent).toContain("Beach");
  });
});
