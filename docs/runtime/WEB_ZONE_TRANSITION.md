# ACL-3391 | Optional Web administration transfer

**Status: HOLD for owner verification.** This review covers an offline rehearsal.
No provider subscription, active route, backup or certificate has been verified.
Keep the incumbent hostname, connector, Access app and Hub trust running unchanged.
The parent administrator keeps the parent domain and registrar. A separate child
zone would put Web DNS, Access and Tunnel administration in the Hub account.

## Owner agreement before any infrastructure work

- [ ] Target owner confirms [Enterprise child zone entitlement and topology](https://developers.cloudflare.com/dns/zone-setups/subdomain-setup/).
  For a full parent use the [existing subdomain procedure](https://developers.cloudflare.com/dns/zone-setups/subdomain-setup/setup/parent-on-full/)
  with a full child. Confirm cross-account activation with the provider.
  Unknown plan, unsupported topology or missing entitlement stops delegation.
  In that case keep current administration and ask the owner to choose a separate
  full zone they already control in the target account for a first-level staging name.
  A cross-account alias to the new connector cannot substitute for this
  [same-account tunnel route](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/routing-to-tunnel/dns/).
- [ ] Parent administrator inventories the exact child boundary, descendants,
  wildcards, validation records, CAA, proxy flags, TTLs including negative caches,
  DNSSEC signing state, existing NS and DS. Agree privately on the assigned child
  nameservers, DS responsibility, change window, incident contacts and reversal.
  Target owner reproduces all required records and checks for collisions.
  Keep existing answers until an approved cutover. No registrar transfer.
- [ ] Both operators export versioned DNS, Access/IdP, origin, tunnel and trust
  settings privately. Check integrity, access to original credentials and restore
  in isolation. Record approvers, timestamps and restore result privately.
- [ ] Target owner verifies staging TLS before use. For an existing child follow
  the provider procedure above to pre-order and validate advanced coverage for
  the child and deeper hosts. Verify renewal, chain, hostname and expiry.
  [Universal coverage](https://developers.cloudflare.com/ssl/edge-certificates/universal-ssl/limitations/)
  on a full zone only covers its apex and first level.

## Independent rehearsal

The [synthetic plan](../../deploy/acl-hub/test/staging-access.json) describes two
independent routes. It contains labels only. Never deploy the fixture.

1. Use a separate staging host with dedicated service, tunnel, credentials,
   configuration, logs, isolated Web root, Gateway and child loopback ports
   (in that order), separate Hub Worker and empty staging D1. Check port and path
   ownership first. Disable live integrations. No shared cookies, signing secrets
   or state. Bind only the exact protected hostname to its Gateway. Reject all
   unmatched ingress with 404. Keep the child private.
2. Before publishing any route, compare effective [Access policies](https://developers.cloudflare.com/cloudflare-one/access-controls/policies/)
   including path precedence, session duration, MFA, groups and IdP constraints.
   Require corporate identity AND approved network in the same allow rule.
   Deny by default. Reject bypasses, broader alternate rules or direct origin access.
3. Gateway and isolated Hub each pin the staging application's exact
   [issuer, JWKS and audience](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/authorization-cookie/validating-json/).
   Match allowed email domains and exact HTTPS public origin. Never extend the
   incumbent audience list or forward test identities to production.
4. Run locally from the repository root.

       python -m pytest -q tests/test_acl3391_staging.py
       node --test deploy/acl-hub/test/session.test.js

   The Python policy truth table models the edge only. Gateway and Hub exercise
   real verification with local signers and fake key endpoints. Hub uses fake D1.
   Rechecking the incumbent after rejection tests application isolation only.

## Independent operator acceptance and rollback

- [ ] Reviewer checks all four identity/network combinations against the actual
  protected staging route after separate authorization. Only both together pass.
  Check unauthorized domain, wrong audience, expired identity, logout, session
  renewal, origin isolation and a staging restart. Record redacted pass/fail.
  Verify incumbent health throughout. Any mismatch stops promotion.
- [ ] Owner and independent reviewer agree baseline and alert thresholds for DNS
  validation, TLS, connector health, unexpected denials, latency and 5xx.
  Require an observed healthy staging window and successful rollback rehearsal.
  Any unauthorized success is an immediate stop. For stage-only failures
  withdraw only the staging route, retain protection and isolate its connector.
- [ ] Live work requires separate approval under ACL-3168 / ACL-3380, a tested
  trust transition for both routes and confirmation that parallel service is
  supported. Otherwise defer. Parent operator owns the NS and conflicting record
  changes per provider order. Validate authoritative and recursive answers,
  DNSSEC chain and both protected paths throughout cache convergence.
- [ ] On failure after delegation, coordinate parent and child operators.
  Restore the known-good protected path. If a new child DS exists, arrange
  verified removal and wait for cached DS expiry while serving signed child
  answers before reversing delegation. Restore the recorded parent records,
  proxy settings and original trust chain in the rehearsed order. Never leave
  stale DS against unsigned or mismatched answers. If continuous signing is
  mandatory, require provider-approved signed rollback before proceeding.
  Keep both protected services available through the longest relevant cache
  and session window. Recheck DNS, TLS, allow/deny cases and incumbent health
  before owner sign-off. Retiring any old route requires separate approval.
