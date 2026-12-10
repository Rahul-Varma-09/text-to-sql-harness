import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { parseBlocks, SkillMarkdown, splitFrontMatter } from "./SkillMarkdown";

const SKILL = `---
name: query-ir-delta
description: Turns a follow-up into a delta.
metadata:
  version: "1.2.0"
  owner: query
---

# Follow-ups

Read the **previous query** and the
follow-up, then answer with \`delta\`.

## Rules

1. Keep what doesn't change.
2. A breakdown is fine when a join reaches it:
   - through trips
   - through shipments
3. Otherwise say \`cannot_answer\`.

| Says | Means |
|---|---|
| top 5 | \`limit\` |

\`\`\`json
{"status": "ok", "delta": {"limit": 5}}
\`\`\`

<script>alert(1)</script>
`;

describe("SkillMarkdown", () => {
  it("reads the front matter's values, nested ones flattened", () => {
    const { meta, body } = splitFrontMatter(SKILL);
    expect(meta).toEqual([
      ["name", "query-ir-delta"],
      ["description", "Turns a follow-up into a delta."],
      ["version", "1.2.0"],
      ["owner", "query"],
    ]);
    expect(body.startsWith("\n# Follow-ups")).toBe(true);
    expect(splitFrontMatter("# No front matter").meta).toEqual([]);
  });

  it("parses the Markdown skills use", () => {
    const blocks = parseBlocks(splitFrontMatter(SKILL).body);
    expect(blocks.map((b) => b.kind)).toEqual(["heading", "paragraph", "heading", "list", "table", "code", "paragraph"]);
    const list = blocks[3];
    expect(list?.kind === "list" && list.list.items.map((i) => [i.text, i.children?.items.length ?? 0])).toEqual([
      ["Keep what doesn't change.", 0],
      ["A breakdown is fine when a join reaches it:", 2],
      ["Otherwise say `cannot_answer`.", 0],
    ]);
  });

  it("renders it as elements, never as HTML", () => {
    render(<SkillMarkdown source={SKILL} label="query-ir-delta@1.2.0 preview" />);
    const article = screen.getByRole("article", { name: "query-ir-delta@1.2.0 preview" });
    expect(within(article).getByRole("heading", { name: "Follow-ups" })).toBeInTheDocument();
    expect(within(article).getByText("previous query").tagName).toBe("STRONG");
    expect(within(article).getAllByRole("list")).toHaveLength(2); // the rules, and the nested one
    expect(within(article).getByRole("table")).toHaveTextContent("top 5");
    expect(article.querySelector("pre")).toHaveTextContent('{"status": "ok"');
    expect(article.querySelector("script")).toBeNull();
    expect(article).toHaveTextContent("<script>alert(1)</script>");
  });
});
