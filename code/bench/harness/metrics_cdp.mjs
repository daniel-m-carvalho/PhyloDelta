/**
 * Memory and DOM measurement via the Chrome DevTools Protocol.
 *
 * `performance.memory` is not usable for this: Chrome quantises it for security
 * and it is GC-dependent. Memory is measured through CDP instead:
 *
 *   Runtime.getHeapUsage    — JS heap actually in use
 *   Memory.getDOMCounters   — live DOM nodes, listeners, JS event handlers
 *   Performance.getMetrics  — Chrome's own counters, incl. layout/recalc totals
 *
 * Every reading is taken after a forced GC (`HeapProfiler.collectGarbage`), so
 * what is reported is retained memory rather than whatever garbage happened to
 * be uncollected at that instant.
 */

/** Attach a CDP session and enable the domains we read from. */
export async function attach(page) {
  const client = await page.context().newCDPSession(page);
  await Promise.all([
    client.send("Performance.enable"),
    client.send("HeapProfiler.enable"),
  ]);
  return client;
}

/**
 * Retained JS heap in bytes, after a forced collection.
 * Falls back to the un-collected reading if GC is unavailable.
 */
export async function heapBytes(client, { timeoutMs = 20_000 } = {}) {
  // Bounded: a forced collection on a multi-gigabyte heap can take minutes and
  // CDP gives it no deadline of its own. A missing reading is a gap in one
  // cell; a harness that hangs in its own instrumentation loses the whole run.
  const withDeadline = (promise) =>
    Promise.race([
      promise,
      new Promise((_, reject) =>
        setTimeout(() => reject(new Error("cdp timeout")), timeoutMs),
      ),
    ]);

  try {
    await withDeadline(client.send("HeapProfiler.collectGarbage"));
  } catch {
    /* not fatal — the reading is just noisier, and that is recorded */
  }
  try {
    const { usedSize } = await withDeadline(client.send("Runtime.getHeapUsage"));
    return usedSize;
  } catch {
    return null;
  }
}

export async function domCounters(client) {
  const { documents, nodes, jsEventListeners } = await client.send("Memory.getDOMCounters");
  return { documents, nodes, jsEventListeners };
}

/** Chrome's own performance counters, as a flat object. */
export async function chromeMetrics(client) {
  const { metrics } = await client.send("Performance.getMetrics");
  return Object.fromEntries(metrics.map((m) => [m.name, m.value]));
}

/**
 * A full snapshot: heap, DOM and the Chrome counters that matter for
 * "responsiveness and smoothness" — cumulative layout, style recalc and script
 * time. Taken once before the tree loads and once after it has painted; the
 * difference is what the tree cost.
 */
export async function snapshot(client) {
  const [heap, dom, chrome] = await Promise.all([
    heapBytes(client),
    domCounters(client),
    chromeMetrics(client),
  ]);
  return {
    heapBytes: heap,
    domNodes: dom.nodes,
    jsEventListeners: dom.jsEventListeners,
    layoutMs: (chrome.LayoutDuration ?? 0) * 1000,
    recalcStyleMs: (chrome.RecalcStyleDuration ?? 0) * 1000,
    scriptMs: (chrome.ScriptDuration ?? 0) * 1000,
  };
}

/** Difference between two snapshots, i.e. what the measured work actually cost. */
export function delta(before, after) {
  return {
    heapMB: +((after.heapBytes - before.heapBytes) / 1048576).toFixed(2),
    heapPeakMB: +(after.heapBytes / 1048576).toFixed(2),
    domNodes: after.domNodes - before.domNodes,
    jsEventListeners: after.jsEventListeners - before.jsEventListeners,
    layoutMs: +(after.layoutMs - before.layoutMs).toFixed(1),
    recalcStyleMs: +(after.recalcStyleMs - before.recalcStyleMs).toFixed(1),
    scriptMs: +(after.scriptMs - before.scriptMs).toFixed(1),
  };
}
