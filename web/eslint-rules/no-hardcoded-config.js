// Ground rule 2 for the web app: URL, host, port, API-path and model-ID literals belong in
// the runtime config, never in components. Mirrors scripts/check_hardcoded.py.

/** @type {ReadonlyArray<[string, RegExp]>} */
export const PATTERNS = [
  ["URL", /\b[a-z][a-z0-9+.-]*:\/\/[^\s/]/i],
  ["host", /^(?:localhost|\d{1,3}(?:\.\d{1,3}){3})(?::\d{1,5})?$/i],
  ["host:port", /^[a-z0-9.-]*:\d{2,5}$/i],
  ["path", /^\/[a-z0-9_-]+(?:\/[a-z0-9_{}.:-]*)*$/i],
  ["model ID", /\b(?:claude|gpt|gemini|llama|mistral)-[a-z0-9.-]*\d/i],
];

/** @param {string} value */
export function classify(value) {
  for (const [kind, pattern] of PATTERNS) {
    if (pattern.test(value)) return kind;
  }
  return null;
}

/** @param {import("eslint").Rule.Node} node */
function isModuleSource(node) {
  const parent = node.parent;
  return (
    parent?.type === "ImportDeclaration" ||
    parent?.type === "ExportNamedDeclaration" ||
    parent?.type === "ExportAllDeclaration" ||
    parent?.type === "ImportExpression"
  );
}

/** @type {import("eslint").Rule.RuleModule} */
export const noHardcodedConfig = {
  meta: {
    type: "problem",
    docs: { description: "Disallow URL, host, port, API-path and model-ID literals" },
    schema: [],
    messages: {
      hardcoded:
        "{{kind}} literal {{value}}: take it from the runtime config (useConfig / api.url).",
    },
  },
  create(context) {
    /**
     * @param {import("eslint").Rule.Node} node
     * @param {string} value
     */
    function check(node, value) {
      const kind = classify(value);
      if (kind) {
        context.report({ node, messageId: "hardcoded", data: { kind, value: JSON.stringify(value) } });
      }
    }
    return {
      Literal(node) {
        if (typeof node.value === "string" && !isModuleSource(node)) check(node, node.value);
      },
      TemplateElement(node) {
        const cooked = node.value.cooked;
        if (cooked) check(node, cooked);
      },
    };
  },
};
