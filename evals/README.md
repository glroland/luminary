# Chat evals

Runs scripted user requests through Luminary's **real** chat code
(`api/src/app/chat.py`: tool definitions, handlers, search-list logic,
`_prefer_tag`) against any OpenAI-compatible endpoint, and scores what the
model did. The tool descriptions are the model's only instructions (there is
no system message), so changing a model, or a description, can change
behaviour; this is how you find out.

```bash
make eval-chat BASE_URL=http://host:8000/v1 MODEL=qwen3.8-flash RUNS=3
# or directly
PYTHONPATH=api/src target/venv/bin/python evals/run_evals.py \
    --base-url http://host:8000/v1 --model qwen3.8-flash --runs 3 --workers 2
```

`--api-key` / `$LUMINARY_OPENAI_API_KEY` if the endpoint needs one;
`--category tag-first`, `--cases beach concert` to run a subset; `--list` to
see the cases; `--streaming` to request streamed replies;
`--min-accuracy 0.9` makes the exit code 1 below that (for CI).
`make eval-selftest` (run it after changing the harness or `chat.py`'s tool loop) checks the harness itself against scripted mock models.

Nothing touches Postgres or the photos backend. The data behind the tools
is `fixtures.py`'s in-memory library (28 photos, 6 tags, 3 individuals, 2
albums, 3 trips) and time is frozen at 2026-12-15 so "last year" is stable.
The fake semantic search is a crude word-overlap score: these evals judge
*which tools the model chose and how it combined them*, not search ranking
(`api/eval_search.py` does that against your real library).

## What a run reports

- **Accuracy**: share of runs that passed *every* check of their case.
  Also check-level accuracy (partial credit) and mean search-result F1.
- **Tag-first compliance**: for requests a tag covers ("beach photos" with a
  Beach tag), did the model look at the tags before searching descriptions?
  Split into runs where the model chose the tag itself and runs rescued only
  because `_prefer_tag` rewrote a semantic search whose query was exactly a
  tag name. A model leaning on the safety net is one bad query wording from
  failing.
- Per-category table, a PASS/FAIL line per case, and for each failure the
  failed checks with the reason, the tool calls it made (with the first line
  of each result) and its reply.
- **Prompt lint** of the tool descriptions, and which tools no case used.

Reports are saved to `target/eval-results/` (git-ignored; removed by `make clean`) as `.md` and `.json`; the
header records the model, git sha and a hash of the tool definitions so two
reports are comparable.

## Cases (`cases.json`)

Categories: `tag-first` (the regression), `no-tag-fallback` (no tag covers
it, so the description search is right, and a missing tag must not stop the
model), `other-tools`, `listing`, `follow-up` (starts with an existing
search list), `conditions` (several conditions at once, one of which may match
nothing), `no-search` (plain conversation must not search).

Each case has a `prompt`, optional `history` / `initial_list`, and checks:

| field | passes when |
|---|---|
| `tag_first` (tag name) | a tag lookup (`list_tags`/`search_photos_by_tag`) happens, and no semantic/text search runs before it; the tag is then actually searched |
| `first_search_in` | the first search tool called is one of these |
| `expect` (spec) + `min_f1` | the final search list equals the photos matching the spec in `fixtures.select()` (tag, person, any_person, album, trip, year, media_kind, country, ids) |
| `must_call`, `must_call_any`, `must_not_call` | tool usage |
| `no_search` | the search list is left untouched |
| `reply_contains`, `reply_contains_any` | the reply text mentions these |
| `max_tool_calls` | default 8 |
| `keeps_first_search` | the final list is non-empty and within what the first search found |
| `query_words_from_prompt` | semantic/text queries use no word the prompt didn't |

Every case also requires: the request completed, a reply was given, and no
tool call was rejected (`Invalid arguments`, `Unknown tool`, ...), no search
was repeated (including a repeat `chat.py` refused to run), and no tool call
was written out as text (which `chat.py` hides from the user).

Models are not deterministic: use `--runs 3` or more; cases that pass only
sometimes are listed as flaky. To add a case, append to `cases.json`; if it
needs data, add photos to `fixtures.py` (keep tags and descriptions
disagreeing where the case is about tag priority).
