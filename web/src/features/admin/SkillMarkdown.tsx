/**
 * A SKILL.md, rendered: the front matter as key/values (in full), then the Markdown skills use (headings,
 * paragraphs, bullet and numbered lists with nesting, fenced code, tables; **bold**, *italic*
 * and `code` inline). Built as React elements, never as HTML, so a skill's text can't inject
 * markup.
 */
import type { ReactNode } from "react";

import { inline } from "../chat/Markdown";

type ListItem = { text: string; children: List | null };
type List = { ordered: boolean; start: number; items: ListItem[] };
type Block =
  | { kind: "heading"; level: number; text: string }
  | { kind: "paragraph"; text: string }
  | { kind: "code"; lang: string; text: string }
  | { kind: "table"; head: string[]; rows: string[][] }
  | { kind: "list"; list: List };

const FENCE = /^\s*```(.*)$/;
const HEADING = /^(#{1,6})\s+(.*)$/;
const ITEM = /^(\s*)([-*•]|\d+[.)])\s+(.*)$/;

/** ``---`` front matter at the top: its ``key: value`` lines (nested keys flattened), and the body. */
export function splitFrontMatter(source: string): { meta: [string, string][]; body: string } {
  const match = /^---\r?\n([\s\S]*?)\r?\n---\r?\n?/.exec(source);
  if (!match) return { meta: [], body: source };
  const meta: [string, string][] = [];
  for (const line of (match[1] ?? "").split(/\r?\n/)) {
    const kv = /^\s*([\w.-]+):\s*(.*)$/.exec(line);
    const value = kv?.[2]?.trim().replace(/^["'](.*)["']$/, "$1");
    if (kv?.[1] && value) meta.push([kv[1], value]);
  }
  return { meta, body: source.slice(match[0].length) };
}

function cells(line: string): string[] {
  return line
    .trim()
    .replace(/^\||\|$/g, "")
    .split("|")
    .map((c) => c.trim());
}

function parseList(lines: string[], start: number): { list: List; next: number } {
  const first = ITEM.exec(lines[start] ?? "");
  const indent = first?.[1]?.length ?? 0;
  const marker = first?.[2] ?? "-";
  const list: List = { ordered: /\d/.test(marker), start: Number.parseInt(marker, 10) || 1, items: [] };
  let i = start;
  while (i < lines.length) {
    const line = lines[i] ?? "";
    if (!line.trim()) {
      // a blank line ends the list unless the next line carries on inside it
      const after = lines[i + 1] ?? "";
      const nextItem = ITEM.exec(after);
      const carriesOn = (nextItem && (nextItem[1]?.length ?? 0) >= indent) || /^\s+\S/.test(after);
      if (!carriesOn) break;
      i += 1;
      continue;
    }
    const item = ITEM.exec(line);
    const depth = item ? (item[1]?.length ?? 0) : line.length - line.trimStart().length;
    if (item && depth === indent) {
      list.items.push({ text: item[3] ?? "", children: null });
      i += 1;
    } else if (item && depth > indent && list.items.length) {
      const nested = parseList(lines, i);
      const last = list.items.at(-1);
      if (last) last.children = nested.list;
      i = nested.next;
    } else if (!item && depth > indent && list.items.length) {
      const last = list.items.at(-1);
      if (last) last.text += ` ${line.trim()}`; // a wrapped line of the item
      i += 1;
    } else {
      break;
    }
  }
  return { list, next: i };
}

export function parseBlocks(body: string): Block[] {
  const lines = body.split(/\r?\n/);
  const out: Block[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i] ?? "";
    const fence = FENCE.exec(line);
    if (fence) {
      const code: string[] = [];
      i += 1;
      while (i < lines.length && !FENCE.test(lines[i] ?? "")) code.push(lines[i++] ?? "");
      out.push({ kind: "code", lang: (fence[1] ?? "").trim(), text: code.join("\n") });
      i += 1;
      continue;
    }
    if (!line.trim()) {
      i += 1;
      continue;
    }
    const heading = HEADING.exec(line);
    if (heading) {
      out.push({ kind: "heading", level: heading[1]?.length ?? 1, text: heading[2] ?? "" });
      i += 1;
      continue;
    }
    if (line.trimStart().startsWith("|")) {
      const rows: string[][] = [];
      while (i < lines.length && (lines[i] ?? "").trimStart().startsWith("|")) rows.push(cells(lines[i++] ?? ""));
      const separator = rows[1]?.every((c) => /^:?-{2,}:?$/.test(c));
      out.push({ kind: "table", head: rows[0] ?? [], rows: rows.slice(separator ? 2 : 1) });
      continue;
    }
    if (ITEM.test(line)) {
      const { list, next } = parseList(lines, i);
      out.push({ kind: "list", list });
      i = next;
      continue;
    }
    const text: string[] = [];
    while (i < lines.length) {
      const l = lines[i] ?? "";
      if (!l.trim() || HEADING.test(l) || FENCE.test(l) || ITEM.test(l) || l.trimStart().startsWith("|")) break;
      text.push(l.trim());
      i += 1;
    }
    out.push({ kind: "paragraph", text: text.join(" ") });
  }
  return out;
}

const HEADING_CLASS: Record<number, string> = {
  1: "text-lg font-semibold",
  2: "text-base font-semibold",
  3: "text-sm font-semibold",
};

function ListView({ list }: { list: List }): ReactNode {
  const items = list.items.map((item, index) => (
    <li key={index}>
      {inline(item.text)}
      {item.children && <ListView list={item.children} />}
    </li>
  ));
  return list.ordered ? (
    <ol start={list.start} className="mt-1 list-decimal space-y-1 pl-5">
      {items}
    </ol>
  ) : (
    <ul className="mt-1 list-disc space-y-1 pl-5">{items}</ul>
  );
}

function BlockView({ block }: { block: Block }): ReactNode {
  switch (block.kind) {
    case "heading": {
      const Tag = `h${Math.min(block.level + 2, 6)}` as "h3" | "h4" | "h5" | "h6";
      return <Tag className={`${HEADING_CLASS[block.level] ?? "text-sm font-semibold"} mt-2 text-fg`}>{inline(block.text)}</Tag>;
    }
    case "paragraph":
      return <p>{inline(block.text)}</p>;
    case "code":
      return (
        <pre className="overflow-x-auto rounded bg-surface-muted p-3 font-mono text-xs text-fg" data-lang={block.lang || undefined}>
          <code>{block.text}</code>
        </pre>
      );
    case "table":
      return (
        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-xs">
            <thead>
              <tr>
                {block.head.map((c, i) => (
                  <th key={i} className="border border-border bg-surface-muted px-2 py-1 text-left font-semibold">
                    {inline(c)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {block.rows.map((row, r) => (
                <tr key={r}>
                  {row.map((c, i) => (
                    <td key={i} className="border border-border px-2 py-1 align-top">
                      {inline(c)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    case "list":
      return <ListView list={block.list} />;
  }
}

export function SkillMarkdown({ source, label }: { source: string; label: string }) {
  const { meta, body } = splitFrontMatter(source);
  return (
    <article aria-label={label} className="max-h-[32rem] space-y-3 overflow-auto rounded border border-border p-4 text-sm leading-relaxed text-fg">
      {meta.length > 0 && (
        <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1.5 rounded bg-surface-muted p-3">
          {meta.map(([key, value]) => (
            <div key={key} className="contents">
              <dt className="text-xs font-medium text-muted">{key}</dt>
              <dd className="min-w-0 break-words text-fg">{value}</dd>
            </div>
          ))}
        </dl>
      )}
      {parseBlocks(body).map((block, index) => (
        <BlockView key={index} block={block} />
      ))}
    </article>
  );
}
