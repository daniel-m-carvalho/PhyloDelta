// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api } from "../api/client";
import type { ComparisonStatus, MetricSummary } from "../api/types";
import { UploadPanel, uploadStage } from "./UploadPanel";

afterEach(() => {
  document.body.innerHTML = "";
  vi.restoreAllMocks();
});

const metric = (name: string, title: string, available = true) =>
  ({ name, title, available, reason: available ? "" : "not installed" }) as unknown as MetricSummary;

async function render(metrics: MetricSummary[] | undefined) {
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => root.render(<UploadPanel onReady={() => {}} metrics={metrics} />));
  return { host, root };
}

describe("UploadPanel", () => {
  it("offers the metrics the app already has, without asking the server again", async () => {
    const asked = vi.spyOn(api, "metrics");
    const { host } = await render([metric("rf", "Robinson-Foulds"), metric("spr", "SPR", false)]);
    expect(asked).not.toHaveBeenCalled();
    const options = [...host.querySelectorAll("option")].map((o) => o.textContent ?? "");
    expect(options.some((t) => t.includes("Robinson-Foulds"))).toBe(true);
    expect(options.some((t) => t.includes("SPR"))).toBe(true);
  });

  it("fills in once the app's list arrives", async () => {
    const asked = vi.spyOn(api, "metrics");
    const { host, root } = await render(undefined);
    expect(host.textContent).not.toContain("Robinson-Foulds");
    await act(async () =>
      root.render(<UploadPanel onReady={() => {}} metrics={[metric("rf", "Robinson-Foulds")]} />),
    );
    expect([...host.querySelectorAll("option")].some((o) => o.textContent?.includes("Robinson-Foulds"))).toBe(true);
    expect(asked).not.toHaveBeenCalled();
  });
});

describe("a tree with polytomies", () => {
  it("asks first, and on agreement has the server resolve them without uploading again", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const refused = {
      id: "c1",
      status: "failed",
      error: "The left tree (mario.nwk) has 9 polytomies (the largest with 12 children). PhyloDelta compares rooted binary trees.",
      polytomies: { left: { count: 9, largest: 12, added: 31 } },
    } as unknown as ComparisonStatus;
    const ready = { id: "c1", status: "ready" } as unknown as ComparisonStatus;
    const upload = vi.spyOn(api, "upload").mockResolvedValue({ id: "c1" } as never);
    const resolve = vi.spyOn(api, "resolvePolytomies").mockResolvedValue({ id: "c1" } as never);
    vi.spyOn(api, "status").mockResolvedValueOnce(refused).mockResolvedValueOnce(ready);
    const onReady = vi.fn();

    const host = document.createElement("div");
    document.body.appendChild(host);
    await act(async () =>
      createRoot(host).render(<UploadPanel onReady={onReady} metrics={[metric("rf", "Robinson-Foulds")]} />),
    );
    const inputs = host.querySelectorAll<HTMLInputElement>('input[type="file"]');
    for (const [i, name] of ["mario.nwk", "nj.nwk"].entries()) {
      Object.defineProperty(inputs[i], "files", { value: [new File(["(A,B,C,D);"], name)] });
      await act(async () => inputs[i].dispatchEvent(new Event("change", { bubbles: true })));
    }
    const button = (text: string) =>
      [...host.querySelectorAll("button")].find((b) => b.textContent === text)!;
    await act(async () => button("Upload and compare").click());

    expect(upload).toHaveBeenCalledTimes(1);
    expect(host.textContent).toContain("has 9 polytomies");
    expect(host.textContent).toContain("Do you want to continue?");
    expect(host.textContent).not.toContain("Failed:");

    await act(async () => button("Resolve and continue").click());
    await act(async () => vi.runAllTimersAsync());
    expect(resolve).toHaveBeenCalledWith("c1");
    expect(upload).toHaveBeenCalledTimes(1);
    expect(onReady).toHaveBeenCalledWith("c1");
    vi.useRealTimers();
  });
});

describe("uploadStage", () => {
  // Said beside a spinner while the form is paused: each stage the wait goes through.
  it("names each stage of an upload in order", () => {
    const at = (status: string) => ({ status }) as unknown as ComparisonStatus;
    expect(uploadStage(null)).toBe("Uploading the trees…");
    expect(uploadStage(at("pending"))).toBe("Queued — waiting for a worker…");
    expect(uploadStage(at("running"))).toBe("Computing the comparison…");
    expect(uploadStage(at("ready"))).toBe("Opening the comparison…");
  });
});
