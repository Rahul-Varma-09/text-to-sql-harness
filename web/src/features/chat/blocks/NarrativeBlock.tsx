import type { Answer } from "../types";
import { Markdown } from "../Markdown";
import type { BlockProps } from "./registry";

export interface NarrativeData {
  readonly answer: Answer;
}

/** The written answer: the headline, then its sections (findings, how it was calculated, caveats). */
export function NarrativeBlock({ data }: BlockProps<NarrativeData>) {
  const { answer } = data;
  return (
    <article className="space-y-4" aria-label="Answer">
      <p className="text-base font-semibold leading-snug text-fg">{answer.headline}</p>
      {answer.sections.map((section) => (
        <section key={section.title} className="space-y-1.5">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-subtle">{section.title}</h3>
          <Markdown>{section.body}</Markdown>
        </section>
      ))}
    </article>
  );
}
