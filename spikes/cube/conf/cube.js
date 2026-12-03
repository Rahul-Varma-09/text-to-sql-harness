// P2.12 Cube spike config. Everything a request may do comes from its JWT (the security
// context the harness would sign from the Principal):
//   groups  -> which access policies apply (row filters, members)
//   db_role -> which ClickHouse user runs the SQL, so the database's own grants and row
//              policies apply too, as the harness requires ("queries run under the user's role")
//   city    -> a value row filters can use
//
// Found in the spike (see REPORT.md): Cube also calls `driverFactory` just to learn the SQL
// dialect, sometimes with no security context, and a config holding only `type` silently gets
// the default user from CUBEJS_DB_* env. So the factory never falls back to that user: a call
// without a known role gets an account that cannot log in, which answers the dialect question
// and can run nothing. Requests without a known role are refused earlier, when Cube picks
// their orchestrator. Throwing in the factory instead breaks compiling the model for everyone.

const rolePassword = (role) => process.env[`SPIKE_ROLE_PASSWORD_${role}`];
const knownRole = (securityContext) => {
  const role = securityContext?.db_role;
  return role && rolePassword(role) ? role : null;
};

module.exports = {
  contextToGroups: ({ securityContext }) => securityContext?.groups ?? [],

  // one orchestrator (connections, queue, cache) per database role, so results fetched under
  // one role are never served to another; a request without a known role stops here
  contextToOrchestratorId: ({ securityContext }) => {
    const role = knownRole(securityContext);
    if (!role) throw new Error(`unknown database role '${securityContext?.db_role}'`);
    return `role_${role}`;
  },

  driverFactory: ({ securityContext }) => {
    const role = knownRole(securityContext);
    return {
      type: "clickhouse",
      host: process.env.CUBEJS_DB_HOST,
      port: process.env.CUBEJS_DB_PORT,
      username: role ?? "no_role",
      password: role ? rolePassword(role) : "no_role",
      database: process.env.CUBEJS_DB_NAME,
      readOnly: true,
    };
  },
};
