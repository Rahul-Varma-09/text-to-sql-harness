// Cube Core configuration (P2.13). The model itself is generated from the semantic store into
// CUBE_MODEL_DIR (mounted at /cube/conf/model); this file only says who may run what, where.
//
// Every request carries a JWT signed by the harness (CUBE_API_SECRET) whose claims are the
// security context:
//   groups  -> the access policies that apply: "all_domains", or "domain_<domain>"
//   db_role -> the database user the SQL runs as, so the source's own grants and row policies
//              apply ("queries run under the user's role")
//
// Each generated cube names its harness source (`data_source: dw_ch`). A source's connection
// comes from SOURCE__<ID>__ADAPTER / __HOST / __PORT / __DATABASE in this container's
// environment, a role's password from CUBE_ROLE_PASSWORD__<role>.
//
// Learned in the P2.12 spike (spikes/cube/REPORT.md, condition C4): Cube also calls
// driverFactory only to learn a source's SQL dialect, sometimes without a security context,
// and a config holding only `type` silently gets the default CUBEJS_DB_* user. So the factory
// never falls back: without a known role it returns an account that cannot log in. Unknown
// roles are refused when Cube picks the request's orchestrator, before any SQL runs. Throwing
// inside the factory would break compiling the model for every user.

const crypto = require("crypto");
const fs = require("fs");
const path = require("path");

const MODEL_DIR = path.join(__dirname, "model");
const env = (name) => process.env[name] || undefined;
const sourceEnv = (dataSource, key) => env(`SOURCE__${String(dataSource).toUpperCase()}__${key}`);
const rolePassword = (role) => env(`CUBE_ROLE_PASSWORD__${role}`);

const knownRole = (securityContext) => {
  const role = securityContext?.db_role;
  return role && rolePassword(role) ? role : null;
};

module.exports = {
  // the generated model changes while Cube runs; recompile when its files do
  schemaVersion: () => {
    const hash = crypto.createHash("sha256");
    // the generated files only (not the generator's in-flight temporary files)
    for (const file of fs.readdirSync(MODEL_DIR).filter((f) => f.endsWith(".yml")).sort()) {
      hash.update(file).update(fs.readFileSync(path.join(MODEL_DIR, file)));
    }
    return hash.digest("hex");
  },

  contextToGroups: ({ securityContext }) => securityContext?.groups ?? [],

  // one orchestrator (connections, queue, cache) per database role, so results fetched under
  // one role are never served to another; a request without a known role stops here
  contextToOrchestratorId: ({ securityContext }) => {
    const role = knownRole(securityContext);
    if (!role) throw new Error("the request names no known database role");
    return `role_${role}`;
  },

  driverFactory: ({ securityContext, dataSource }) => {
    const type = sourceEnv(dataSource, "ADAPTER");
    if (!type) throw new Error(`no source '${dataSource}' is configured for Cube`);
    const role = knownRole(securityContext);
    const user = role ?? "no_role";
    return {
      type,
      host: sourceEnv(dataSource, "HOST"),
      port: sourceEnv(dataSource, "PORT"),
      database: sourceEnv(dataSource, "DATABASE"),
      username: user, // the ClickHouse driver's name for it
      user, // the Postgres driver's (P5.3)
      password: role ? rolePassword(role) : "no_role",
      readOnly: true,
    };
  },
};
