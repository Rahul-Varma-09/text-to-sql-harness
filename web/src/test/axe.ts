/**
 * Accessibility checks for component tests (P4.6): axe-core over a rendered element, failing
 * with each violation's rule, impact and the elements it found. jsdom has no layout, so rules
 * that need rendering (colour contrast) are off here; the browser pass covers those.
 */
import axe from "axe-core";
import { expect } from "vitest";

const OPTIONS: axe.RunOptions = {
  rules: {
    "color-contrast": { enabled: false }, // jsdom computes no colours
    region: { enabled: false }, // a component rendered alone isn't inside a landmark
  },
  resultTypes: ["violations"],
};

export function describeViolations(violations: axe.Result[]): string {
  return violations
    .map(
      (v) =>
        `${v.id} (${v.impact ?? "?"}): ${v.help}\n` +
        v.nodes.map((n) => `  ${n.target.join(" ")}\n    ${n.failureSummary?.replace(/\n/g, "\n    ") ?? ""}`).join("\n"),
    )
    .join("\n\n");
}

/** Fail the test when axe finds any violation in ``element`` (the whole document by default). */
export async function expectAccessible(element: Element = document.body): Promise<void> {
  const { violations } = await axe.run(element, OPTIONS);
  expect(violations, describeViolations(violations)).toEqual([]);
}
