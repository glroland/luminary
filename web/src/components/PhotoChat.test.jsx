import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import PhotoChat, { describeToolCall } from "./PhotoChat.jsx";
import * as client from "../api/client.js";

describe("PhotoChat", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("shows a prompt when there are no messages yet", () => {
    render(<PhotoChat photoId="1" />);
    expect(screen.getByText(/ask something about this photo/i)).toBeInTheDocument();
  });

  it("sends the message and shows the reply", async () => {
    const chatMock = vi
      .spyOn(client, "chatAboutPhoto")
      .mockResolvedValue({ reply: "It's a red square.", boxes: [] });

    render(<PhotoChat photoId="1" />);

    const input = screen.getByLabelText(/chat message/i);
    fireEvent.change(input, { target: { value: "Where was this taken?" } });
    fireEvent.click(screen.getByRole("button", { name: /send/i }));

    expect(screen.getByText("Where was this taken?")).toBeInTheDocument();
    expect(input.value).toBe("");

    await waitFor(() => {
      expect(screen.getByText("It's a red square.")).toBeInTheDocument();
    });

    expect(chatMock).toHaveBeenCalledWith("1", "Where was this taken?", [], expect.any(Function), null, expect.any(Function), expect.any(Function), expect.any(Object));
  });

  it("has no backend checkbox -- the model decides when to search for an object", () => {
    render(<PhotoChat photoId="1" />);
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  });

  it("sends prior turns as history on the next message", async () => {
    const chatMock = vi
      .spyOn(client, "chatAboutPhoto")
      .mockResolvedValueOnce({ reply: "first reply", boxes: [] })
      .mockResolvedValueOnce({ reply: "second reply", boxes: [] });

    render(<PhotoChat photoId="1" />);

    fireEvent.change(screen.getByLabelText(/chat message/i), { target: { value: "first question" } });
    fireEvent.click(screen.getByRole("button", { name: /send/i }));
    await waitFor(() => expect(screen.getByText("first reply")).toBeInTheDocument());

    fireEvent.change(screen.getByLabelText(/chat message/i), { target: { value: "second question" } });
    fireEvent.click(screen.getByRole("button", { name: /send/i }));
    await waitFor(() => expect(screen.getByText("second reply")).toBeInTheDocument());

    expect(chatMock).toHaveBeenLastCalledWith(
      "1",
      "second question",
      [
        { role: "user", text: "first question" },
        { role: "assistant", text: "first reply" },
      ],
      expect.any(Function),
      null,
      expect.any(Function),
      expect.any(Function),
      expect.any(Object),
    );
  });

  it("shows an error message when the chat request fails", async () => {
    vi.spyOn(client, "chatAboutPhoto").mockRejectedValue(
      new Error("OpenAI chat isn't configured: set LUMINARY_OPENAI_API_KEY.")
    );

    render(<PhotoChat photoId="1" />);

    fireEvent.change(screen.getByLabelText(/chat message/i), { target: { value: "hi" } });
    fireEvent.click(screen.getByRole("button", { name: /send/i }));

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("LUMINARY_OPENAI_API_KEY");
    });
  });

  it("does not send an empty or whitespace-only message", () => {
    const chatMock = vi.spyOn(client, "chatAboutPhoto");

    render(<PhotoChat photoId="1" />);

    const input = screen.getByLabelText(/chat message/i);
    fireEvent.change(input, { target: { value: "   " } });
    fireEvent.click(screen.getByRole("button", { name: /send/i }));

    expect(screen.getByText(/ask something about this photo/i)).toBeInTheDocument();
    expect(chatMock).not.toHaveBeenCalled();
  });

  it("grows the assistant message in place as streamed chunks arrive", async () => {
    vi.spyOn(client, "chatAboutPhoto").mockImplementation(async (photoId, message, history, onChunk) => {
      onChunk("Hel");
      // "Thinking..." must disappear as soon as the first chunk starts the
      // assistant message, not only once the whole reply has arrived.
      expect(screen.queryByText(/thinking/i)).not.toBeInTheDocument();
      onChunk("lo, ");
      onChunk("world");
      return { reply: "Hello, world", boxes: [] };
    });

    render(<PhotoChat photoId="1" />);

    fireEvent.change(screen.getByLabelText(/chat message/i), { target: { value: "hi" } });
    fireEvent.click(screen.getByRole("button", { name: /send/i }));

    await waitFor(() => {
      expect(screen.getByText("Hello, world")).toBeInTheDocument();
    });
    // Must be one single growing message, not three separate ones.
    expect(screen.getAllByText(/Hello, world/)).toHaveLength(1);
  });

  it("shows each tool call as it starts, then marks it finished", async () => {
    let finish;
    vi.spyOn(client, "chatAboutPhoto").mockImplementation(
      async (photoId, message, history, onChunk, searchList, onTool) => {
        const call = { index: 0, name: "search_photos_semantic", arguments: { query: "beach", mode: "filter" } };
        onTool({ ...call, status: "running" });
        await new Promise((resolve) => {
          finish = resolve;
        });
        onTool({ ...call, status: "done" });
        onChunk("Found 3.");
        return { reply: "Found 3.", boxes: [], searchResults: null };
      },
    );

    render(<PhotoChat photoId={null} />);
    fireEvent.change(screen.getByLabelText(/chat message/i), { target: { value: "beach photos" } });
    fireEvent.click(screen.getByRole("button", { name: /send/i }));

    // The row is there while the tool is still running, before any reply.
    const row = await screen.findByText("Searching for photos of “beach” (narrowing the results)");
    expect(row).toHaveAttribute("data-status", "running");
    expect(screen.queryByText("Found 3.")).not.toBeInTheDocument();

    await act(async () => finish());

    await waitFor(() => expect(screen.getByText("Found 3.")).toBeInTheDocument());
    expect(row).toHaveAttribute("data-status", "done");
    // One row for the call, not one per event.
    expect(screen.getAllByText(/searching for photos of/i)).toHaveLength(1);
  });

  it("leaves tool rows out of the history, and sends a reply split by one as a single turn", async () => {
    const chatMock = vi
      .spyOn(client, "chatAboutPhoto")
      .mockImplementationOnce(async (photoId, message, history, onChunk, searchList, onTool) => {
        onChunk("Let me look.");
        onTool({ index: 0, name: "list_tags", arguments: {}, status: "running" });
        onTool({ index: 0, name: "list_tags", arguments: {}, status: "done" });
        onChunk("You have two tags.");
        return { reply: "Let me look.You have two tags.", boxes: [], searchResults: null };
      })
      .mockResolvedValueOnce({ reply: "ok", boxes: [], searchResults: null });

    render(<PhotoChat photoId={null} />);
    const input = screen.getByLabelText(/chat message/i);
    fireEvent.change(input, { target: { value: "what tags are there?" } });
    fireEvent.click(screen.getByRole("button", { name: /send/i }));
    await waitFor(() => expect(screen.getByText("You have two tags.")).toBeInTheDocument());
    expect(screen.getByText("Listing tags")).toBeInTheDocument();

    fireEvent.change(input, { target: { value: "thanks" } });
    fireEvent.click(screen.getByRole("button", { name: /send/i }));
    await waitFor(() => expect(chatMock).toHaveBeenCalledTimes(2));

    expect(chatMock.mock.calls[1][2]).toEqual([
      { role: "user", text: "what tags are there?" },
      { role: "assistant", text: "Let me look.\nYou have two tags." },
    ]);
  });

  it("reports boxes the model's object search found via onBoxesChange", async () => {
    const boxes = [{ label: "the dog", x1: 1, y1: 2, x2: 3, y2: 4 }];
    vi.spyOn(client, "chatAboutPhoto").mockResolvedValue({ reply: "found it", boxes });
    const onBoxesChange = vi.fn();

    render(<PhotoChat photoId="1" onBoxesChange={onBoxesChange} />);

    fireEvent.change(screen.getByLabelText(/chat message/i), { target: { value: "where is the dog?" } });
    fireEvent.click(screen.getByRole("button", { name: /send/i }));

    await waitFor(() => {
      expect(onBoxesChange).toHaveBeenCalledWith(boxes);
    });
  });

  it("clears boxes from the previous turn as soon as a new message is sent", async () => {
    vi.spyOn(client, "chatAboutPhoto").mockResolvedValue({ reply: "a reply", boxes: [] });
    const onBoxesChange = vi.fn();

    render(<PhotoChat photoId="1" onBoxesChange={onBoxesChange} />);

    fireEvent.change(screen.getByLabelText(/chat message/i), { target: { value: "hi" } });
    fireEvent.click(screen.getByRole("button", { name: /send/i }));

    // Cleared synchronously on submit, before the response even resolves.
    expect(onBoxesChange).toHaveBeenCalledWith([]);

    await waitFor(() => expect(screen.getByText("a reply")).toBeInTheDocument());
  });

  it("chats about the library when no photo is open", async () => {
    const found = [
      { id: "a", filename: "a.jpg", score: 0.9 },
      { id: "b", filename: "b.jpg", score: 0.6 },
      { id: "c", filename: "c.jpg", score: 0.4 },
    ];
    const chatMock = vi
      .spyOn(client, "chatAboutPhoto")
      .mockResolvedValue({ reply: "Found 3.", boxes: [], searchResults: found });
    const onSearchResults = vi.fn();
    // The list an earlier search left: sent along so the model's tools can
    // filter or truncate it.
    const previous = [{ id: "z", filename: "z.jpg", score: 1 }];

    render(<PhotoChat photoId={null} searchList={previous} onSearchResults={onSearchResults} />);

    expect(screen.getByText(/ask me to find photos/i)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(/chat message/i), { target: { value: "find beach photos" } });
    fireEvent.click(screen.getByRole("button", { name: /send/i }));

    await waitFor(() => expect(screen.getByText("Found 3.")).toBeInTheDocument());
    expect(chatMock).toHaveBeenCalledWith(null, "find beach photos", [], expect.any(Function), previous, expect.any(Function), expect.any(Function), expect.any(Object));
    expect(onSearchResults).toHaveBeenCalledWith(found);
  });

  it("reports an empty search, but not a reply that didn't search", async () => {
    const chatMock = vi.spyOn(client, "chatAboutPhoto");
    const onSearchResults = vi.fn();
    render(<PhotoChat photoId="1" onSearchResults={onSearchResults} />);

    chatMock.mockResolvedValueOnce({ reply: "just chatting", boxes: [], searchResults: null });
    fireEvent.change(screen.getByLabelText(/chat message/i), { target: { value: "hi" } });
    fireEvent.click(screen.getByRole("button", { name: /send/i }));
    await waitFor(() => expect(screen.getByText("just chatting")).toBeInTheDocument());
    expect(onSearchResults).not.toHaveBeenCalled();

    chatMock.mockResolvedValueOnce({ reply: "nothing found", boxes: [], searchResults: [] });
    fireEvent.change(screen.getByLabelText(/chat message/i), { target: { value: "find unicorns" } });
    fireEvent.click(screen.getByRole("button", { name: /send/i }));
    await waitFor(() => expect(screen.getByText("nothing found")).toBeInTheDocument());
    expect(onSearchResults).toHaveBeenCalledWith([]);
  });

  it("keeps the conversation, but clears the boxes, when the photo changes", async () => {
    vi.spyOn(client, "chatAboutPhoto").mockResolvedValue({ reply: "a reply", boxes: [], searchResults: null });
    const onBoxesChange = vi.fn();

    const { rerender } = render(<PhotoChat photoId="1" onBoxesChange={onBoxesChange} />);

    fireEvent.change(screen.getByLabelText(/chat message/i), { target: { value: "Hello" } });
    fireEvent.click(screen.getByRole("button", { name: /send/i }));
    await waitFor(() => expect(screen.getByText("a reply")).toBeInTheDocument());

    onBoxesChange.mockClear();
    await act(async () => {
      rerender(<PhotoChat photoId={null} onBoxesChange={onBoxesChange} />);
    });
    expect(screen.getByText("Hello")).toBeInTheDocument();
    expect(screen.getByText("a reply")).toBeInTheDocument();
    expect(onBoxesChange).toHaveBeenCalledWith([]);
  });

  it("describes a details search in words", () => {
    const call = (args) => describeToolCall({ name: "search_photos_by_details", arguments: args });
    expect(call({ media_kind: "video", date_from: "2019", date_to: "2019", country: "France" })).toBe(
      "Searching for videos from 2019 in France",
    );
    expect(call({ date_from: "2020-06", mode: "filter" })).toBe(
      "Searching for photos from 2020-06 on (narrowing the results)",
    );
    expect(describeToolCall({ name: "search_photos_by_text", arguments: { text: "IMG_1", path_only: true } })).toBe(
      "Searching file names for “IMG_1”",
    );
    expect(call({ city: "Boone", state: "North Carolina" })).toBe("Searching for photos in Boone, North Carolina");
    expect(describeToolCall({ name: "search_photos_by_album", arguments: { name: "Summer" } })).toBe(
      "Searching the album “Summer”",
    );
  });

  it("hands each search-list change up as it arrives; only the first replaces the view", async () => {
    const first = [{ id: "a", filename: "a.jpg", score: 0.9 }, { id: "b", filename: "b.jpg", score: 0.6 }];
    const narrowed = [first[0]];
    vi.spyOn(client, "chatAboutPhoto").mockImplementation(async (...args) => {
      const onSearch = args[6];
      onSearch(first);
      onSearch(narrowed);
      return { reply: "Done.", boxes: [], searchResults: narrowed };
    });
    const onSearchResults = vi.fn();

    render(<PhotoChat photoId={null} onSearchResults={onSearchResults} />);
    fireEvent.change(screen.getByLabelText(/chat message/i), { target: { value: "beach, then dogs" } });
    fireEvent.click(screen.getByRole("button", { name: /send/i }));

    await waitFor(() => expect(screen.getByText("Done.")).toBeInTheDocument());
    expect(onSearchResults.mock.calls).toEqual([
      [first, { update: false }],
      [narrowed, { update: true }],
    ]);
  });
});

describe("PhotoChat slow tools", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  function send(text) {
    fireEvent.change(screen.getByLabelText(/chat message/i), { target: { value: text } });
    fireEvent.click(screen.getByRole("button", { name: /^send$/i }));
  }

  // The first reply stops to ask before a semantic search.
  function mockConfirm() {
    return vi.spyOn(client, "chatAboutPhoto").mockImplementationOnce(async (...args) => {
      args[7].onConfirm({ name: "search_photos_semantic", arguments: { query: "snow" }, state: "s1" });
      return { reply: "", boxes: [], searchResults: null };
    });
  }

  it.each([
    ["Run", true],
    ["Skip", false],
  ])("asks before a slow search; %s resumes the turn", async (button, approved) => {
    const chatMock = mockConfirm().mockResolvedValueOnce({ reply: "Done.", boxes: [] });
    render(<PhotoChat photoId={null} />);

    send("kids in snow");
    expect(await screen.findByText(/search what the photos show for “snow”/i)).toBeInTheDocument();
    fireEvent.click(await screen.findByRole("button", { name: button }));

    expect(await screen.findByText("Done.")).toBeInTheDocument();
    const [, message, history, , , , , options] = chatMock.mock.calls[1];
    expect(message).toBe("kids in snow");
    expect(history).toEqual([]);
    expect(options.resume).toEqual({ approved, state: "s1" });
    expect(screen.queryByRole("button", { name: "Run" })).not.toBeInTheDocument();
  });

  it("treats a new message as a no, keeping user and assistant turns alternating", async () => {
    const chatMock = mockConfirm().mockResolvedValueOnce({ reply: "Hello.", boxes: [] });
    render(<PhotoChat photoId={null} />);

    send("kids in snow");
    await screen.findByRole("button", { name: "Run" });
    send("never mind");

    expect(await screen.findByText("Hello.")).toBeInTheDocument();
    expect(chatMock.mock.calls[1][2]).toEqual([
      { role: "user", text: "kids in snow" },
      { role: "assistant", text: "(Not answered.)" },
    ]);
    expect(chatMock.mock.calls[1][7].resume).toBeUndefined();
    expect(screen.getByText("Skipped")).toBeInTheDocument();
  });

  it("shows progress while a tool runs, and Stop keeps what was found", async () => {
    const found = [{ id: "a", filename: "a.jpg", score: 0.9 }];
    vi.spyOn(client, "chatAboutPhoto").mockImplementation((...args) => {
      const [, , , , , onTool, onSearchResults, { signal, onProgress }] = args;
      onTool({ index: 0, name: "search_photos_semantic", arguments: { query: "snow" }, status: "running" });
      onProgress({ index: 0, label: "Comparing photos", done: 8, total: 40 });
      onSearchResults(found);
      return new Promise((resolve, reject) => {
        signal.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
      });
    });
    const onSearchResults = vi.fn();
    render(<PhotoChat photoId={null} onSearchResults={onSearchResults} />);

    send("snow");
    const bar = await screen.findByRole("progressbar");
    expect(bar).toHaveAttribute("value", "8");
    expect(bar).toHaveAttribute("max", "40");
    expect(screen.getByText(/comparing photos 8 of 40/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));

    expect(await screen.findByText(/stopped\. the search results show what was found/i)).toBeInTheDocument();
    expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(onSearchResults).toHaveBeenCalledWith(found, { update: false });
    expect(screen.getByRole("button", { name: "Send" })).toBeInTheDocument();
  });
});
