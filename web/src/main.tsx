import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { App } from "./app/App";
import { applyAppearance } from "./app/appearance";
import { ConfigErrorScreen } from "./app/pages";
import { loadRuntimeConfig } from "./config";
import "@fontsource-variable/inter";
import "@fontsource-variable/jetbrains-mono";
import "./styles/index.css";

applyAppearance(); // before the first paint, so the chosen theme never flashes

const container = document.getElementById("root");
if (!container) throw new Error("index.html has no #root element");
const root = createRoot(container);

loadRuntimeConfig()
  .then((config) => {
    root.render(
      <StrictMode>
        <App config={config} />
      </StrictMode>,
    );
  })
  .catch((error: unknown) => {
    root.render(<ConfigErrorScreen message={error instanceof Error ? error.message : String(error)} />);
  });
