# AdsPower next to Multilogin in Web

Status: draft, 2026-12-23. First slice is written and tested offline; nothing was run against a real AdsPower profile.

## Goal

Some accounts live in Multilogin, others in AdsPower. An employee in Web works with both the same way; the account's
own row says which browser opens it. Multilogin behaviour does not change.

Not a goal: moving accounts between providers, creating or editing AdsPower profiles, RPA campaign creation.

## Decisions

1. **The provider is part of the profile id.** `profile_id = adspower:<id>`, `multilogin_instance = ADS`,
   `folder_id = <AdsPower group id>`. No new column or migration. An older build refuses such an id as "not a UUID"
   instead of opening something in Multilogin.
2. **Both parts must agree.** An `adspower:` id with slot A/B, or a UUID with `ADS`, is refused.
3. **Local API v2 on the computer that opens windows** (in Web, the server). `ADSPOWER_API_KEY` is in that computer's
   `.env`, is sent only in a header and only to a loopback address.
4. **No proxy, no opening.** `no_proxy` and an unreadable proxy both refuse. Multilogin continues when its check
   is unavailable; AdsPower does not, because the same local application answers the check and the start.
5. **An open window is attached to, never closed as ours.** A lost start answer is resolved by reading the state;
   a second start is never sent. Closing goes through AdsPower only, never by killing a process.

## Written

- `src/adspower/`: identity, client, opening and closing.
- `src/fb_api/profile.py`: `open_profile` routes by provider (reads, Check plan and publishing all use it).
- `src/web/operational_auth.py`: the Web grant accepts a complete AdsPower binding.
- `src/fb_ads_rpa/profile_lease.py`: one lock per AdsPower profile, so "this account is with a buyer" applies to it.
- `src/meta_campaign_agent/ad_account_map.py`: slot `ADS` is kept (any other unknown slot still becomes A).
- `src/fb_ads_rpa/browser.py`: "Close profile" goes to `stop_adspower`; the old RPA start paths refuse an AdsPower id.
- `src/fb_api/warm.py`: the "is it really stopped" question is asked of AdsPower for its own profiles.
- `tests/test_adspower_provider.py`.

## Left

1. Hub, after ACL-3498 lands: `profileId` and the `["A","B"]` checks in `operational_scope.js`, `binding.js`,
   `operational_state.js`, `operational_feed.js`, `web_onboarding.js`, `approved_provider.js`; the matching checks in
   `profile_ownership.py` / `profile_agent.py`. Until then Web still refuses AdsPower accounts.
2. Web screens: AdsPower connection state, finding a profile when an account is added, provider name in messages that
   now always say "Multilogin".
3. Profile status chips and memory places: `warm.scan_local` and `profile_slots` look only at Mimic processes, so an
   AdsPower window is not counted yet. `profile_proxy_gate` in the warm path still asks Multilogin about it first
   (finds nothing and continues); the real proxy check is the one in `open_adspower`.
4. Live check on one test profile: plan includes API, member permission, port, Graph session, closing, one account
   open under two logins.
