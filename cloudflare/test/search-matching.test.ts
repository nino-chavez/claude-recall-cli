import { Miniflare } from "miniflare";
import { afterAll, beforeAll, beforeEach, describe, expect, it } from "vitest";

import worker, { searchMemories, type Env } from "../src/index";
import { applyMigrations } from "./schema";

// Real local D1/FTS5 with made-up records. No production credentials or data.
const runtime = new Miniflare({
  modules: true,
  script: "export default { fetch() { return new Response('test'); } }",
  compatibilityDate: "2026-07-29",
  d1Databases: ["DB", "WITHOUT_COUNTS"],
});
let DB: D1Database;

const RECORDS: [id: string, title: string, body: string, status: string][] = [
  [
    "new-mac",
    "Set up a replacement Mac from the dotfiles checkout",
    "Run the installer on the new Mac, keep the local changes already there, then compare.",
    "Approved",
  ],
  [
    "app-store",
    "App Store release stages",
    "In review, approved and released are three stages. Read the store page for each one.",
    "Approved",
  ],
  [
    "website",
    "Release a website without losing newer pages",
    "Confirm the stage before the app goes out.",
    "Approved",
  ],
  [
    "handouts",
    "Make handouts from a slide deck",
    "Print the deck after the laptop wakes from sleep. Prints go to the front desk.",
    "Approved",
  ],
  [
    "retired-mac",
    "Set up a new Mac, first version",
    "Run the dotfiles installer and keep local changes.",
    "Superseded",
  ],
  [
    "plants",
    "Water the office plants",
    "Use the watering can on Mondays.",
    "Approved",
  ],
];

const search = (query: string, status = "Approved", limit = 8) =>
  searchMemories({ DB }, query, status, undefined, limit);
const ids = (rows: Record<string, unknown>[]) => rows.map((row) => row.id);

async function seed(target: D1Database): Promise<void> {
  for (const [id, title, body, status] of RECORDS) {
    await target.prepare(`INSERT INTO memories
      (id, stable_key, kind, title, body, status, source_client, source_machine, provenance_json)
      VALUES (?, ?, 'recipe', ?, ?, ?, 'codex', 'fixture', '{}')`)
      .bind(id, id, title, body, status).run();
  }
}

beforeAll(async () => {
  DB = await runtime.getD1Database("DB");
  await applyMigrations(DB);
  await seed(DB);
}, 30_000);

afterAll(async () => { await runtime.dispose(); });

describe("multi-word search", () => {
  it("finds the recipe when the query has a word the record lacks", async () => {
    const [top] = await search("new Mac installer dotfiles keep local changes rollback");
    expect(top).toMatchObject({ id: "new-mac", matched_words: 7, query_words: 8 });
  });

  it("finds the App Store recipe and leaves out the weaker release record", async () => {
    // "release" and "released" are one word, so the website record holds 4 of 7.
    // Counted twice it would hold 5 of 8 and qualify.
    const rows = await search("App Store release review approved released confirm stage");
    expect(ids(rows)).toEqual(["app-store"]);
    expect(rows[0]).toMatchObject({ matched_words: 6, query_words: 7 });
  });

  it("does not let repeated word forms carry an off-topic record", async () => {
    // The handouts record holds print, after, sleep and laptop: 4 of 7 words, but
    // 5 of 8 if "prints" counts again.
    expect(await search("printer print prints after sleep driver missing laptop")).toEqual([]);
  });

  it("drops a record below the threshold instead of matching any word", async () => {
    expect(await search("watering submarines telescope")).toEqual([]);
  });

  it("needs the one word of a one-word query and both of a two-word query", async () => {
    expect(ids(await search("watering"))).toEqual(["plants"]);
    expect(ids(await search("office plants"))).toEqual(["plants"]);
    expect(await search("office submarines")).toEqual([]);
  });

  it("filters status before ranking and before the limit", async () => {
    const query = "new Mac dotfiles installer keep local changes";
    expect(ids(await search(query, "Approved", 1))).toEqual(["new-mac"]);
    expect(ids(await search(query, "Superseded", 1))).toEqual(["retired-mac"]);
  });

  it("accepts the longest query the tool allows", async () => {
    const words = Array.from({ length: 160 }, (_, index) => index.toString(36).padStart(2, "q"));
    expect(await search(words.join(" ").slice(0, 500))).toEqual([]);
  });
});

describe("search counts", () => {
  const pending: Promise<unknown>[] = [];
  const ctx = {
    waitUntil: (promise: Promise<unknown>) => { pending.push(promise); },
    passThroughOnException: () => {},
    props: {},
  } as unknown as ExecutionContext;

  async function callSearch(target: D1Database, args: Record<string, unknown>) {
    const env = { DB: target, CONTEXT_PLANE_TOKEN: "fixture-token" } as unknown as Env;
    const request = new Request("https://recall.test/mcp", {
      method: "POST",
      headers: {
        Authorization: "Bearer fixture-token",
        "Content-Type": "application/json",
        Accept: "application/json, text/event-stream",
      },
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: 1,
        method: "tools/call",
        params: { name: "search_memory", arguments: args },
      }),
    });
    const fetch = worker.fetch as unknown as (
      request: Request, env: Env, ctx: ExecutionContext,
    ) => Promise<Response>;
    const response = await fetch(request, env, ctx);
    // This client sends no session, so the handler answers with one server-sent event.
    const data = (await response.text()).split("\n").find((line) => line.startsWith("data: "));
    const body = JSON.parse(data!.slice("data: ".length)) as {
      result: { structuredContent: { memories: unknown[]; note?: string } };
    };
    await Promise.all(pending.splice(0));
    return body.result.structuredContent;
  }

  beforeEach(async () => { await DB.prepare("DELETE FROM search_days").run(); });

  it("counts each search and each empty search by day, without the words", async () => {
    expect((await callSearch(DB, { query: "watering" })).memories).toHaveLength(1);
    const empty = await callSearch(DB, { query: "zebra submarines telescope" });
    expect(empty.memories).toEqual([]);
    expect(empty.note).toContain("at least 2 of the 3 distinct query words");
    // The script is not on PATH; install.sh puts it here.
    expect(empty.note).toContain("python3 ~/.claude/commands/recall-cli.py find");
    await callSearch(DB, { query: "watering", status: "Candidate" });
    const scoped = await callSearch(DB, { query: "watering", project: "apps/unknown" });
    expect(scoped.note).toContain("in the requested project");
    expect(scoped.note).toContain("search without the project filter");

    const rows = await DB.prepare("SELECT * FROM search_days ORDER BY status").all();
    const today = new Date().toISOString().slice(0, 10);
    expect(rows.results).toEqual([
      { day: today, status: "Approved", searches: 3, empty_searches: 2 },
      { day: today, status: "Candidate", searches: 1, empty_searches: 1 },
    ]);
  });

  it("still answers when the count cannot be written", async () => {
    const target = await runtime.getD1Database("WITHOUT_COUNTS");
    await applyMigrations(target, (name) => !name.includes("0005"));
    await seed(target);
    expect((await callSearch(target, { query: "watering" })).memories).toHaveLength(1);
  });
});
