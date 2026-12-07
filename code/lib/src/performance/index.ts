/**
 * Caching, standalone.
 *
 * A separate entry point (`phylo-tree-viewer/performance`) because nothing in
 * here touches the renderer, and the package root does: importing it pulls in
 * Sigma, which needs a WebGL context and therefore a browser. A consumer that
 * only wants an LRU (or runs in plain unit tests) should not have to provide one.
 */

export { CacheManager } from "./cache_manager";
export type { CacheManagerOptions, CacheCallback } from "./cache_manager";
export { CacheEntry } from "./cache_entry";
export type { CacheTier } from "./cache_entry";
