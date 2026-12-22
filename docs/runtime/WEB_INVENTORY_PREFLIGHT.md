# Local Web Staging inventory preflight (ACL-3446)

For dynamic Multilogin rows only. Use Python 3.11+ with the pinned dependencies.
Obtain a protected request JSON from the operator-reviewed source with string fields
`environment`, `user_email`, `account_name`, `country`, `ad_account_id`.
Use the exact full name, lowercase email, two-letter uppercase country and canonical numeric ID.
The Hub treats numeric names as suffix searches and recognizes equivalent prefixes
from `config/account_name_rules.json`. Equivalent names and duplicate account IDs
block the entire inventory, even across buyers. Numeric suffix searches are scoped
to the selected buyer. Stop if more than one row matches the buyer's
query, even when only one has the reviewed ID. A single match still needs the exact
reviewed name, country and ID. Run from a checkout with the Hub's current rules.
Never derive the expected values from the snapshot being checked.

Run `python -B scripts/web_inventory_preflight.py --base STAGING_DIRECTORY --expected REQUEST_FILE`.
The directory contains local.toml, .dev.vars and root/{gateway,shared}.
Use the same loopback origin with an explicit non-default port throughout.
The Hub drops HTTPS port 443 and HTTP port 80 from the request origin.
Keep the environment name free of surrounding whitespace. Define each pin once
in its source and keep Worker bindings in either local.toml or .dev.vars per key.
Malformed dotenv files and duplicate pins block both checks. Exit 1 means stop and reconcile.
An offline match checks files only and does not confer access.

Run again shortly before the pilot. After expiry the trusted operator must independently
recheck recipient, country, account ID, exact profile, workspace and folder against
the approved sources. Never edit the old timestamp. Obtain a newly reviewed full
inventory and validate with `--candidate SNAPSHOT_FILE`. Keep both files outside Git.
Only an authorized staging operator may replace the protected binding after review.
Preserve other grants and verify the selected environment again before the user test.
Stop on any mismatch. The live Hub still checks scope, expiry, provider proof and conflicts.
See [approved onboarding](../../deploy/acl-web/approved-onboarding.md).

For dynamic resolution, the Admin selects the intended Buyer using Assign to
in Accounts, enters the full name, reviews the match and confirms. The Buyer
then checks their own feed. A Buyer searching alone cannot resolve a dynamic
entry. Stop if the administrator cannot verify the recipient or the row.
