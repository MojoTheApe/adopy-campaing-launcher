// The hub and dashboard share the KLD rules in config/account_name_rules.json (checked by the BI parity test).
export const KLD_NAME_RULES = [["KLD_BFL_", "FacebookMKTOBFL"], ["KLD_BFM_", "FacebookMKTOBFM"]];

function kldNames(name) {
  const word = name.trim().split(/\s+/, 1)[0].toLowerCase();
  for (const prefixes of KLD_NAME_RULES) {
    const lower = prefixes.map((prefix) => prefix.toLowerCase());
    const prefix = lower.find((p) => word.startsWith(p) && word.length > p.length);
    if (prefix) return lower.map((p) => p + word.slice(prefix.length));
  }
  return null;
}

export function assignmentNameKey(name) {
  const aliases = kldNames(name);
  return aliases ? "kld:" + aliases[0] : "name:" + name.toLowerCase();
}

// The same guard is used by the insert and its audit entry inside a single D1 batch ({ sql, values }).
export function selfAddFree(name, email) {
  const aliases = kldNames(name);
  if (!aliases) {
    return { sql: "NOT EXISTS (SELECT 1 FROM account_assignments WHERE account_name = ? COLLATE NOCASE "
      + "AND user_email <> ? AND removed_at IS NULL)", values: [name, email] };
  }

  // A KLD suffix belongs to the first word. Match the whole word so J33 never claims J330.
  // Use the JavaScript whitespace set for word boundaries in SQLite as well.
  const whitespace = "char(9,10,11,12,13,32,160,5760,8192,8193,8194,8195,8196,8197,8198,8199,8200,8201,8202,8232,8233,8239,8287,12288,65279)";
  const label = "ltrim(account_name, " + whitespace + ")";
  return {
    sql: "NOT EXISTS (SELECT 1 FROM account_assignments, json_each(?) AS alias WHERE removed_at IS NULL "
      + "AND substr(" + label + ", 1, length(alias.value)) = alias.value COLLATE NOCASE "
      + "AND trim(substr(" + label + ", length(alias.value) + 1, 1), " + whitespace + ") = '')",
    values: [JSON.stringify(aliases)],
  };
}
