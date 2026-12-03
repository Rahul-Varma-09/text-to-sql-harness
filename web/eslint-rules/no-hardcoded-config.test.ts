import { RuleTester } from "eslint";
import tseslint from "typescript-eslint";
import { describe, it } from "vitest";

import { noHardcodedConfig } from "./no-hardcoded-config.js";

RuleTester.describe = describe;
RuleTester.it = it;
RuleTester.itOnly = it.only;

const tester = new RuleTester({
  languageOptions: {
    parser: tseslint.parser,
    parserOptions: { ecmaFeatures: { jsx: true } },
  },
});

tester.run("no-hardcoded-config", noHardcodedConfig, {
  valid: [
    'import { useConfig } from "./config";',
    'export * from "../api/client";',
    'const label = "Revenue by city";',
    'const css = "flex w-full gap-2";',
    "const url = `${prefix}/${route}`;",
    'const root = "/";',
    'const all = "*";',
    'const model = "fake-llm";',
    "const n = 8080;",
  ],
  invalid: [
    { code: 'fetch("http://127.0.0.1:8080/api")', errors: [{ messageId: "hardcoded" }] },
    { code: 'const host = "localhost";', errors: [{ messageId: "hardcoded" }] },
    { code: 'const target = "redis:6379";', errors: [{ messageId: "hardcoded" }] },
    { code: 'const health = "/api/v1/health";', errors: [{ messageId: "hardcoded" }] },
    { code: 'const page = <Link to="/chat">Chat</Link>;', errors: [{ messageId: "hardcoded" }] },
    { code: "const u = `${base}/health`;", errors: [{ messageId: "hardcoded" }] },
    { code: 'const model = "claude-haiku-5-5";', errors: [{ messageId: "hardcoded" }] },
  ],
});
