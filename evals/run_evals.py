#!/usr/bin/env python
"""Chat-tool evals: run scripted user requests through Luminary's real chat
code against any OpenAI-compatible model endpoint and score what the model
did -- which tools it picked, in what order, what ended up in the search
list, and what it told the user.

    PYTHONPATH=api/src target/venv/bin/python evals/run_evals.py \
        --base-url http://host:8000/v1 --model qwen3.8-flash [--runs 3]

See evals/README.md. Nothing here touches Postgres or the photos backend:
the data behind the tools is evals/fixtures.py's in-memory library.
"""

import argparse
import hashlib
import json
import os
import re
import statistics
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "api" / "src"))
sys.path.insert(0, str(HERE))

import fixtures  # noqa: E402
from app import chat, notes, storage  # noqa: E402

SEARCH_TOOLS = {
    "search_photos_semantic", "search_photos_by_text", "search_photos_by_individual", "search_photos_by_tag",
    "search_photos_by_album", "search_photos_by_trip", "search_photos_by_details", "search_photos_by_repeated_individual",
}
DESCRIPTION_SEARCHES = {"search_photos_semantic", "search_photos_by_text"}
TAG_TOOLS = {"list_tags", "search_photos_by_tag"}
ERROR_PREFIXES = ("Invalid arguments", "Unknown tool", "Not permitted", "The tool failed")
DEFAULT_MAX_TOOL_CALLS = 8
FROZEN_NOW = (2026, 12, 15, 10, 0)  # so "last year" means the same thing every run

_local = threading.local()


# --- instrumentation: observe chat.py without changing what it does ----------


def install_hooks(args) -> None:
    for name, fn in fixtures.STORAGE_PATCHES.items():
        setattr(storage, name, fn)
    for name, fn in fixtures.NOTE_PATCHES.items():
        setattr(notes, name, fn)

    real_datetime = chat.datetime

    class Frozen(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(*FROZEN_NOW, tzinfo=tz)

    chat.datetime = Frozen

    prefer, reporting = chat._prefer_tag, chat._run_reporting
    repeats, leaked = chat._repeats_empty_filter, chat._note_leaked_call

    def prefer_wrapper(call, turn):
        new_call, note = prefer(call, turn)
        _local.rewritten_from = call["name"] if new_call["name"] != call["name"] else None
        return new_call, note

    def record(call, turn, result, **extra):
        _local.trace.append(
            {
                "name": call["name"],
                "arguments": chat._parsed_arguments(call),
                "condition": chat._condition(call),
                "result": result,
                "rewritten_from": getattr(_local, "rewritten_from", None),
                "list_after": [e["id"] for e in turn.search_list],
                **extra,
            }
        )
        _local.rewritten_from = None

    # _run_reporting, not _run_tool_call: slow tools run the latter on a
    # thread of their own, where this case's trace isn't visible.
    def reporting_wrapper(call, turn):
        started = time.monotonic()
        result = yield from reporting(call, turn)
        record(call, turn, result, seconds=round(time.monotonic() - started, 3))
        return result

    # A repeat that chat.py refuses never runs, but the model still asked.
    def repeats_wrapper(call, turn):
        refused = repeats(call, turn)
        if refused:
            record(call, turn, chat._ALREADY_EMPTY, refused=True, seconds=0.0)
        return refused

    def leaked_wrapper():
        _local.leaked += 1
        leaked()

    chat._prefer_tag, chat._run_reporting = prefer_wrapper, reporting_wrapper
    chat._repeats_empty_filter, chat._note_leaked_call = repeats_wrapper, leaked_wrapper

    os.environ["LUMINARY_CHAT_TOOLS"] = "1"
    os.environ["LUMINARY_OPENAI_STREAMING"] = "1" if args.streaming else "0"
    os.environ.pop("MLFLOW_TRACKING_URI", None)


# --- running one case ------------------------------------------------------


def initial_search_list(case: dict):
    spec = case.get("initial_list")
    if not spec:
        return None
    by_id = {p["id"]: p for p in fixtures.PHOTOS}
    if "scores" in spec:
        scores = spec["scores"]
    else:
        scores = {pid: spec.get("score", 1.0) for pid in fixtures.select(spec["select"])}
    return [{"id": pid, "filename": by_id[pid]["filename"], "score": score} for pid, score in scores.items()]


def run_case(case: dict) -> dict:
    _local.trace, _local.rewritten_from, _local.leaked = [], None, 0
    initial = initial_search_list(case)
    run = {"text": "", "search_results": None, "error": None, "initial_ids": [e["id"] for e in initial or []]}
    started = time.monotonic()
    try:
        for event in chat.ask_events(
            None, None, case["prompt"], case.get("history", []),
            search_list=initial, role=chat.auth.ADMIN, timezone="America/New_York",
        ):
            if "text" in event:
                run["text"] += event["text"]
            elif "search_results" in event:
                run["search_results"] = event["search_results"]
    except Exception as exc:  # endpoint down, bad model name, config...
        run["error"] = f"{type(exc).__name__}: {exc}"
    run["seconds"] = round(time.monotonic() - started, 2)
    run["trace"] = list(_local.trace)
    run["written_out_calls"] = _local.leaked
    return run


# --- checks --------------------------------------------------------------------


def _fmt_call(entry: dict) -> str:
    args = json.dumps(entry["arguments"], ensure_ascii=False) if entry["arguments"] else ""
    shown = entry["name"] + f"({args})"
    return f"{shown} [rewritten from {entry['rewritten_from']}]" if entry["rewritten_from"] else shown


def _same_name(a: str, b: str) -> bool:
    return a.strip().casefold().removesuffix("s") == b.strip().casefold().removesuffix("s")


def final_ids(case: dict, run: dict) -> list[str]:
    if run["search_results"] is not None:
        return [e["id"] for e in run["search_results"]]
    return run["initial_ids"]


def f1(expected: set, got: set) -> float:
    if not expected and not got:
        return 1.0
    hits = len(expected & got)
    if not hits:
        return 0.0
    precision, recall = hits / len(got), hits / len(expected)
    return 2 * precision * recall / (precision + recall)


def evaluate(case: dict, run: dict) -> list[dict]:
    checks = []

    def check(name, passed, detail="", **extra):
        checks.append({"name": name, "passed": bool(passed), "detail": "" if passed else detail, **extra})

    trace = run["trace"]
    names = [t["name"] for t in trace]
    if run["error"]:
        check("completed", False, f"the chat request failed: {run['error']}")
        return checks
    check("completed", True)
    check("replied", run["text"].strip(), "the model ended its turn without any reply text")

    errors = [f"{_fmt_call(t)} -> {t['result'].splitlines()[0]}" for t in trace if t["result"].startswith(ERROR_PREFIXES)]
    check("no_tool_errors", not errors, "tool calls were rejected: " + "; ".join(errors))
    limit = case.get("max_tool_calls", DEFAULT_MAX_TOOL_CALLS)
    check("tool_call_budget", len(trace) <= limit, f"{len(trace)} tool calls (limit {limit}): {', '.join(names)}")

    searches = [t for t in trace if t["name"] in SEARCH_TOOLS]

    check("no_written_out_call", not run["written_out_calls"],
          f"the model wrote {run['written_out_calls']} tool call(s) out as text (out of rounds, or the server didn't parse it)")
    seen, repeated = set(), []
    for t in searches:
        if t.get("refused") or t["condition"] in seen:
            repeated.append(_fmt_call(t) + (" [refused]" if t.get("refused") else ""))
        seen.add(t["condition"])
    check("no_repeated_search", not repeated, "searched again for something already searched: " + "; ".join(repeated))

    if case.get("keeps_first_search"):
        first = next((t["list_after"] for t in searches if t["list_after"]), None)
        got = final_ids(case, run)
        check("keeps_first_search", first is not None and set(got) <= set(first) and got,
              f"the final search list ({', '.join(got) or 'empty'}) is not within what the first search found ({', '.join(first or []) or 'nothing'})")

    if case.get("query_words_from_prompt"):
        said = fixtures._tokens(case["prompt"])
        added = []
        for t in searches:
            key = {"search_photos_semantic": "query", "search_photos_by_text": "text"}.get(t["name"])
            words = fixtures._tokens(str((t["arguments"] or {}).get(key, ""))) - said if key else set()
            if words:
                added.append(f"{_fmt_call(t)} adds {', '.join(sorted(words))}")
        check("query_words_from_prompt", not added, "the query has words the user didn't say: " + "; ".join(added))

    if "tag_first" in case:
        tag = case["tag_first"]
        first_tag = next((i for i, t in enumerate(trace) if t["name"] in TAG_TOOLS), None)
        first_desc = next((i for i, t in enumerate(trace) if t["name"] in DESCRIPTION_SEARCHES), None)
        if first_tag is None:
            check("tag_first", False, f'never looked at the tags, although a "{tag}" tag exists; it went straight to '
                  + (_fmt_call(trace[first_desc]) if first_desc is not None else "something else"))
        elif first_desc is not None and first_desc < first_tag:
            check("tag_first", False, f'searched the descriptions with {_fmt_call(trace[first_desc])} before looking at the tags, '
                  f'although a "{tag}" tag exists')
        else:
            check("tag_first", True)
        used = [t for t in trace if t["name"] == "search_photos_by_tag" and _same_name(str((t["arguments"] or {}).get("name", "")), tag)]
        check("tag_searched", used, f'the "{tag}" tag was never searched (tool calls: {", ".join(_fmt_call(t) for t in trace) or "none"})')
        run["via_safety_net"] = bool(used) and all(t["rewritten_from"] for t in used)

    if "first_search_in" in case:
        allowed = case["first_search_in"]
        first = searches[0]["name"] if searches else None
        check("first_search", first in allowed, f"first search was {first or 'none'}, expected one of {', '.join(allowed)}")

    for tool in case.get("must_call", []):
        check(f"called:{tool}", tool in names, f"{tool} was never called (called: {', '.join(names) or 'nothing'})")
    if case.get("must_call_any"):
        check("called_any", set(names) & set(case["must_call_any"]),
              f"none of {', '.join(case['must_call_any'])} was called (called: {', '.join(names) or 'nothing'})")
    for tool in case.get("must_not_call", []):
        check(f"not_called:{tool}", tool not in names, f"{tool} was called: " + "; ".join(_fmt_call(t) for t in trace if t["name"] == tool))

    if case.get("no_search"):
        check("no_search", run["search_results"] is None,
              f"the search list was changed ({len(run['search_results'] or [])} photos) by: {', '.join(_fmt_call(t) for t in searches)}")

    if "expect" in case:
        expected, got = fixtures.select(case["expect"]), set(final_ids(case, run))
        score, minimum = f1(expected, got), case.get("min_f1", 1.0)
        missing, extra = sorted(expected - got), sorted(got - expected)
        detail = f"search list F1 {score:.2f} (needs {minimum:.2f}): expected {len(expected)} photos, got {len(got)}"
        if missing:
            detail += f"; missing {', '.join(missing)}"
        if extra:
            detail += f"; unexpected {', '.join(extra)}"
        check("result_set", score >= minimum - 1e-9, detail, f1=round(score, 3))
        checks[-1]["f1"] = round(score, 3)

    text = run["text"].casefold()
    if case.get("reply_contains"):
        absent = [w for w in case["reply_contains"] if w.casefold() not in text]
        check("reply_contains", not absent, f"the reply doesn't mention: {', '.join(absent)}")
    if case.get("reply_contains_any"):
        check("reply_contains_any", any(w.casefold() in text for w in case["reply_contains_any"]),
              f"the reply mentions none of: {', '.join(case['reply_contains_any'])}")
    return checks


# --- reporting -----------------------------------------------------------------


def pct(n, d) -> str:
    return f"{100 * n / d:.1f}%" if d else "n/a"


def summarize(cases: list[dict], results: list[dict]) -> dict:
    total = len(results)
    passed = sum(r["passed"] for r in results)
    all_checks = [c for r in results for c in r["checks"]]
    f1s = [c["f1"] for c in all_checks if "f1" in c]
    tag_runs = [r for r in results if "tag_first" in r["case"]]
    tag_ok = [r for r in tag_runs if r["passed"]]
    safety = [r for r in tag_ok if r["run"].get("via_safety_net")]
    by_case = {}
    for r in results:
        by_case.setdefault(r["case"]["id"], []).append(r)
    by_category = {}
    for r in results:
        by_category.setdefault(r["case"]["category"], []).append(r)
    called = {t["name"] for r in results for t in r["run"]["trace"]}
    offered = [tool["function"]["name"] for tool in chat._SEARCH_TOOLS]
    return {
        "runs": total, "passed": passed, "accuracy": passed / total if total else 0.0,
        "check_accuracy": sum(c["passed"] for c in all_checks) / len(all_checks) if all_checks else 0.0,
        "mean_result_f1": statistics.mean(f1s) if f1s else None,
        "tag_first": {
            "runs": len(tag_runs), "passed": len(tag_ok), "via_safety_net": len(safety),
            "direct": len(tag_ok) - len(safety),
        },
        "flaky": sorted(cid for cid, rs in by_case.items() if 0 < sum(r["passed"] for r in rs) < len(rs)),
        "errors": sum(1 for r in results if r["run"]["error"]),
        "mean_seconds": statistics.mean(r["run"]["seconds"] for r in results) if results else 0,
        "mean_tool_calls": statistics.mean(len(r["run"]["trace"]) for r in results) if results else 0,
        "categories": {c: (sum(r["passed"] for r in rs), len(rs)) for c, rs in sorted(by_category.items())},
        "tools_never_called": sorted(set(offered) - called),
    }


def prompt_lint() -> list[tuple[bool, str]]:
    tools = {t["function"]["name"]: t["function"]["description"] for t in chat._SEARCH_TOOLS}
    out = []
    for name in ("search_photos_semantic", "search_photos_by_text"):
        out.append(("tag" in tools[name].casefold(), f"{name}'s description points the model at tags"))
    out.append(("list_tags" in tools["search_photos_semantic"], "search_photos_semantic's description names list_tags"))
    out.append(("subject" in tools["search_photos_by_tag"].casefold() or "topic" in tools["search_photos_by_tag"].casefold()
                or "event" in tools["search_photos_by_tag"].casefold(),
                "search_photos_by_tag's description says it is for subjects/events, not only for \"tagged X\""))
    out.append(("tag" in tools["list_tags"].casefold() and ("first" in tools["list_tags"].casefold()),
                "list_tags' description tells the model to call it first"))
    return out


def trace_text(run: dict) -> str:
    if not run["trace"]:
        return "  (no tool calls)"
    lines = []
    for t in run["trace"]:
        first_line = t["result"].splitlines()[0] if t["result"] else ""
        lines.append(f"  - `{_fmt_call(t)}` -> {first_line[:160]}")
    return "\n".join(lines)


def render(meta: dict, cases: list[dict], results: list[dict], summary: dict) -> str:
    s, tf = summary, summary["tag_first"]
    o = [f"# Chat eval report", ""]
    o += [f"- Model: `{meta['model']}` at `{meta['base_url']}`", f"- When: {meta['when']}   Code: `{meta['git']}`   Tool definitions: `{meta['tools_hash']}`",
          f"- Cases: {len(cases)}   Runs per case: {meta['runs']}   Mean time per run: {s['mean_seconds']:.1f}s   Mean tool calls: {s['mean_tool_calls']:.1f}", ""]
    o += ["## Score", ""]
    o += [f"**Accuracy: {100 * s['accuracy']:.1f}%** ({s['passed']}/{s['runs']} runs passed every check)", ""]
    o += [f"- Check-level accuracy (partial credit): {100 * s['check_accuracy']:.1f}%"]
    if s["mean_result_f1"] is not None:
        o += [f"- Mean search-result F1 against ground truth: {s['mean_result_f1']:.2f}"]
    if tf["runs"]:
        o += [f"- **Tag-first compliance: {pct(tf['passed'], tf['runs'])}** ({tf['passed']}/{tf['runs']}): "
              f"{tf['direct']} chose the tag themselves, {tf['via_safety_net']} only because `_prefer_tag` rewrote a semantic search"]
    o += [f"- Endpoint/transport errors: {s['errors']}"]
    if s["flaky"]:
        o += [f"- Flaky (passed some runs, failed others): {', '.join(s['flaky'])}"]
    o += ["", "| Category | Passed | Accuracy |", "|---|---|---|"]
    o += [f"| {c} | {p}/{n} | {pct(p, n)} |" for c, (p, n) in s["categories"].items()]

    o += ["", "## Results", "", "| Case | Result | Runs passed | Prompt |", "|---|---|---|---|"]
    by_case = {}
    for r in results:
        by_case.setdefault(r["case"]["id"], []).append(r)
    for case in cases:
        rs = by_case.get(case["id"], [])
        ok = sum(r["passed"] for r in rs)
        o.append(f"| {case['id']} | {'PASS' if ok == len(rs) else 'FAIL'} | {ok}/{len(rs)} | {case['prompt']} |")

    failures = [(cid, [r for r in rs if not r["passed"]]) for cid, rs in by_case.items()]
    failures = [(cid, rs) for cid, rs in failures if rs]
    o += ["", "## Failures", ""]
    if not failures:
        o += ["None."]
    for cid, rs in failures:
        r = rs[0]
        o += [f"### {cid}  ({len(rs)}/{len(by_case[cid])} runs failed)", "", f"Prompt: *{r['case']['prompt']}*", ""]
        o += [f"- **{c['name']}**: {c['detail']}" for c in r["checks"] if not c["passed"]]
        o += ["", "Tool calls:", trace_text(r["run"]), "", f"Reply: {r['run']['text'].strip()[:400] or '(none)'}", ""]

    o += ["", "## Prompt lint (tool descriptions are the model's only instructions)", ""]
    o += [f"- [{'x' if ok else ' '}] {what}" for ok, what in prompt_lint()]
    if s["tools_never_called"]:
        o += ["", f"Tools no case exercised in this run: {', '.join(s['tools_never_called'])}"]
    return "\n".join(o) + "\n"


# --- main ----------------------------------------------------------------------


def git_sha() -> str:
    try:
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "api/src/app/chat.py"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
        return sha + ("+local chat.py changes" if dirty else "")
    except Exception:
        return "unknown"


def load_cases(args) -> list[dict]:
    cases = json.loads((HERE / "cases.json").read_text())["cases"]
    if args.category:
        cases = [c for c in cases if c["category"] == args.category]
    if args.cases:
        cases = [c for c in cases if any(w in c["id"] for w in args.cases)]
    return cases


def run_all(cases: list[dict], args) -> list[dict]:
    jobs = [(case, i) for case in cases for i in range(args.runs)]

    def work(job):
        case, _ = job
        run = run_case(case)
        checks = evaluate(case, run)
        result = {"case": case, "run": run, "checks": checks, "passed": all(c["passed"] for c in checks)}
        print(f"  {'PASS' if result['passed'] else 'FAIL'}  {case['id']}", flush=True)
        return result

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        return list(pool.map(work, jobs))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base-url", default=os.environ.get("LUMINARY_OPENAI_BASE_URL"), help="OpenAI-compatible endpoint (default $LUMINARY_OPENAI_BASE_URL)")
    ap.add_argument("--model", default=os.environ.get("LUMINARY_OPENAI_MODEL"), help="model name (default $LUMINARY_OPENAI_MODEL)")
    ap.add_argument("--api-key", default=os.environ.get("LUMINARY_OPENAI_API_KEY"), help="default $LUMINARY_OPENAI_API_KEY; a placeholder if the endpoint needs none")
    ap.add_argument("--runs", type=int, default=1, help="times to run each case (models are not deterministic)")
    ap.add_argument("--workers", type=int, default=1, help="cases in flight at once")
    ap.add_argument("--category", help="only this category")
    ap.add_argument("--cases", nargs="*", help="only cases whose id contains one of these")
    ap.add_argument("--streaming", action="store_true", help="ask the model for a streamed reply (LUMINARY_OPENAI_STREAMING)")
    ap.add_argument("--min-accuracy", type=float, help="exit 1 if accuracy (0-1) is below this")
    ap.add_argument("--out-dir", default=str(ROOT / "target" / "eval-results"))
    ap.add_argument("--no-save", action="store_true")
    ap.add_argument("--list", action="store_true", help="list the cases and exit")
    ap.add_argument("--selftest", action="store_true", help="check the harness against scripted mock models")
    args = ap.parse_args()

    if args.selftest:
        return selftest(args)
    cases = load_cases(args)
    if args.list:
        for c in cases:
            print(f"{c['category']:16} {c['id']:32} {c['prompt']}")
        return 0
    if not (args.base_url and args.model) :
        ap.error("--base-url and --model are required (or LUMINARY_OPENAI_BASE_URL / LUMINARY_OPENAI_MODEL)")
    return execute(cases, args)


def execute(cases: list[dict], args) -> int:
    os.environ["LUMINARY_OPENAI_BASE_URL"] = args.base_url
    os.environ["LUMINARY_OPENAI_MODEL"] = args.model
    os.environ["LUMINARY_OPENAI_API_KEY"] = args.api_key or "eval-placeholder"
    install_hooks(args)
    print(f"Running {len(cases)} cases x {args.runs} against {args.model} ...", flush=True)
    results = run_all(cases, args)
    summary = summarize(cases, results)
    meta = {
        "model": args.model, "base_url": args.base_url, "runs": args.runs, "git": git_sha(),
        "when": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "tools_hash": hashlib.sha256(json.dumps(chat._SEARCH_TOOLS, sort_keys=True).encode()).hexdigest()[:10],
    }
    report = render(meta, cases, results, summary)
    print("\n" + report)
    if not args.no_save:
        out = Path(args.out_dir)
        out.mkdir(parents=True, exist_ok=True)
        stem = f"{datetime.now():%Y%m%d-%H%M%S}-{re.sub(r'[^A-Za-z0-9._-]+', '_', args.model)}"
        (out / f"{stem}.md").write_text(report)
        (out / f"{stem}.json").write_text(json.dumps({"meta": meta, "summary": summary, "results": results}, indent=2, default=list))
        print(f"Saved {out / (stem + '.md')} and .json")
    if args.min_accuracy is not None and summary["accuracy"] < args.min_accuracy:
        return 1
    return 0


def selftest(args) -> int:
    """Scripted models with known behaviour: the harness must score the good
    one 100% on the tag-first cases and catch the lazy one."""
    import mock_model

    outcomes = {}
    for policy in ("good", "lazy"):
        server, url = mock_model.serve(policy)
        sub = argparse.Namespace(**{**vars(args), "base_url": url, "model": f"mock-{policy}", "category": "tag-first",
                                    "cases": None, "runs": 1, "no_save": True, "workers": 1, "min_accuracy": None})
        os.environ["LUMINARY_OPENAI_BASE_URL"], os.environ["LUMINARY_OPENAI_MODEL"] = url, f"mock-{policy}"
        os.environ["LUMINARY_OPENAI_API_KEY"] = "x"
        if policy == "good":
            install_hooks(sub)
        results = run_all(load_cases(sub), sub)
        outcomes[policy] = summarize(load_cases(sub), results)
        server.shutdown()
        print(f"\n[{policy}] accuracy {100 * outcomes[policy]['accuracy']:.0f}%, tag-first {outcomes[policy]['tag_first']}\n")
    good, lazy = outcomes["good"], outcomes["lazy"]
    ok = good["accuracy"] == 1.0 and lazy["accuracy"] < 1.0 and lazy["tag_first"]["via_safety_net"] >= 1

    # The multi-condition cases: "good" passes them, and "sloppy" (repeats an
    # empty narrowing, then writes a call out as text) must be caught.
    caught = {}
    for policy in ("good", "sloppy"):
        server, url = mock_model.serve(policy)
        os.environ["LUMINARY_OPENAI_BASE_URL"], os.environ["LUMINARY_OPENAI_MODEL"] = url, f"mock-{policy}"
        sub = argparse.Namespace(**{**vars(args), "category": "conditions", "cases": None, "runs": 1, "workers": 1})
        results = run_all(load_cases(sub), sub)
        server.shutdown()
        caught[policy] = {(r["case"]["id"], c["name"]) for r in results for c in r["checks"] if not c["passed"]}
        print(f"\n[{policy}] failed checks: {sorted(caught[policy]) or 'none'}\n")
    ok = ok and not caught["good"] and {
        ("empty-narrowing", "no_repeated_search"), ("empty-narrowing", "no_written_out_call"),
    } <= caught["sloppy"]
    print("SELFTEST", "OK" if ok else "FAILED: expected good=100%, lazy<100% with at least one run rescued by _prefer_tag, "
          "good to pass the conditions cases and sloppy to be caught repeating and writing out a call")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
