# ACM Web Limited_QA PROD relay

Requires the [shared web gateway](../../deploy/acl-web/README.md) and a reviewed Hub Worker.
Employee browsers use existing ACM routes behind Cloudflare Access. The web server checks the
selected buyer against stats and keeps history in the employee's own process directory. It reads
status only for local requests. The Worker trusts the authenticated web server for that ownership
check. Neither a Hub user key alone nor the server key alone grants relay access.

1. Deploy the Worker with ACM_PROD_ENABLED unset or false. Create a fresh random 32-byte
   hex ACL_WEB_RELAY_KEY as a Worker secret and on the shared web server only (shared .env).
   Keep it distinct from all upstream credentials. Use the trusted HTTPS Hub origin ACL_HUB_URL.
2. Set Worker secrets ACM_PROD_TOKEN (current rotated Jcloud credential, see #2190) and
   ACM_PROD_REQUESTERS using the approved buyer list from Jcloud, not the operator identity.
   Format: {"version":1,"requesters":[{"name":"Buyer in ACM stats","requester_id":"approved-id"}]}.
   Never copy the Jcloud secret into web settings, a package or a browser.
3. Update the shared ACM Web deployment and restart web processes. Enable ACM_PROD_ENABLED=true
   on the Worker when ready. No desktop installation or JSON file is involved. The existing
   desktop app retains its own settings. Use the web URL for this workflow.
4. Check GET /v1/limited-qa-buyers with the web server credentials and GET /v1/limited-qa-status
   with a known test request_id. A missing upstream request produces a generic 502 at the relay.
   Verify authentication separately with the upstream read-only smoke from #2190. Only create
   an actual LP when requested. Do not replay DEV history.

POST /v1/limited-qa verifies the name and ID again, sends only the fixed PROD fields, and keeps
acm-prod: plus the same UUID on retry. The list is fetched for each submit and retry. Changes to
a saved buyer binding block retries. No token provisioning endpoint exists. A disabled relay
rejects all three operations without DEV fallback. The web menu reflects local server readiness,
so remote errors may appear only on submission. Disable centrally with ACM_PROD_ENABLED=false.
