/**
 * Answer blocks (P4.2): an answer is a list of typed blocks, each drawn by the component
 * registered for its type. New kinds (forecast, finding, agent plan, approval request) plug
 * in with one `register` call and no change to the chat page. A type nobody registered, or a
 * block whose component throws, falls back to a safe, read-only view of its data.
 */
import { Component, createContext, useContext, type ComponentType, type ErrorInfo, type ReactNode } from "react";
import { Braces } from "lucide-react";

import { ChartRendererRegistry } from "./charts/registry";

export interface AnswerBlock<T = unknown> {
  /** Unique within the turn; React key. */
  readonly id: string;
  readonly type: string;
  readonly data: T;
}

export interface BlockProps<T> {
  readonly data: T;
}

export class BlockRegistry {
  private readonly components = new Map<string, ComponentType<BlockProps<unknown>>>();

  register<T>(type: string, component: ComponentType<BlockProps<T>>): this {
    this.components.set(type, component as ComponentType<BlockProps<unknown>>);
    return this;
  }

  get(type: string): ComponentType<BlockProps<unknown>> | undefined {
    return this.components.get(type);
  }

  types(): string[] {
    return [...this.components.keys()];
  }
}

export interface Blocks {
  readonly blocks: BlockRegistry;
  readonly charts: ChartRendererRegistry;
}

const BlocksContext = createContext<Blocks | null>(null);

export function BlocksProvider({ value, children }: { value: Blocks; children: ReactNode }) {
  return <BlocksContext.Provider value={value}>{children}</BlocksContext.Provider>;
}

export function useBlocks(): Blocks {
  const blocks = useContext(BlocksContext);
  if (!blocks) throw new Error("useBlocks() needs a <BlocksProvider>");
  return blocks;
}

/** Longest JSON the fallback shows; a block's data could be a whole result. */
const MAX_JSON = 20_000;

function json(data: unknown): string {
  let text: string;
  try {
    text = JSON.stringify(data, null, 2) ?? String(data);
  } catch {
    text = String(data);
  }
  return text.length > MAX_JSON ? `${text.slice(0, MAX_JSON)}\n…` : text;
}

/** The view of a block this app can't draw: what it is, and its data as text (never HTML). */
export function FallbackBlock({ block, reason }: { block: AnswerBlock; reason: string }) {
  return (
    <section aria-label={`Unsupported block: ${block.type}`} className="rounded-md border border-dashed border-border-strong p-3 text-sm">
      <p className="flex items-center gap-2 text-muted">
        <Braces aria-hidden className="size-4" />
        {reason}
      </p>
      <details className="mt-2">
        <summary className="cursor-pointer text-xs text-subtle hover:text-muted">Show its data</summary>
        <pre className="mt-2 max-h-64 overflow-auto rounded bg-surface-muted p-2 font-mono text-xs text-fg">{json(block.data)}</pre>
      </details>
    </section>
  );
}

class BlockBoundary extends Component<{ block: AnswerBlock; children: ReactNode }, { failed: boolean }> {
  override state = { failed: false };

  static getDerivedStateFromError(): { failed: boolean } {
    return { failed: true };
  }

  override componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error(`answer block "${this.props.block.type}" failed`, error, info.componentStack);
  }

  override render() {
    if (this.state.failed) {
      return <FallbackBlock block={this.props.block} reason="This part of the answer couldn't be shown." />;
    }
    return this.props.children;
  }
}

export function AnswerBlocks({ blocks }: { blocks: readonly AnswerBlock[] }) {
  const { blocks: registry } = useBlocks();
  return (
    <>
      {blocks.map((block) => {
        const View = registry.get(block.type);
        return (
          <BlockBoundary key={block.id} block={block}>
            {View ? (
              <View data={block.data} />
            ) : (
              <FallbackBlock block={block} reason={`This version can't show “${block.type}” blocks yet.`} />
            )}
          </BlockBoundary>
        );
      })}
    </>
  );
}
