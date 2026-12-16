import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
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
});
