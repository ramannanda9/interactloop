import { describe, expect, it } from "vitest";
import { marker } from "./explore";

describe("marker", () => {
  it("marks the search and idea names as whole words, any case, regex characters literal", () => {
    const re = marker("MOE", ["MoE routing"])!;
    const hits = (t: string) => [...t.matchAll(re)].map((m) => m[0]);
    expect(hits("An moe layer; MoE  routing works")).toEqual(["moe", "MoE  routing"]);
    expect(hits("homoeostasis")).toEqual([]);
    const dot = marker("a.b", [])!;
    expect([..."axb a.b".matchAll(dot)].map((m) => m[0])).toEqual(["a.b"]);
    expect(marker(" ", [])).toBeNull();
  });
});
