/**
 * phylo.io 2.2.5: does it paint at 17,645 and 35,290 leaves, and how often?
 *
 * In the ladder (`ceiling.mjs`) one deadline covers load *and* comparison, so
 * a run that paints and then fails to compare is recorded only as a failure.
 * This measures the paint alone, as its own question, without changing the
 * budgets every ladder row was measured under.
 *
 * **Protocol, matching `ceiling.mjs` so the numbers are comparable:** same
 * `phyloio.html` harness, same `launch()` flags, same 1440x900 viewport, the
 * same two nested animation frames before reading, and the same element census.
 * `load()` already reports both halves — `total` is the time to paint and
 * `compareComplete` says whether the worker landed — and the outer deadline is
 * longer than the inner budget, so paint and compare are recorded separately
 * whatever happens to either.
 *
 *     PHYLOIO_HOME=../vendor/phyloio-2.2.5 node harness/phyloio_paint.mjs
 */
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { execSync } from "node:child_process";
import { launch, versionOf } from "./browser.mjs";
import { start } from "./serve.mjs";
import { attach, heapBytes, domCounters } from "./metrics_cdp.mjs";

const BENCH = join(fileURLToPath(new URL(".", import.meta.url)), "..");
const PORT = 8099;
const VIEWPORT = { width: 1440, height: 900 };

//: The rungs where phylo.io paints but its comparison may not complete.
const RUNGS = (process.env.BENCH_RUNGS ?? "17645 35290").split(" ").map(Number);
//: The campaign's `paint_extra` step writes 70,580 to its own file.
const OUT = process.env.BENCH_OUT ?? "phyloio_paint_2.2.5.json";

//: Five loads per rung, as for every browser figure. One load cannot
//: distinguish "cannot do this size" from "did not this time".
const LOADS = Number(process.env.BENCH_LOADS || 5);

//: Page load and harness readiness only — not the measurement.
const PAINT_MS = 300_000;
//: The ladder's comparison budget, unchanged, so a "did it compare" answer here
//: means the same thing it means in Table 1.
const COMPARE_MS = 600_000;
//: Outer deadline, comfortably above COMPARE_MS so that the inner budget is the
//: thing that expires, with room left for the paint.
const ATTEMPT_MS = 700_000;

const nwk = (leaves, side) =>
  `/trees/ladder/ladder-${String(leaves).padStart(6, "0")}-${side}.nwk`;

const commit = (() => {
  try {
    const sha = execSync("git rev-parse --short HEAD", { cwd: BENCH }).toString().trim();
    // Results excluded: writing them is what this run does.
    const dirty = execSync("git status --porcelain -- . ':!results'", { cwd: BENCH })
      .toString()
      .trim();
    return dirty ? `${sha} + uncommitted changes` : sha;
  } catch {
    return "unknown";
  }
})();

async function oneLoad(leaves) {
  const browser = await launch();
  const page = await browser.newPage({ viewport: VIEWPORT });
  const client = await attach(page);
  try {
    const before = await heapBytes(client);
    await page.goto(`http://localhost:${PORT}/harness/phyloio.html`, { timeout: PAINT_MS });
    await page.waitForFunction(() => window.__benchReady === true, undefined, {
      timeout: PAINT_MS,
    });

    // --- one call: it reports the paint and the comparison separately
    let phases = null;
    try {
      phases = await Promise.race([
        page.evaluate(
          ([a, b, budget]) => window.__bench.load(a, b, budget),
          [nwk(leaves, "a"), nwk(leaves, "b"), COMPARE_MS],
        ),
        new Promise((_, reject) =>
          setTimeout(() => reject(new Error(`attempt exceeded ${ATTEMPT_MS / 1000}s`)), ATTEMPT_MS),
        ),
      ]);
    } catch (failed) {
      return { outcome: describe(failed), paint_ms: null, drawn: null, compared: null };
    }

    await page.evaluate(
      () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))),
    );
    const drawn = await page.evaluate(() => ({
      svg: document.querySelectorAll("svg").length,
      paths: document.querySelectorAll("path").length,
      texts: document.querySelectorAll("text").length,
    }));
    const after = await heapBytes(client);
    // CDP's counter, the one Table 2 reads; `querySelectorAll("*")` would skip
    // text nodes.
    const dom = await domCounters(client).catch(() => null);

    return {
      outcome: drawn.paths > 0 || drawn.texts > 0 ? "painted" : "drew nothing",
      paint_ms: phases === null ? null : Math.round(phases.total),
      phases,
      drawn,
      dom,
      heap_bytes: before === null || after === null ? null : after - before,
      compared: phases === null ? null : phases.compareComplete,
    };
  } catch (failed) {
    return { outcome: describe(failed), paint_ms: null, drawn: null, compared: null };
  } finally {
    await browser.close().catch(() => {});
  }
}

/** Keep the harness's own failure mode, not a flattened "failed". */
function describe(failed) {
  const text = String(failed?.message ?? failed);
  if (/Target crashed/i.test(text)) return "renderer crashed";
  if (/[Tt]imeout/.test(text)) return `timeout >${PAINT_MS / 1000}s`;
  return text.split("\n")[0].slice(0, 140);
}

const median = (xs) =>
  xs.length ? [...xs].sort((a, b) => a - b)[Math.floor(xs.length / 2)] : null;

const server = await start(PORT);
const probe = await launch();
const browser = versionOf(probe);
await probe.close();

console.log(`\n${browser} · viewport ${VIEWPORT.width}x${VIEWPORT.height}`);
console.log(`phylo.io from ${process.env.PHYLOIO_HOME ?? "(default)"}`);
console.log(`bench commit ${commit}\n`);

const rows = [];
for (const leaves of RUNGS) {
  const loads = [];
  for (let i = 0; i < LOADS; i++) {
    const result = await oneLoad(leaves);
    loads.push(result);
    console.log(
      `${leaves.toLocaleString().padStart(7)} load ${i + 1}/${LOADS}: ` +
        `${result.outcome}` +
        `${result.paint_ms === null ? "" : ` · paint ${(result.paint_ms / 1000).toFixed(1)}s`}` +
        `${result.drawn ? ` · ${result.drawn.paths} paths, ${result.dom?.nodes} DOM nodes` : ""}` +
        ` · compare ${
          result.compared === null
            ? "not reached"
            : result.compared
              ? `completed in ${(result.phases.toCompare / 1000).toFixed(0)}s`
              : `unfinished in ${COMPARE_MS / 1000}s`
        }`,
    );
  }
  const ok = loads.filter((l) => l.outcome === "painted");
  rows.push({
    leaves,
    loads: LOADS,
    painted: ok.length,
    paint_ms_median: median(ok.map((l) => l.paint_ms)),
    paths_median: median(ok.map((l) => l.drawn.paths)),
    dom_nodes_median: median(ok.map((l) => l.dom?.nodes).filter((n) => n != null)),
    compare_completed: loads.filter((l) => l.compared === true).length,
    per_load: loads,
  });
}

writeFileSync(
  join(BENCH, "results", OUT),
  JSON.stringify(
    {
      label: "2.2.5",
      browser,
      viewport: VIEWPORT,
      phyloio_home: process.env.PHYLOIO_HOME ?? null,
      bench_commit: commit,
      attempt_budget_ms: ATTEMPT_MS,
      compare_budget_ms: COMPARE_MS,
      rows,
    },
    null,
    1,
  ) + "\n",
);
console.log(`\nwritten to results/${OUT}`);
await server.close?.();
process.exit(0);
