/**
 * The little Markdown an answer uses (harness/query/compose.py): paragraphs, `- ` bullet
 * lists, **bold**, *italic* and `code`. Built as React elements, never as HTML, so text from
 * the data can't inject markup.
 */
import type { ReactNode } from "react";

const INLINE = /(\*\*[^*]+\*\*|\*[^*\s][^*]*\*|`[^`]+`)/g;

export function inline(text: string): ReactNode[] {
  return text.split(INLINE).map((part, index) => {
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      return <strong key={index} className="font-semibold text-fg">{part.slice(2, -2)}</strong>;
    }
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
      return (
        <code key={index} className="rounded bg-surface-muted px-1 py-px font-mono text-xs">
          {part.slice(1, -1)}
        </code>
      );
    }
    if (part.startsWith("*") && part.endsWith("*") && part.length > 2) {
      return <em key={index}>{part.slice(1, -1)}</em>;
    }
    return part;
  });
}

type Block = { kind: "list"; items: string[] } | { kind: "paragraph"; text: string };

function blocks(source: string): Block[] {
  const out: Block[] = [];
  for (const raw of source.split("\n")) {
    const line = raw.trim();
    if (!line) continue;
    const bullet = /^[-*•]\s+(.*)$/.exec(line);
    const last = out.at(-1);
    if (bullet) {
      if (last?.kind === "list") last.items.push(bullet[1] ?? "");
      else out.push({ kind: "list", items: [bullet[1] ?? ""] });
    } else {
      out.push({ kind: "paragraph", text: line });
    }
  }
  return out;
}

export function Markdown({ children }: { children: string }) {
  return (
    <div className="space-y-2 text-sm leading-relaxed text-fg">
      {blocks(children).map((block, index) =>
        block.kind === "list" ? (
          <ul key={index} className="list-disc space-y-1 pl-5 marker:text-subtle">
            {block.items.map((item, i) => (
              <li key={i}>{inline(item)}</li>
            ))}
          </ul>
        ) : (
          <p key={index}>{inline(block.text)}</p>
        ),
      )}
    </div>
  );
}
