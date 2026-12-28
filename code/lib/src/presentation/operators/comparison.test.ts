// @vitest-environment jsdom
import { describe, expect, it, vi } from "vitest";
import { ComparisonOperator, placeInside } from "./comparison";
import { SequentialColorScale } from "../color/color_scale";
import { keyByName } from "../data/comparison";
import { makeHarness, namedTree } from "./harness";

describe("ComparisonOperator — lifecycle & state", () => {
  it("defaults to gradient mode and enabled", () => {
    // Note the operator defaults to enabled; the *config* layer decides whether
    // a panel starts showing differences (ComparisonConfig.enabled, default off).
    const cmp = new ComparisonOperator();
    expect(cmp.getMode()).toBe("gradient");
    expect(cmp.isEnabled()).toBe(true);
  });

  it("honours the enabled and mode options", () => {
    const cmp = new ComparisonOperator({ enabled: true, mode: "membership" });
    expect(cmp.isEnabled()).toBe(true);
    expect(cmp.getMode()).toBe("membership");
  });

  it("switches mode at runtime", () => {
    const cmp = new ComparisonOperator();
    cmp.setMode("membership");
    expect(cmp.getMode()).toBe("membership");
  });

  it("attaches and detaches without throwing", () => {
    const h = makeHarness(namedTree());
    const cmp = new ComparisonOperator({ enabled: true });
    cmp.attach(h.viewer);
    h.render();
    expect(() => cmp.detach()).not.toThrow();
  });
});

describe("ComparisonOperator — gradient mode", () => {
  const values = () => new Map([["a", 0], ["c", 1]]);

  it("colors a branch by its child node's value", () => {
    const h = makeHarness(namedTree());
    new ComparisonOperator({
      enabled: true,
      values: values(),
      keyOf: keyByName,
      scale: new SequentialColorScale({ stops: ["#000000", "#ffffff"] }),
    }).attach(h.viewer);
    h.render();

    // Values 0 and 1 sit at opposite ends of the ramp, so the branches differ.
    const low = h.edgeStyleOf("named_a");
    const high = h.edgeStyleOf("named_c");
    expect(low).toBeTruthy();
    expect(high).toBeTruthy();
    expect(low!.color).not.toBe(high!.color);
  });

  it("leaves a branch untouched when the backend has no value for it", () => {
    // Absent data must look absent, never a fabricated mid-scale color.
    const h = makeHarness(namedTree());
    const before = h.edgeStyleOf("named_d")!.color;

    new ComparisonOperator({
      enabled: true,
      values: values(), // no entry for 'd'
      keyOf: keyByName,
    }).attach(h.viewer);
    h.render();

    expect(h.edgeStyleOf("named_d")!.color).toBe(before);
  });

  it("does not color branches while disabled", () => {
    const h = makeHarness(namedTree());
    // Use 'c' (value 1 -> white); 'a' is value 0, which maps to #000000 and is
    // indistinguishable from the default branch color.
    const before = h.edgeStyleOf("named_c")!.color;

    const cmp = new ComparisonOperator({
      enabled: false,
      values: values(),
      keyOf: keyByName,
      scale: new SequentialColorScale({ stops: ["#000000", "#ffffff"] }),
    });
    cmp.attach(h.viewer);
    h.render();
    expect(h.edgeStyleOf("named_c")!.color).toBe(before);

    cmp.setEnabled(true);
    expect(h.edgeStyleOf("named_c")!.color).not.toBe(before);
  });

  it("leaves node markers alone by default (colorNodes off)", () => {
    // A gradient value describes a branch; coloring the node too double-encodes
    // it and would fight CladeShapePresenter's transparent marker.
    const h = makeHarness(namedTree());
    const before = h.styleOf("named_a").color;

    new ComparisonOperator({
      enabled: true,
      values: values(),
      keyOf: keyByName,
    }).attach(h.viewer);
    h.render();

    expect(h.styleOf("named_a").color).toBe(before);
  });

  it("colors internal markers but keeps leaves neutral when colorNodes is on", () => {
    const h = makeHarness(namedTree());
    new ComparisonOperator({
      enabled: true,
      colorNodes: true,
      leafColor: "#123456",
      values: new Map([["b", 1]]),
      keyOf: keyByName,
      scale: new SequentialColorScale({ stops: ["#000000", "#ffffff"] }),
    }).attach(h.viewer);
    h.render();

    expect(h.styleOf("named_a").color).toBe("#123456"); // leaf: neutral
    expect(h.styleOf("named_b").color).toBe("#ffffff"); // internal: valued
  });

  it("accepts values supplied after construction", () => {
    const h = makeHarness(namedTree());
    const cmp = new ComparisonOperator({
      enabled: true,
      keyOf: keyByName,
      scale: new SequentialColorScale({ stops: ["#000000", "#ffffff"] }),
    });
    cmp.attach(h.viewer);
    h.render();
    const before = h.edgeStyleOf("named_a")!.color;

    cmp.setValues(new Map([["a", 1]]));
    expect(h.edgeStyleOf("named_a")!.color).not.toBe(before);
  });
});

describe("ComparisonOperator — membership mode", () => {
  it("marks leaves the backend does NOT list as differing", () => {
    // The mode encodes agreement: shared leaves get equalColor + a marker.
    const h = makeHarness(namedTree());
    new ComparisonOperator({
      enabled: true,
      mode: "membership",
      keyOf: keyByName,
      differing: ["a"], // 'a' differs; 'c' and 'd' are shared
      equalColor: "#00ff00",
    }).attach(h.viewer);
    h.render();

    expect(h.styleOf("named_c").color).toBe("#00ff00");
    expect(h.styleOf("named_a").color).not.toBe("#00ff00");
  });

  it("leaves internal nodes untouched (the mode describes tips)", () => {
    const h = makeHarness(namedTree());
    const before = h.styleOf("named_b").color;

    new ComparisonOperator({
      enabled: true,
      mode: "membership",
      keyOf: keyByName,
      differing: [],
      equalColor: "#00ff00",
    }).attach(h.viewer);
    h.render();

    expect(h.styleOf("named_b").color).toBe(before);
  });

  it("accepts a predicate as well as a set", () => {
    const h = makeHarness(namedTree());
    new ComparisonOperator({
      enabled: true,
      mode: "membership",
      keyOf: keyByName,
      isDifferent: (key) => key === "c",
      equalColor: "#00ff00",
    }).attach(h.viewer);
    h.render();

    expect(h.styleOf("named_c").color).not.toBe("#00ff00"); // differs
    expect(h.styleOf("named_a").color).toBe("#00ff00"); // shared
  });

  it("updates when the differing set is replaced", () => {
    const h = makeHarness(namedTree());
    const cmp = new ComparisonOperator({
      enabled: true,
      mode: "membership",
      keyOf: keyByName,
      differing: [],
      equalColor: "#00ff00",
    });
    cmp.attach(h.viewer);
    h.render();
    expect(h.styleOf("named_a").color).toBe("#00ff00");

    cmp.setDiffering(["a"]);
    expect(h.styleOf("named_a").color).not.toBe("#00ff00");
  });

  it("does not color branches in membership mode", () => {
    const h = makeHarness(namedTree());
    const before = h.edgeStyleOf("named_a")!.color;

    new ComparisonOperator({
      enabled: true,
      mode: "membership",
      keyOf: keyByName,
      values: new Map([["a", 1]]),
      differing: [],
    }).attach(h.viewer);
    h.render();

    expect(h.edgeStyleOf("named_a")!.color).toBe(before);
  });
});

describe("ComparisonOperator — legend placement", () => {
  const legendOf = (container: HTMLElement) =>
    [...container.querySelectorAll("div")].find((el) => /Identical/.test(el.textContent ?? "")) as HTMLDivElement;

  it("sits on the outer side: left normally, right in a mirrored panel", () => {
    const plain = makeHarness(namedTree());
    new ComparisonOperator({ enabled: true, legendLabels: ["Identical", "Diverged"] }).attach(plain.viewer);
    plain.render();
    expect(legendOf(plain.viewer.getContainer()).style.left).toBe("10px");

    const mirrored = makeHarness(namedTree());
    vi.spyOn(mirrored.viewer, "isReflected").mockReturnValue(true);
    new ComparisonOperator({ enabled: true, legendLabels: ["Identical", "Diverged"] }).attach(mirrored.viewer);
    mirrored.render();
    const legend = legendOf(mirrored.viewer.getContainer());
    expect(legend.style.right).toBe("10px");
    expect(legend.style.left).toBe("auto");
  });
});

describe("ComparisonOperator — legend labels", () => {
  const text = (h: ReturnType<typeof makeHarness>) => h.viewer.getContainer().textContent ?? "";

  it("takes new end labels, and goes back to its own when given none", () => {
    const h = makeHarness(namedTree());
    const cmp = new ComparisonOperator({ enabled: true, legendLabels: ["Identical", "Diverged"] });
    cmp.attach(h.viewer);
    h.render();
    cmp.setLegendLabels(["Same score", "Far apart"]);
    expect(text(h)).toContain("Same score");
    expect(text(h)).not.toContain("Identical");
    cmp.setLegendLabels(undefined);
    expect(text(h)).toContain("Identical");
    expect(text(h)).toContain("Diverged");
  });

  it("writes a label as text, never as markup", () => {
    const h = makeHarness(namedTree());
    const cmp = new ComparisonOperator({ enabled: true });
    cmp.attach(h.viewer);
    h.render();
    cmp.setLegendLabels(["<b>low</b>", "high"]);
    expect(h.viewer.getContainer().querySelector("b")).toBeNull();
    expect(text(h)).toContain("<b>low</b>");
  });
});

describe("ComparisonOperator — the key to added branches", () => {
  const text = (h: ReturnType<typeof makeHarness>) => h.viewer.getContainer().textContent ?? "";

  it("is there only when asked for, and in every mode", () => {
    const h = makeHarness(namedTree());
    const cmp = new ComparisonOperator({ enabled: true });
    cmp.attach(h.viewer);
    h.render();
    expect(text(h)).not.toContain("Added");
    cmp.setAddedLabel("Added to make the tree binary");
    expect(text(h)).toContain("Added to make the tree binary");
    cmp.setMode("categories");
    expect(text(h)).toContain("Added to make the tree binary");
    cmp.setAddedLabel(undefined);
    expect(text(h)).not.toContain("Added");
  });
});

describe("ComparisonOperator — categories mode", () => {
  const KEPT = { color: "#0000ff", label: "Kept" };
  const MOVED = { color: "#ffff00", label: "Moved" };
  const byName = (node: { name: string }) =>
    node.name === "a" ? MOVED : node.name === "c" || node.name === "d" ? KEPT : undefined;

  it("paints each leaf the colour of its category", () => {
    const h = makeHarness(namedTree());
    new ComparisonOperator({ enabled: true, mode: "categories", categoryOf: byName }).attach(h.viewer);
    h.render();

    expect(h.styleOf("named_a").color).toBe(MOVED.color);
    expect(h.styleOf("named_c").color).toBe(KEPT.color);
  });

  it("leaves internal nodes and branches as the tree drew them", () => {
    const h = makeHarness(namedTree());
    const node = h.styleOf("named_b").color;
    const edge = h.edgeStyleOf("named_a")!.color;

    new ComparisonOperator({
      enabled: true,
      mode: "categories",
      categoryOf: () => MOVED,
      values: new Map([["a", 1]]),
    }).attach(h.viewer);
    h.render();

    expect(h.styleOf("named_b").color).toBe(node);
    expect(h.edgeStyleOf("named_a")!.color).toBe(edge);
  });

  it("leaves a leaf with no category unpainted rather than inventing one", () => {
    const h = makeHarness(namedTree());
    const before = h.styleOf("named_a").color;
    new ComparisonOperator({ enabled: true, mode: "categories", categoryOf: () => undefined }).attach(h.viewer);
    h.render();
    expect(h.styleOf("named_a").color).toBe(before);
  });

  it("keys its colours in the legend, under a heading, and only its own", () => {
    const h = makeHarness(namedTree());
    const cmp = new ComparisonOperator({
      enabled: true,
      mode: "categories",
      categoryOf: byName,
      categoryLegend: [KEPT, MOVED],
      categoryTitle: "Moved leaves (MAST)",
      legendLabels: ["Identical", "Diverged"],
    });
    cmp.attach(h.viewer);
    h.render();

    const legend = h.viewer.getContainer().textContent ?? "";
    expect(legend).toContain("Moved leaves (MAST)");
    expect(legend).toContain("Kept");
    expect(legend).toContain("Moved");
    expect(legend).not.toContain("Diverged");
  });

  it("switches presentation in place, without rebuilding", () => {
    const h = makeHarness(namedTree());
    const cmp = new ComparisonOperator({ enabled: true, mode: "gradient", legendLabels: ["Identical", "Diverged"] });
    cmp.attach(h.viewer);
    h.render();

    cmp.setCategories(byName, [KEPT, MOVED], "Moved leaves");
    cmp.setMode("categories");
    expect(h.styleOf("named_a").color).toBe(MOVED.color);
    expect(h.viewer.getContainer().textContent).not.toContain("Diverged");

    cmp.setMode("gradient");
    expect(h.styleOf("named_a").color).not.toBe(MOVED.color);
    expect(h.viewer.getContainer().textContent).toContain("Diverged");
  });
});

describe("ComparisonOperator — linking", () => {
  it("links two operators without throwing", () => {
    const left = makeHarness(namedTree());
    const right = makeHarness(namedTree());
    const a = new ComparisonOperator({ enabled: true });
    const b = new ComparisonOperator({ enabled: true });
    a.attach(left.viewer);
    b.attach(right.viewer);

    expect(() => {
      a.link(b);
      b.link(a);
    }).not.toThrow();
  });

  it("highlightByKey targets the matching node in the peer", () => {
    const left = makeHarness(namedTree());
    const right = makeHarness(namedTree());
    const a = new ComparisonOperator({ enabled: true, keyOf: keyByName });
    const b = new ComparisonOperator({ enabled: true, keyOf: keyByName });
    a.attach(left.viewer);
    b.attach(right.viewer);
    left.render();
    right.render();
    a.link(b);

    expect(() => a.highlightByKey("c")).not.toThrow();
  });
});

describe("moving the gradient between branches and markers", () => {
  it("stops colouring branches when edges are switched off, without losing the values", () => {
    const h = makeHarness(namedTree());
    const cmp = new ComparisonOperator({
      enabled: true,
      values: new Map([["a", 0], ["c", 1]]),
      keyOf: keyByName,
      scale: new SequentialColorScale({ stops: ["#000000", "#ffffff"] }),
    });
    cmp.attach(h.viewer);
    h.render();
    const colored = h.edgeStyleOf("named_c")!.color;

    cmp.setColorTargets({ edges: false });
    expect(h.edgeStyleOf("named_c")!.color).not.toBe(colored);

    // The operator was not disabled, only redirected: switching back restores
    // the same colour rather than needing the values to be fed again.
    cmp.setColorTargets({ edges: true });
    expect(h.edgeStyleOf("named_c")!.color).toBe(colored);
  });

  it("reports what it is currently colouring, and leaves the other target alone", () => {
    const cmp = new ComparisonOperator({ enabled: true });
    expect(cmp.getColorTargets()).toEqual({ edges: true, nodes: false });

    cmp.setColorTargets({ nodes: true });
    expect(cmp.getColorTargets()).toEqual({ edges: true, nodes: true });
  });
});

describe("pointing at a node the view is already arranged around", () => {
  it("blinks in the colour asked for, not a fixed red", () => {
    // Red means "not in the other tree" in the app that drives this, so a
    // momentary signal sharing that hue would read as a permanent claim.
    const h = makeHarness(namedTree());
    const cmp = new ComparisonOperator({
      enabled: true,
      keyOf: keyByName,
      highlightColor: "#d400ff",
    });
    cmp.attach(h.viewer);
    h.render();

    cmp.highlightByKey("a", { center: false });
    expect(h.styleOf("named_a").color).toBe("#d400ff");
  });

  it("marks a node the key cannot name, by its graph id", () => {
    // The case this exists for: a collapsed clade. A wedge has no identifier of
    // its own — it is a group, not a thing — so keying by name matches every
    // unnamed internal node at once, and the app that drives this needs to
    // point at the wedge holding a leaf the slice could not draw.
    const h = makeHarness(namedTree());
    const cmp = new ComparisonOperator({
      enabled: true,
      keyOf: keyByName,
      highlightColor: "#d400ff",
    });
    cmp.attach(h.viewer);
    h.render();

    expect(cmp.highlightByNode("named_a", { center: false })).toBe(true);
    expect(h.styleOf("named_a").color).toBe("#d400ff");
    // Not a key-keyed mark, so nothing should claim it is one.
    expect(cmp.getHighlightedKey()).toBeNull();
  });

  it("says so rather than marking nothing when the node is not on screen", () => {
    const h = makeHarness(namedTree());
    const cmp = new ComparisonOperator({ enabled: true, keyOf: keyByName });
    cmp.attach(h.viewer);
    h.render();

    expect(cmp.highlightByNode("not_in_this_view")).toBe(false);
  });

  it("holds one mark at a time across both ways of placing it", () => {
    // Two marks painted at once would be two answers to "where is it".
    const h = makeHarness(namedTree());
    const cmp = new ComparisonOperator({
      enabled: true,
      keyOf: keyByName,
      highlightColor: "#d400ff",
    });
    cmp.attach(h.viewer);
    h.render();

    cmp.highlightByKey("a", { center: false });
    cmp.highlightByNode("named_c", { center: false });
    expect(h.styleOf("named_c").color).toBe("#d400ff");
    expect(h.styleOf("named_a").color).not.toBe("#d400ff");

    cmp.highlightByKey("a", { center: false });
    expect(h.styleOf("named_a").color).toBe("#d400ff");
    expect(h.styleOf("named_c").color).not.toBe("#d400ff");

    cmp.clearHighlight();
    expect(h.styleOf("named_a").color).not.toBe("#d400ff");
    expect(h.styleOf("named_c").color).not.toBe("#d400ff");
  });

  it("says which node is lit, however the mark was placed", () => {
    const h = makeHarness(namedTree());
    const cmp = new ComparisonOperator({ enabled: true, keyOf: keyByName });
    cmp.attach(h.viewer);
    h.render();

    expect(cmp.getHighlightedNode()).toBeNull();
    cmp.highlightByNode("named_c", { center: false });
    expect(cmp.getHighlightedNode()).toBe("named_c");
    // Placed by key, it is still a node on screen, and that is what is asked.
    cmp.highlightByKey("a", { center: false });
    expect(cmp.getHighlightedNode()).toBe("named_a");
    cmp.clearHighlight();
    expect(cmp.getHighlightedNode()).toBeNull();
  });

  it("can blink without moving the camera", () => {
    const h = makeHarness(namedTree());
    const cmp = new ComparisonOperator({ enabled: true, keyOf: keyByName });
    cmp.attach(h.viewer);
    h.render();
    const camera = h.viewer.getRenderer()!.getCamera();
    const before = { x: camera.x, y: camera.y, ratio: camera.ratio };

    cmp.highlightByKey("a", { center: false });

    // Centering zooms to 0.7, which on a freshly fitted subtree crops the
    // structure the node was worth pointing at within.
    expect({ x: camera.x, y: camera.y, ratio: camera.ratio }).toEqual(before);
  });
});

describe("how long a located node stays marked", () => {
  it("flashes the requested number of times, then stops marking it", () => {
    vi.useFakeTimers();
    try {
      const h = makeHarness(namedTree());
      const cmp = new ComparisonOperator({
        enabled: true,
        keyOf: keyByName,
        flashes: 5,
        flashInterval: 100,
      });
      cmp.attach(h.viewer);
      h.render();

      const lit = () => h.styleOf("named_a").color === "#ff0000";
      cmp.highlightByKey("a", { center: false });

      // On immediately, then dark and lit again on each pair of ticks.
      const seen: boolean[] = [lit()];
      for (let tick = 1; tick < 10; tick += 1) {
        vi.advanceTimersByTime(100);
        seen.push(lit());
      }
      expect(seen).toEqual([true, false, true, false, true, false, true, false, true, false]);
      // Five on-phases: the change is what draws the eye, so they are counted.
      expect(seen.filter(Boolean)).toHaveLength(5);

      // And it is over — a permanent mark would claim the node is special for
      // as long as the panel is open, when the view merely came here once.
      vi.advanceTimersByTime(1000);
      expect(lit()).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it("moves a mark without flashing it again when asked not to", () => {
    vi.useFakeTimers();
    try {
      const h = makeHarness(namedTree());
      const cmp = new ComparisonOperator({
        enabled: true,
        keyOf: keyByName,
        flashes: 5,
        flashInterval: 100,
        persistHighlight: true,
      });
      cmp.attach(h.viewer);
      h.render();

      cmp.highlightByNode("named_c", { center: false, flash: false });
      // Lit at once and on every tick: there is no off-phase to see.
      for (let tick = 0; tick < 12; tick += 1) {
        expect(h.styleOf("named_c").color).toBe("#ff0000");
        vi.advanceTimersByTime(100);
      }
      // A blink still running from an earlier placement is stopped, not left
      // to toggle the new node.
      cmp.highlightByNode("named_a", { center: false });
      vi.advanceTimersByTime(100);
      cmp.highlightByNode("named_c", { center: false, flash: false });
      for (let tick = 0; tick < 12; tick += 1) {
        expect(h.styleOf("named_c").color).toBe("#ff0000");
        vi.advanceTimersByTime(100);
      }
    } finally {
      vi.useRealTimers();
    }
  });

  it("stays lit after flashing when the mark is meant to persist, until cleared", () => {
    vi.useFakeTimers();
    try {
      const h = makeHarness(namedTree());
      const cmp = new ComparisonOperator({
        enabled: true,
        keyOf: keyByName,
        flashes: 5,
        flashInterval: 100,
        persistHighlight: true,
      });
      cmp.attach(h.viewer);
      h.render();
      const lit = () => h.styleOf("named_a").color === "#ff0000";

      cmp.highlightByKey("a", { center: false });
      vi.advanceTimersByTime(5000);
      // The case the persistent mark exists for: long after the flashing.
      expect(lit()).toBe(true);
      expect(cmp.getHighlightedKey()).toBe("a");

      cmp.clearHighlight();
      expect(lit()).toBe(false);
      expect(cmp.getHighlightedKey()).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it("moves the mark rather than adding a second one", () => {
    vi.useFakeTimers();
    try {
      const h = makeHarness(namedTree());
      const cmp = new ComparisonOperator({ enabled: true, keyOf: keyByName, persistHighlight: true });
      cmp.attach(h.viewer);
      h.render();

      cmp.highlightByKey("a", { center: false });
      cmp.highlightByKey("b", { center: false });
      vi.advanceTimersByTime(5000);
      expect(h.styleOf("named_b").color).toBe("#ff0000");
      expect(h.styleOf("named_a").color).not.toBe("#ff0000");
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps the mark on the same node across a re-layout", () => {
    // Held by graph id, a re-render re-minted the ids under it.
    vi.useFakeTimers();
    try {
      const h = makeHarness(namedTree());
      const cmp = new ComparisonOperator({ enabled: true, keyOf: keyByName, persistHighlight: true });
      cmp.attach(h.viewer);
      h.render();
      cmp.highlightByKey("a", { center: false });
      vi.advanceTimersByTime(5000);

      h.render();
      expect(h.styleOf("named_a").color).toBe("#ff0000");
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps a persistent mark when the colouring is switched off", () => {
    vi.useFakeTimers();
    try {
      const h = makeHarness(namedTree());
      const cmp = new ComparisonOperator({ enabled: true, keyOf: keyByName, persistHighlight: true });
      cmp.attach(h.viewer);
      h.render();
      cmp.highlightByKey("a", { center: false });
      vi.advanceTimersByTime(5000);

      cmp.setEnabled(false);
      expect(h.styleOf("named_a").color).toBe("#ff0000");
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("branches the backend gave no value for", () => {
  // Cross-species pairs share few leaves, so most of a panel can be in this
  // state. They are not on the scale at all — no counterpart means no score,
  // which is not a score of zero — so they get a colour and a row of their own.
  const partial = () => new Map([["a", 0]]);

  it("draws them at the same width as a branch that has a value", () => {
    // Two different answers, not two degrees of confidence: a thinner line
    // would read as a weaker version of the same statement.
    const h = makeHarness(namedTree());
    new ComparisonOperator({
      enabled: true,
      values: partial(),
      keyOf: keyByName,
      absentColor: "#e03131",
      edgeWidth: 3,
    }).attach(h.viewer);
    h.render();

    expect(h.edgeStyleOf("named_c")!.size).toBe(h.edgeStyleOf("named_a")!.size);
  });

  it("paints them in the colour given, not from the ramp", () => {
    const h = makeHarness(namedTree());
    new ComparisonOperator({
      enabled: true,
      values: partial(),
      keyOf: keyByName,
      scale: new SequentialColorScale({ stops: ["#000000", "#ffffff"] }),
      absentColor: "#e03131",
    }).attach(h.viewer);
    h.render();

    expect(h.edgeStyleOf("named_c")!.color).toBe("#e03131");
    expect(h.edgeStyleOf("named_a")!.color).not.toBe("#e03131");
  });

  it("leaves them alone when no colour was chosen", () => {
    const h = makeHarness(namedTree());
    const before = h.edgeStyleOf("named_c")!.color;
    new ComparisonOperator({ enabled: true, values: partial(), keyOf: keyByName }).attach(
      h.viewer,
    );
    h.render();

    expect(h.edgeStyleOf("named_c")!.color).toBe(before);
  });

  it("always shows the legend row, even where nothing is missing", () => {
    // A key that appears and disappears as you navigate is a key you cannot
    // learn, and the gradient beside it is not conditional either.
    const h = makeHarness(namedTree());
    const every = new Map(
      [...h.nodeMap().values()].map((n) => [n.source.name ?? "", 0.5] as const),
    );
    new ComparisonOperator({
      enabled: true,
      values: every,
      keyOf: keyByName,
      absentLabel: "Not in the other tree",
    }).attach(h.viewer);
    h.render();

    expect(h.container.textContent).toContain("Not in the other tree");
  });

  it("stays silent unless a label was asked for", () => {
    const h = makeHarness(namedTree());
    new ComparisonOperator({ enabled: true, values: partial(), keyOf: keyByName }).attach(
      h.viewer,
    );
    h.render();

    expect(h.container.textContent).not.toContain("Not in the other tree");
  });
});

describe("ComparisonOperator — branches whose value says nothing", () => {
  // A single leaf always matches itself, a clade of two holds no triple: a
  // value is there, but nothing was measured. Drawn on the ramp it reads as
  // strong agreement, so it gets a grey and a row of its own — and a node
  // with no counterpart stays absent, whatever the rule says.
  const unmeasured = (node: { name?: string }) => node.name === "a" || node.name === "c";

  it("draws them grey, at full width, and keeps an absent node absent", () => {
    const h = makeHarness(namedTree());
    const every = new Map(
      [...h.nodeMap().values()]
        .filter((n) => n.source.name !== "c")
        .map((n) => [n.source.name ?? "", 0] as const),
    );
    new ComparisonOperator({
      enabled: true,
      values: every,
      keyOf: keyByName,
      absentColor: "#e03131",
      isUnmeasured: unmeasured,
      edgeWidth: 3,
    }).attach(h.viewer);
    h.render();

    expect(h.edgeStyleOf("named_a")!.color).toBe("#adb5bd");
    expect(h.edgeStyleOf("named_a")!.size).toBe(3);
    expect(h.edgeStyleOf("named_c")!.color).toBe("#e03131");
  });

  it("names them in the legend, and can be switched off in place", () => {
    const h = makeHarness(namedTree());
    const every = new Map(
      [...h.nodeMap().values()].map((n) => [n.source.name ?? "", 0] as const),
    );
    const cmp = new ComparisonOperator({ enabled: true, values: every, keyOf: keyByName });
    cmp.attach(h.viewer);
    cmp.setUnmeasured(unmeasured, "Nothing to measure");
    h.render();
    expect(h.edgeStyleOf("named_a")!.color).toBe("#adb5bd");
    expect(h.container.textContent).toContain("Nothing to measure");

    cmp.setUnmeasured(undefined);
    h.render();
    expect(h.edgeStyleOf("named_a")!.color).not.toBe("#adb5bd");
    expect(h.container.textContent).not.toContain("Nothing to measure");
  });
});

describe("placeInside — a tooltip stays inside its panel", () => {
  // A tooltip past the right panel's edge would widen the page, and on Windows
  // the scrollbar that brings resizes everything under the cursor.
  const box = { width: 120, height: 24 };
  const panel = { width: 640, height: 600 };

  it("goes below and to the right where there is room", () => {
    expect(placeInside({ x: 100, y: 100 }, box, panel)).toEqual({ x: 108, y: 108 });
  });

  it("flips to the left near the right edge, and up near the bottom", () => {
    expect(placeInside({ x: 600, y: 590 }, box, panel)).toEqual({ x: 472, y: 558 });
  });

  it("never ends past the edge, whatever the point", () => {
    for (const x of [0, 50, 320, 520, 600, 639]) {
      for (const y of [0, 10, 300, 580, 599]) {
        const at = placeInside({ x, y }, box, panel);
        expect(at.x).toBeGreaterThanOrEqual(0);
        expect(at.y).toBeGreaterThanOrEqual(0);
        expect(at.x + box.width).toBeLessThanOrEqual(panel.width);
        expect(at.y + box.height).toBeLessThanOrEqual(panel.height);
      }
    }
  });

  it("pins a box wider than the panel to its left edge rather than off it", () => {
    expect(placeInside({ x: 50, y: 50 }, { width: 700, height: 24 }, panel).x).toBe(0);
  });
});
