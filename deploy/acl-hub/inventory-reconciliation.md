# Account inventory reconciliation

The Hub remains the operational assignment authority. An authenticated current administrator can reconcile an approved inventory snapshot and import explicitly selected new assignments. Company inventory or an authorized desktop map can establish a proposed owner only when the operator supplies that owner explicitly. Profile mapping evidence alone cannot authorize ownership. BI telemetry is excluded.

Use the authorized desktop/export interface to inspect the complete account map, including hidden rows, and the authorized profile mapping interface to verify binding. Build a reconciliation plan of up to 2,000 rows with only the fields below. Record hidden/local-only status using the reviewed scope classification and omit tracking links, local machine settings and credentials. Do not use the desktop first-sign-in seed to extract inventory because it can omit hidden and duplicate rows. Preserve original private source evidence separately. Choose `source_at` from the source snapshot's actual freshness and use a new `plan_id` for each independently reviewed import selection.

POST `/api/inventory/reconcile` using a named administrator's user session. A synthetic example follows.

```json
{
  "plan_id": "pilot-review-01",
  "source_at": "2025-01-01T00:00:00Z",
  "rows": [
    {
      "source": "desktop_map",
      "owner": "buyer@example.test",
      "account_name": "Example-Account",
      "ad_account_id": "act_123456",
      "profile_id": "example-profile",
      "scope": "operational",
      "binding_verified": true
    }
  ]
}
```

`source` is `desktop_map`, `company_inventory` or `profile_mapping`. `owner` can be null when unknown. Set `scope` to `hidden`, `local_only`, `unknown`, or `operational` after confirming operational inventory. Set `binding_verified` to true only after reviewing the authorized profile mapping. The import requires operational scope and verified binding, and hidden or local-only rows need separate review. Optional metadata is `page_id`, `page_name`, `country`, `multilogin_instance`, and `folder_id`. Unknown fields are rejected. Meta account identifiers use the numeric identifier, accepting the optional `act_` prefix in input. A missing or malformed profile identifier is not eligible for import. Compare source aliases and profile bindings explicitly using authorized evidence; unresolved discrepancies must remain excluded from the import. Submit a corrected plan for reviewed ambiguity resolution. Multiple source rows for a single account are flagged instead of automatically combined.

The response contains row indexes, discrepancy classifications for submitted and existing Hub rows, pseudonymous references, before and projected after active-assignment counts by owner and active team, and a preview token. Team totals can overlap when one owner belongs to several teams. Rows without a team are counted separately. References are scoped to the plan and use the Hub's server-side key. The authoritative Meta identifier is the normalized numeric account ID and the authoritative persisted assignment identity is the Hub's existing `(user_email, account_name)` key; the report's account and assignment references are pseudonyms for those identities. No account names, emails, profile identifiers or metadata are echoed in the report. An `eligible` result is necessary for import; `already_assigned` rows remain unchanged. Rows missing from the submitted source are reported, not removed.

After review, POST `/api/inventory/import` with the identical plan, returned `preview` and explicit `selected` list of up to 20 eligible zero-based input row indexes. For example, `"selected": [0]` imports the first row. Preview the full source again under a new plan ID before the next selection so that previously imported rows and duplicates stay visible during reconciliation. A stale preview requires fresh reconciliation, including when an account assignment, roster or team changes. The batch inserts assignments and assignment audit records atomically with a durable plan receipt. The same actor can repeat the identical applied request and receive its previous result. A changed request using an already applied plan ID is rejected. A failed transaction may be retried with the identical preview if the inventory revision has not changed. Existing active assignments, metadata, historical removals and user preferences are never updated by this endpoint.

The migration is additive. Existing desktop first-sign-in seed, user account list, assignment management and personal settings continue to use their existing interfaces. Reconciliation does not run provider calls. Actual pilot inventory, owner confirmation and rollout are separately reviewed under ACL-3379.
