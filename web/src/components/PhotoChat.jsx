import ChatMarkdown from "./ChatMarkdown.jsx";
import { useEffect, useRef, useState } from "react";
import { chatAboutPhoto } from "../api/client.js";

// `photoId` is the photo open in PhotoModal, which the model is shown and
// can be asked about -- or null when none is open, when the chat is about
// the library as a whole. Either way the model can search the library
// (see chat.py's tools); the search list it builds ({id, filename, score}
// entries, best score first) goes up through `onSearchResults`, and boxes
// it locates in the open photo through `onBoxesChange`.
//
// `searchList` is that same list coming back down: it is sent with every
// message, so the model's tools can filter or truncate an earlier search
// without the list ever being part of the conversation text.
//
// `messages` holds what the chat window lists, oldest first: the user's
// and the assistant's messages ({role, text}), and between them a row per
// tool the model called ({role: "tool", index, name, arguments, status}),
// added the moment the call starts and ticked off when it finishes.
//
// The conversation carries on across photos being opened and closed: a
// search closes the open photo to show its results, and that mustn't wipe
// the reply that announced them. Only the boxes are per-photo.
// What each of chat.py's tools is doing, in the user's terms, and the
// argument that says what it's doing it to.
// search_photos_by_details' arguments, in words: "videos from 2019 in France".
function describeDetails(args) {
  const kinds = { image: "photos", video: "videos", animated: "animations" };
  const parts = [kinds[args?.media_kind] || "photos"];
  const from = args?.date_from?.trim?.();
  const to = args?.date_to?.trim?.();
  if (from && to) parts.push(from === to ? `from ${from}` : `from ${from} to ${to}`);
  else if (from) parts.push(`from ${from} on`);
  else if (to) parts.push(`up to ${to}`);
  const place = [args?.city, args?.state, args?.country].filter((v) => typeof v === "string" && v.trim());
  if (place.length) parts.push(`in ${place.map((v) => v.trim()).join(", ")}`);
  return parts.join(" ");
}

const TOOL_LABELS = {
  search_photos_semantic: ["Searching for photos of", "query"],
  search_photos_by_text: ["Searching descriptions for", "text"],
  search_photos_by_individual: ["Searching for photos of", "name"],
  search_photos_by_tag: ["Searching for photos tagged", "name"],
  search_photos_by_album: ["Searching the album", "name"],
  search_photos_by_trip: ["Searching the trip", "name"],
  search_photos_by_details: ["Searching for", describeDetails],
  get_notes: ["Reading notes"],
  search_photos_by_repeated_individual: ["Searching for photos with the same person tagged more than once"],
  list_individuals: ["Listing people and pets"],
  list_tags: ["Listing tags"],
  list_albums: ["Listing albums"],
  list_trips: ["Listing trips"],
  search_list_stats: ["Checking the search results"],
  truncate_search_list: ["Trimming the search results below", "min_score"],
  locate_object: ["Looking in the photo for", "object"],
};

const SEARCH_MODE_NOTES = { filter: "narrowing the results", add: "adding to the results" };

export function describeToolCall({ name, arguments: args }) {
  let [label, argument] = TOOL_LABELS[name] || [name];
  if (name === "search_photos_by_text" && String(args?.path_only).toLowerCase() === "true") {
    label = "Searching file names for";
  }
  let text = label;
  if (typeof argument === "function") text += ` ${argument(args)}`;
  const value = typeof argument === "string" ? args?.[argument] : undefined;
  if (typeof value === "string" && value.trim()) text += ` “${value.trim()}”`;
  // A score: the model writes a percentage, or a fraction of 1 (see
  // chat.py's _score_argument).
  else if (typeof value === "number") text += ` ${Math.round(value <= 1 ? value * 100 : value)}%`;
  const note = SEARCH_MODE_NOTES[args?.mode];
  return note ? `${text} (${note})` : text;
}

// The question put to the user before a slow tool runs.
export function describeConfirm({ name, arguments: args }) {
  if (name === "locate_object") return `Look in this photo for “${args?.object}”? This can take a minute or more.`;
  return `Search what the photos show for “${args?.query}”? This can take a minute or more.`;
}

// The conversation as the API takes it: {role, text} turns only. Tool and
// confirmation rows are display-only, and a reply a tool call split into two
// bubbles goes back as one message -- some chat templates reject two
// assistant turns in a row, or two user turns (a question that was never
// answered gets a placeholder).
function toHistory(messages) {
  const history = [];
  for (const { role, text } of messages) {
    if (role === "tool" || role === "confirm") continue;
    const last = history[history.length - 1];
    if (role === "user" && last?.role === "user") history.push({ role: "assistant", text: "(Not answered.)" }, { role, text });
    else if (role === "assistant" && last?.role === "assistant") last.text += `\n${text}`;
    else history.push({ role, text });
  }
  // A new message follows this, so it can't end on an unanswered one.
  if (history[history.length - 1]?.role === "user") history.push({ role: "assistant", text: "(Not answered.)" });
  return history;
}

export default function PhotoChat({ photoId, searchList = null, onBoxesChange, onSearchResults, onNavigate }) {
  const [messages, setMessages] = useState([]);
  const [draft, setDraft] = useState("");
  const [isSending, setIsSending] = useState(false);
  const [error, setError] = useState(null);
  // The running slow tool's {label, done, total}, and how long it has been.
  const [progress, setProgress] = useState(null);
  const [elapsed, setElapsed] = useState(0);
  const abortRef = useRef(null);
  // The turn waiting on a confirmation: what to send again with the answer.
  const pendingRef = useRef(null);
  useEffect(() => () => abortRef.current?.abort(), []);
  useEffect(() => {
    if (!isSending) return undefined;
    const started = Date.now();
    setElapsed(0);
    const timer = setInterval(() => setElapsed(Math.round((Date.now() - started) / 1000)), 1000);
    return () => clearInterval(timer);
  }, [isSending]);
  // The open photo as of now, for a reply that arrives after it changed.
  const photoIdRef = useRef(photoId);
  photoIdRef.current = photoId;
  useEffect(() => {
    onBoxesChange?.([]);
  }, [photoId]);

  // Keep the newest content in view while a reply streams in -- but only
  // while the reader is already at (or near) the bottom, so scrolling up to
  // reread something isn't fought. `stickToBottom` is updated by the scroll
  // handler below, never by our own programmatic scrolling.
  const messagesRef = useRef(null);
  const stickToBottom = useRef(true);
  function handleScroll() {
    const el = messagesRef.current;
    if (el) stickToBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
  }
  useEffect(() => {
    const el = messagesRef.current;
    if (el && stickToBottom.current) el.scrollTop = el.scrollHeight;
  }, [messages, isSending, error, progress]);

  function handleClear() {
    if (isSending) return;
    pendingRef.current = null;
    setMessages([]);
    setDraft("");
    setError(null);
    stickToBottom.current = true;
    onBoxesChange?.([]);
  }

  // Marks the confirmation on screen as answered.
  function settleConfirm(status) {
    pendingRef.current = null;
    setMessages((current) =>
      current.map((message) => (message.role === "confirm" && message.status === "pending" ? { ...message, status } : message)),
    );
  }

  function handleSubmit(event) {
    event.preventDefault();
    const text = draft.trim();
    if (isSending || !text) return;

    const history = toHistory(messages);
    // Asking something else instead is a "no" to a waiting confirmation.
    settleConfirm("skipped");
    setMessages((current) => [...current, { role: "user", text }]);
    setDraft("");
    run({ photoId, message: text, history });
  }

  function handleConfirm(approved) {
    const pending = pendingRef.current;
    if (isSending || !pending) return;
    settleConfirm(approved ? "approved" : "skipped");
    run(pending.turn, { approved, state: pending.state });
  }

  function handleStop() {
    abortRef.current?.abort();
  }

  // One request: a new message, or the rest of a turn once its confirmation
  // is answered.
  async function run(turn, resume) {
    setError(null);
    setProgress(null);
    setIsSending(true);
    stickToBottom.current = true;
    const controller = new AbortController();
    abortRef.current = controller;
    // Clear any box(es) drawn for the previous turn immediately -- they're
    // specific to that reply, not the conversation as a whole. New ones
    // arrive with the reply if the model searched the photo for an object
    // (its locate_object tool, see chat.py) and found it.
    onBoxesChange?.([]);

    // Each piece of the reply grows the assistant message at the end of
    // the list, or starts one if the list ends in anything else -- the
    // user's message, or a tool row, so text that follows a tool call
    // gets a bubble of its own below it.
    let receivedChunk = false;
    function handleChunk(chunk) {
      receivedChunk = true;
      setMessages((current) => {
        const last = current[current.length - 1];
        if (last?.role !== "assistant") return [...current, { role: "assistant", text: chunk }];
        return [...current.slice(0, -1), { ...last, text: last.text + chunk }];
      });
    }

    // A tool call is reported twice: when the model makes it ("running",
    // which adds its row) and when it has finished (which updates that row).
    function handleTool(tool) {
      setProgress(null);
      setMessages((current) => {
        const existing = current.findLastIndex(
          (message) => message.role === "tool" && message.index === tool.index && message.status === "running",
        );
        if (existing === -1) return [...current, { role: "tool", ...tool }];
        const next = [...current];
        next[existing] = { ...next[existing], status: tool.status };
        return next;
      });
    }

    // The list is applied as each event arrives, so the gallery narrows while
    // the model is still working. The first event of a turn switches the
    // gallery to the results; later ones update it in place.
    let appliedLive = false;
    let found = 0;
    function handleLiveSearch(entries) {
      found = entries.length;
      onSearchResults?.(entries, { update: appliedLive });
      appliedLive = true;
    }

    let asked = false;
    function handleConfirmRequest({ state, ...request }) {
      asked = true;
      pendingRef.current = { turn, state };
      setMessages((current) => [...current, { role: "confirm", ...request, status: "pending" }]);
    }

    try {
      const { reply, boxes, searchResults } = await chatAboutPhoto(
        turn.photoId,
        turn.message,
        turn.history,
        handleChunk,
        searchList,
        handleTool,
        handleLiveSearch,
        { signal: controller.signal, resume, onProgress: setProgress, onConfirm: handleConfirmRequest },
      );
      if (!receivedChunk && !asked && reply) {
        // A reply that came whole (a plain JSON response): no chunks
        // arrived via handleChunk, so the message was never started above.
        setMessages((current) => [...current, { role: "assistant", text: reply }]);
      }
      // Boxes are positions in one photo; not drawn on another.
      if (turn.photoId === photoIdRef.current) onBoxesChange?.(boxes);
      // A whole (non-streamed) reply never fired the live callback.
      if (searchResults && !appliedLive) onSearchResults?.(searchResults);
    } catch (err) {
      if (err.name === "AbortError") {
        const note = found ? "Stopped. The search results show what was found up to then." : "Stopped.";
        setMessages((current) => [...current, { role: "assistant", text: note }]);
      } else {
        setError(err.message);
      }
    } finally {
      setProgress(null);
      setIsSending(false);
    }
  }

  const lastMessage = messages[messages.length - 1];
  // "Thinking…" covers the waits with nothing else on show: not while the
  // reply is arriving, nor while a tool row is spinning.
  const isStreamingReply =
    isSending &&
    (lastMessage?.role === "assistant" || (lastMessage?.role === "tool" && lastMessage.status === "running"));

  return (
    <div className="photo-chat">
      <div className="photo-chat-messages" ref={messagesRef} onScroll={handleScroll}>
        {messages.length === 0 ? (
          <p className="photo-chat-empty">
            {photoId
              ? "Ask something about this photo, or ask me to find photos."
              : "Ask me to find photos — by what's in them, a name or place, or a file name."}
          </p>
        ) : (
          messages.map((message, index) =>
            message.role === "confirm" ? (
              <div key={index} className="photo-chat-confirm">
                <p>{describeConfirm(message)}</p>
                {message.status === "pending" ? (
                  <div className="photo-chat-confirm-actions">
                    <button type="button" onClick={() => handleConfirm(true)} disabled={isSending}>
                      Run
                    </button>
                    <button type="button" className="secondary" onClick={() => handleConfirm(false)} disabled={isSending}>
                      Skip
                    </button>
                  </div>
                ) : (
                  <p className="photo-chat-confirm-answer">{message.status === "approved" ? "Run" : "Skipped"}</p>
                )}
              </div>
            ) : message.role === "tool" ? (
              // A call still "running" once the turn is over was cut off
              // by a failure; it stops spinning but is never ticked.
              <div
                key={index}
                className="photo-chat-tool"
                data-status={message.status === "running" && !isSending ? "stopped" : message.status}
              >
                <span className="photo-chat-tool-mark" aria-hidden="true" />
                {describeToolCall(message)}
              </div>
            ) : (
              <div key={index} className={`photo-chat-message photo-chat-message-${message.role}`}>
                {message.role === "assistant" ? <ChatMarkdown text={message.text} onNavigate={onNavigate} /> : message.text}
              </div>
            ),
          )
        )}
        {isSending && !isStreamingReply && <p className="photo-chat-pending">Thinking…</p>}
        {isSending && progress && (
          <div className="photo-chat-progress">
            {/* No value = indeterminate: the step has no measure. */}
            <progress
              aria-label={progress.label}
              {...(progress.total ? { value: progress.done, max: progress.total } : {})}
            />
            <span>
              {progress.label}
              {progress.total ? ` ${progress.done} of ${progress.total}` : ""} · {elapsed}s
            </span>
          </div>
        )}
      </div>

      {error && (
        <p className="photo-chat-error" role="alert">
          {error}
        </p>
      )}

      <form className="photo-chat-form" onSubmit={handleSubmit}>
        <input
          type="text"
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          placeholder={photoId ? "Ask about this photo, or search..." : "Search your photos..."}
          aria-label="Chat message"
          disabled={isSending}
        />
        {isSending ? (
          // Its own key, so pressing it can't turn into a submit.
          <button key="stop" type="button" onClick={handleStop}>
            Stop
          </button>
        ) : (
          <button key="send" type="submit">
            Send
          </button>
        )}
        <button
          type="button"
          className="photo-chat-clear"
          onClick={handleClear}
          disabled={isSending || (messages.length === 0 && !error)}
        >
          Clear
        </button>
      </form>

    </div>
  );
}
