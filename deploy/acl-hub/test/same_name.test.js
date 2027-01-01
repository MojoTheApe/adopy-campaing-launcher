// ACL-3657: the Hub already reads names that differ by spaces or letter case only as one account.
import { test } from "node:test";
import assert from "node:assert/strict";
import { accountKey } from "../src/operational_scope.js";

test("spaces and letter case do not make another account, a different name does", () => {
  assert.equal(accountKey(" Blue   Sky "), accountKey("blue sky"));
  for (const other of ["Blue Skies", "BlueSky", "Blue Sk y"]) assert.notEqual(accountKey(other), accountKey("Blue Sky"));
});
