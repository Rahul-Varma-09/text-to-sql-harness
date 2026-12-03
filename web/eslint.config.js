// @ts-check
import js from "@eslint/js";
import reactHooks from "eslint-plugin-react-hooks";
import globals from "globals";
import tseslint from "typescript-eslint";

import t2s from "./eslint-rules/index.js";

export default tseslint.config(
  { ignores: ["dist", "coverage", "node_modules"] },
  js.configs.recommended,
  ...tseslint.configs.strict,
  {
    files: ["**/*.{ts,tsx}"],
    languageOptions: { globals: globals.browser },
    plugins: { "react-hooks": reactHooks, t2s },
    rules: {
      ...reactHooks.configs.recommended.rules,
      // Ground rule 2: URLs, hosts, ports, API paths and model IDs come from runtime config.
      "t2s/no-hardcoded-config": "error",
    },
  },
  {
    // The config modules, tests and tooling may name paths and hosts.
    files: [
      "src/config/**",
      "src/test/**",
      "**/*.test.{ts,tsx}",
      "eslint-rules/**",
      "vite.config.ts",
    ],
    rules: { "t2s/no-hardcoded-config": "off" },
  },
  {
    files: ["eslint.config.js", "eslint-rules/**/*.js"],
    languageOptions: { globals: globals.node },
  },
);
