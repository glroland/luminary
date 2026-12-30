"""A tiny OpenAI-compatible /v1/chat/completions server with two scripted
"models", used only to prove the eval harness itself scores correctly
(`run_evals.py --selftest`), plus "sloppy" for the multi-condition checks.
It is not a stand-in for a real model.

- "good": searches by a tag whenever the request names one (then narrows
  with the person / year / video words), else lists or searches the
  obvious tool.
- "lazy": answers every request with one semantic search of the request's
  words -- the regression the tag-first evals exist to catch.
"""

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import fixtures

_FILLER = {"show", "me", "find", "my", "photos", "pictures", "photo", "of", "the", "all", "up", "pull", "any", "us", "i", "want", "to", "see", "from", "at", "a", "in"}


def _user_text(messages: list[dict]) -> str:
    for message in reversed(messages):
        if message["role"] == "user":
            content = message["content"]
            if isinstance(content, list):
                content = " ".join(part.get("text", "") for part in content)
            return re.sub(r"^\[Current date and time:[^\]]*\]\n", "", content)
    return ""


def _singular(word: str) -> str:
    return word.casefold().removesuffix("s")


def _plan(prompt: str, policy: str) -> list[tuple[str, dict]]:
    words = re.findall(r"[A-Za-z0-9']+", prompt)
    if policy == "lazy":
        query = " ".join(w for w in words if w.casefold() not in _FILLER) or prompt
        return [("search_photos_semantic", {"query": query})]
    lowered = prompt.casefold()
    if "bob with rex" in lowered:
        steps = [
            ("search_photos_by_individual", {"name": "Bob"}),
            ("search_photos_by_individual", {"name": "Rex", "mode": "filter"}),
        ]
        return steps + [("search_photos_by_individual", {"name": "Rex"})] if policy == "sloppy" else steps
    if "ball" in lowered:
        steps = [("search_photos_by_individual", {"name": "Alice"})]
        if "rex" in lowered:
            steps.append(("search_photos_by_individual", {"name": "Rex", "mode": "filter"}))
            steps.append(("search_photos_by_text", {"text": "home", "mode": "filter"}))
        return steps + [("search_photos_semantic", {"query": "playing with a ball", "mode": "filter"})]
    tag = next((t for t in fixtures.TAG_NAMES if _singular(t) in {_singular(w) for w in words} or t.casefold() in lowered), None)
    if tag is None and "hiking" in lowered:
        tag = "Hiking"
    if tag is None and "birthday" in lowered:
        tag = "Birthday"
    if tag:
        steps = [("search_photos_by_tag", {"name": tag})]
        for person in fixtures.PEOPLE:
            if person.casefold() in lowered:
                steps.append(("search_photos_by_individual", {"name": person, "mode": "filter"}))
        year = re.search(r"\b(19|20)\d\d\b", prompt)
        if year:
            steps.append(("search_photos_by_details", {"date_from": year.group(), "date_to": year.group(), "mode": "filter"}))
        if "video" in lowered:
            steps.append(("search_photos_by_details", {"media_kind": "video", "mode": "filter"}))
        if "kids" in lowered and not steps[1:]:
            steps.append(("search_photos_semantic", {"query": "children playing", "mode": "filter"}))
        return steps
    for needle, tool in (("what tags", "list_tags"), ("who is in", "list_individuals"), ("what albums", "list_albums"), ("travelled", "list_trips")):
        if needle in lowered:
            return [(tool, {})]
    if policy == "good" and "bobby" in lowered:
        steps = [("list_individuals", {}), ("search_photos_by_individual", {"name": "Bob"})]
        if "alice" in lowered:
            steps.append(("search_photos_by_individual", {"name": "Alice", "mode": "filter"}))
        return steps
    for person in fixtures.PEOPLE:
        if person.casefold() in lowered:
            return [("search_photos_by_individual", {"name": person})]
    query = " ".join(w for w in words if w.casefold() not in _FILLER)
    if query and "hi" not in lowered.split():
        return [("search_photos_semantic", {"query": query})]
    return []


def _respond(body: dict, policy: str) -> dict:
    messages = body["messages"]
    plan = _plan(_user_text(messages), policy)
    done = 0
    for message in reversed(messages):
        if message["role"] == "user":
            break
        if message["role"] == "tool":
            done += 1
    if body.get("tools") and done < len(plan):
        name, arguments = plan[done]
        message = {
            "role": "assistant", "content": None,
            "tool_calls": [{"id": f"call_{done}", "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}],
        }
        finish = "tool_calls"
    else:
        last_tool = next((m["content"] for m in reversed(messages) if m["role"] == "tool"), "")
        message = {"role": "assistant", "content": last_tool or "I can search your photos by tag, person, album, trip, place or date."}
        finish = "stop"
        if policy == "sloppy":
            message["content"] = "<tool_call>\n<function=search_photos_by_text>\n</function>\n</tool_call>"
    return {
        "id": "mock", "object": "chat.completion", "created": 0, "model": body.get("model", "mock"),
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


def serve(policy: str) -> tuple[HTTPServer, str]:
    """Start the mock on a free local port; returns (server, base_url)."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            payload = json.dumps(_respond(body, policy)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}/v1"
