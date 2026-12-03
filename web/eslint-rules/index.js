import { noHardcodedConfig } from "./no-hardcoded-config.js";

/** Local ESLint plugin for project rules. */
export default {
  meta: { name: "t2s" },
  rules: { "no-hardcoded-config": noHardcodedConfig },
};
