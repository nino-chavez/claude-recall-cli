# The context plane

The tool now has one local memory on each machine and one optional private cloud index. Claude Code, Codex, and Gemini CLI feed the same local miner. They can all query the same reviewed cloud memory through MCP.

Git still owns instructions and project truth. The context plane holds evidence that may help an agent find that truth. It does not turn a transcript observation into policy.

```mermaid
flowchart LR
  subgraph Machines["Each development machine"]
    C["Claude Code"] --> H["Fast SessionEnd queue"]
    O["Codex"] --> H
    G["Gemini CLI"] --> H
    H --> L["Local mining"]
    L --> S["SQLite recall.db"]
    S --> P["Deliberate recipe promotion"]
    P --> B["Durable local outbox"]
  end

  B -->|"Bearer-authenticated batches"| I["Cloudflare Worker"]
  I --> Q["Queue"]
  Q --> N["Optional AI Gateway normalization"]
  N --> D["D1 memory and provenance"]
  D --> M["Authenticated stateless MCP"]
  D --> R["R2 approved-memory snapshots"]
  M --> C
  M --> O
  M --> G
  X["Git instructions and owning project docs"] -. "remain authoritative" .-> M
```

## What crosses the network

Only manually saved `recipes` cross the network. Automatically mined
`voice_signals` are transcript-derived evidence and remain local, even after
credential masking. A recipe crosses only after the closeout or `/recall save`
path has deliberately promoted its intent, outcome, and optional reusable
prompt. Credential redaction runs again before the outbox write. Raw messages,
assistant responses, transcript fields, mined phrases, and evidence excerpts
stay on the machine where they were created.

Cloud provenance contains identifiers only: source client, machine, session ID,
source timestamp, local table, local row ID, and the `manual_recipe` curation
marker. The Worker rejects automatic signals and transcript-derived provenance
fields. Stable event IDs make retries safe. A local item is not complete when
the Worker accepts it; it becomes `acknowledged` only after the Queue consumer
records a processed receipt.

## Memory states

| State | Meaning | May guide normal work? |
|---|---|---|
| `Candidate` | Locally curated recipe waiting for cloud review | No |
| `Approved` | A human accepted the memory for reuse | Yes, unless Git contradicts it |
| `Contradicted` | Later evidence conflicts with it | No |
| `Superseded` | A newer memory replaced it | No |
| `Stale` | Its explicit lifetime ended | No |

Ingestion can only create `Candidate`. AI normalization can shorten or clean a candidate, but it cannot set status. The MCP write tool requires a reason, and `Superseded` also requires the replacement memory ID.

## Search matching

A record matches when it contains at least 60% of the distinct query words, rounded up:

| Distinct query words | Words a record must contain |
|---|---|
| 1 | 1 |
| 2 or 3 | 2 |
| 4 or 5 | 3 |
| 6 | 4 |
| 7 or 8 | 5 |
| 9 or 10 | 6 |

Words that share a Porter stem, such as `print` and `prints`, count as one word. FTS5 already stores them as one term. Counting both lets an off-topic record qualify on half the evidence. A hyphenated word counts as one word and matches as a phrase. Operators and wildcards in a query are plain text.

Each result returns `matched_words` and `query_words`, so a weak hit is visible. An empty result returns a `note` with the number of words that were needed and the command that searches local memory notes.

FTS5 has no minimum-match operator. The query looks up each word separately, counts the matched words per row, and then scores the qualifying rows with BM25. The Worker stems words only to remove duplicates; matching stays in FTS5.

Two simpler rules were measured on 35 real agent queries against 85 Approved records (2026-12-02). Requiring every word found a record for 8 of them. Accepting any word returned something for all 35, and about half of the top hits were off topic. The 60% rule found 12, each with an on-topic top hit for a query of two or more words. The other 23 queries appear to have no Approved record on their topic, so this replay does not show a need for vector search.

### Search counts

`search_days` holds one row per UTC day and status filter: `searches` and `empty_searches`. A run of empty searches shows up there without reading transcripts. The `search_memory` tool writes it without holding up the answer. A failed write is logged and never fails the search. `search_memory` is still marked read-only for clients, because the counter changes no memory.

The query text is not stored. An agent writes it in the middle of a conversation, so it can carry private names or a pasted value. Only reviewed recipes are stored in the cloud. The words stay in the local transcript, and the day narrows down which one to read.

## Memory notes stay local

Claude Code writes memory notes to `~/.claude/projects/<project>/memory/`, and a session loads only its own project's index. `recall-cli.py find` searches the notes of every project with the rule above. It builds the index in memory for one call, reads the files without changing them, and sends nothing to the Worker. It skips `MEMORY.md` and `*_hub.md` files, because an index names every topic and would match everything. Notes are unreviewed: each result shows its path and date so the reader can check it.

## Outcomes and links

Neither of these changes a memory's state. Approval stays a human status change.

**Outcomes** record what a retrieved memory did to the run that used it. `report_memory_outcome` takes one of two values:

| Outcome | Test sentence |
|---|---|
| `helped` | Following it moved the work forward as written. |
| `misled` | Following it cost time or produced a wrong result. |

One report counts per memory, session and actor. Search multiplies the BM25 relevance score by `0.5 + (helped + 1) / (helped + misled + 2)`, so the factor stays between 0.5 and 1.5. A memory with no reports keeps a factor of 1. One report moves it only slightly, and a much more relevant match still ranks first. The status and project filters apply before ranking and before the result limit. Each result returns its `outcomes` counts and the combined `score`, so the order can be checked.

**Links** connect two memories with one typed relation, read from source to target:

| Relation | Test sentence | Written by |
|---|---|---|
| `supersedes` | The source replaces the target. | `set_memory_status` only, with `Superseded` |
| `requires` | Applying the source needs the target applied too. | `link_memories` |
| `conflicts_with` | The source and the target cannot both hold. | `link_memories` |
| `refines` | The source is a narrower, more specific case of the target. | `link_memories` |

`search_memory` and `get_memory` return each memory's links in both directions, with the other memory's title and status. A link to a `Stale` or `Contradicted` memory is still shown, so its state stays visible. Adding or removing a link writes an event to the memory's history. The `supersedes` link follows the status: setting `Superseded` writes it, and any later status change clears it.

## Project matching

`search_memory` and `list_memory_candidates` resolve project aliases before
filtering rows. A scoped identity such as `apps/rally-hq` matches its paths under
`~/Workspace/dev` on either Mac, including repository-local `.worktrees` paths.
Home-directory names do not affect that identity. Codex-managed worktree roots
and legacy short names resolve by repository name only when the stored scoped
identity is unique. Dotfiles paths resolve to `.dotfiles`.

If both `apps/demo` and `sites/demo` exist, `demo` returns an ambiguity error.
An explicit `apps/demo` query excludes legacy `demo` rows because their owner
cannot be established. All memory states participate in collision detection;
changing approval status cannot silently merge projects.

Project filters are exact after alias resolution. They no longer perform
substring or SQL wildcard matching. Omit `project` for an all-project search;
an empty or unknown project never broadens a query. Stored project values and
provenance remain unchanged. Status filtering still happens before the result
limit, and normal searches still default to `Approved`.

This read-time resolver queries distinct stored project values, capped at 1,000.
A larger catalog fails explicitly instead of guessing from a partial list.
The cap bounds resolver input, not D1's scan cost. An indexed project registry
is the next step if measured catalog size or lookup cost requires it.

This is a naming convention, not proof of repository ownership. Two repositories
with the same short name need scoped paths in their records. Arbitrary labels,
URLs, and paths containing parent traversal do not receive basename aliases.

## Why these Cloudflare services

- D1 is the primary store because relational provenance, state transitions, uniqueness, and FTS5 search matter more than semantic similarity at this stage.
- Queues separate the fast ingest response from distillation and make retries explicit. Delivery is at least once, so the schema uses stable event and memory keys.
- R2 holds replaceable daily snapshots of approved memory. It is not the source of truth.
- AI Gateway is optional. When enabled, it normalizes already-redacted candidates with payload logging disabled. Deterministic pass-through remains the fallback.
- The Worker exposes one stateless Streamable HTTP MCP endpoint, so all three harnesses use the same retrieval contract.

Vector search is intentionally absent. FTS5 is cheaper, easier to inspect, and adequate until failed real queries show that lexical retrieval is the bottleneck.

## Failure behavior

The local database is the offline buffer. A failed upload stays `pending`. An accepted upload stays `sent` until the client sees a `processed` receipt. A failed Queue attempt returns the item to `pending` on the next receipt check. Duplicate delivery is safe because D1 enforces stable IDs.

The daily maintenance job marks expired Candidate or Approved records Stale, deletes old ingest receipts after the configured retention period, and writes a fresh approved-memory snapshot to R2. D1 Time Travel remains the recovery mechanism for the primary store.

## Storage is three separate problems

Do not use one disk-usage number to make a retention decision. Measure these independently:

- **Source evidence:** active and archived harness transcripts. A transcript becomes eligible for local cleanup only after its exact path and modification time are covered by the ingest watermark and its durable lessons have been promoted.
- **Distilled memory:** `recall.db`, the local outbox, D1 rows, and replaceable R2 snapshots. These should grow much more slowly than the source corpus and keep their own retention receipts.
- **Disposable work output:** linked-worktree build directories such as `target/`, `node_modules/`, and `.next/`. Prune these with the worktree reaper; they are neither source evidence nor memory.

The context plane must not solve local disk pressure by copying raw transcripts into cloud storage. Local cleanup stays watermark-gated, and build-output cleanup stays an independent operation.
