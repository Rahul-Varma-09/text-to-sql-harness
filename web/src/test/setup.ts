import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterAll, afterEach, beforeAll } from "vitest";

import { server } from "./server";

// jsdom has no canvas: say so the way a browser without one would (no 2D context), instead
// of jsdom's "not implemented" error. Charts then draw nothing and their tables carry the data.
HTMLCanvasElement.prototype.getContext = (() => null) as typeof HTMLCanvasElement.prototype.getContext;

beforeAll(() => server.listen({ onUnhandledFrame: "error" }));
afterEach(() => {
  server.resetHandlers();
  cleanup();
  localStorage.clear(); // forget what the pages remembered (the last conversation)
});
afterAll(() => server.close());
