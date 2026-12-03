/**
 * Chart renderers, registered by id. The backend sends a chart spec, never a picture
 * (harness/query/chart.py); a renderer draws a `ChartModel` on a canvas. UI_CHART_RENDERER
 * says which one is preferred; a spec it can't draw goes to any other that can. Swapping
 * the chart library is one `register` call.
 */
import type { Formats } from "../format";
import type { ChartModel } from "./model";

/** Colours and type read from the design tokens at draw time, so charts follow the theme. */
export interface ChartTheme {
  readonly series: readonly string[];
  readonly grid: string;
  readonly text: string;
  readonly muted: string;
  readonly surface: string;
  readonly font: string;
}

export interface ChartHandle {
  destroy(): void;
}

export interface ChartRenderer {
  readonly id: string;
  supports(kind: ChartModel["kind"]): boolean;
  /** Draw on ``canvas``. Resolves to null when the canvas can't be drawn on (no 2D context). */
  mount(canvas: HTMLCanvasElement, model: ChartModel, theme: ChartTheme, formats: Formats): Promise<ChartHandle | null>;
}

export class ChartRendererRegistry {
  private readonly renderers = new Map<string, ChartRenderer>();

  register(renderer: ChartRenderer): this {
    this.renderers.set(renderer.id, renderer);
    return this;
  }

  ids(): string[] {
    return [...this.renderers.keys()];
  }

  /** The preferred renderer if it draws ``kind``, else the first registered one that does. */
  pick(preferred: string, kind: ChartModel["kind"]): ChartRenderer | null {
    const first = this.renderers.get(preferred);
    if (first?.supports(kind)) return first;
    return [...this.renderers.values()].find((r) => r.supports(kind)) ?? null;
  }
}

const SERIES_SLOTS = 6;

/** The theme as the element sees it now (light or dark, whichever applies). */
export function readChartTheme(element: Element): ChartTheme {
  const style = getComputedStyle(element);
  const token = (name: string) => style.getPropertyValue(`--t2s-${name}`).trim();
  return {
    series: Array.from({ length: SERIES_SLOTS }, (_, i) => token(`chart-${i + 1}`)),
    grid: token("chart-grid"),
    text: token("fg"),
    muted: token("muted"),
    surface: token("surface"),
    font: token("font-sans"),
  };
}
