// @vitest-environment jsdom
/**
 * What waits looks like it is waiting (§57): a panel's first slice, the leaf
 * counts, the typing legend, and the veil over the view while a re-root builds.
 */

import { act, createRef, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

// The view module imports sigma, which needs WebGL classes jsdom lacks; nothing here draws.
vi.hoisted(() => {
  const g = globalThis as Record<string, unknown>;
  g.WebGL2RenderingContext ??= class {};
  g.WebGLRenderingContext ??= class {};
});

import { TypingLegend } from "../typing/TypingLegend";
import { BlockedOverlay, Panel, Side } from "./ComparisonView";
import type { SideState } from "./useSide";

afterEach(() => {
  document.body.innerHTML = "";
});

function render(node: ReactNode): HTMLElement {
  const host = document.createElement("div");
  document.body.appendChild(host);
  act(() => createRoot(host).render(node));
  return host;
}

const SLICE = { displayed_leaves: 80, total_leaves: 17645, hidden_leaves: 17565 };

function state(over: Partial<SideState>): SideState {
  return {
    treeId: "t", slice: null, loading: false, error: null, path: [], canGoBack: false,
    jumpError: null, ...over,
  } as SideState;
}

describe("Panel", () => {
  it("fills the panel while its first slice loads", () => {
    const host = render(<Panel host={createRef()} state={state({ loading: true })} onDismissJump={() => {}} />);
    expect(host.querySelector(".panel-loading")?.textContent).toContain("Loading tree");
    expect(host.querySelector(".panel-note")).toBeNull();
  });

  it("keeps the tree and says so in a note when a later slice loads", () => {
    const loaded = state({ loading: true, slice: SLICE as SideState["slice"] });
    const host = render(<Panel host={createRef()} state={loaded} onDismissJump={() => {}} />);
    expect(host.querySelector(".panel-loading")).toBeNull();
    expect(host.querySelector(".panel-note")?.textContent).toContain("Loading slice");
  });
});

describe("Side", () => {
  it("holds the place of the leaf counts until a slice arrives", () => {
    const host = render(<Side label="Left" state={state({ loading: true })} selected={null} />);
    expect(host.querySelector(".side-counts .skeleton")).not.toBeNull();
  });

  it("shows the counts once it has them", () => {
    const host = render(<Side label="Left" state={state({ slice: SLICE as SideState["slice"] })} selected={null} />);
    expect(host.querySelector(".skeleton")).toBeNull();
    expect(host.querySelector(".side-counts")?.textContent).toContain("17,645");
  });

  it("shows no placeholder beside an error: absent data must look absent", () => {
    const host = render(<Side label="Left" state={state({ error: "no such tree" })} selected={null} />);
    expect(host.querySelector(".skeleton")).toBeNull();
  });
});

describe("TypingLegend", () => {
  const legend = (loading: boolean, assignments: Map<string, string>) =>
    render(
      <TypingLegend
        assignments={assignments} segmentKeys={["st"]} keys={["st"]} onSegmentKeys={() => {}}
        scale="linear" onScale={() => {}} loading={loading} error={null}
      />,
    );

  it("shows placeholder rows while nothing has arrived", () => {
    const host = legend(true, new Map());
    expect(host.querySelectorAll(".legend-placeholder")).toHaveLength(3);
  });

  it("keeps the swatches it has while it updates", () => {
    const host = legend(true, new Map([["ST1", "#f00"]]));
    expect(host.querySelectorAll(".legend-placeholder")).toHaveLength(0);
    expect(host.textContent).toContain("ST1");
    expect(host.textContent).toContain("updating");
  });
});

describe("BlockedOverlay", () => {
  it("says what is being built, as a status", () => {
    const host = render(<BlockedOverlay message="Re-rooting vibrio UPGMA: computing…" />);
    const veil = host.querySelector(".panels-blocked");
    expect(veil?.getAttribute("role")).toBe("status");
    expect(veil?.textContent).toContain("Re-rooting vibrio UPGMA: computing…");
  });

  it("is not there without a message", () => {
    expect(render(<BlockedOverlay />).innerHTML).toBe("");
  });
});
