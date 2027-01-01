# System history

## ACL-3652 — Home: Duplicate says when the campaign history is incomplete — 2026-12-31

The Hub can give only a part of the campaign history of a country. Duplicate then said that only statistics are known,
as if nothing had been saved. Now the panel and the tabs of an account use one reading of the history, and when the
campaign is not in the loaded part both say that the history is incomplete. In a history that was not loaded completely
a campaign counts as found only by its campaign id: a name alone can belong to another campaign, so nothing is copied then.
An own campaign that is in the saved list is asked for by its id, so an incomplete history does not matter for it.
"Try again" asks the Hub at once.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2652).

## ACL-3632 — Home: Duplicate panel for any campaign — 2026-12-30

Duplicate on Home opens a panel on the right instead of a small window. It says what is copied (ad sets, ads, audience,
budget, texts) and, apart from it, what is left to fill in; for an unknown campaign it says what is not known. Own
accounts are ticked there, this country first; Issue and Dead ones cannot be ticked. One Builder card opens per
campaign and account. Nothing is published.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2632).

## ACL-3631 — Home: manage an own account inside Company traffic — 2026-12-30

An opened own account that is on the map has an on/off switch and a checkbox on campaigns, ad sets and ads, a budget
button under the amount, and Raise budget and Stop on a row. Stop names what it stops: a campaign with one ad set is
stopped by its ad set. Ticked rows can be turned on or off, raised by a percent, given a bid (ad sets) or duplicated.
"Rules and history" opens the campaign table of the account map (rules, bulk edit, sorting by rejected ads) and the
history of commands. Every change is the existing campaign command with its preview and confirmation. Bulk edit of
that table no longer says that the command helper did not load.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2631).

## ACL-3195 — Builder: read errors, warnings and late answers — 2026-12-30

The Builder's per-country list that cannot be read is no longer replaced by an empty one: the save fails with a
message and the file stays. A link that could not bring the account back into the Builder now says so. A removal or
its Undo answered after the 15 s limit is not called a failure: the screen follows the answer when it arrives, and
Undo still wins. An account that starts building while its removal is still pending stays in the country.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2195).

## ACL-3582 — Joining map rows keeps each buyer's account — 2026-12-29

An untagged map row belongs to the default buyer. Two rows of one account are no
longer joined when that would give it another buyer (one row tagged, one not): both
stay, as rows with two different tags already did. Rows of one buyer join as before.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2582).

## ACL-3664 — Two tests that failed by chance in CI — 2027-01-01

Test-only changes. The network-failure sweep test waited on the queue view before the page
had it; it now waits for the view itself. The test stand for two live commands counted only
open windows as used memory and ran without the queue's warm-up reserve, so two reads could
be admitted into the same free memory; it now runs with the product's warm-up reserve.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2664).

## ACL-3630 — Home: own account actions and list tools in Company traffic — 2026-12-30

In the List of Company traffic the person's own accounts now have a note, Open (a green dot when the profile is open)
and three icons: Open on my laptop (Web), Remove from the country and Remove from ACM. Search, Add account and Add
country stand above the list next to Expand all and Collapse all, and a country row has a menu with Open profiles for
today, Close profiles, Manage and Remove country. Every action is the same operation as in My campaigns, which stays.
The words "could be … or …" of a line that fits several own accounts now wrap and show both names. Compact and Board
are unchanged.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2630).

## ACL-3629 — Home: open an account in place with Campaigns, Ad sets and Ads — 2026-12-30

An account of Company traffic opens with three tabs and their counts: Campaigns, Ad sets and Ads, with the number
columns of the feed. Only an account the person opens is read, from saved data; nothing goes to Meta and no profile
is started. Loading, an error with Retry and an empty result are shown inside the account. Raise budget, Stop,
Duplicate and "Check CPL" stand on the ad set, and on a campaign of one ad set. New "Expand all" and "Collapse all"
above the list, and a chosen advice, show the campaign rows the page already has and read no account. An account
with only late money can now be opened. A long tab grows by 100 rows a press. When the saved list of an account changes,
opened tabs are read again. Board, Compact and My campaigns are unchanged.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2629).

## ACL-3278 — The English-UI guard also reads static JavaScript — 2026-12-29

The guard scanned only HTML templates, so a Russian string set from `src/web/static/*.js` passed CI. It now fails on
any Cyrillic in those files outside comments. Current files pass.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2278).

## ACL-3227 — Markdown that tests read no longer takes the docs-only CI path — 2026-12-29

Six Markdown files are read by tests. A change to one of them now runs the test shards on the source PR and on a
stage push; other Markdown keeps the fast path. A test fails when a test names a docs file that is not classified.
An invalid changed changelog fragment also leaves the fast path, and a change to `docs/SETUP-NEW-PC.md` runs the
installer checks.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2227).

## ACL-3653 — A large campaign history is read in parts — 2026-12-31

The Hub gives the campaign history of a country in one bounded answer, so for a large country the older campaigns were
missing and their names were not shown on Home. `GET /v1/build-history` takes a `cursor` now and says with `next` where
the following part begins; records that come in between do not change the parts of a reading that has begun. Home reads
up to 10 parts for up to 20 seconds, and keeps at most about 32 MB of history in memory as JSON. When a part fails or the bound is reached, what was loaded is shown and `names` is
`incomplete`; a failed part is asked again after 5 seconds. Without `cursor` the answer is the same as before.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2653).

## ACL-3627 — Home: all accounts of the selected buyers in Company traffic — 2026-12-30

Company traffic lists the accounts under each country, own accounts first, with their state, also those without
spend. A country line has one dot per own account and "N my / M"; new My accounts buttons show own accounts by state;
a new Compact view shows one chip per account and opens it in List. Totals moved to the end of the table. Own
accounts and states come from the account map the page already builds; nothing new is asked of the Hub or Meta. My
campaigns below is unchanged. In List "Check CPL" is now a button: a press shows the reason under it, so it can
be read on a phone too. Traffic whose name fits two own accounts of one number is listed under its own name with
the words "could be … or …" and is not counted as one more account. "Me" is only the signed-in person: a team member's
account on the map of a lead, or another Workspace buyer on Desktop, does not become an own account.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2627).

## ACL-3214 — An identical Stories / Reels copy publishes as one file — 2026-12-29

A one-ad Website ad set with several texts is no longer refused when the Stories / Reels file has another path but
the same bytes as the main file. It goes as one file carrying both placement labels, as the page already treats it.
Files with different bytes and unreadable files behave as before.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2214).

## ACL-3181 — The publish review says what changed and why a campaign is "copy N" — 2026-12-28

The "Campaigns changed since this review" notice lists campaign, field, before and after. A "copy N" campaign
names the campaign already on the account (created, status, whether it looks like an earlier ACL attempt), and
the review states whether publishing now can create duplicates. Every changed field is listed (after six they fold).
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2181).

## ACL-3135 — A Page restricted from advertising is named, not shown as a temporary block — 2026-12-28

Meta's 368/1404155 is now a definite refusal of one Facebook Page: the stop names the Page and says to use
another Page or appeal (https://fb.me/PageAdRestricted). It no longer pauses the account. "Automatic Facebook
Page" skips that Page for the rest of the job and names both Pages. Instant Form campaigns keep their Page (the
form belongs to it) and show the same stop if Meta refuses it.
A profile Page refused at the Page check before creation is remembered the same way and gets the same stop.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2135).

## ACL-3651 — A country removed from an account does not come back — 2026-12-31

The company account list and the team list of the Hub showed the country of the assignment also after the buyer had
removed it in ACM. Now it is left out for that buyer until the country is added again or the account is assigned again;
"Mexico" and "MX" are one country. The assignment and the other buyers of the account do not change. The app now tells
the Hub about a country it has just placed at once, so a removal right after the assignment reaches the Hub too.
A second computer of the same person does not put the country back either.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2651).

## ACL-3601 — Remove really removes; no hidden accounts — 2026-12-30

An account is added or removed; there is no hidden state, counter or Hide/Unhide action. Remove on Accounts,
Home and Available accounts takes the account out of every country and asset and removes the person's own
assignment in the Hub (`POST /v1/my-accounts/remove`, soft, logged); while the Hub does not answer, the removal
waits in a queue and the page says so. Removing accounts from a country in the Builder takes them out of that
country on every computer. An account known only from the shared sheet or statistics is offered under Add.
Old hidden marks change nothing by themselves; `scripts/acl_hidden_conversion.py` (dry run by default, saved copy,
rollback) turns them into removals once, after the owner's approval. Order: Hub and migration 0023, conversion,
site, app. [Task](https://github.com/maragents/adopy-campaing-launcher/issues/2601).

The conversion keeps an account the person took into use again after the mark (assigned or added again, put into a
country, or dates that cannot be compared), says why for each, and its rollback also restores the marks it cleared
from kept accounts; adding through the new Hub voids an old mark. A removal needs a signed-in
person. An account removed in an old Desktop version after the conversion comes back after the update and is removed
again by the person.

## ACL-3551 — A build refresh no longer runs before the page has loaded — 2026-12-29

A build event that arrived while the page was still loading could call `cbFormKey` before it existed: a page error
and one lost refresh of the build locks. The refresh is now kept and applied when the page is ready.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2551).

## ACL-3255 — The builder rail shows the link state of each country — 2026-12-29

An account with builder blocks in several countries showed one combined state in every country row. Each row now
uses the tracking link of its own country, with the same wording and marks. One-country accounts look as before.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2255).

## ACL-3640 — Shared limits for the direct JCloudFront search — 2026-12-30

All employees search through one JCloudFront service account, so its limits now apply to the whole
Hub. After HTTP 429 nobody calls the API until the pause ends, and one employee can start a limited
number of calls per 10 minutes; saved answers are still served and an interrupted search continues.
"Load more" survives a reload of unchanged data, internal errors leave a fixed line in the log, and
a password or client secret shorter than 8 characters keeps the search off. Adds migration 0024.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2640).

## ACL-3638 — Five more browser tests no longer fail at random — 2026-12-30

One product fix: saved publish jobs coming from the server while the page was still loading raised
"cbFormKey is not defined"; they are now taken up once the page is whole. In the tests: the drawer helper
also waits for the card check and the redraw it causes, the publish button test waits for that check before
it disables the button, and the Home duplicate test waits for the answer to its request.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2638).

## ACL-3633 — Company traffic lists the accounts without spend — 2026-12-30

Company traffic knew other buyers' accounts only from spend. The Hub has a new read-only route,
`GET /v1/company-accounts`: every active signed-in person gets the assigned accounts with their country, without
addresses, roles or profile data. `GET /api/company-traffic` adds `accounts_without_spend`: the accounts that have
no traffic in the chosen period, once per buyer and with the countries set in ACM. An old or silent Hub gives `available: false` and changes nothing else.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2633).

## ACL-3628 — Read the campaigns, ad sets and ads of one account — 2026-12-30

`GET /api/company-traffic/account` returns the contents of any account of the company feed as three flat lists whose
numbers add up to the account. The own account is joined with the saved campaign list (budgets, on/off); for another
buyer the campaign names come from the Hub build history, and an ad set with no certain campaign has no name.
When the Hub cut its list, `names` is "incomplete" and only names proven by the campaign id of the statistics are
given. An own saved item that can have traffic not shown on it is `unsure`: without traffic of its own its numbers are
unknown, not 0. Read-only: no Meta call and no profile. The screen does not use it yet.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2628).

## ACL-3626 — Home: Check instead of Too early and Keep — 2026-12-30

Company traffic marks a campaign Raise, Stop or Check, or not at all. Check is new: neither Raise nor Stop, and CPL
above the country's `max_cpl` in `config/benchmarks.json`. It needs no CPA goal, and the Board card says why, for
example "CPL $31 is above the $25 limit". Raise and Stop keep their limits. A campaign the saved list shows as stopped
has no mark. The Board has a Check column, a second click on a pressed button shows all campaigns, and My campaigns
below reads as before. `GET /api/company-traffic` now returns `max_cpl` for every country and `judged` and `early` for
every row.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2626).

## ACL-3623 — Hub searches JCloudFront landings through the direct API — 2026-12-30

ACM Hub reads stocks, landings and landing cards from the JCloudFront API itself and no longer calls
the MCP server. Search rules, grouping and the answer format are unchanged. Large searches continue
over several requests and keep their progress in the Hub database. The search stays off until the
Hub gets its own read-only JCloudFront access.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2623).

## ACL-3619 — Expand all and Collapse all in My campaigns — 2026-12-30

My campaigns on Home opened with the campaigns of every account shown, and they could only be closed one account at a
time. Expand all and Collapse all next to the account filters now do it for every account. Collapse all also closes the
lists opened with Ads; Expand all does not open them, so it never asks Meta for a read. The last choice is kept in the
browser, and one account still opens and closes by itself.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2619).

## ACL-3614 — Four tests no longer fail at random — 2026-12-30

Only tests changed; the product behaved correctly. The drag test waits for the delayed redraw of the
builder tree before it takes a handle. The log out test records whether the other tab is already covered
when the log out message reaches it, because that state ends when the tab reloads. The LP duplication polling tests move the fake clock only after the
previous answer is in. The upload helper tests wait for the job to finish, with an upper limit.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2614).

## ACL-3613 — Builder: the archive refusal stays after the tree is redrawn — 2026-12-30

The archive message lived only in the DOM of the Builder's bottom block, so a redraw
of the tree (120 ms after a change) could replace the block and wipe the progress or
the refusal. The message is now kept for the workspace buyer and the campaigns of the
attempt and put back after every redraw. A new attempt replaces it; it is dropped for
another buyer, once all of them are gone, or when they are no longer in the state the
message describes (changed from another tab). The "Archive selected" button of a block
rebuilt during the request is enabled again after the answer.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2613).

## ACL-3612 — Company traffic shows Leads, CR, Net Deposit and PV instead of Result — 2026-12-30

The Result column was empty on most rows. The list now shows, on the total, country, account and campaign rows, the
leads, the conversion rate (FTDs / Leads), the net deposit of the period and PV (net deposit / FTDs). A missing divisor
gives a dash, amounts in different currencies are not added up, and no amount is cut on narrow screens.
A stopped campaign without spend and FTDs stays out of the list and the number of campaigns, but its late leads and the
money its players pay in or take out are in the sums of its account, country and the total. An account or a country with
only such campaigns has its own row marked "stopped", so the rows add up. An advice filter leaves them out. CPL of the
tiles counts the late leads too, so it equals CPL of the list.
`GET /api/company-traffic` now returns `net` for every row: the net deposit of the period in the currency of the row.
Amounts and buttons also fit at 1366 and 1440 with a font wider than Segoe UI, as on Linux.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2612).

## ACL-3603 — Accounts follow the signed-in person, not the computer — 2026-12-29

The application no longer remembers who used a computer first. After any sign-in the accounts, countries, removed
accounts, drafts, publish history and jobs on screen are those of the signed-in person; signed out there is no list. Each
further person has an own folder `people/<hash>` in the settings folder, and the first person's files stay where they are.
A running job keeps the files of the person who started it and is not shown to another one.
Every account change goes to the Hub at once: a new account with its Multilogin profile, folder, slot and ad account
number, and a change of an existing one through `POST /v1/my-accounts/binding`. Without the Hub the person's own last list
stays, the change waits, and the account is marked "not saved to the Hub yet".
On an existing computer the first sync saves the accounts nobody has in the Hub. Accounts of other people are not moved:
their rows go to `accounts_not_moved.json` and the person sees who has them. Replaces the ACL-2901 upload of the whole map.
When the Hub has an account without its connection details and this computer knows them, only the empty fields are sent;
a different Hub value is never replaced and is reported. An empty Hub value erases nothing on the computer.
Before its first change the new version keeps a copy of the old work files in `people/before` (no credentials), and
everybody except the owner of the settings folder gets their part from it, so the order of sign-ins does not matter.
Accounts nobody has are saved in the Hub for the person who was signed in at the update, and on a computer nobody was ever
signed in on for the first person who signs in (ACL-2901): one line names them. If somebody worked there before and it is
not known who, a person gets the details of the accounts the Hub already gives them, and the free ones stand in one line
with "Add to my accounts", which saves them with their profile, ad account, proxy and tracking link; the line stays until
the person adds or dismisses it. Accounts waiting in another person's queue stay theirs. Drafts, publish history, statuses, goals, rules and landing page requests come too.
The report in memory belongs to one person. A page of somebody who is not signed in any more cannot change anything: the
app says so and offers to reload, so typed text can be copied first. Jobs are stopped only by the person who started them.
Signed out, accounts cannot be added or changed: the control says "Sign in with Google to add accounts." with a Sign in
button, and nothing is stored. A computer without the Hub works as before. Accounts an earlier version stored while signed
out go to nobody: they are kept in `accounts_not_moved.json` and stand in the same line. When Google signed the person in
and the Hub did not, the app says "Could not reach the ACL Hub. Try again." and asks the Hub again without a new sign-in.
The one-time change does not bring back a country the person removed on another computer. While the Hub does not
answer about those countries, the person sees the accounts the Hub gives them and one line that some accounts of this
computer are still waiting. A dismissed line does not come
back for the person who dismissed it. When the old files cannot be copied (a locked file, a full disk), nothing changes,
one line at the bottom of the page names the reason and what to do, and every sync tries again. The support bundle hides
the account details of everybody who used the computer; if one of those files cannot be read, it has no logs and says so.
Rollback: an older version ignores `people/` and shows the first person's list in the settings folder to whoever signs in.
After the next update the other people have their own lists again. What the older version wrote into the settings folder
for another person stays in the first person's list on that computer until it is removed there. An older version also
uploads that folder's list for a person who has nothing in the Hub yet. So on a computer used by several people, sign in
as the first person before a rollback.
No Hub change or migration. Web is unchanged.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2603).

## ACL-3596 — Company traffic groups campaigns by account — 2026-12-29

A long campaign name hid the account after it. In each country the campaigns now stand under an account row per account
and buyer, with its spend, FTDs, CPL, CPA and campaigns to raise and stop; own accounts come first. Accounts start
closed and open by click or keyboard; a chosen result shows its accounts opened. 25 accounts and 25 campaigns are shown
before "Show N more", and the rows of a long table follow the first screen in idle portions. Ticking the only team in Teams now filters to its buyers.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2596).

## ACL-3555 — Raise budget, stop and duplicate on Home — 2026-12-28

- Every launch row and card of Home has its actions. Own campaigns: Raise budget, Stop, Duplicate. Other buyers': only
  Duplicate; the server refuses budget and stop for them.
- Raise budget and Stop use the existing campaign commands with their preview, confirmation and result. A row is matched
  to Meta only when the saved campaign list of the account has exactly one ad set of that name; otherwise nothing changes
  and the row offers to open the account.
- Duplicate asks for one of your own accounts and opens a Builder card from the saved ACM build, else the composition
  collected from Meta, else the statistics. Missing fields are highlighted and listed. A creative file is chosen only on
  an exact library match; otherwise the field shows the original name and the file is picked from the list.
- Review fixes: an unsure account or a renamed object is not changed; a raise is checked against the budget Meta reports;
  both parts of Home and the campaign tree follow the same saved state; a failed read of saved builds says so.
- Owner feedback: the Builder covers Company traffic and never rearranges it; countries and campaigns with neither spend
  nor FTDs are left out; "$-0" is "$0".
- Speed: moving the Builder no longer restyles and repaints the whole page, and a country shows its first 25 campaigns
  (own ones first) with "Show N more".

## ACL-3600 — Web: any buyer can renew an expired Multilogin sign-in into the same workspace — 2026-12-29

On the Web every active person can now use "Sign in again" when the Multilogin sign-in is expired, about to
expire or refused. For a buyer or team lead the server saves it only into the workspace already connected, and
only the sign-in changes. A first connection, a workspace switch, a pasted token, disconnect and repair stay
admin-only. The server log says who renewed which connection. The Web no longer shows the Multilogin login
email in the connection status. Desktop is unchanged.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2600).

## ACL-3592 — Web: a person can remove accounts that are not assigned to them — 2026-12-29

Removing an account that is not assigned to you now takes it out of your countries, Available accounts and the
Accounts list, one at a time or several; assignments and other people's lists do not change. The server also accepts
such a removal for an account that stands only in your own countries. A removed account stays removed also when it
was stored under another spelling of its name. A refusal is shown next to the button.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2592).

## ACL-3591 — Web: an admin's Multilogin sign-in reaches everybody — 2026-12-29

On the Web, sign-in, saving a token, disconnecting and slot repair now change the shared team settings
(`shared/.env`), and a personal copy of a Multilogin connection value no longer counts. Running workspaces pick
up the change without a restart. Desktop is unchanged.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2591).

## ACL-3554 — Home shows the whole company's traffic — 2026-12-28

Home starts with Company traffic: a tile for every buyer and, below, the launches of the selected statistics by country
(List) or as three columns to raise, stop and duplicate (Board). Market, team and buyer filters, the tiles and the
advice buttons work in the browser on one loaded answer. Edit goals opens the shared goals editor. "My campaigns" keeps
your own accounts in one table lined up with it, with their launches under each account, and does not change with the
filters above. "You vs Others", the other buyers' account blocks and the My Goals tiles left Home.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2554).

## ACL-3511 — BI deposits push sends its own User-Agent — 2026-12-28

`scripts/acl_hub_bi_push.py` sent the default Python User-Agent, which Cloudflare
rejects with HTTP 403 (error 1010) before the request reaches the telemetry hub, so
the reports bot showed no deposits (FTD). Every part of the push now carries
`User-Agent: acl-hub-bi-push/1`. The BI query, payload and hub Worker are unchanged.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2511).

## ACL-3593 — Team leads' buyer lists appear in the Teams filter — 2026-12-29

The Teams filter of Company traffic was empty when no explicit team had been created. `GET /v1/company-teams` now
also returns "<lead name>'s team" for every active team lead who leads no active explicit team and has at least one
active buyer on the watch list: the lead and those people. It is a filter only: no access rule changes, nothing is
written, no migration. Needs the Hub deployment.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2593).

## ACL-3510 — Hub bot: /operator report — 2026-12-28

`/operator <name> [today|yesterday|all|YYYY-MM-DD]` shows one operator by buyer:
campaigns, accounts and FTD by deposit day, month to date by default. When an
account is not in BI, this report, /mtd, /alltime, /yesterday and the digest now
take the buyer from the latest active ACM assignment. FTD rows
without a CM_ID go to the same buyer as the account's campaigns. Unassigned accounts stay under "?".
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2510).

## ACL-3521 — Web: each person's own Google Drive — 2026-12-24

On the Web version a person can press Connect Google Drive in the creative picker and use pictures and videos from the
folders shared with them. Access is read-only and belongs to that person only. A draft keeps the exact file: a replaced,
renamed or no longer shared one must be picked again. Off until the site's Google OAuth client is placed on the server.
Desktop does not change.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2521).

## ACL-3501 — Meta targeting searches ask for English names — 2026-12-23

ACL looks up languages, countries and interests by their English names, but Meta could answer in the language of the
Facebook profile. "Spanish" then had no match and was dropped, so the ad set ran without a language restriction. Every
targeting search now asks for English names. Matching rules did not change.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2501).

## ACL-3431 — Web: Log out — 2026-12-23

Log out sits beside the email and role in Web. It saves drafts first, ends this browser's sign-in on the gateway and
goes to the Cloudflare Access sign-out. Other tabs of the same browser hide their data and reload, and Back asks the
server again. Builds keep running, drafts stay. Desktop has no such button.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2431).

## ACL-3559 — Composition of campaigns that were not published from ACM — 2026-12-28

After a refresh that a person started, ACM also reads what the account's campaigns without a saved ACM composition
consist of and saves it on the Hub as a build record marked as collected from Meta, so it can be duplicated without
that account. The read is read-only, uses the profile and the tab the refresh left open (none is started), never
touches a held or paused profile, and takes at most 25 requests and about a minute per refresh, active and newest
campaigns first; the profile is free between batches, so a command goes first. Unchanged campaigns are skipped, a
Meta limit stops it at once, a refused request is not repeated before an ACM update, and the refresh result does not
wait for it. The record belongs to the buyer of the account and is taken only for that account's ad account.
Audiences, Lead forms, Page, pixel, Instagram, attribution and targeting the Builder cannot express are named as
missing; a creative file is used only when its content proves it; the landing link is not copied. An ACM record
always wins, and Best builds counts the campaign once. New Hub route `GET /v1/builds/saved`, `campaign_id` filter on
`GET /v1/builds`; no migration. Three "reduce the data" errors in a row pause the account for an hour or longer.
When two ad accounts claim one campaign, only the record whose account has its statistics is used; if unclear, none.
With an older Hub the records wait in the outbox. Needs the Hub deployment.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2559).

## ACL-3517 — Creatives from several folders — 2026-12-24

`FB_CREATIVES_EXTRA` adds creative folders to the main one, including Google Drive folders from "Shared with me"
that have a shortcut in one of them. Their files appear in the picker under the folder name. Without the setting
nothing changes.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2517).

## ACL-3512 — Home Total counts FTDs of a country without spend — 2026-12-24

A country with leads or FTDs but no spend and no placed accounts is now shown on Home and counted in the Total, so the
Total and "You vs Others" agree.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2512).

## ACL-3508 — Target library loads from any click on its name — 2026-12-23

A click on the text or the icon of Target library loads the list instead of leaving "Loading…".
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2508).

## ACL-3503 — Web uses the same shared library as the app — 2026-12-23

Targets, ad titles, text sets and form templates in Web can now come from the library the Desktop app uses. Adding and
editing work right away and are seen by everyone. The server operator turns it on with `github-v1`; the key
comes from ACL Hub, as in the app. Without a usable key the library reports an error and saves nothing. Edits made in
Web are signed with the name part of the login. Desktop does not change.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2503).

## ACL-3537 — Landing search shows the catalog wait in the Search button — 2026-12-25

While JCloudFront prepares its catalog, the line under the landing search fields
blinked once a second. The Search button now shows a spinner with "Searching..."
and then "Preparing catalog 0:12"; there is no waiting line, and "Load more"
uses the same state. Requests to JCloudFront and their frequency are unchanged.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2537).

## ACL-3535 — Three-item country menu and the Best builds page — 2026-12-25

An open country shows Workbench, Best builds and Accounts, framed and without numbers. Trend and Optimization are tabs of
Workbench, and old addresses open them.
Best builds lists the campaign setups with deposits by asset, with FTDs, CPA, CPL, CR and Spend for the campaign, its ad
sets and ads, and the labels Stable, New and High CR. Setups with 1–2 FTDs are a separate list.
"Use build" adds a filled Builder card for every ticked setup: today's date in the names, the chosen account, one link per
asset. Existing cards stay as they are and nothing is published. Fields a restored setup does not know are highlighted,
also after a reload and in a copy, until they are filled; an unknown language of an ad set is an error of the publish check.
The budget is copied only into an account of the same known currency, otherwise it is left empty and highlighted.
A campaign may hold its own tracking link; an empty one means the link of the account, as before.
A draft with an Instant Form keeps the button "See details" after a reload. "Remove empty account" finds the account on every
country page.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2535).

## ACL-3534 — Best builds: results of repeated campaigns and a form to refill the Builder — 2026-12-25

`GET /api/best-builds?country=` returns the best builds of a country for the last 30 days without the last 2, grouped
by asset, with Stable, New and High CR labels and a separate early list. A build is the same country, asset, creative
files and audience; launches of all people and accounts are added together. `GET /api/best-builds/form` returns one
build as a Builder card without dates and without a tracking link. Results are matched by account, final ad set name and
dates; a name that fits two campaigns and results on ad set "Unknown" are given to no build, and a number that is not
known is empty. Campaigns published since 30 October 2026 without a saved record are restored from their publish plan,
marked as partly restored, with the missing fields named (including the language of the second and later ad sets, which
the publish plan does not hold). A campaign completed later counts from its first publication. Money in different
currencies is not added: the value is empty. A library file whose content is known to differ is not offered.
The page is a separate task (ACL-3535).
Compositions come from the new Hub route `GET /v1/build-history` in one read from 30 October 2026 on, limited
by rows and size and kept for 10 minutes; when something is cut off, the answer says that the list may be incomplete.
Until the Hub is updated, or when it does not answer, the last saved copy and this computer's own unsent records are used and the
answer says that the list may be incomplete. No Hub migration beyond 0021 of ACL-3532.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2534).

## ACL-3532 — Save the full composition of every published campaign — 2026-12-25

Every campaign ACM publishes, in the app and in Web, now leaves one permanent record on the Hub: final names, Meta
ids of the campaign, ad sets, ads and creatives, budget, bid, targeting, placements, files, texts and the Builder
card as it was filled in. Any signed-in person can read the records of all buyers through the Hub; there is no page
for it yet (part 1 of Best builds). The record holds a fixed list of fields; a field outside it is left out and named in
`omitted_fields`. Ad texts and names are kept exactly, except that a web link keeps only its site, and then the field is
named in `altered_fields`. Publishing does not wait for it: a record that could not be sent
stays in `build_records` of the person's settings folder and is retried, also after a restart. Needs Hub migration
0021 first; with an older Hub the records wait.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2532).

## ACL-3528 — Country pages, libraries and date picker without clutter — 2026-12-24

Workbench: the destination bar, the "Full tables" links, the peers cell and repeated explanations are gone. "Use"
answers with a short message and a link to the draft in the Builder; "Use landing" starts the landing search of the
open campaign, like the Landings page. Period comparison reads "36 · was 25 · +44%" on one line.
KPI goals saved on Home show on Workbench and Manage; in Web the page asks for the signed-in person's goals only, and
the cached report still holds none. Trend keeps full creative names. Days without statistics are faded and selectable.
CPA and counts use one format. Manage counts
leads per day over the days that have statistics, and goal marks agree with the numbers shown. Page hints and developer notes are removed.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2528).

## ACL-3556 — Teams and buyers for the company traffic filter — 2026-12-28

The Hub has a new read-only route, `GET /v1/company-teams`: every active signed-in person gets the active teams
and each buyer's display name and teams, without emails, roles or accounts. The app reads it with
`src/web/company_teams.py` and names buyers the same way the statistics do. An old or silent Hub gives
"teams are not available". The route works after the Hub is deployed.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2556).

## ACL-3553 — Company traffic of all buyers (data for Home) — 2026-12-28

New read `GET /api/company-traffic` (`date_from`, `date_to`, `span`) for any signed-in active person:
one row per launch (country, buyer, account, ad set) from the statistics in memory, the list of mapped
buyers, the viewer's CPA goal per country (else the benchmark), advice and totals. No request to Meta.
The advice limits are named constants in `src/web/company_traffic.py`.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2553).

## ACL-3527 — Builder is easier to use — 2026-12-24

- The footer keeps only Publish, "Check with Meta", "+ Add" and the status lines. "+ Add" opens the country, account, + Campaign,
  + Country, + Account and Remove empty account controls. Archive selected and Remove selected appear once a campaign is ticked.
  The archive opens from one small link. At 1280x720 the footer takes about 110 px instead of 324.
- A failed or refused publish shows its real reason in full under Publish; clicking it opens the campaign at the field it names.
- "Publish is off" lists actions ("Choose a file · Enter a budget"); each opens its field. With several campaigns it names the campaign.
- A published campaign shows "Published 14:05" on its card (with the date when it was not today), also after a reload. After an edit it
  reads "Published 14:05 · edited since". The confirmation says "Already published at …, this will create a copy"; publishing again is allowed.
- Targeting that was typed but not picked says "Not selected — pick from the list" under the field. Publish is not blocked by it.
- Fixed: the first click on Campaign / Ad set / Ad right after editing a field was lost, because the tab buttons were replaced mid-click.
- The File field finds images and videos together and shows which is which. The Image / Video switch is gone: the picked file sets the type
  and the automatic name. A Stories / Reels file of the other type stays and the field asks to pick it again. A missing file keeps its type.
- With Stories-only placements an image and a video in one ad are now refused before anything is created, as with other placements.
  Before, the old Stories / Reels file went live alone. A matching pair or a single file publishes as before.
- An empty File field opens the list on click; arrows, Enter and Escape work in it. Tab stays inside an open confirmation.
- "Copy to accounts" is grouped by country with select-all per country. The answer of Check with Meta comes before the notification controls.
  "Use goes here" shows only while a library with "Use" is open. The empty budget reads "e.g. 50". Messages name real buttons.
- The confirmation says "Checked with Meta" only for campaigns that were really checked ("2 of 3 campaigns checked", "Not checked with Meta").
- The widest Builder covers the page menu fully, a closed one casts no shadow. "Names only" and the close icon under the Builder tab are gone;
  Performance in the Builder head is Desktop only.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2527).

## ACL-3526 — Home, Accounts, header and menu are easier to use — 2026-12-24

Available accounts can be put in a country from their row. "Close" on a country is now "Remove country" and says
where its accounts go; it takes exactly the accounts Home shows, also those that are not ready to work yet. An account
put in a country joins the block that is already on Home, whichever way the country is written. KPI goals are one line with a small form beside each country. A person without accounts gets
one message and the whole menu; when the Hub does not answer, Home says so instead of showing zeros, and the related
endpoints answer 503 instead of an empty list. Web no longer shows blocks about "this computer" to buyers and team
leads, the version line, Performance, Robot health and the Buyer feed. The header keeps two rows beside the open
Builder, the menu folds into one button on a phone, and the Home and Manage tables fit at 1280 px.
Accounts that share only the first word of their name (KLD B88, KLD B91) no longer hide each other in Available
accounts. A draft that could not be saved because the Hub did not answer is sent again
by itself. Save and Remove on Accounts stay visible beside the open Builder.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2526).

## ACL-3506 — Builder and library texts say what really happens — 2026-12-23

The Builder offers only targets the build can apply and takes a fresh Target library without a reload. A saved target
outside the library keeps its name and shows a warning. Remove names the real scope. "no errors on this card" is not a
Meta check. The pixel field and Robot health explain their real state.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2506).

## ACL-3192 — The source repository is maragents/adopy-campaing-launcher — 2026-12-25

After the GitHub transfer from MojoTheApe the code, both one-file installers and the active
documents name `maragents/adopy-campaing-launcher`. The old source name stays accepted: a clone whose origin was never
re-pointed keeps updating, and release tags that link CI runs under the old name still verify.
Another owner's repository with the same name is refused. The tracker configuration records the
old name in `project.previous_repositories` next to the unchanged repository id, and the PR
linkage check accepts a base that still has the old name. The team library, the tracker engine
and the master repositories keep their names.
The release badge and the download links point to `maragents/acl-releases`, transferred
together with the source repository.
[Task](https://github.com/maragents/adopy-campaing-launcher/issues/2192).

## ACL-3548 — Move runbook: account for the bridge release — 2026-12-26

The move runbook now says that the release request of step 14 needs a GitHub account
with maintain or admin permission on the source repository, and lists that account as
a check before the move. The Windows installer test may run for 180 seconds instead
of 60, because the harness takes about 63 seconds on a developer PC since ACL-3191.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2548).

## ACL-3176 — Repository-move runbook and review notes — 2026-12-25

The move of the source and release repositories to the company's personal GitHub
account now has a move-day checklist (`docs/runtime/REPO_MOVE.md`): prerequisites,
each step with who does it, the expected result and the stop condition, rollback
per stage, per-PC checks, update-token ownership and the CI-minutes decision. It
states the risk that GitHub retires the old source name, puts the go / no-go point
before the source transfer and makes going forward the main way out after it. The
batch Coordinator's origin check accepts every accepted name in any letter case,
the stored Git credential is looked up for each accepted name, and
`Install ACL.command` escapes dots the same way under macOS bash 3.2 and bash 5.
Behaviour is unchanged today.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2176).

## ACL-3191 — Transfer-safe release verification — 2026-12-10

Source installs now recognise a release's CI run as ours by the repository's GitHub id,
which a transfer does not change, or by an accepted name. A release tag may link the
run under any owner of the same repository name; the GitHub API answer decides.
`Install ACL.bat` follows GitHub's redirect with its token, only within the API host,
because PowerShell 5.1 drops the token when it follows a redirect itself. It compares
the redirect's host ordinally, so a look-alike Unicode host never gets the token, and
the update gate treats any answer from another host as unverified. A Mac source install
recognises its origin in any letter case. This must be
released before the repository moves to the company organization. Behaviour is
unchanged for today's name.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2191).

## ACL-3203 — Tracker config names the repository by its numeric id — 2026-12-26

`tracker/config.json` now carries `project.repository_id` (1346243985), the GitHub id of this
repository. The rename-aware tracker engine matches live GitHub data by this id, so tracker
checks keep working while the repository moves to the company organization. The pinned engine
(3.30.0) verifies the id once per command; a test compares it with the id GitHub Actions reports.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2203).

## ACL-3514 — Web: the same accounts on Home and in the Builder — 2026-12-24

The Web Builder now takes an account's countries from Home, so an account added in one place is in the other, and one
taken out on Home, or on the person's Desktop, leaves the Builder. New assignments are fetched before the page is drawn,
so they are visible at the first load. Desktop does not change.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2514).

## ACL-3498 — Web: full Desktop workflow, limited only by visible accounts — 2026-12-23

Web had the Desktop code, but a deny list closed ordinary operations for every role and Home hid the Desktop
blocks. Each operation now checks the exact account against the current Hub scope instead. Home is laid out as in
the application, with a lead's "My buyers" groups; the separate team tree is gone. A person can add an account by
name through Multilogin, also one a colleague works with: one account may be with several people. The
Builder offers only accounts in the person's scope. Status, bid and bulk edits work in Web and change live accounts
after Confirm. RPA, Rules, app update and server sign-in stay unavailable. Needs Hub migration 0020 first.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2498).

## ACL-3234 — Missing Stories / Reels file in Check plan — 2026-12-22

With a main file and Advantage+ or Feed-only placements, Check plan explains
why the missing Stories / Reels file is unused. Placements that need the file
still block publishing, including Stories-only selections.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2234).

## ACL-3491 — First account in Web Builder — 2026-12-23

Shared Builder and Accounts expose **+ Account** even without campaign rows.
A newly selected country can appear without statistics. An approved owner and
key can now use a [verified Desktop export](../../deploy/acl-web/approved-onboarding.md#first-use-from-a-verified-desktop-export-acl-3491)
for the Meta ID before any assignment exists. Confirmation still requires the
named Hub user and matching provider metadata. Desktop remains unchanged.

## ACL-3485 — Staging budget review for Home — 2026-12-23

The Staging gateway enables budget-only previews in its dashboard child.
Single campaign and ad set edits and bulk campaign reviews use the existing
Graph command engine. The server checks the named Hub assignment through
confirmation and execution. See deploy/acl-web/operational-scope.md.

## ACL-3458 — Add an approved account from Builder — 2026-12-22

Buyers, team leads and admins can use an existing account or confirm a new
approved account directly in the shared picker. Hub preserves the approved
owner and reporting scope.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2458).

## ACL-3446 — Offline Web Staging inventory preflight — 2026-12-22

[Operator checklist](../runtime/WEB_INVENTORY_PREFLIGHT.md) checks a dynamic grant before the pilot without issuing or renewing it.

## ACL-3441 — Shared account selection in Web Builder — 2026-12-21

Optional cross-team selection preserves account ownership and reporting scope.
Generate keeps the full assigned name while preparing a landing request.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2441).

## ACL-3438 — Resolve approved Multilogin names for buyers — 2026-12-21

ACM searches connected workspaces automatically. Admins can preview and confirm approved accounts without copying profile
or folder identifiers. Hub repeats the metadata lookup before assignment.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2438).

## ACL-3434 — Authorize Builder landing actions for the selected buyer — 2026-12-21

Web Admins can select a buyer to use that buyer's assigned accounts and manager routing.
The signed-in Admin remains the actor. Request history is bound to the assignment.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2434).

## ACL-3432 — Connect approved Web accounts — 2026-12-21

Web Accounts now supports scoped search and explicit confirmation of a
reviewed account before its first assignment. Hub checks recipient permissions,
records an audit entry and rechecks the binding. Desktop behavior is unchanged.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2432).

## ACL-3401 — Distinguish local reservation from verified launch — 2026-12-20

Account Feed distinguishes manual reservation, pending launch, confirmed
opening, failure, offline status and verified return. Automatic launch requires
current managed device capability and explicit launch intent. The legacy panel
directs coordinated profiles to Account Feed instead of advising a second start.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2401).

## ACL-3377 — Optional Windows profile companion — 2026-12-20

Support enrolled Windows workstations with short-lived profile-specific commands, confirmed closure, and manual fallback before managed takeover. Enrollment and launch are opt-in.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2377).

## ACL-3389 — Shared Drive upload in Campaign Builder — 2026-12-20

In a Web workspace with an enabled shared library, choose Upload beside
the creative file picker. Filter existing folders, select one, and upload
an image or video. The picker refreshes while the Builder is open.
A retry uses the same operation for an unchanged selection. After final
transfer, cancelling the wait does not undo a provider write. Check the
library before selecting the file again. Desktop folder workflows are unchanged.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2389).

## ACL-3385 — Shared Web KPI planning — 2026-12-20

The Web dashboard now loads permitted managers from the current Hub roster,
shows shared country goals and refreshes active sessions automatically.
The standalone Desktop goals file and team targeting presets remain separate.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2385).

## ACL-3376 — Manual profile transfer in Account Feed — 2026-12-20

Show transfer progress to authorized roles and restrict manual requests to the assigned owner. Keep server execution blocked until verified return. Local launch remains manual.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2376).

## ACL-3374 — Scoped Account Feed notifications — 2026-12-20

Add optional authenticated SSE invalidation, coalesced reads per workspace, bounded streams and full snapshot recovery. Keep conditional polling as fallback.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2374).

## ACL-3416 — Confirm the latest Builder draft before changing the archive — 2026-12-20

A valid archive or restore waits for the confirmed latest local draft generation when saves overlap. Existing conflict and failure protection keeps drafts intact.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2416).

## ACL-3375 — Exclusive profile ownership fencing — 2026-12-19

Add central physical-profile ownership epochs and confirmed-close transitions. Keep an expired or ambiguous hold blocked until reconciliation, validate current ownership at Web execution boundaries, and retain same-host lease/slot protection. Desktop device integration follows the authenticated bridge in ACL-3376.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2375).

## ACL-3403 — Responsive preflight and profile controls — 2026-12-19

The Web Builder preflight status, profile actions and long details wrap inside the available editor width. Profile-control refresh preserves the focused button, and existing audit actions remain accessible at laptop and desktop widths.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2403).

## ACL-3402 — Verified campaign creation progress — 2026-12-19

Web campaign progress and profile handoff count newly created campaigns only from unique Graph API results with matching PAUSED readback. Reused, failed, partial and pending campaigns remain separate, and earlier hold records without verification no longer claim creation.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2402).

## ACL-3400 — Web Campaign Builder Generate uses approved server configuration — 2026-12-19

Web Generate reads the approved PROD integration settings and requester map
from the gateway's shared configuration. Named users may generate and poll only
for their current Hub-assigned account, with their explicitly mapped campaign
manager. The Builder tracking-link action validates the generated result and
manager's tracking domain. Desktop integration behavior is unchanged. The Web child guard admits only the scoped
Generate, history, request detail and retry routes, while retaining the legacy
operation refusals.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2400).

## ACL-3372 — Shared operational status and verified campaign observations — 2026-12-19

Add actor-neutral binding-versioned operational state with named scoped worker
events, deterministic retries, last-good campaign observations and redacted
audit. Existing Desktop and BI snapshots remain intact; Web Feed can read the
shared projection. Deployment configuration and live migration remain separate.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2372).

## ACL-3370 — Hierarchical Web operational account Feed — 2026-12-19

Home shows the current named Hub role and its authorized account hierarchy, with single-count account metrics, currency and period, fresh scoped actions, and responsive keyboard-accessible filtering and expansion. Optional binding-matched operational observations supply statuses; missing observations stay unknown. Existing Desktop views and the separate Buyer analytics Feed remain available.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2370).

## ACL-3369 — Current named Web operational authorization — 2026-12-18

Adds a current named Hub account and profile scope for Web operations, explicit team/role checks, guarded assignment transitions and revalidation before delayed draft work. Separates the legacy owner/watch interfaces from Web operational authority and preserves existing Desktop behavior and draft-only publishing. Web creation uses the existing Graph API with PAUSED confirmation and current named authorization at provider operations.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2369).

## ACL-3399 — restore the Web JCloudFront landing picker — 2026-12-19

Use trusted shared Web transport configuration, current Hub account access, and preserve legacy Desktop catalog modes.

## ACL-3388 — Shared Drive creative catalog and verified cache — 2026-12-18

Web Builder can select version-bound media from an explicitly configured shared Drive root, preview and resolve verified local copies for campaign drafts. Added a resumable, idempotent server-side upload operation with scoped folder selection and content verification. Existing Desktop creative-folder behavior is preserved. Web upload controls and live company Drive configuration are delivered separately.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2388).

## ACL-3371 — Shared Web BI onboarding — 2026-12-18

- Web workspaces can use one versioned owner-managed BI mapping for verified Hub email, BI code and manager label. The reporting cache follows map changes and the scoped Buyer Feed retains its current Hub authorization.
- Existing Desktop and Web legacy configuration files are preserved. Missing identities and malformed central maps remain visible without inferred bindings.

## ACL-3368 — Guarded account inventory reconciliation — 2026-12-18

Adds a read-only reconciliation report for explicitly supplied authorized inventory and a transactional, review-bound import of new assignments. Existing active rows, removed rows, settings and desktop seed behavior are preserved.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2368).

## ACL-3367 — Explicit Hub teams and membership — 2026-12-18

Hub has a verified-role-scoped team roster, optional administrator responsibility grouping with equal scope, explicit membership plans with dry-run and idempotent apply, and a legacy watch mapping preview. Existing watch lists and account assignment access remain compatible. Team changes and role revocations have durable audit records and revoked explicit memberships require a regrant.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2367).

## ACL-3188 — Remove an empty account from the Builder — 2026-12-17

The Builder account picker now offers Remove empty account. It confirms the account and country, hides only that Builder row, and uses the existing 10-second Undo. An account that gains campaigns or starts building while confirmation is open is kept. The account map, statistics and Meta remain unchanged.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2188).

## ACL-3132 — Close delivered Merged Issues — 2026-12-17

605 delivered Merged Issues were closed as completed on 2026-12-09 (584 verified, 19 not-required, 2 historical in the pilot), and 17 more verified ones on 2026-12-17, with no label or body change.
`release close` only clears release labels and needs a warning-free scope, so the delivery contract now has a Release Lead step that closes delivered Issues after each delivery; it first ran on release acl-release-2026-12-17.2362 (#2049, #2221).
Closing a historical task breaks its allowlist digest, so the other 39 stay open until ACL-3143.
Record: [ISSUE_CLOSE_ACL-3132.md](../../repository/ISSUE_CLOSE_ACL-3132.md).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2132).

## ACL-3221 — Install ACL.bat never prompts for a GitHub login — 2026-12-17

The clone and the release fetch in `Install ACL.bat` now run through one helper that sets `GIT_TERMINAL_PROMPT=0`, `GCM_INTERACTIVE=never`, drops `GIT_ASKPASS`/`SSH_ASKPASS`, empties `core.askPass` and puts ssh in BatchMode (the user's own ssh command is kept), the same rules as ACL-3205/ACL-3211. On a PC without a stored GitHub login a refusal ends in one plain message and the current ACL install is untouched; no Git Credential Manager window, no hang. The repository name still comes from the single bound literal, so the planned move to the company organization needs no change here.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2221).

## ACL-3049 — Repeated ad set names get " 2", " 3"; no 10 ad set cap — 2026-12-17

A repeated ad set name (case and edge spaces ignored, empty counts as the campaign name) is no longer an error: the later ad sets publish as "Name 2", "Name 3"… and Check plan shows a warning that names the new name; the page and the server use the same rule, and the final names are the ones searched, matched and resumed. The limit of 10 ad sets per campaign is removed from the creator and the builder form (it only existed for the call budgets removed in ACL-2687).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2049).

## ACL-3266 — Reading a profile after a buyer returns it — 2026-12-17

After a buyer takes a Multilogin profile to their PC and returns it, reads use the new profile opening. A delayed close from before the handoff can no longer close the reopened profile. Returns by a stale holder remain refused under the profile lease.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2266).

## ACL-3352 — Prepare JCloud catalog search through ACL Hub — 2026-12-16

Add an authenticated relay for landing and stock searches. Catalog requests stay disabled until
the Hub is configured. Existing desktop installations keep their configured search, and ACM Web
can opt in to the Hub route.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2352).

## ACL-3173 — Web mode: "Open on my PC" / "Return to server" — 2026-12-11

A buyer can now take an account from the web server to their own PC. "Open on my PC" closes the account's Multilogin profile on the server, releases its slot, and shows the available profile name and IDs for opening it in their own Multilogin. Until the buyer presses "Return to server", or 8 hours pass, the server does not open that profile for anything: publish, reads, warm-ups, commands.

- The button is on the account on Home, next to "Check with Meta" in the Pre-flight check, and on a review/problem window that was kept open. From that window, the reason and what was already created go with the account.
- The take is refused while a run or a queued job uses the account, when the server queue does not answer, or when Multilogin does not confirm the profile closed. If the coordinator cannot confirm release of the stopped profile’s slot, no hold is created.
- The chip shows "with buyer <name> until HH:MM" or "on the server". Only the buyer who took the account, or an admin, returns it. Every take, return, expiry and refused server operation is recorded.
- With several server computers, taking an account is turned off for now.
- `ACL_HOLD_HOURS` in the team settings changes the 8 hours (1–72).

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2173).

## ACL-3217 — Web mode: each employee keeps their own saved page state — 2026-12-11

In web mode every employee opens the same address, so the browser kept one set of saved page state (builder drafts, open panels, theme, job progress) for everyone using that browser. Two employees sharing a browser profile could see each other's drafts.

Now each employee's workspace gives the page its own short code. The code is a hash and never contains the email. Every saved key gets that code as a prefix, so the page never shows or changes another employee's drafts. State saved before web mode, without a prefix, is not shown to any web employee. Report pages saved before this change get the same protection when they are shown. This is a separation of the page's own state, not a security boundary: anyone with the browser's developer tools can still see every key.

The desktop app is unchanged: the same keys as before, and the page is byte-for-byte the same.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2217).

Reconciled with current Home/report templates. The inherited slot-factory regression check retains its real host-memory reader assertion after the prerequisite factory refactor.

The existing gateway prerequisite also carries the bounded ACL-3199 correction preserving successful connection resets under lifecycle contention and isolating counter observations by process.

## ACL-3199 — Web mode hardening: slot returns, stuck workspaces, raw paths, key age, Hub outages — 2026-12-11

Fixes in the web gateway, employee processes and the machine-wide profile slot coordinator:
- **Slot returns after a restart.** Once the 20-second grace after a coordinator restart is over, a returning profile slot that no longer fits is refused. That is either the ceiling is full or the profile is busy elsewhere. The employee process then closes that window, or stops that job and closes its profile (when the profile is busy with another employee, it only stops its own job), instead of pushing the machine over its ceiling.
- **Failed grants.** A slot from a grant that failed half-way is forgotten and never comes back.
- **Stuck workspaces.** An employee process that is running but refuses three connections in a row is stopped and started again on the next request. Before, the employee saw 502 until the gateway restarted.
- **Health.** The gateway's `/health` answers 503 when the slot coordinator thread has died.
- **Fast requests during start-ups.** Workspace start-ups run in their own pool of 4, so many employees reloading after a gateway restart no longer hold up requests for workspaces that are already running. Extra requests from an employee whose workspace is starting wait without taking a worker.
- **Hub outages.** When ACL Hub cannot be reached (network error, 502 or 504), an employee with a valid sign-in keeps working under their last known identity until their key expires. A Hub refusal (disabled user) or a deliberate Hub 503 is never overridden.
- **Raw paths.** Paths reach the employee process as sent, so `%3F`, `%23` and `%2F` inside a path survive.
- **Key age.** Cloudflare Access keys that could not be refreshed for 24 hours are no longer trusted, on both the gateway and the Hub; sign-ins get 503 until the keys refresh.
- **Websockets.** A websocket to an employee process without the gateway secret is closed.
- **Ports.** Ports 9400 and 9450 are never given to an employee process.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2199).

The production-memory regression check now follows the slot factory and verifies its real memory-reader identity without probing live host memory.

Successful connections now always reset consecutive-failure accounting, even during workspace lifecycle contention. Counter observations are tied to the proxied process, and delayed observations cannot affect a replacement workspace.

## ACL-3183 — Web mode, part 2: admin-only settings, no machine actions from the web, desktop joins the profile pool by choice — 2026-12-11

In web mode, an employee process now refuses the shared-server settings unless the gateway marks the user
as `admin` (from the Hub role). A non-admin user gets 403 "Only an admin can change this on the shared
server." This covers the Creatives folder and manager label, run limits, the team library token, the
Multilogin sign-in, token, logout and slot repair, and the account-assignment tools. Reading those settings
stays open. Updating ACM and the Google sign-in that opens a browser on the PC answer 409 "Not available in
web mode" for everyone, admin included: the web install is updated on the server itself. The sheet and
telemetry sign-ins inside a web-mode process no longer open a browser on the server. The owner's desktop ACL
on the same PC can join the machine-wide profile slot pool, but only when its `.env` sets both
`ACL_SLOT_COORDINATOR_URL` and `ACL_SLOT_TOKEN_FILE`. The gateway rewrites `<web-root>\gateway\slot_token`
at every start, and the desktop reads it on each request. If both the coordinator and the gateway are down,
the desktop decides by its own memory, up to 2 profiles. Without these settings the desktop behaves exactly
as before. [Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2183).

## ACL-3339 — Bind the desktop Hub session to the signed-in Google account — 2026-12-15

Connections opens Google's account chooser and verifies a fresh Hub session for the selected account. Signing out or failing to verify the new account removes the previous Hub authority. When a different account signs in, its team view uses that account's Hub role while the local account map and its sync queue stay with the original workspace.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2339).

## ACL-3334 — Show the signed-in work account and add a read-only buyer feed — 2026-12-15

ACM shows the verified Google work email and Hub role in the header. Admins can view eligible buyers' BI accounts and metrics in Buyer feed, and team leads can view their team. The buyer and date filters only affect this feed. BI data uses a confirmed email-to-manager-code map and does not create account assignments or grant Builder access.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2334).

## ACL-3340 — Lighter progress updates during Publish — 2026-12-15

Job progress refreshes the affected accounts' indicators. Responses received
together share a display update, and regular progress no longer reruns the
workspace audit. The full validation still runs before submission. Identical
status responses keep their existing controls in place.

Starting a job or receiving its result leaves the page at the current scroll
position. Status, Stop and explicit navigation to a job remain available.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2340).

## ACL-3336 — Home account section cards — 2026-12-15

Arrange visible account and people sections in two columns on desktop and one on narrow screens. Expanded sections retain the full available width and existing assignment and disclosure behavior.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2336).

## ACL-3327 — Open watched buyer accounts from My buyers — 2026-12-15

Team leads can open a buyer's account panel directly from My buyers. The Open accounts action appears after the buyer is saved to the list and opens the panel with that buyer selected. The empty list explains how to add a buyer.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2327).

## ACL-3324 — Live dashboard performance diagnostics — 2026-12-14

Open Performance from the dashboard or Builder to see estimated JavaScript
memory, page elements, responsiveness and draft counts. The panel plots the
last ten minutes and can download local numeric samples. Closing the panel or
hiding the tab stops collection.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2324).

## ACL-3314 — Lighter builder editor and recoverable campaign archive — 2026-12-14

Campaign Builder mounts one complete editor and keeps inactive campaigns as
compact native controls. Input validation and autosave are scoped to the edited
account; shared changes and publication still trigger fresh checks. Daily
campaigns no longer allocate hidden schedule grids. Editor switching preserves
schedules, typed text, copy numbering and unfinished local Instant Forms/files.

An explicit archive removes campaigns from the active working and publication
set without deleting their drafts. Buyer-scoped lifecycle revisions and a shared
publication admission guard prevent stale tabs from silently restoring archived
campaigns. Restore preserves identity and content. Copy Undo and publication
receipts resolve campaign IDs instead of retaining complete editors; edited
copies are protected from Undo.

Offline measurements at ten accounts and fifty campaigns reduced DOM elements
from 36,250 to 11,785 and input handlers from 241–442 ms to 23–28 ms. Larger active
sets still have long tasks; use the archive to keep old campaigns out of current
work. See `BUILDER_PERFORMANCE.md` for methods, stress results and limitations.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2314).

## ACL-3270 — Match Cyrillic account names regardless of letter case — 2026-12-13

Admin and team-lead assignment now check active holders using JavaScript lowercase matching, as self-add already
does, so a Cyrillic name in a different case is refused with 409 taken before any batch writes. Transfer resolves
the stored account spelling first, preserving its attributes and conditional transaction. A moved response also
finds Cyrillic names regardless of case and retains the existing holder-visibility checks.

The existing SQL batch guards remain. This change does not add a normalized database key or change the existing
self-add concurrency boundary for simultaneous new Unicode case variants.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2270).

## ACL-3264 — Report database failures from the user API as unavailable — 2026-12-13

The user API now logs unexpected database failures and answers 503 unavailable instead of misreporting them as
bad input. Assignment removal keeps its existing logged 503 and transaction rollback. Malformed JSON and invalid
assignment, removal or role bodies still answer 400 without being logged as database failures.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2264).

## ACL-3280 — Refresh buyer account counts after assignment changes — 2026-12-13

After adding, removing or transferring an account in Accounts of my buyers, the affected account counts refresh
in the admin people table and My buyers without reloading the page. My buyers shows counts only for saved,
manageable watched buyers. Existing scoped assignment reads retain the hub's access checks.

One assignment event starts one deduplicated refresh cycle: one HTTP read per affected buyer (A and B means two
reads), with no unrelated buyer read or watch-change event. Repeated events during a read coalesce to one follow-up.
Picker selections, unrelated rows and the previous count on a failed read are preserved.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2280).

## ACL-3252 — Home: a team lead sees each watched buyer's accounts under every country, in Expanded and Compact — 2026-12-13

On a team lead's Home, every country now shows the lead's own accounts first and then one collapsible group per watched
buyer, in the hub's order (owner's pick: variant 1 in both layouts).

- **Expanded.** «My accounts» holds the lead's own rows, unchanged, and collapses. Each buyer block shows an avatar,
  the name and «N · $spend · K issue», with the same 9-column grid. Buyer rows are read-only: Open, plus a ▸ that lists
  the account's published campaigns (loaded once per buyer).
- **Compact.** The «Mine» lane (own tiles, not collapsible) comes first, then one collapsible lane per buyer. A buyer
  tile's popover has Open only.
- **Counts.** Next to the own state chips, the country header reads «12 accounts · 9 active · 2 issue»: own accounts
  plus the buyers' totals. In Compact, «A of N active» and the money line include buyers.
- **Empty groups.** A watched buyer with no accounts in a country gets an «Add accounts» placeholder. It opens the lead's
  add flow for that buyer and country. More than 5 such buyers in one country fold into «+N buyers without accounts
  here».
- **Collapse state.** Remembered per country and buyer in `acl.amap.buyers.open` (Expanded) and `acl.aov.buyers.open`
  (Compact). Buyer groups start collapsed; a search match opens a group while the search is on.
  A successful empty lead list also removes departed buyers' saved state in both layouts; hub failures keep it.
- **Hub.** The data comes from the hub (T5) through `/api/buyer-groups/*`; the user key stays on the computer.
  - The hub is re-read on page open, tab visible, a period change, the «My buyers» picker and an account add.
  - When the hub is down, own accounts show as before; a known team lead also sees one line, «Buyers' accounts
    unavailable». Nobody else does.
  - A snapshot older than 24 h says «data from …».
- **Unchanged.** Buyers' accounts are never written to the local map. A buyer's Home, and a lead's with an empty list,
  look exactly as before.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2252).

## ACL-3296 — Sentry HTTP breadcrumbs keep method, host and status, never the path or query — 2026-12-13

HTTP breadcrumbs (stdlib, urllib, requests, httpx) used to carry full request URLs into every Sentry
event: a webhook path that works as a secret by obscurity, and identifiers in paths and query strings. A
new `before_breadcrumb` in `src/acl_sentry.py` keeps the method, host, port, status and duration, cuts the
path to its first segment when that is a plain word or an API version (`/v19.0/<hidden>`), and replaces
the query and fragment (`http.*` and `url.*` keys) with `<hidden>`. Internal hosts keep only scheme, host
and port: n8n (`maragents.cloud`), the hub (`workers.dev`), loopback, and any host this machine is
configured to call (Limited_QA, hub, event log, telemetry, Jira, JCloud URLs). Log breadcrumbs of HTTP
client loggers (`urllib3.connectionpool`, `httpx`) lose relative and scheme-less request paths too. Every
breadcrumb message, and every text field of an HTTP breadcrumb, loses addresses of any scheme (`https`, `wss`,
`ftp`, protocol-relative `//host`) and `url: /path` parts (quoted or not); punctuation after an address stays. `before_send` applies the same rule to breadcrumbs
already on an event, and a breadcrumb or event that cannot be cleaned is dropped, not sent raw. The
telemetry sheet records no request URLs, so it is unchanged. Tests make real requests with urllib,
requests and httpx to a made-up webhook path with a query and prove the event keeps the host and status
only. [Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2296).

## ACL-3250 — The hub shows a team lead his buyers' accounts by country, with counters and campaigns — 2026-12-13

The hub has three new read endpoints for team leads. `GET /v1/team/overview` returns, in one call, every buyer on
the lead's list, and each buyer's accounts grouped by country. Each group has counters: number of accounts, how many
are active, have an issue, are dead, new or unknown, plus spend, leads and FTD. The numbers come from the daily
snapshots the buyers' ACL sends (ACL-3244/3248): summed over the requested period, today by default. The status is
taken from the latest snapshot. An account with no snapshot shows as unknown with zeros. Accounts the buyer hid are
left out. A buyer with no accounts in a country is not listed there, but still appears in the buyers list.
`GET /v1/team/accounts` returns the same for one buyer. `GET /v1/team/campaigns` returns the latest run of each
campaign on that buyer's accounts over the last 14 days (up to 90).
A lead sees only buyers on his list who are not disabled, and gets 403 `not_on_your_list` for anyone else. An admin
names the lead with `lead_email`. Buyers get 403. Proxy, tracking links and who sent a snapshot are never returned.
Nothing in the app uses these endpoints yet; the Home view comes in a later task. No migration.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2250).

## ACL-3294 — Two CI flakes, and the Sentry scrubber now hides act_ account numbers — 2026-12-13

`test_acl3131_identical_campaigns_browser`: the name edits schedule the drawer's background check 350 ms
later, and the test waited only 300 ms before applying its own plan. When the fake server's answer, which
carries no plan, arrived between that apply and the read, it overwrote both verdicts with «Invalid check
response». The test now cancels the pending check (and ignores one already in flight) before applying its
plan. A variant with a check that is certainly pending proves the race is closed.

`test_run_summary_reaches_sentry`: breadcrumbs survive on the process's Sentry scopes, and the fixture's
teardown keeps a client without an address. A later Limited_QA test's fake webhook requests (a made-up path
that contains «123456789») therefore rode on this file's next event. The fixture now clears breadcrumbs
before and after each test, and a test with a leftover breadcrumb proves it never reaches the event.

**Product fix — the scrubber could leak.** The shared scrubber behind Sentry's `before_send` (and the
telemetry sheet) hid `act=` and bare runs of 10+ digits. Several forms of an ad account number got through
unchanged:
- `act_<number>` glued to `_` or `/`, as in a Graph URL in an HTTP breadcrumb or in a log line;
- percent-encoded forms, as in the Ads Manager address that Facebook's login and checkpoint redirects
  carry in `next=`: `%2Fact_<n>`, `act%3D<n>`, `act%5F<n>`, and the double-encoded `%252Fact_<n>`;
- a long number right after a percent escape, such as `id%3D<id>`.

Now `act_<number>` in any of these forms becomes `act_<hidden>` (upper case and short numbers included),
`act%3D<number>` becomes `act%3D<hidden>`, and a run of 10+ digits right after a percent escape becomes
`<digits>`. A long number glued to a letter or `_` stays as before: report ids and picture file names are
needed for debugging.
Tests prove each form, including a login-redirect URL in a breadcrumb and in the message. HTTP breadcrumb
URLs (paths and the DEV webhook path) are handled separately in ACL-3296.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2294).

## ACL-3249 — Hub keeps a history of assignments, transfers and watch lists — 2026-12-13

The hub now records who added, removed or self-added an account, who moved it from one buyer to
another, and who changed a team lead's buyer list. Each entry is written in the same database
step as the change itself, so a change that fails leaves no entry, and an entry is never written
for a change that did not happen. `GET /api/assignment-log` reads the history: an admin sees all
of it; a team lead sees entries about himself and the buyers currently on his list (emails of
people outside that circle, such as the other side of a transfer or another lead, stay hidden); a buyer gets 403. New migration
`0013_assignment_log.sql` (0012 is taken by ACL-3244); applying it is an owner step and must come
before the deploy: without the table every assignment and watch-list write answers 503.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2249).

## ACL-3062 — One account, one map row: join rows equal by a name rule — 2026-12-12

A bulk-added account could sit in the machine map twice, under its workbook name (`FacebookMKTOBFM…`) and under its Multilogin name (`KLD_BFM_…`), and then showed twice on Accounts and Home.

At dashboard start, ACL now joins such a pair into one row and moves the pair's notes, links, drafts, statuses, readings and hub-sync names to the kept name. It keeps the row that has the Multilogin profile, or else the `KLD_` name. The first join saves a copy of the map, and a journal lets the next start finish a join that was interrupted. A pair that disagrees is left as it is and written to the log; this covers a different ad account, profile, buyer, note, draft, domain or a rule that names the old label.

Hub sync, settings pull, bulk-add readiness and the profile heal no longer create or fill a second row. The Accounts tab lists a sheet label and its rule-equal row once.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2062).

## ACL-3261 — Review browser tests read the budget field instead of searching the raw body — 2026-12-12

Two ACL-2353 review browser tests checked that an edited budget of 999 did not reach the
job by looking for "999" anywhere in the raw multipart body, so a random boundary (or a
request id) that happened to contain 999 failed them by chance. The tests now parse the
form fields and check the budget fields; a test with a fixed boundary containing 999
proves the check no longer depends on luck. Test-only change.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2261).

## ACL-3123 — Check plan notes a long primary text or headline on every line — 2026-12-12

The grey "Meta may cut the text" notes (primary text over 125 characters, headline over 40) used to look only
at line 1 of an ad. They now check every line that goes to Meta, in Type mode and for library texts 2–5, and
name the line: "Ad 1: primary text 2, 4; Ad 2". A long line 1 alone keeps the old "Ad 1, 2" wording. Ads 2+
that take Ad 1's headlines are still not marked. The notes stay grey and never block Publish; Python and the
page give the same verdict. A test now covers a description over 255 characters on line 3 (a plan problem).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2123).

## ACL-3115 — Type mode saves its texts to the library and picks saved text sets — 2026-12-12

An ad card in Type mode has **Save to library** under the Text name and a **From library** search above the
primary texts. A saved set keeps the name and up to 5 primary texts, headlines and descriptions; picking one
fills the card (on Ad 2+ only the primary texts and the name, since headlines come from Ad 1). Sets live in
`ad_text_sets.json`: in the team library when it is connected, otherwise on this computer, and Connect, the
CLI seed and the background sync now carry them too. A set can be removed from the list with «×» and brought
back with Undo. A damaged sets file or an unreachable sets endpoint only affects this list; library texts,
Type fields and publishing keep working. The new controls send nothing with the form and add nothing to drafts.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2115).

## ACL-3048 — Language and targeting label are dropped with a note — 2026-12-12

A language Meta has no match for (chosen or filled from the country) no longer stops the plan: the ad set runs
without it and gets a note; a name equal after case and spacing is taken with a note (Check plan row
`language_resolves` is a warning). A targeting label the library cannot use (renamed, removed, not in the copy)
drops that ad set's detailed targeting with a note, and a saved text 2–5 missing from the library is skipped with a
note; text 1 stays required. An unreadable library, an ambiguous text title or a failed team sync still stop the
plan, and live bulk edits still refuse an unknown language.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2048).

## ACL-3224 — Publish-ready-only tests wait for the job instead of sleeping — 2026-12-11

Three publish-ready-only browser tests slept a fixed time after Confirm and then checked
the posted job, but the job is posted only after the window closes (after the connection
preparation), so a slow CI runner could see no job yet. They now wait for the job
request's answer. Every fixed test also runs on a 4× slowed CPU, and the first one has a
variant that answers the preparation only after the window has closed. Test-only change.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2224).

## ACL-3286 — Tracker refuses review while an owner-only acceptance line is still in the Issue — 2026-12-12

A batch member's line that only the owner can satisfy («DEV run per the protocol, result
recorded») passed source review, froze in the batch and then blocked post-merge acceptance
of the whole batch. The ACL tracker entry point now refuses source and integration
`record-review` and `batch review-acquire` while a linked Issue still has an unchecked
owner-only line (DEV/PROD run, deploy, live Publish, D1 migration, Cloudflare/Access/GitHub
settings, the owner as actor), naming each line and asking to split it into a follow-up
Issue first. `check-pr` and the prepare/plan commands warn early. A line marked
`(agent-provable)` passes; no GitHub role is involved.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2286).

## ACL-3251 — Team lead adds, removes and transfers accounts for his buyers — 2026-12-12

A new Home block, «Accounts of my buyers», lets a team lead work with the accounts of the
buyers on his list (and his own) with his own sign-in, no owner key needed. He can paste
accounts to assign, remove them, and move an account from one of his buyers to another in one
step («Transfer…»). An account that is already at another person stays on its row as «at
<name>» with «Move here», or «at another buyer» when that person is not on his list. An admin
sees the same block for anyone. Other blocks can open it for one person
(`acl:assign-open`), and it announces changes (`acl:assignments-changed`). A buyer does not see
the block. The owner's «Assign accounts to…» block is unchanged.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2251).

## ACL-3248 — ACL sends the state and numbers of your own accounts to the hub — 2026-12-12

When Home is built and you are signed in to the hub, ACL sends the state and the spend, leads and FTD of your
accounts for today and yesterday to the hub, so a team lead can later see them. Only accounts assigned to you on
the hub are sent, whatever your role; accounts added only on this machine or assigned to someone else are not.
Only rows that changed since the last accepted send go out, at most 500 per call, with no timers. Home never
waits for it: sending runs in the background, and if the hub is down nothing is lost, the changed rows go out
with the next Home build. A row the hub answers as not yours is not sent again that day. The state sent is worked out from that
day's own numbers, so switching the period on Home does not change it, and a day whose numbers are missing on
one build does not wipe numbers already sent. Without a hub sign-in
nothing is sent and Home works as before. No proxy, tracking link or key is ever in the request.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2248).

## ACL-3244 — The hub stores daily account snapshots, only from the account's assignee — 2026-12-12

The hub has a new endpoint, `POST /v1/my-snapshots`, for the state, spend, leads and FTD of accounts per day. It
takes the user key, up to 500 rows per call. A row is stored only when the account is actively assigned to the
user who sends it; any other row comes back as `not_yours`, so a buyer cannot change another buyer's numbers, and
after a transfer only the new assignee can write. If an account is still active at two people, only the one
who wrote a day's row can change it until the other is removed. Admins and team leads get no exemption. A bad row (unknown
state, a negative number, a day in the future or older than 7 days, an unknown field such as proxy or tracking
data) comes back as `invalid`, and the other rows are still stored. One row is kept per account and day, the
latest write wins, and rows older than 120 days are removed by the hub's scheduled run. Nothing reads these rows
yet, and the app does not send them yet: both come in later tasks. Migration 0012 must be applied when the hub is
deployed. [Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2244).

## ACL-3174 — Twin-cards test waits for the publish job instead of racing it — 2026-12-11

The ACL-2353 twin-cards browser test checked the posted job right after the review
window closed, but the job is posted later (after the connection preparation), so a
slow CI runner sometimes saw no job yet. The test now waits for the job request's
answer. A variant that answers the connection preparation only after the window has
closed reproduces the CI order every run; a 4× slowed CPU variant adds timing stress.
Test-only change.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2174).

## ACL-3290 — Launcher offset tests: newest release for offsets, pre-helper release for 3211 checks — 2026-12-13

Since the E5 release, the latest release tag already contains the ACL-3211 launcher and
`scripts/acl_launcher_git_fetch.sh`. The update-in-place tests broke on main because the
simulated installed release had no helper, and the "old launcher does not call the helper"
check compared with that tag. Changes:
- Continuation offsets, the bash and cmd swap simulations and the shifted-bytes control compare
  with the newest release, which is what machines run now. The installed release in the
  simulation includes the helper when that release has it.
- The 3211-only checks and a second swap run compare with the newest release without the
  helper; later tags do not move this baseline.
- In CI, a missing tag fails instead of skipping.

Tests only.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2290).

## ACL-3246 — «My buyers»: a team lead picks their buyers, the admin sees a people table — 2026-12-12

Home has a new collapsible block under the account map, next to «Add accounts to my map». It shows only for a
team lead or the admin; a buyer does not get it. Everything goes to the hub through the dashboard, and the hub key
stays on this computer.
- **Team lead.** «My buyers» lists the company's buyers with a search and a tick per person. Save sends only what
  changed (who was added, who was removed). If the hub refuses one person, the reason stays on that person's row
  and the others are saved.
- **Admin.** The block («People and buyers») is a table with one row per person:
  - avatar and colour, name and email;
  - the role, Team lead or Buyer, changed from a dropdown;
  - for a team lead, the buyers they watch as chips: ✕ removes one, «+ buyer» adds one;
  - for a buyer, «watched by: …», the leads who watch them;
  - the number of accounts;
  - «Open», which hands the person to the account block (it does nothing until that block learns it);
  - an error stays on its own row.
- **Removed people.** A buyer removed from the company stays on a lead's list greyed, marked «removed from the
  company», with a Remove action.
- **Freshness.** The list is read again when the page opens, when the tab comes back, and once when another block
  reports a stale list. There are no timers. If the hub does not answer, the block says so.
- **In a period comparison** the block is not shown: that view only looks.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2246).

## ACL-3245 — «Add accounts to my map» and a new single account also go to the hub — 2026-12-12

Add in «Add accounts to my map» now sends the new accounts to the hub in one call, through the endpoint from
ACL-3243. The hub stays the main list of who holds which account. The local add itself works as before.
- **Held by another buyer.** If another buyer already holds an account, it is not added to this computer. Its line
  says «Already at <name>», or «Already at another buyer» when the hub has no name for that buyer.
- **Accepted by the hub.** If the hub accepts an account, or the buyer already holds it there, it is added to the map
  and to its country on Home as before. The readiness check after Add runs as before.
- **Hub did not answer.** If the hub does not answer (no network, a server error, the endpoint not deployed yet), the
  accounts are still added to this computer. Their line says «Not in the hub yet», and the message under the block
  says why.
- **Not signed in.** If the buyer is not signed in to the hub on this computer, the accounts are added and marked the
  same way. The message says they go to the hub after sign-in.
- **The waiting queue.** ACL keeps the waiting accounts in a small queue on this computer
  (`hub_pending_adds.json`, with names, countries and ad account ids only). It sends them once on the next sync, when
  the dashboard opens or the tab comes back; there are no timers. While accounts wait, a removal the hub remembers
  does not hide them.
- **Final answers at sync.** If a sync's answer is final (another buyer holds the account, or the hub refuses it), the
  account leaves the queue and stays on this computer. The block says so once, the next time it loads (not in a
  period comparison, which only views; the notice waits for an ordinary load). If the queue
  cannot be saved, the message says that the accounts are on this computer only.
- **A new account added on its own.** When one account is connected and that creates a new row in the map, ACL sends
  the same hub call. If another buyer holds that account, the answer says so; the account is still saved on this
  computer. Editing an existing row sends nothing to the hub. A bulk Add sends one call, not one per row.
- **Check.** Check still looks only at this computer. The hub has no read-only check yet, so «Already at …» shows
  on Add.
- **Repeated presses.** A second Add of the same lines sends nothing. Check and Add cannot run at the same time, and
  an answer that a later press overtook no longer repaints the block.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2245).

## ACL-3243 — Hub: a buyer adds accounts to himself, with an «already at another buyer» check — 2026-12-12

The hub has a new endpoint for buyers, `POST /v1/my-accounts/add {rows}`, which takes the buyer's own user key.
It writes the rows to the buyer's assignments in the hub, so the hub stays the main list of who holds which account.
Each row gets its own answer:
- `added`: the account was written, with `assigned_by` set to the buyer. A row the buyer had removed earlier comes back.
- `already_mine`: the buyer already holds it. The row is not changed.
- `taken`: another buyer holds it. Names are compared without case, Cyrillic included. The answer carries only that
  buyer's name (`by_name`, empty if he has none), never the email. A row another buyer removed earlier does not block.
  An account the admin gave to both buyers is `taken` too, so the buyer learns of the clash.
- `retry`: nothing was written for this row and the hub could not say who holds it now (two writes at once, or the
  check after the write failed). Sending the row again gives a clear answer.
Good rows are written even when other rows are taken. If two buyers add the same account at the same moment,
only one gets it, and the other is told who holds it.
A missing, expired or disabled key gets 401. A bad row or more than 500 rows gets 400, and nothing is written.
No app change yet: the app starts calling this endpoint in ACL-3245. The new hub code goes live only when the owner deploys the hub.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2243).

## ACL-3164 — Employee names out of shipped code, tests and docs — 2026-12-12

The repository no longer holds the names of real people. Names now come only from the
local BI manager map (`bi_cm_map.json`, ACL-3162) on each machine.

- **Keitaro table.** `MANAGERS` in `src/keitaro/client.py` keeps only the Keitaro setup for each
  manager code: initials, groups, team and networks. The initials stay, so campaign names are
  unchanged. The manager's name is read from the map. Without a map, the "Keitaro manager"
  list shows codes only, and a name that is not in the map gives no manager code.
- **DEV Campaign Managers for LP duplication.** The fixed DEV `requester_id` table is gone.
  An optional `limited_qa_dev_requesters.json` in the machine config folder takes priority; it
  uses the same format as the PROD list. If that file is invalid, DEV is turned off with
  "the DEV Campaign Manager list is invalid". A missing file never turns DEV off. Without the
  file, the list is built from the map: a two-word name `First Last` becomes `first.last`, and
  other names need the file. A map name that is not on the list gives "not set up". With no
  map and no file, the error names the missing list of this computer. As with PROD, an invalid
  file also stops status checks and retries of DEV requests until it is fixed.
- **Keitaro without a map.** A Campaign Manager chosen by name, not by code, says that the map
  is missing instead of "no Keitaro setup". A manager code works without the map.
- **Morning report.** With no `my_cm` and no `MY_CM_NAME`, no row is highlighted, and section 1
  is titled "My accounts vs Team". GSheet rows are then fetched without a CM filter, so
  sections 6–9 list the accounts of every CM. The report warns that the CM name is not set, the header reads
  "CM: not set", and "Logged as" shows "(not set)".
- **Texts.** The setup wizard asks you to contact "your team lead". The goals panel shows the
  name of the person who is logged in, or no name.
- **Guard.** `tests/test_acl3164_no_real_names.py` builds its name list at run time from git
  history and from the optional `ACL_NAME_GUARD_LIST`, then scans every tracked file. A failure
  lists `path:line` with every name masked. If no names are found (for example, in a shallow
  clone), the scan is skipped and the structural checks still run.
  Docs-only PRs skip the test jobs, so the guard does not run on them; the next PR that runs
  the tests catches a name such a PR added.
- Tests, hub tests and docs use made-up names. The hub fixture is now
  `deploy/acl-hub/test/fixtures-buyer-h23.json`. The old reports in `analysis_agent/` are
  left for ACL-3138.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2164).

## ACL-3225 — A second tracking link for the same account in another country — 2026-12-12

One account can now have its own landing pages and Keitaro tracking link in each country. A finished or
running LP duplication request in one country no longer blocks or replaces the Generate and Keitaro blocks of
the account in another country: each country block shows only its own request and link, and lists the other
countries' links read-only. Save keeps the tracking link for the country of the block; the account's earlier
link still works for countries without their own and is marked "shared by countries". The upload workbook,
the plan check and publishing use the link of each campaign's country. When Keitaro refuses "Create a new
link" because the campaign name is already used, ACL says so clearly and keeps the existing link.
If the per-country links of an account in the account map cannot be read, or name one country twice with different links, the builder says so on the block and uses the account link; nothing overwrites that cell until it is fixed.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2225).

## ACL-3211 — Launchers and installers never ask for a GitHub login when fetching — 2026-12-11

The update fetch in `start_dashboard.bat` / `start_dashboard.sh`, the fetch in
`enable_stable_updates.bat` and the release fetch that updates an existing Mac install in
`Install ACL.command` now run with `GIT_TERMINAL_PROMPT=0`, `GCM_INTERACTIVE=never`, no inherited
askpass, an empty `core.askPass` and ssh in `BatchMode` (an own `GIT_SSH_COMMAND` or
`core.sshCommand` is kept; a bare `GIT_SSH` such as plink is left alone), the same as the update
gate and the release badge (ACL-3205). Once the repository is private, a PC without a stored
GitHub login gets a plain "could not reach GitHub" and the dashboard starts on the current
version, instead of a login window or a hang. A fresh Mac install may still ask to sign in for
its first download, as before. A machine on the previous release still updates to this one:
the update replaces `start_dashboard.bat` while it runs and cmd goes on reading at the old byte
offset, so every byte up to the points where it goes on stays where it was in the last release
(the `.sh` fetch moved to `scripts/acl_launcher_git_fetch.sh` for the same reason). A test compares
those offsets with the last release tag and runs the released launcher through a real update to
this branch.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2211).

## ACL-3204 — LP duplication in DEV no longer follows redirects — 2026-12-11

The DEV client of LP duplication (Limited_QA) now refuses HTTP redirects exactly as the PROD client does
(ACL-3189). Before, a redirect from the DEV automation was followed, and the HTTP library sent the DEV token
header to whatever host the redirect named. Now a redirect on submit keeps the request as `unknown` ("answered
with a redirect; it may or may not have the request. Retry uses the same request ID."), and a redirect on a
status read answers "redirect, which is not followed". Normal DEV requests and answers are unchanged byte for
byte.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2204).

## ACL-3102 — LP duplication shows a landing as ready only when it opens — 2026-12-11

When the automation reports landing pages as created, ACL now checks that each page really opens before it
shows the request as done. The Generate panel and the LP duplication page say "Done · page opens (HTTP 200)",
or what is wrong: the page is not reachable yet (with the HTTP code, re-checked every 30 s for 30 minutes),
it redirects to another site, visitors still get an old cached error from the CDN, or the page could not be
checked. After 30 minutes a "Check again" button checks it on request. The check never puts an error page
into the CDN cache and only requests pages on the account's own domain. The Keitaro tracking link can still be
created; while the page does not open, the button reads "Create tracking link anyway" and shows why.
A request sent to the other automation (DEV or PROD) is not checked and shows no page check, so it never stays at "checking". "Check again" can be pressed once the last check is 30 s old, and its answer appears under the button, not in place of the Generate message or the form error.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2102).

## ACL-3097 — Six Linux CI shards for two-CPU runners — 2026-12-11

On the private repository the hosted Linux runners have two CPUs, and with three shards a Linux
test job took 25-33 minutes against its 32-minute limit, so a full CI run could stop every batch.
CI now runs six Linux shards per Python (`linux tests (<py>, 1..6)`), about 15-19 minutes each;
the 32-minute limit and the hang guard stay. The shard count lives in one place
(`CI_LINUX_SHARDS` in `scripts/acl_ci_reuse.py`); the reuse proof and the release gate need all
twelve Linux jobs, and the tests tie the `ci.yml` matrix to that constant.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2097).

## ACL-3247 — Hub: atomic account transfer and no double assignment — 2026-12-12

New `POST /api/assignments/transfer {account_name, from_email, to_email}` for admins and team
leads (a lead needs both buyers on his list). One D1 batch copies the row to the new buyer and
soft-removes it at the old one, both only while the account is still active there. If another
transfer was faster, nothing is written and the reply is `409 moved` with the current holder.
`POST /api/assignments` now refuses an account that is active at another user, for admins too:
`409 taken`, with the holder's name only when the caller may manage that buyer.
Not deployed: hub deploy is an owner step.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2247).

## ACL-3218 — Review browser tests wait for the job instead of sleeping — 2026-12-11

Six ACL-2353 review browser tests slept a fixed time after Confirm or Retry and then
checked the posted job, but the job is posted only after the window closes (after the
connection preparation), so a slow CI runner could see no job yet. They now wait for
the job's answer, the fake's state or the queue line it produces; three more tests, the
review-settle helper and the card-fill helpers (which now wait for the card check) lost
their fixed sleeps the same way. An edit made right after Confirm is now made while the
job is provably still waiting. Every fixed test also
runs on a 4× slowed CPU, and the blocker test has a variant that answers the
preparation only after the window has closed. Test-only change.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2218).

## ACL-3047 — Two-file pairs publish with a note — 2026-12-11

A main file that is not 1:1 / 4:5, a Stories / Reels file that is not 9:16 / 1:1, or a pair whose size cannot be
read no longer blocks: the pair publishes and the ad gets a note (Check plan row `vertical_ratio` is a warning).
With Advantage+ placements, or Manual placements of only one group (only Feed or only Stories / Reels), the file
that has no placement is dropped with a note on that ad and the ad publishes as a one-file ad; with only Stories /
Reels placements the Stories / Reels file runs as the only file. An image paired with a video stays an error when
both files are used. The Check plan page uses the file that is really sent, so the page and server agree.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2047).

## ACL-3162 — BI manager map leaves the repo and the installer — 2026-12-10

The BI manager map (CM code -> name) now lives only in the machine ACL folder. The repo
keeps a generic `config/bi_cm_map.example.json`, the installer no longer ships the map,
and a test keeps real maps out of tracked config. Existing installs copy their map once
from an older version folder, the old checkout file or git history; new computers get it
from `BI_CM_<code>` rows of the team connection file, which never wipe a good map. A
missing or broken map works like an empty one, and Connections shows the manager count.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2162).

## ACL-3098 — Web mode, part 1: gateway with Cloudflare Access, one ACL per employee, shared profile slots — 2026-12-10

New `serve_gateway.py` runs Campaign Manager as a web application on one shared PC, behind Cloudflare
Tunnel and Access. It listens on `127.0.0.1:9400` only and trusts nothing but the signed Access JWT
(RS256 against the team keys, issuer, audience, expiry and the email domain): no JWT gets 401, a bad one
403, unavailable keys 503; identity headers are ignored and stripped. ACL Hub verifies the same JWT on
`POST /v1/session {cf_access_jwt}` and returns the employee's key, so each employee sees only their Hub
assignments. Every employee gets their own ACL process with its own settings folder
(`%LOCALAPPDATA%\ACL-Web\users\<hash>`), port and per-start secret; the gateway never uses the owner's
`%LOCALAPPDATA%\ACL`, 8765 or 9090–9109. One machine-wide coordinator on `127.0.0.1:9450` decides how
many Multilogin profiles run at once, with a fair queue across employees and a configurable server ceiling;
a crashed process frees its slots, and the employee processes stop together with the gateway. Finished
profiles close after 15 idle minutes (windows left for review or with a problem after 60); memory pressure
closes the coldest finished profile first and never a review, problem or held window. If the coordinator
cannot start, the gateway does not start either. The gateway logs to `<web-root>\gateway\logs\gateway.log`
and each employee process to `logs\workspace.log` in its own folder (no tokens in either). Without the web-mode settings the desktop app
behaves exactly as before. Autostart: `packaging\windows\acl_web_task.ps1`; setup notes in
`deploy/acl-web/README.md`. Admin routes and the owner rollout are separate tasks (ACL-3183, ACL-3168).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2098).

## ACL-3242 — Hub: team lead role and per-lead buyer lists — 2026-12-12

The hub gets a third role, `team_lead`, and a personal list of watched buyers per lead
(migration `0011_lead_watch.sql`, soft remove). New endpoints: `/v1/my-watch`,
`/v1/company-buyers` and the admin `/api/watch?lead_email=`. A lead may read, assign and
remove accounts only for himself and for active buyers on his list; any other target gets
`403 not_on_your_list`. One exported check, `canManage`, decides this for every lead-facing
route. Admins may now set roles too. Not deployed: hub deploy is an owner step.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2242).

## ACL-3209 — CI runs the tests when only the tracker config changes — 2026-12-11

`scripts/acl_ci_scope.py` no longer treats `tracker/config.json` and `tracker/engine.json` as documentation:
tests read them (repository id, master adoption), so a PR that changes only them runs the full test shards.
Pure Markdown changes keep the docs-only fast path.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2209).

## ACL-3207 — The LP duplication polling test no longer fails on slow CI runners — 2026-12-11

The once-a-minute polling test of the LP duplication page (and its two sibling clock tests) moved the
page's fake clock before the page had armed its next status poll. On a slow runner the page armed it a
moment later, past the moved clock, so the poll came a whole period late and the test failed. The tests now
wait until the next poll is armed before they move the clock, and the polling test also runs with Chromium
slowed down 4×, the timing that reproduced the hosted Linux failures. The page itself was right: in real
time the poll fires on schedule. Test-only change.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2207).

## ACL-3194 — Blobless CI checkouts to cut Actions minutes — 2026-12-11

Every full-history `actions/checkout` in `ci.yml` and `windows-installer.yml` now adds `filter: blob:none`:
commits and tags stay (flow_version, merge-base, scope diff), old file contents are fetched only when
read. A clone of the repository drops from about 59 s / 916 MB to 7 s / 26 MB, which saves one to two
minutes on each of the jobs of every PR run (about 8-13% of the measured 14-day CI minutes). Jobs, check
names and gates are unchanged; release and delivery workflows are not touched.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2194).

## ACL-3178 — Remove several campaigns and accounts from the Builder at once — 2026-12-10

Tick campaigns in the Builder rail (the same ticks as for publishing) and press «Remove selected (N)». A
confirmation lists the campaigns by name and skips the cards of an account that is being built now, with the
reason. When every campaign of an account is ticked, a second question can also remove the account itself from
this country's Builder; «Hidden in builder: N · show» under the rail brings it back, and linking the account to
the country again («+ Account», the account map) shows it too. For 10 seconds «Undo» restores everything. The
account map, the Accounts tab, statistics and Meta are never changed; campaigns already created in Meta stay
there. [Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2178).

## ACL-3205 — Release badge git never asks for a GitHub login — 2026-12-11

Every git call of the dashboard's release badge and Update check now runs with
`GIT_TERMINAL_PROMPT=0`, `GCM_INTERACTIVE=never`, no `GIT_ASKPASS`/`SSH_ASKPASS` and an empty
`core.askPass`, the same as the update gate. Once the repository is private, a PC without a
stored GitHub credential gets a quick failed fetch and the usual "release unknown" badge
instead of a login window or a hang.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2205).

## ACL-3200 — A copy's number drops on the first edit after a reload too — 2026-12-11

After a page reload, changing a copied campaign's targeting (or another name parameter) left
"copy N" on the name until something else happened to rename the card first. The Builder now
remembers each restored copy's name parameters while it lays out the draft, so the first edit
drops the number at once. This race also made a Builder rail test fail on main CI at random;
the date in the name was not the cause. New tests pin the page clock and time zone (noon,
midnight, month and year boundaries) and cover the lazy-country path.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2200).

## ACL-3189 — LP duplication can run against the PROD automation — 2026-12-10

LP duplication (Limited_QA) now has an explicit environment: `ACL_LIMITED_QA_ENV=dev` or `prod`; anything else keeps
it off. DEV works exactly as before, byte for byte. PROD calls only `https://maragents.cloud/webhook/acm-prod-limited-qa`
and its `-status` path, sends only the `X-ACM-PROD-Token` header, never follows a redirect, uses `acm-prod:<request ID>`
as the idempotency key, and reads only its own variables (`ACM_PROD_TOKEN`, optional `ACM_PROD_LIMITED_QA_URL` that
must equal the fixed URL), so the DEV token never goes to PROD. `ACM_PROD_TOKEN` is DPAPI-protected at rest like the
other machine secrets, and a token echoed in an automation answer is hidden before it is shown, saved or logged. The
`requester_id` comes from the machine's PROD Campaign Manager list (`limited_qa_prod_requesters.json`, installed by the
owner, never in the repo); without a valid list PROD stays off, and an unlisted manager is refused before any call.
History stays one file: PROD rows are tagged, and a DEV request is never polled, resent or counted as a duplicate in
PROD. The `DEV` badge shows only in DEV. Release turns nothing on: every machine stays as configured until the
owner switches it (ACL-3190).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2189).

## ACL-3177 — the Keitaro link no longer depends on LP duplication — 2026-12-10

The account's Landings row has its own "Keitaro link" button. It works whenever Keitaro is configured on this
machine, whatever state LP duplication (the n8n DEV automation) is in: not configured, unconfirmed, failed or
unreachable. The landing URLs come from the newest ready LP duplication request of the account, or the buyer
types 1–10 URLs by hand. A later LP duplication result never replaces typed URLs; a "Use the URLs of …" button
offers them instead. Pressing again with the same account, country, landings, manager and tracking domain returns
the link already made instead of a second Keitaro campaign, also after a restart or from a second ACL process;
"Create a new link" makes another one on purpose. A new link fills the row's Tracking link field only when it is
empty (Save stays the buyer's); otherwise "Use this link" offers it. An unconfirmed LP duplication now says
whether the automation did not answer in time or could not be reached, shows the full request ID, and logs the
error class. The Keitaro routes and LP duplication sends run in their own thread pools.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2177).

## ACL-3167 — Rules tests no longer inherit an earlier app start's trigger subscriptions — 2026-12-10

Tests only, no product change. The dashboard startup subscribes the rules engine to every saved inventory
snapshot and new workbook for the whole process. On Linux CI a test that started the app earlier in the
same worker made the ACL-1822 rules page run a real evaluation ("statistics are not available"), so the
seeded suggestion lost its Apply button. Every test now starts without those subscriptions.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2167).

## ACL-3160 — Hub reports as tables with FTD from BI, /mtd and /alltime — 2026-12-10

The hub's morning digest now goes at 09:20 Israel time (was 07:00) as a monospace table: each operator (who launched) with the buyers whose accounts they launched on nested underneath, each with campaigns, ok, failed and FTD, and a total row. The buyer of an account is its BI owner (`CM_ID`); the operator row is the sum of its buyers. Jobs, active hours and problem runs fold into an expandable «Подробнее» under the table. FTD are BI deposits on the campaigns the manager launched through ACM, matched by account and ad set. Deposits without an ad set count by account and are marked `*`.

BI usually loads yesterday only in the evening. In that case the digest shows FTD for the last day BI has loaded, with its date. When yesterday loads, one short «💰 FTD · <day>» table follows, never more than once a day. The hub waits up to 7 days for a day, for example over a weekend. If BI never loads it, the bot says so once. If BI can't be read, the digest still goes and says `FTD: unavailable`. The digest has no month total.

/today and /yesterday use the same table. The new menu commands /mtd (month to date) and /alltime show it with FTD; /alltime says from which date BI data exists in the hub. The hub sets the bot's command menu itself, with every command the bot answers. The owner can send a test copy of the digest now with `POST /api/digest-preview`.

BI data arrives by push: `scripts/acl_hub_bi_push.py` (or n8n with the same SQL) reads BI read-only and POSTs FTD counts to the new `POST /v1/bi-ftd` (secret `BI_PUSH_KEY`). The window goes as several small pushes that fit the D1 limits of any Workers plan. The hub keeps no BI credentials. The new D1 migration is `0010_bi_ftd`.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2160).

## ACL-3138 — Repository names live in one place — 2026-12-10

No visible change for installs. The GitHub repository names (source, releases, team library) now come from one
setting, `src/github_repos.py`, ahead of the move to the company organization. After a rename, the source
installers (`Install ACL.bat`, `Install ACL.command`), the update gate and the release badge still accept the
previous name, so existing installs keep updating. A test fails on any new hard-coded repository name.
One deliberate narrowing for developer clones: the release badge now recognises the project remote by its exact
name (`https://github.com/…`, `git@github.com:…`, `ssh://git@github.com/…`), so an ssh host alias
(`git@github-work:…`), `http://` or `git://` remote is no longer recognised; the badge then simply does not fetch
release tags.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2138).

## ACL-3152 — Builder drawer keeps the chosen country after «+ Account» — 2026-12-09

After «+ Account in selected country» (or a country row's «+ Account» in the drawer tree) connected an
account and the page reloaded, the drawer foot came back on the country of the page that was open (the
one in the address bar) instead of the country the buyer had chosen. The load-time restore of the view
from the URL was taken for a navigation. Now the foot keeps the chosen country with the new account
selected; a later click in the sidebar or a hash change still moves it. The main view does not change.
A «+ Account» that connected nothing, or that the buyer left by going to another page, does not hold
the foot after a reload.
If the one new account turned out to be linked to another country, the foot says «<account>» was added to
<country>, not <chosen country>. Template-only change; no server restart, no Meta call.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2152).

## ACL-3148 — LP duplication shows tracking links, with a filter for your requests — 2026-12-09

The LP duplication page shows each request's Keitaro tracking link and its manager. A new "Show" filter
starts at the logged-in buyer's requests and can switch to another buyer, the buyer's team, requests without a
Keitaro manager, or everyone on this machine. The page always says how many requests are shown and offers
"Show everyone". The filter only hides rows: running requests are still followed and Retry still works. If the
managers cannot be loaded, or Logged as has no Keitaro manager, every request is shown and the page says why.
Only links made through ACL on this machine are listed; Keitaro is not called.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2148).

## ACL-3150 — Duplicated cards are highlighted until their first edit — 2026-12-09

Builder: a just-duplicated ad, ad set or campaign is tinted until its first edit. A copy drops its " copy N"
when you change a parameter its name is built from (targeting, OS, age, asset, creative type), unless it was
already published under that name or the new name still repeats another card's. Page change — reload the
dashboard page.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2150).

## ACL-3145 — Update finds the new version in your own folder — 2026-12-09

In-app Update now installs into, looks in and starts the current user's own
`%LOCALAPPDATA%\Programs\ACL`, even when the running ACL.exe came from another
Windows profile through an old taskbar pin; before, that update rolled back with
"ACL.exe of <v> is missing". The Update dialog warns when the running copy is
outside your own folder. After every successful update the desktop, Start Menu
and pinned taskbar shortcuts open the new own copy. Rollback texts name both
places without profile names.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2145).

## ACL-3130 — Meta "blocked content" names the link and stops the pile-up — 2026-12-09

When Meta refuses an ad as blocked content (subcode 1885260, or its "blocked by our security systems" words),
the Publish result keeps Meta's words for that ad and adds the link without its query (long numbers in the
link are hidden) and its domain, noting that ACL sends the tracker link. The next step is to check the link in
Meta's Sharing Debugger and use another domain or landing. The later campaigns of the same job whose link has
the same domain are not started and write nothing; their result says why. A campaign made only of Instant
Form ad sets sends no tracker link and still publishes. A transient answer changes nothing.
The stop message names the leftover campaign as published (a copy is not given a guessed copy name), its id
goes to the technical details, a leftover without ads says to delete it in Meta if it will not be
published again (ACL never deletes), and the double period is gone.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2130).

## ACL-3106 — A Facebook settings page no longer stops Publish as a security check — 2026-12-09

A Facebook settings or verification page open in the profile (Accounts Center two-factor, a 2FA setup page) no
longer sets a security-check hold during Open profile, so Publish is not refused on a healthy account. A real
checkpoint, two-step or hacked-protection page and Meta's checkpoint answers still stop it, and the error now says
where it was seen (a short address with no ids, or the Graph answer). The page script reads lock addresses from
the same table as Python. A password dialog on an Ads Manager page is no longer read as a logout.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2106).

## ACL-3131 — Identical campaigns in one form publish as "X" and "X copy N" — 2026-12-09

Two campaigns with the same name in one account form (for example two cards built with the same settings,
or a campaign dragged next to its twin) are no longer an error. When the cards are checked or published, one
of them gets the same "copy N" number as ⧉ Duplicate, saved with the card, so both pass Check plan and Publish
under their own names, also when only some cards are published. A card that was already published keeps its
name and number (the dragged-in or newly matching card gets the number), and an unpublished card loses the
number again once its name is unique. The drawer check shows each twin its own result. Older saved drafts are numbered the same way on the server, with a warning.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2131).

## ACL-3110 — «Use landing» searches for the campaign open in the builder — 2026-12-09

«Use landing» on a country's Landings statistics now opens the landing search, prefilled with
the row's Variant, in the Landings block of the account that owns the campaign open in the
builder drawer. It no longer switches to Manage or picks the expanded or the first account of
the country. The stats page stays where it is; the drawer opens at the campaign level with that
account's block unfolded. With no campaign open, or with a campaign of another country, a short
note says what to open first and nothing is searched or saved. A second press with the same
Variant does not start a second search; the picker's own Search button and Enter still do. The
old endless retry when a country's builder could not be loaded is gone.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2110).

## ACL-3108 — A dead neighbour dashboard stops blocking a warm profile — 2026-12-09

A warm profile kept by another dashboard process (for example a branch test server on port 8765) is no
longer refused with "kept warm by another dashboard" after that process has stopped. Opening and manual
recovery re-check the owner's process (pid and start time) at every refusal; a dead owner's record is
dropped and its leftover robot tab is closed by the next action, so no ACL restart is needed. A live
neighbour is refused exactly as before.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2108).

## ACL-3104 — Feed/Stories pairing by image/video size — 2026-12-09

A creative file without a `_post`/`_square`/`_story` marker now gets its Feed/Stories role from
its pixel size: 1:1 or 4:5 → Feed, 9:16 → Stories (1.5 % tolerance, the same as Check plan's pair
check). Files with the same creative number then pair like marked files, in the builder
(`Story: …`, the API Stories / Reels prefill) and in the RPA Crop step. A marker still wins over
the size; the same prefix wins before size; then the most pixels, the heavier file, the shorter
name. A size that cannot be read (WebP/AVIF, webm/mkv, a broken header) keeps the old behaviour.
The builder's creatives list reads sizes only for same-number files, at most 2 s per call, cached.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2104).

## ACL-3129 — Publish no longer stops on accounts with many creatives — 2026-12-09

Publish no longer stops with "The creative lookup is incomplete" on accounts with many creatives (or when Meta
answers the creative listing badly): it creates a new creative instead, and a rare duplicate creative is accepted
(owner decision 2026-12-09). An earlier creative is still reused only after the full content check. A retry an
hour later continues the same leftover campaign instead of making "copy N+1" when only the builder's start hour
moved (same day, whole hour, start still ahead, not Lifetime); the result says "keeps the start HH:MM from the
earlier run".
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2129).

## ACL-3124 — Keitaro links carry the Facebook parameters — 2026-12-09

Deposits arrived without the ad set and the ad because ACL published bare Keitaro links. Generate now
returns the Keitaro link with the Facebook parameters (`utm_source={{site_source_name}}…&adset_id={{adset.id}}&ad_id={{ad.id}}…`),
Save link stores the full link and shows it in the field, and publishing adds any missing parameter to the
website link (no duplicates; Instant Form and other links stay as they are; Check plan says when ACL added
them). A Keitaro link whose `adset_id` or `ad_id` holds something else is now an error in the pre-flight audit.
On the first start after the update ACL repairs bare Keitaro links saved in the account map and in the Generate
records, keeping a `.acl3124-<time>.bak` copy of each changed file. Live ads are not changed.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2124).

## ACL-3121 — Several primary texts with no headline are not blocked — 2026-12-09

A Website ad with several primary texts and no headline is no longer blocked, both with a Stories / Reels
file and in an ad set with several ads. It goes as the placement-labelled feed with exactly one empty
headline carrying both labels, the shape Ads Manager sends for an ad without a headline (ACL-2584). Check
plan, the server plan and the write policy (and its page mirror) agree; the only note for this case is the
grey "Some placements show only the first texts". The `feed_texts` rule is now only the Instant Form warning.
If Meta refuses the creative or the ad of ad N, Publish shows "Ad N: Meta: …" with Meta's own words, even
when the error catalog knows the code; other stops keep their lines. A PAUSED owner run of this shape follows
delivery.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2121).

## ACL-3112 — Target root domain falls back to the account's last used domain and warns on the source domain — 2026-12-08

When an account has no saved domain and no workbook mapping, the Generate panel now fills "Target root
domain" from that account's newest successful Limited QA request on this machine and says "Last used
for this account."; the first accepted send saves it on the account. An empty field explains that the
copies go to the account's own root domain, not the source landing's. Typing the source landing's
root domain shows a warning but never blocks "Create landing pages".
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2112).

## ACL-3111 — Campaign Manager follows Logged as; Keitaro link has its own manager and a free tracking domain — 2026-12-08

The Generate panel and `/limited-qa` now preselect "Logged as" instead of the machine's `.env` owner.
The Keitaro tracking-link step has its own Campaign Manager select, so a request sent with the wrong
manager still gets its link in the right groups; the link stores and shows that manager, and the
request's n8n/Jira requester is unchanged. Manager 1106 has no Keitaro setup and gets a clear refusal
instead of another team's groups. The tracking domain can be typed, pasted or picked from every active
Keitaro domain (own team first); unknown text is refused in the panel and the server re-validates.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2111).

## ACL-3080 — Type ad texts in the card; several texts next to other ads — 2026-12-06

The ad card has a Library / Type switch. In Type mode the person types up to 5 primary texts, 5 headlines
and 5 descriptions as independent lists, plus a Text name for the ad name (filled from the first text when
left empty). Typed texts go only through the API backend; the RPA backend keeps the Type button off and Upload FB
refuses them by name. Old
drafts and library cards keep exactly the same fields. A typed Ad 1 gives all its headlines and
descriptions to ads 2+ of the ad set (ACL-2406), on the page and on the server alike.
A Website ad set with 2+ ads no longer refuses an ad with several texts and one file (the old
"texts_dynamic" check is gone): the ad goes as the placement-labelled feed with one file carrying both
labels, and the ad set is not Dynamic Creative; such an ad needs a headline. Live acceptance on a PAUSED
owner run is pending. An ad set with a single ad keeps Dynamic Creative. Manual placements of only Feed or
only Stories / Reels publish the first text, headline and description with a note (Website and Instant
Form without a Stories / Reels file), and Check plan notes that Stories / Reels show only the first texts.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2080).

## ACL-3100 — Landing copies: BI account name to n8n, failure reason and Jira link — 2026-12-07

The DEV Limited_QA request now sends `facebook_account` as the BI account name without "Facebook"
— the same name Keitaro uses (`KLD_BFM_080 Chile` → `MKTOBFM080`, `Doc533 EC` → `Doc533`,
`Doc 659 - <name>` → `Doc659`); free-text names without a code are sent as before. The saved request keeps the dashboard label, so the busy guard, the panel's own requests
and the Keitaro alias are unchanged, and Retry resends the stored body with the same idempotency key.
A finished request in the Generate panel and on `/limited-qa` shows "Jira: MAR-… · status" (a link only to
`https://<site>.atlassian.net/browse/<that key>`), n8n's reason overall and per source, and, when n8n gave
no reason, the Jira task and request to ask about instead of "Contact support".
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2100).

## ACL-3101 — Keitaro alias is the BI account name — 2026-12-07

A new Keitaro offer link for a `KLD_BFM_xxx` / `KLD_BFL_xxx` account now carries the account's BI name
(`KLD_BFM_080` → `alias=FacebookMKTOBFM080`), and the offer and campaign names use the same alias, so BI
joins the landing traffic to the account's spend. The name comes from the account-name rules file
(`account_names.bi_name`); one account under two names gets one alias. A letters/digits tail after a
code with a digit is dropped (`Doc533 EC` → `FacebookDoc533`; `Main 1` stays `FacebookMain1`, so
different accounts never share an alias). Doc accounts and canonical names are unchanged. Without
the rules file the link is still created with the previous alias. Existing Keitaro offers keep their alias
until they are fixed by hand.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2101).

## ACL-3094 — Stats workbook removed: statistics only from BI and the local archive — 2026-12-07

ACL no longer reads the Excel stats workbook (`cursor example.xlsx` / `FB_STATS_EXCEL`).
The report comes from BI and the local stats archive; without BI the dashboard shows the
saved days with "BI is not connected on this computer — showing saved days.", and with an
empty archive the "Connect statistics" sign-in. Rows an older ACL imported from the
workbook stay and are shown as "Saved history". `FB_STATS_EXCEL` and
`FB_STATS_SOURCE=excel` are ignored and left in `.env`; a machine that ran on
`FB_STATS_SOURCE=excel` has no saved days and gets the sign-in screen. The
"Stats workbook" field, the installer parameter, the doctor check and the workbook-only
scripts (`run_morning.py`, `run_upload_interactive.py`, `run_analysis_then_upload.py`,
`run.py analyze/morning/upload-bridge` and others) are gone. History for a VPS or a new
computer: copy `bi_stats_archive.sqlite3` once (docs/runtime/DELIVERY.md).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2094).

## ACL-3090 — Installer CI test fails fast on a hang and keeps its evidence — 2026-12-07

The Windows installer test (PR checks and the release build) now runs as six separate
steps: install, installed bundle start and stop, launcher and token protection, stop
server, repair and uninstall, each with its own time limit. Every program the test starts
has a time limit; on a timeout the step prints the process tree, disks, memory, CPU,
Defender state and log tails, stops the hung programs and fails with a clear `TIMEOUT`
message. The installer logs and a final snapshot are kept as a build artifact even after a
failure. Each step reports its own `TIMEOUT` before GitHub's step limit, including the
health, REST and file-wait loops. The bundle check fails if its port is already taken or if the
dashboard survives its stop, and the stop-server step checks that port 9090 is free.
Releases of older versions still run their original test. The app itself is unchanged.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2090).

## ACL-3085 — Builder rail: ⧉ Duplicate on every campaign row; copies are "… copy N" — 2026-12-07

Every campaign row in the builder rail now shows ⧉ next to ×. One click copies the campaign with
all its ads into the same account, right under the original, without opening or ticking the row.
A copy inside the same account (rail ⧉ or the card's "⧉ Duplicate campaign") is named
"<name> copy N" from a hidden copy number: editing the copy's targeting rebuilds the name and keeps
the number, renaming it by hand drops the number, and a copy of a copy continues the count. Before,
the copy had the same name, so Check plan refused both campaigns and the copy could reuse the
original's cached verdict. The same-name warning now says that Check plan refuses both instead of
promising to combine them. Page change — reload the dashboard page.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2085).

## ACL-3083 — Tracking link works for "DocNNN - Name" accounts — 2026-12-07

"Create tracking link" uses the account code as the Keitaro alias for accounts named "<code> - <name>" (e.g. FacebookDoc659). Every alias that worked before is unchanged. An account name that still can't become an alias gets an error naming the account and the problem instead of "Facebook account is required".
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2083).

## ACL-3081 — Generate and LP duplication show steps and elapsed time while landing pages are created — 2026-12-06

While a Limited_QA request runs, the Generate panel and the LP duplication page show its steps:
Sent → Jira MAR-… (with the live Jira status) → "Creating landing pages · 0:47 elapsed · usually
1.5–2.5 min" → Done. The usual range comes from this computer's own finished requests (at least
three in the last 30 days); after its upper bound the line says "taking a bit longer than usual".
When the automation sends a stage, that stage is shown instead. Status is checked every 15 s at
:07/:22/:37/:52, just after the automation's once-a-minute check, and ACL asks the automation at most
once per 10 s per request however many panels or tabs are open. Limited_QA reads no longer run in
the dashboard's event loop or in the pool shared with Keitaro, JCloud and Check plan, and a damaged
request history no longer breaks the request list.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2081).

## ACL-3075 — FacebookMKTOBFMnnn and KLD_BFM_nnn are one account — 2026-12-06

An account of the BFM series is listed under two names, `FacebookMKTOBFMnnn` and
`KLD_BFM_nnn`. ACL now knows they are the same account, as it already did for the BFL
series: `FacebookMKTOBFM034` in a country builder finds the machine-map row of
`KLD_BFM_034` (ad account, profile, tracking link) instead of "Account not in
ad_account_map.csv", and a tracking link saved under one name is kept in that same row.
Where the map still has a row under each name and they name different ad accounts, the
account card says so, and Check plan warns ("One ad account in the account map") with both
ad accounts and the row publishing uses — the row with the account's own name. Only when the
account has no row of its own and two such rows disagree does Check plan stop that account,
and saving it is refused, because ACL cannot tell which row to use.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2075).

## ACL-3044 — Check plan: a start time in the past is moved forward with a note, not refused — 2026-12-06

A start that has passed no longer stops the campaign, for Daily (ad account time zone) and Lifetime (Israel time), today or any earlier day. Publish moves it to the next quarter hour at least 5 minutes ahead and says so in the result ("the start 2026-12-01 09:00 (Israel time) had passed; moved to 14:45"). The builder and Check plan show a warning "Start … has passed; Publish moves it … (about HH:MM)" and do not rewrite the date; Daily uses the ad account time zone when the page knows it, otherwise the browser clock. The end and the Lifetime total budget stay as entered: an end at or before the moved start is an error naming both times, and the budget minimum counts the shortened period. A repeat or resume finds the earlier campaign instead of "copy 1". The Check plan cache does not keep a moved row and does not serve a verdict once its start may have passed. Python and page changes — restart the dashboard after release.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2044).

## ACL-3043 — Check plan: a restricted ad account is a warning, only a disabled or closed one blocks — 2026-12-06

Check plan and the publish job now judge the ad account status the same way as Publish all,
through one shared table (`src/fb_api/account_status.py`). A restricted or under-review
account (unsettled payment, grace period, risk review, pending settlement) or an unknown
status shows a warning on that account's campaigns and publishing goes on; Meta refuses by
itself if it cannot publish. Only a disabled or closed account (status 2, 100, 101, 202)
blocks, and the error now carries Meta's reason (for example `CLOSED, reason PERMANENT_CLOSE`).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2043).

## ACL-3042 — Check plan names who stopped the plan — 2026-12-06

The "Meta plan check" line of the Check plan card now says "Plan check stopped" when ACL itself stopped the plan
(plan rules, draft errors, targeting that could not be checked, Graph stops that do not judge the plan, a failed
check). "Meta refused the plan" is kept only for a real Graph API error and now ends with Meta's code and subcode.
Statuses and the Publish gate are unchanged; the server sends `refusal` with each dry-run row and the labels live in
the rules table (`preflight_rules.json`).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2042).

## ACL-3073 — Generate: no greyed-out button, duplicate request or hidden landing copy — 2026-12-06

In a country builder that is built when opened, Generate stayed greyed out; it now works
there too. Pressing "Create landing pages" again for the same account, domain and source
landings no longer sends a second request: the panel says "Already sent — continuing with
request …" and shows the original (a request with no answer from the automation is retried
under its own ID). While the account has a request in progress the button waits; a request
the automation never confirmed (the app stopped mid-send) no longer holds the account and is
resent by pressing again. Requests from the LP duplication page without an account are always
sent. When a
later request fails, the finished copy above it keeps its links and the Keitaro step. For
a Lions manager the tracking link no longer stops at "No Keitaro traffic source matches the
manager's network": Keitaro names his source Facebook-Gray, so it is now set explicitly.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2073).

## ACL-3068 — Facebook security-notice tab no longer stops Check plan — 2026-12-03

A profile tab on Facebook's security-notice page `facebook.com/hacked-protection/details/`
(opened from a notification; the account works there) was taken for a checkpoint, so
Check plan and publishing stopped healthy accounts with "Facebook security check". That
page is no longer a stop; other `/hacked-protection`, `/checkpoint`, two-factor and
login pages still are. A hold already written for it ends on the next Open, Check or Publish.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2068).

## ACL-3065 — Lions and Pumas managers and one more CM in "Logged as" — 2026-12-03

BI rows with `CM_ID` 1101, 1104, 1109, 2101 and 2102 were dropped because
`config/bi_cm_map.json` had no entry for them, so these buyers were missing from the
selector. Added five Campaign Managers
from the Keitaro manager table (same codes as BI `CM_ID`); other names are unchanged.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2065).

## ACL-3056 — Limited_QA sends the backend's requester_id values — 2026-12-03

The DEV backend identifies the Campaign Manager by values such as `first.last`, not
by the name shown in the stats. ACM keeps the same selector and now sends the
backend value; a manager without one is refused before any upstream call.
A DEV token stored DPAPI-protected in the machine settings is now decrypted;
before, the encrypted text was sent and the intake rejected the request.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2056).

## ACL-3045 — Keitaro tracking link from the Builder's Generate panel — 2026-12-02

The account's Generate button (active only when LP duplication is configured for DEV)
creates landing page copies through the existing Limited_QA integration, then one
Keitaro offer per created landing and one campaign with equal shares on a chosen
tracking domain. The asset picked in the JCloudFront filter is kept with the landing.
Needs `KEITARO_API_URL` and `KEITARO_API_KEY` in the machine environment.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2045).

## ACL-3019 — Campaign Manager selector for DEV Limited_QA requests — 2026-11-30

Brings the DEV-only LP duplication page from ACL-2894 onto main and adds a
Campaign Manager selector. The chosen CM is sent as `requester_id`, and the
DEV backend maps it to the Jira Reporter. The list is the stats CM column and
defaults to the logged-in buyer. Unknown CMs are rejected before any upstream call.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2019).

## ACL-3052 — Bulk-added accounts find their Multilogin profile under the other name prefix — 2026-12-02

Accounts added in bulk under the workbook name (for example `FacebookMKTOBFLJ33`) did not get a Multilogin profile, because the profile is named `KLD_BFL_J33` and the search looked only for the exact typed name. Home then showed their stats but no **Open profile**. Bulk add now also looks for the name under the other prefixes of the explicit name rule (`config/account_name_rules.json`). When the dashboard starts, map rows that have no profile and fall under a name rule get their single matching profile linked once from the Multilogin catalog; no profile is opened and nothing is read from Meta. Rows that already have a profile, names outside the rules, and names with several matching profiles are left as they are.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2052).

## ACL-3050 — Open profile clears a stale Facebook lock — 2026-12-02

A "Facebook locked" row now clears itself once none of the profile's tabs is on a Facebook checkpoint
page any more. Open profile, Check and Publish all do this, so Retry is no longer needed after the check
was solved or the campaign was published by hand. A tab still on the checkpoint keeps the lock. Holds
that come from a Meta API code (for example "confirm this account") still need Retry.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2050).

## ACL-2782 — Compact status line instead of the OUTDATED box — 2026-12-01

The saved-report state is one short line in the header status line (age, why it is not rebuilt yet, names and counts of publishes, errors in red); the big red box and the red page frame are gone.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1782).

## ACL-1822 — Rules Decision flow, review and human Apply/Undo — 2026-10-23

The Rules workspace presents the rule list and Split editor, Scope → Evidence →
Conditions → Action cards, assigned-object verdicts and reasons, an explicit Review
step and S1 stop-loss / S3 scale templates. Disabled, Observe and Suggest remain
the available modes; Automatic stays disabled until the rules executor task.
Country campaign tables expose the Rules cell and object inspector.

Apply and Undo use the existing human command preview, confirmation and read-back
flow. Undo restores the previous value from the saved, verified original command,
including currency units for budgets. It never trusts an older evaluator's value.
The local Rules API only prepares the inverse request and records a matching new
command result. Unknown undo results remain uncertain; they are not retried or
labelled Undone. Original and undo operation IDs stay in the journal. Backend,
loopback, owner, exact object/value and operation-reuse guards are retained.

Refresh preserves the current SVG navigation and Forms view alongside Rules.
The portable seed-escaping regression has a narrow JSON-data annotation rather
than moving the Rules tests into a Windows-only selection.

Offline full-dashboard regressions exercise both UI entry points in both themes
and at four widths, separate Apply/Undo confirmations, Cancel, verified status and
budget restoration, and no implicit parent activation. All command writes in these
tests use synthetic FakeMeta; no real advertising calls are made. The original
ACL-1816 evaluation-engine dependency remains separate and must complete its own
review, integration and delivery.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/822).

## ACL-3036 — Accounts row profile search looks in every Multilogin workspace — 2026-12-01

The profile search on an account row in Accounts used to look only in the Multilogin workspace selected in the Add block (slot A by default), so a profile that lives in the other workspace (for example KLD in slot B) was reported as "not in Multilogin". It now searches both connected slots, shows the hits from both, and saves the slot the profile was found in as the account's Multilogin instance.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2036).

## ACL-3031 — Bulk-added accounts link their profile and ad account — 2026-12-01

After "Add accounts to my map", every added account gets ready to launch by itself, one after another: the Multilogin profile with the same name is found in the catalog and linked; the profile is opened once and its ad accounts are read from inside the profile (its own session and proxy). One ad account is written automatically; several (or an unreadable list) are offered as a choice on that account's line. Each line shows Profile, Ad account and Page; a problem on one account stays on its line. Before this, bulk-added accounts failed to publish with "ad_account_id not mapped in ad_account_map.csv".
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2031).

## ACL-3030 — Check plan: no false headline error for one text with a Stories / Reels file — 2026-12-01

The Check plan no longer blocks an ad with one primary text, a Stories / Reels file and no headline: such an
ad now goes out with one empty headline, as Ads Manager sends it, instead of an empty headline list that the
write policy refused. The rule "Headline needed: several texts with a Stories / Reels file" now blocks only
what the publisher refuses itself: a Website ad with several texts, a Stories / Reels file and no headline
(an Instant Form ad only gets a warning). The in-profile write helper accepts the same single empty headline.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2030).

## ACL-2517 — Builder lazy video not needed — 2026-12-01

Builder video previews already load no video until Play is clicked (ACL-2662), so the old lazy-video snapshot is dropped; a test locks this in.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1517).

## ACL-3023 — Lifetime hours default to 15:00–02:00 every day — 2026-12-01

The builder's Lifetime hour grid now ends up as the team norm, 15:00–02:00 Israel time on all 7 days,
without a click. A new Lifetime card starts with it; a grid loaded from a draft, Reuse or a copy is shown
as the norm when it is empty, differs between days or is the old 15–01 pattern. The plan applies the same
rule right before publish. The same hours on all 7 days, and any grid the buyer edits by hand, stay as set.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2023).

## ACL-2672 — Light dashboard: a country's builder is built when it is opened — 2026-11-28

The page no longer renders every country's builder at load: a country without saved drafts shows only its account rows, and its builder (`/builder-panel`) is built on first open, on the first action in it, or as soon as saved drafts exist for it. Drafts are never read from an unopened country as empty, so saving can only keep or add campaigns. [Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1672).

## ACL-3015 — One ad account number may sit in several map rows — 2026-11-30

Saving an ad account number no longer fails with "This ad account is already linked to …". An account whose Multilogin profile was replaced keeps its cabinet, so the same number can now be in more than one row (each row keeps its own profile). The check is also gone from "Assign accounts to…": an account found by name is assigned even if another row has the same number. An unreadable number is still refused.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2015).

## ACL-3007 — Rename any builder name by double-click — 2026-11-30

The "Optional: your own name" field is gone: double-click a campaign or ad set name (in the editor or the tree) to edit it in place; Enter or leaving the field saves, Escape cancels, empty restores the auto name. The own name is still stored in `name_override`, so drafts and publishing are unchanged.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2007).

## ACL-3012 — Home: add accounts to my map in bulk on every machine — 2026-11-30

Without the hub owner key, Home now shows "Add accounts to my map": paste `name, PE` lines (optional `act_…`), Check, Add. New accounts go into this machine's `ad_account_map.csv` and under their country on Home; nothing is sent to the hub. With the key, "Assign accounts to <buyer>" is unchanged.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2012).

## ACL-3011 — Connections shows the signed-in Google account and Sign out — 2026-11-30

The Connections dialog now says "Signed in as <email>" (or "Not signed in"), offers "Sign out" that forgets only this computer's saved Google sign-in, and shows "Switch account" while signed in.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2011).

## ACL-2527 — Instant Form ads: "See details" button is form-only everywhere — 2026-11-28

The "See details" button (`SEE_DETAILS`) is offered only for Instant Form ads; the builder's general button list no longer includes it, so website ads cannot pick it. Supersedes the ACL-2056 fragment (PR #1410).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1527).

## ACL-2056 — Instant Form ads: "See details" button — 2026-11-04

Instant Form ads can use the "See details" button (`SEE_DETAILS`). It is the last option, so "Learn more"
stays the default, and it is not offered for website ads. The value is not in Meta's docs (seen on buyer ads),
so it has its own registry rules `acl2056.*`; the documented rules are untouched. Added tests that a form ad
carries the Page's Instagram account (link, video, form created at publish) and that a Page without one is
refused before any write. Several primary texts on a form ad are a separate task.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1056).

## ACL-3003 — ACL-2640 browser tests: end the fixture read on the server, not only in the page — 2026-11-30

The flaky ACL-2640 row tests cleared the read only in the page; on a slow CI runner the expand's queued answer arrived later and drew "reading it now" again. The test now drops the account from the fixture queue and reads the state again; a regression test makes that answer late on purpose, and a timeout prints the row's text and DOM.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2003).

## ACL-2979 — Publish open: start the next profile as soon as the previous tab answers — 2026-11-30

The start-turn and memory waits of queued publish jobs now wake on an event (tab answered, profile forgotten, queue slot released) instead of a fixed 2 s tick; the 2 s stays only as a safety net.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1979).

## ACL-3004 — Test order-dependence: RAM ceiling test after the BI revision test — 2026-11-30

The RAM ceiling test no longer inherits `ACL_MAX_PARALLEL_PROFILES` from the machine `.env` that importing `src.web.app` loads into `os.environ`; test-only change.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2004).

## ACL-3001 — Update: record why the helper could not start or the dashboard did not stop — 2026-11-30

`last_update.json` and the log now keep the real Windows error (class, WinError/errno, whether ACL.exe exists) when the update helper cannot start, and the wait time plus the holding process (pid, exe name) when the dashboard does not stop; the page line shows the short error, and the diagnostic bundle includes `updates/last_update.json`.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2001).

## ACL-2977 — Open profile tells already open, attached, opened and opened by hand apart — 2026-11-29

Open profile now says "Already open; attached." for a running profile the dashboard just took, keeps "Already open in Multilogin" for one it already held, shows "Opened in N s" with the time of the open, and adds "Nothing was changed." to the opened-by-hand refusal.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1977).

## ACL-2980 — Open profile: no full folder walk when another profile is open — 2026-11-29

When another profile's browser is open and this profile has no local folder, the local lookup no longer walks all profile folders (about 11 s); it uses the known folder layout only.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1980).

## ACL-2975 — Open profile: notice a closed profile within one second — 2026-11-29

The closing-profile waits look at the local process every second instead of every 2 to 3 seconds (same total limits), and the wait is its own `closing_wait` step in the `profile.open` event.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1975).

## ACL-2994 — ACL-2640 browser tests wait for the settled status line — 2026-11-29

Every row status read in the ACL-2640 Home row tests now waits for its final text with `wait_line()` first, removing a CI race. Test-only.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1994).

## ACL-2974 — Open profile says "Multilogin is not running" — 2026-11-29

When the Multilogin app refuses connections on every running-list address, Open profile stops at once with code `mlx_not_running` and an English sentence on that account only; nothing is started or retried.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1974).

## ACL-2973 — Record why Multilogin refused a start — 2026-11-29

`fb_api_mlx_start` now carries the slot and MLX's own HTTP status and error code on a failed start (never free text), and failures can be summed by slot from the local journal.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1973).

## ACL-2984 — Stable ACL-2640 zero-campaigns row test — 2026-11-29

The test now waits for the row's final status text before checking the one-line layout, instead of reading it before it settled.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1984).

## ACL-2972 — Open profile event names every wait — 2026-11-29

The per-open `profile.open` event now names memory wait, start turn, slot wait, lease, folder lookup, MLX start, register and the tab-lock/status-queue looks, plus the first local look, the start attempt and, on a failed start, the MLX status and error code. Clocks only; no new calls or waits.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1972).

## ACL-2978 — Read open checks the proxy only in the account's own Multilogin slot — 2026-11-28

Reads now ask the proxy gate about the account's own slot (A or B) instead of both, saving one request on a gate cache miss for slot B profiles; an account with no known slot still asks both.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1978).

## ACL-2971 — Open profile: scan only Mimic processes — 2026-11-28

Finding a profile's browser reads the command line only for Mimic/MLX processes, and looks up the profile folder only when needed, so the local scan takes milliseconds instead of seconds.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1971).

## ACL-2640 — Home account row: no-campaigns line and Open profile status — 2026-11-28

An expanded account with no campaigns read now shows one line ("No campaigns read yet for this account" and the reason when known) instead of an empty table with scrollbars; Open profile and its status line stay inside the account cell, and an already open profile says "Already open in Multilogin - switch to its window".
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1640).

## ACL-2638 — Header version badge compares with the latest release — 2026-11-28

The header badge of a source build now shows the latest release name when equal, "+N tasks not in release" (tooltip lists ACL ids and titles) when ahead, "release <name> + ACL ids" for test builds with extra task branches, and "release unknown" when the release cannot be read; the `stage` comparison is gone.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1638).

## ACL-2650 — Rejected ads on campaign, ad set and account rows — 2026-11-28

Campaign and ad set rows show a neutral "N rejected" badge (tooltip names the ads and Meta's reason), the account row shows the total, "ads not read" appears when the ad level was not read, and clicking the Alerts header lists rows with rejected ads first. Information only: no account colour change, no publish block, no extra Graph calls.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1650).

## ACL-2649 — A stale restricted status no longer keeps an account yellow — 2026-11-28

A heavy status (restricted, disabled) older than 24 h (6 h when it came from page text) is shown as unknown, dim, with its date; any newer API read replaces a page status; Open names why its status read did not start (already running, queue paused until a time).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1649).

## ACL-2787 — Use Facebook Page for a Page without Instagram — 2026-11-19

Check plan and publish now press the native "Use Facebook Page" control once per Page when the Page identity is `none`: a new unsaved ad is opened in the account's own browser profile, the "Instagram profile" block is checked to show exactly that Page, the control is clicked, the tab is closed (Meta may keep a leftover draft: pending owner decision), and the identity is read again, once per Page per run. Nothing is published; any failure keeps the existing manual message on that account's row.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1787).

## ACL-2605 — Source-vs-account comparison in the diagnostic bundle — 2026-11-27

The Windows diagnostic bundle now includes `source_vs_account.json`: saved source spend versus saved account readings for the default period, built only from files already on the machine, with ids masked.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1605).

## ACL-2788 — Control Center Refresh button pulls batches from the old event log — 2026-11-27

The Control Center now has a Refresh button: the Hub fetches new batches (up to 30 per press) from the old event log and ingests them, so machines that are not yet updated show up too.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1788).

## ACL-2634 — Null-safe waits in the dashboard browser test — 2026-11-27

The `.amap-campaigns` wait predicates in `tests/test_acl2063_dashboard_browser.py` no longer throw while the table re-renders, so the test stops failing at random.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1634).

## ACL-2572 — Builder shows partial publish progress and next action — 2026-11-27

The builder result of a partly created campaign now lists what was already created (Meta ids as copyable text), the stage that stopped or is unknown (never counted as created) and the plain next action; a fully created campaign looks as before.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1572).

## ACL-2950 — Hub sync places assigned accounts under their country on the buyer's Home map — 2026-11-27

Accounts synced from the hub carried their country only into the machine's account map, while Home groups by the links store, so a buyer saw every assigned account under "Available accounts". After each sync every hub account with a country is now placed under it (an existing group's spelling is reused, so "SA" and "Saudi Arabia" stay one group). An account the buyer already placed is never moved, links are never removed, accounts removed from the hub are skipped, and a write failure never fails the sync. Accounts synced earlier are placed on the next sync.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1950).

## ACL-2945 — Assign accounts: add accounts missing from the map by name and country — 2026-11-27

In the "Assign accounts to…" block a line can now be "account name, PE" (optionally with an `act_…` number). An account that is not in this machine's map is added to it under its country and assigned to the buyer selected in "Logged as"; Check shows "Will be added to Peru". Unknown country codes stay "Not found" with the code named.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1945).

## ACL-2939 — Targeting refusal notes per campaign — 2026-11-26

A Meta refusal of an optional targeting search is now shown only on the campaign that hit it (or reused that lookup from the cache), not on every later campaign of the run.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1939).

## ACL-2938 — Targeting: re-check old warm cache entries — 2026-11-26

A saved term match from an older release whose name differs from the term (e.g. 'apple' → 'Apple (fruit)') is now looked up again under the current ambiguity rule; entries that still pass keep working and confirmed terms are untouched.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1938).

## ACL-2932 — Detailed targeting: no silent pick between different meanings — 2026-11-26

A term with several possible meanings (for example 'Apple (fruit)' and 'Apple Inc.') is now removed as ambiguous with a "several possible matches" note, each campaign shows only its own targeting notes, and "no match" is used only when no candidate passed.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1932).

## ACL-2933 — Builder: same hours every day past midnight — 2026-11-26

The Lifetime hour grid lost the nights after Friday and Saturday when 00–02 was ticked on weekdays only.
A new "Every day from … to … — Set hours" line sets the same hours on all 7 days (an end before the start runs into the next day),
and a note under the grid names the days whose hours differ.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1933).

## ACL-2925 — Check plan resolves detailed targeting by itself — 2026-11-25

Near matches are used and remembered without a Confirm press; terms Meta does not know are dropped from the request for that account (library and draft keep them), each with an info line.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1925).

## ACL-2907 — Team library shows the real network reason — 2026-11-24

"GitHub is unreachable" in the team library now names the cause: certificate verification failed, proxy refused, connection refused, DNS lookup failed, timed out, or other: <reason>. The text reaches the Target library, Ad titles and Forms banners, the Add error line and the diagnostic bundle's library line. No token, URL or header is included. The library and the update path share the same TLS trust (plain urllib, system store; no custom SSL context in either).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1907).

## ACL-2687 — No ACL call budgets for account reads and publishing — 2026-11-24

Owner decision 8 of the ACL-2668 audit: ACL sets no call budget of its own. An account read no longer stops after
24 Graph calls (`ACL_FB_API_MAX_CALLS` is no longer read for account reads), so the `call_budget` stop of a read is
gone. A publish run no longer has a per-campaign budget (250, floor 150, `ACL_FB_API_CREATE_MAX_CALLS` removed): a
large campaign is not refused up front with "split it", and large videos are uploaded in chunks without the
budget-driven compress fallback (the ACL-2644 rule to compress every video above 500 MB is unchanged). The 1 s
minimum pause between read calls stays. Meta's own rate-limit answers keep being a per-account cooldown. The small
caps of other actions (on/off commands and their chunks, Page, pixel and form reads, the account pre-check) are unchanged.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1687).

## ACL-2896 — Builder Pages and Pixel no longer stay on Loading behind profile reads — 2026-11-24

Cached-only answers for the builder (`/api/account-pages` and `/api/account-pixels` with
`cached=1`, and `/publish-plan/cached`) now run in their own small thread pool
(`acl-cached`) instead of the shared default pool, where Check plan, profile
connections and Page/form reads wait for a profile and could fill every worker.
Refresh pages / Refresh pixels (and clicking the field) now start a real read even while
the cached-only request is still pending; a read already in flight is still not duplicated.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1896).

## ACL-2890 — Update never refused for reads; waits for publishing on the release path — 2026-11-24

The installed ACL.exe Update path (`_apply_release_update`) already follows owner decision 11
since ACL-2668/ACL-2684 (release 2026-11-23.1880): a running read never blocks Update, a running
publish job queues it ("Update starts after publishing finishes") and it installs by itself once
the job ends. The buyer who saw "Wait for browser reading to finish" was on an older build. Added
tests for a job that starts during the download (queued, then installs) and a guard that the old
409 busy refusals do not come back.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1890).

## ACL-2682 — One account's problem marks only that account — 2026-11-24

A rate limit, policy block, used-up call budget, logged-out profile or frozen tab on one account now marks only that account's row; a checkpoint stays its own profile's hold (ACL-2653). Reads of the other accounts go on. The whole machine pauses only for Multilogin problems, the API backend being off, or the shared machine state being unavailable. Per-account stops saved by older builds (queue store, `state.json`, attempt rows) no longer halt anything after the update.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1682).

## ACL-2549 — A problem tab and window stay open at the end of a job — 2026-11-12

Part C of ACL-2091. The robot no longer closes the tab that shows a checkpoint, a login page or a Meta block: it only stops driving it (`PageTab.leave_open`), so the buyer can solve it there. This holds on the warm path, the cold read and the cold publish; a frozen tab is still dropped, and a token-only logout (page still on Ads Manager) is not treated as a login page. The warm chip now says "Security check" for a checkpoint instead of "Logged out". A publish job that ends on such a problem keeps the profile window whatever `ACL_KEEP_PROFILES_OPEN` says, shows the reason line and next step (`profile_problem`) instead of "Nothing was written". Like a kept convenience window (ACL-2686), a window kept for a problem (publish or read) takes no slot and makes no other account wait; it is never closed by idle time, and a job that did not start the profile frees its slot as before. The next job on that profile (Retry) takes the window over. A profile closed on purpose by the automatic resume is not kept. Nothing closes a tab with a problem and nothing polls.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1549).

## ACL-2867 — Installer no longer asks for an Excel stats workbook — 2026-11-24

The Windows setup wizard no longer shows a Stats workbook (Excel) picker, its help text or its validation, and the readiness check no longer needs a workbook. Without BI sign-in setup finishes with no accounts; they are connected to profiles later on the Accounts screen. `FB_STATS_EXCEL` is no longer written unless given. `acl_doctor.py` treats the workbook as informational: with BI connected it reports "Stats source: BI", without BI and without a workbook it warns clearly but does not fail. `docs/SETUP-NEW-PC.md` no longer asks for `cursor example.xlsx`.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1867).

## ACL-2883 — Landing preview shows the real page as a thumbnail — 2026-11-23

The hover preview of a landing in the builder now loads the landing with its own origin, so landings that depend on their own scripts show the real page instead of their error page. The page is laid out at phone size and scaled down into the preview box, so the whole first screen is visible instead of a cropped piece. The frame still cannot reach the dashboard.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1883).

## ACL-2881 — Landing search is faster: one reused connection and a 1-second pending poll — 2026-11-23

The landing picker now keeps one open connection to JCloudFront for later searches instead of connecting for every call, and repeats a "preparing the catalog" answer every second instead of every three. A repeated search takes about 0.2 s instead of 1.3 s, a new code about 0.5 s instead of 5 s. The first search after a long idle still waits while JCloudFront prepares its catalog.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1881).

## ACL-2878 — Landing preview frame is no longer blocked by the dashboard policy — 2026-11-23

The hover preview of a landing in the builder showed an empty grey box because the dashboard's Content-Security-Policy had no `frame-src`. It now allows https pages in the preview frame; the frame stays sandboxed and the dashboard itself still cannot be framed.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1878).

## ACL-2876 — Landing picker: the hover preview stays beside the results list — 2026-11-23

The landing preview in the builder is now placed relative to the window next to the hovered row (right of the list, else left, else at the right edge) instead of at a fixed offset, so it no longer lands over the scrollbar in a narrow panel.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1876).

## ACL-2872 — Landing picker: grouped Variant search by configuration — 2026-11-23

Searching a Variant code such as `1_ar_fm` now finds it inside longer landing addresses and shows one card per unique configuration with the number of pages in it, plus a "unique configurations · landings" line. A pasted URL shows the grouped variants of its template on all domains. The Asset filter narrows the same grouped search.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1872).

## ACL-2694 — Run limits save without a confirm dialog; memory threshold 0-95 % — 2026-11-23

Settings saves any in-bounds run limit at once: no confirm dialog, no warning text, no `confirm` flag in the API. The memory threshold accepts 0-95 % (default 92 %); Profiles at once stays 1-8.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1694).

## ACL-2692 — Publish, commands, Check plan and Open profile work as Retry on a held profile — 2026-11-23

A person-started Publish, campaign command (incl. shut-off), Check plan or Open profile now probes a held profile like Retry: a healthy page lifts the hold, a page that still has the problem sets it again and the row shows the reason. Automatic reads keep respecting the hold. A code-31 hold is still cleared only after Meta answered a person's write.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1692).

## ACL-2697 — Report rebuild waits only for low memory, not for a publish — 2026-11-23

The report no longer defers its own rebuild because a publish is running; it waits only while the computer is short of memory (the same 92 % gate as a new profile). Refresh is never deferred.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1697).

## ACL-2677 — Timed Meta pause no longer refuses actions the person started — 2026-11-23

After a Meta stop, the timed per-profile pause (rate limit, frozen tab) holds only automatic background reads. Publish, Check plan, commands and Read/Retry started by the person go at once. Persisted holds (checkpoint, login page, policy block) are unchanged, and the account row still shows the reason.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1677).

## ACL-2735 — No limit on heavy account actions at once — 2026-11-16

The "Heavy actions at once" limit (default 1, `ACL_WARM_MAX_HEAVY`) is removed by the owner's decision on audit row 3:
publish, Check plan, commands and reads on different accounts no longer wait for each other. How many run at once is
decided only by the memory gate and "Profiles at once". Two actions on the same profile still never run together
(the profile lock). The field is gone from Settings → Run limits; an old `ACL_WARM_MAX_HEAVY` value in `.env` is ignored.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1735).

## ACL-2870 — Home: Open on one account no longer blocks the others — 2026-11-23

Pressing Open on one account disables only that account's button; other accounts and the warm bar stay usable, and the server accepts open jobs for different accounts at once.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1870).

## ACL-2676 — Profile starts no longer wait for the CPU — 2026-11-23

The next profile of a job no longer waits for the CPU to stay below 70 % for 5 s (up to 180 s). The settings
`ACL_START_CPU_SETTLE_S` and `ACL_START_MAX_HOLD_S` are removed. A start is held only by the memory gate (ACL-2255)
and the profile ceiling; profiles of a job still start one at a time while the previous one is warming up. The
restart pause after a profile closed under load no longer waits for the CPU to drop either. The load wait text shows
the CPU reading without a "starts below" level. `ACL_LOAD_CPU_PCT` stays for tab patience.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1676).

## ACL-2695 — Retry a failed account read on expand and in the next window — 2026-11-23

An ordinary failed read (network, timeout, replaced tab) no longer blocks the account for an hour: expanding it reads it again at once, and the next 08/13/18 window reads it as well. A held profile (ACL-2091) is still skipped by every automatic read; only a person's Retry reaches it.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1695).

## ACL-2686 — A kept profile window takes no slot and defers nothing — 2026-11-23

A kept convenience profile window (after a clean publish, Check plan, read or command) no longer counts against "Profiles at once" and no longer defers the scheduled sweep or the report rebuild; only running or waiting jobs do. It closes at once when a job is short of memory; `ACL_KEPT_IDLE_CLOSE_MIN` stays an override. Review windows keep their slot. Multilogin log out/repair still sees kept windows.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1686).

## ACL-2683 — Lead forms: create right away after a lost Meta answer — 2026-11-23

If Meta never answered a lead form write and the form list does not show it, the next Publish no longer waits: it creates the form at once under the name "<template> copy N". A duplicate is acceptable; the copy is matched as our own form on later runs.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1683).

## ACL-2693 — One 24 h freshness rule for account status, show read age — 2026-11-23

Home now uses the same 24 h freshness rule as Manage: a clear read older than 24 h is not shown as fresh Active. A fresh Active status shows its read age next to the word, e.g. "Active · 3h ago".
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1693).

## ACL-2738 — Publish waits for Meta's video processing until the video is ready — 2026-11-16

Publish no longer stops with "the video is still processing after 300 s; publish again later". The creator polls the
video's status until Meta reports it ready (every 15 s, every 60 s after 20 polls), with no time or poll cap; the
buyer's Cancel still works at every poll. The live status line shows "video processing at Meta (NN%), M min SS s"
(Meta's `processing_progress` when given). Polls beyond the plan's reserve (`CALLS_PER_VIDEO_POLLS`) extend the run's
call budget instead of ending the run. Only a real processing error stops that ad, with Meta's reason from the
status phases. A resumed publish no longer stops on a video that is still processing; only a failed video stops it.
Owner decision 16 of the ACL-2668 audit (#1668).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1738).

## ACL-2863 — Home map no longer takes another account's stats by a name-ending guess — 2026-11-23

The tail guess uses only the account's own name (without the " - Person" annotation), needs a digit in the tail, and never matches a non-Facebook alias.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1863).

## ACL-2859 — Landing picker: template fallback after a pending search, lazy load, hidden Asset chip — 2026-11-22

A Variant whose first path search answered "preparing the catalog" is now also searched as a template when the repeat finds nothing. Chosen landings are loaded when an account block is first shown, not for every collapsed block at page load. The empty "×" chip under the Asset field no longer shows when no asset is chosen.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1859).

## ACL-2852 — Builder: pick JCloudFront landings for an account — 2026-11-22

The builder's Account section can search the JCloudFront catalog by Variant, path, URL or Asset, preview a landing on hover or open it in a new tab, and keep up to three landings per account with an even, editable split (100 / 50-50 / 33-33-34). "Use landing" in the stats Landings tab opens the same search. Generate is shown but disabled until the Keitaro connection. The MCP token stays in the machine environment.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1852).

## ACL-2853 — Add country works when the country holds only another buyer's accounts — 2026-11-20

"Add <country> to the account map" and Home "+ Country" now record the country for the selected buyer (KW and Kuwait count as one country), so it appears empty on that buyer's map while other buyers' accounts stay hidden; a press that changes nothing shows the reason next to the button.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1853).

## ACL-2850 — Pixel list loads faster — 2026-11-20

Pixel and Pages are read in one profile session (one open, two read-only calls) and each click fills both caches; Check plan and Publish fill an empty pixel cache from the pixel list they already read; the Pixel field shows the profile wait/opening text; pixel reads write `fb_api_read` with wait, capture and call seconds.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1850).

## ACL-2847 — Logged out of Facebook: Publish and Check plan say so at once — 2026-11-20

A profile that was already open and fell to the Facebook login page is now detected when Publish or Check plan reaches it (local tab addresses only, no Graph call). That account shows "Logged out of Facebook. Open the profile, log in to Ads Manager, then publish again." and Publish and Check plan stop with the same text; other accounts go on. A review that cannot open, or a Confirm that cannot start, now says why instead of doing nothing.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1847).

## ACL-2845 — Arabic texts with a Stories/Reels file: empty default rule in the Website feed — 2026-11-20

The Website labelled feed (several texts plus a Stories/Reels file) now sends its main rule with an empty customization_spec, the default rule Ads Manager sends. Meta refused Arabic texts without it (error 2490266, "Missing Default Rule in Language Asset Feed").
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1845).

Live retest 20.11 still got 2490266, so the same feed now also sends `optimization_type: PLACEMENT`, as Ads Manager and the Instant Form do. Without it Meta treated the Arabic texts as a language asset feed.

## ACL-2831 — Ad texts form: no example placeholders — 2026-11-19

Removed grey example placeholders from the Ad title, Language, Headline and Description fields so they are not mistaken for filled values.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1831).

## ACL-2841 — Facebook lock: login-page hold and Meta's own text — 2026-11-19

A profile tab on the Facebook login or recover page now holds that account (red, "Logged out of Facebook"), and the row shows the tab title Meta wrote, read from the local tab list. [Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1841).

## ACL-2839 — Builder schedule shows the hours as Ads Manager will — 2026-11-19

Under the lifetime schedule grid the line now reads "In Ads Manager (<time zone>): Mon–Thu 08–19, ..." using the same Israel-to-account conversion Publish writes (account time zone and DST of the campaign dates); it waits for Check plan while the zone is unknown.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1839).

## ACL-2835 — Pixel field: empty list wording and no caching of empty answers — 2026-11-19

An account with no pixel now shows "No pixel found on this account" instead of "the only pixel", and an empty answer is no longer cached, so the next open or Refresh pixels re-reads it.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1835).

## ACL-2834 — Pixel refusal text: drop "(inactive)" — 2026-11-19

When Meta refuses an ad because its pixel is no longer available, the message now says "activate it or check access in Events Manager" instead of claiming the pixel is inactive.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1834).

## ACL-2822 — Faster profile open — 2026-11-19

The proxy check asks only the profile's own slot, the running-profiles lookup stops at the first endpoint that answers, a dead folder-id endpoint is skipped, and every open writes one `profile.open` summary (outcome and per-step seconds) to the event log.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1822).

## ACL-2811 — A stopped publish shows Meta's reason, never "wait" — 2026-11-19

A publish that stops shows the account's Meta reason (for example "authenticate this account") with what to do, also when Meta's signal is stored after the stop; no publish text tells the buyer to wait, and with no reason it says "Publish again".
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1811).

## ACL-2821 — Multilogin refusal names the likely workspace mismatch on the account — 2026-11-19

When Multilogin refuses to open a profile (403), the account row now says the Multilogin app may be signed in to the other workspace (Inhouse vs KLD), or that this sign-in is in use on another computer - it is a hint, not a certainty, and works for both slots. A refused slot gets one recheck, is then not started again within the same publish, read or batch, and one successful start clears it.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1821).

## ACL-2820 — Closed profile says "closed", not "busy or locked" — 2026-11-19

A profile closed before or during an action now shows "The profile was closed - press Open (or Retry) to open it again" on that account's row. Real Multilogin locks keep their own text.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1820).

## ACL-2819 — Can't-lock-profile after a stop is released and opened — 2026-11-19

On "can't lock profile" the API open now asks local Multilogin for the profile status: stopped means release the stale lock and start once; running or syncing means wait for stopped, then start. Local calls only, never Meta.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1819).

## ACL-2818 — Profile restart cooldown defaults to 0 — 2026-11-19

The pause after a profile stop (`ACL_PROFILE_RESTART_COOLDOWN_S`) now defaults to 0 s, per the owner's 23.10 decision, so a closed profile reopens at once without the sync-wait or "can be started again" text. The env variable still overrides it.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1818).

## ACL-2814 — Meta's definite refusal is shown, not "did not confirm" — 2026-11-19

A non-transient Graph refusal with Meta's own text (e.g. 100/1784033 "pixel is no longer available", even with HTTP 500) now stops that campaign with Meta's reason and the action, with no readback and no second send.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1814).

## ACL-2816 — Pixel field in the builder — 2026-11-19

The builder has a Pixel field next to the Facebook Page: the account's pixels are read inside the profile (Refresh pixels), several pixels require a choice, Instant Form-only campaigns need none.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1816).

## ACL-2808 — Date change opens faster — 2026-11-19

The Country Workbench for all countries is now computed in one vectorized pass instead of ~700 small groupings per report, so a period that was never opened builds much faster. Numbers, rows and order on screen are unchanged.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1808).

## ACL-2806 — Budget command changes lifetime budgets — 2026-11-19

The manual budget command now raises or lowers the lifetime budget of a campaign or ad set (preview "X lifetime → Y lifetime", readback checks `lifetime_budget`); a Meta refusal stays on that object's row. Daily budgets and automatic rules are unchanged.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1806).

## ACL-2790 — Keep a profile open for the next action without holding a slot — 2026-11-18

After a buyer-started read, command or Check plan on the API path, the profile it opened stays open as a "preemptible" kept window, so a command pressed next on that account does not reopen the profile. Any job that needs a slot or memory (read, command, Check plan, Publish, Open profile) closes such a window at once, least recently used first — nobody waits for it. Post-publish kept windows (ACL-2113) and the RPA path are unchanged.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1790).

## ACL-2652 — A profile hold is lifted by the owner — 2026-11-19

Open profile (single and "Open profiles for today") and a person's budget/status edit lift the "Meta asks to confirm this account" hold (code 31) and make one status call; if Meta asks again the hold returns. Retry shows for any held profile (Home row, Manage, the red banner) and is a status-only read. Open profile also ends a "tab stopped answering" hold, and that refusal no longer carries the `account_blocked` code. Background reads never lift a hold; policy, logged-out and checkpoint holds are never lifted by an edit.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1652).

## ACL-2792 — Fast proxy probe retry — 2026-11-19

When the profile proxy probe fails its first attempt, ACL now re-probes the same neutral host every second within the same 12 s budget instead of sleeping the whole time.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1792).

## ACL-2666 — Ad schedule hours converted with real time zone rules — 2026-11-19

Hours ticked in Israel time are converted to the ad account time zone with real zone rules for the
run dates (not a fixed offset), so a New York account in November gets a 7 hour difference, not 8.
Check plan now states the account zone and the difference used.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1666).

## ACL-2791 — One light tab from command preview to execute — 2026-11-18

A command preview now uses the same read-only helper mode as its execute, so confirming reuses the kept light tab and token instead of opening a capture tab or handing the token over again; the pre-write re-read is unchanged and a lost tab is replaced as before.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1791).

## ACL-2785 — Graph API is the default backend — 2026-11-18

A missing or empty `ACL_FB_BACKEND` in the machine `.env` now means the Graph API backend (from inside the profile), so publish, reads, campaign commands, inventory and the builder no longer fall back to RPA after an update or on a fresh machine. Only an explicit `ACL_FB_BACKEND=rpa` selects RPA, kept for manual intervention on an account. All readers share one helper, `src/fb_api/backend.py`.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1785).

## ACL-2789 — Release the profile before the list refresh after a campaign command — 2026-11-18

A campaign command now frees the account's profile as soon as readback confirms the write: the changed row is updated from the readback at once, and the list refresh runs after the release as one refresh for a run of commands on the same account.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1789).

## ACL-2780 — Campaign Builder follows the selected buyer — 2026-11-18

After you switch "Logged as" to another buyer, the Campaign Builder now shows only that buyer's accounts and drafts, like the Accounts list. Builder drafts are stored separately for each buyer: existing drafts stay with the machine's default buyer, switching never deletes anyone's drafts, and switching back brings them back. Accounts of other buyers no longer appear in the builder's account rows and recommendations. https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1780

## ACL-2764 — One-step statistics sign-in instead of the "No data file" page — 2026-11-18

A computer with no BI connection and no stats workbook (fresh install, or an update from the Excel era) now opens a single "Connect statistics" step: one Google sign-in button, no Excel path or environment-variable text. After sign-in the dashboard starts building and opens on its own, with no "Check again" or manual refresh; if the connection appears another way the page opens by itself. Updates keep the BI settings in the machine `.env`, so sign-in is needed once per computer.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1764).

## ACL-2742 — Fix flaky date-change browser test (null _hc) — 2026-11-18

The browser test for ten date changes polled `document.querySelector('.amap-campaigns')._hc` right after `amapApply` started a page navigation. In the new document `.amap-campaigns` does not exist until `<body>` is parsed, so the poll threw "Cannot read properties of null (reading '_hc')". The test now waits for the navigation itself and its readiness check is null-safe. Test-only change, no dashboard behaviour change.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1742).

## ACL-2773 — Hub test: a tampered session signature always differs — 2026-11-18

The Hub Worker test for a tampered session cookie sometimes left the signature unchanged (its last character was already "0") and failed at random. It now always flips that character to a different one. Test-only change.

Issue: https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1773

## ACL-2768 — Telemetry Hub part 3: Telegram bot for buyers' runs — 2026-11-18

The Hub now has a Telegram bot for the owner. It sends one grouped alert per failed buyer run, with Explain, Mute and Task buttons, and the same failure is not repeated within 30 minutes. It also sends a one-time alert for a stuck job and a morning digest after 07:00 Israel time. It answers /today /yesterday /failures /unfinished /buyer /machine /tasks /done /cleared /hint /mute /unmute. Runs that published with problems count as "ok (N with problems)" and show yellow in the Hub. The bot answers only the owner's chat, and its token lives only in Worker secrets.

Issue: https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1768

## ACL-2767 — Telemetry Hub part 2: the owner's Control Center for buyers' runs — 2026-11-18

The Hub Worker now serves an owner-only Control Center: a per-buyer day summary (campaigns, ok / failed / not started, active hours, median duration, version), a live feed of run lines, and a run detail view with steps, timings and a plain-English explanation of each failure. The owner signs in once with the owner key; the session is kept in a signed cookie for 30 days. No Meta requests, no external scripts.

Issue: https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1767

## ACL-2763 — Per-buyer account map: the accounts connected under the selected buyer — 2026-11-18

When "Logged as" switches to another buyer, the stats already came from BI for that buyer, but the account map still showed the machine's own accounts. An account connected while a buyer is selected is now tagged with that buyer, and the account map, builder accounts and Home show only the selected buyer's accounts. Rows without a tag belong to the machine's default buyer, so nothing existing moves.

Issue: https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1763

## ACL-2752 — Publish popup: publish the ready campaigns, not-ready ones stay in the builder — 2026-11-17

When some selected campaigns are not ready, the publish popup now offers "Publish N ready" (N counts only ready campaigns) and an x to take a not-ready campaign or account out of this publish. Removing only unticks it; the draft stays in the builder.

Issue: https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1752

## ACL-2748 — An unknown write result no longer stops a publish — 2026-11-17

Owner rule 12.11 (publishing beats blocking). An unknown write result of any kind (no answer, a bare
`call_unknown` of the page helper, a 5xx or code 1/2 answer, non-JSON, an answer without an id) whose two readbacks find
nothing is sent again once, uploads included (a duplicate is acceptable, a lost publish is not). If the re-send is
unknown too, only that campaign stops; the next campaigns of the run still publish. A definite Meta error with a real
code, and a deterministic rejection subcode, still stop without a re-send.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1748).

The 15-minute refusal of a rerun after an unresolved creative write is removed (owner decision 17.11): the rerun reads
back, adopts the creative if it is found, otherwise writes it again (a duplicate is acceptable). An unreadable or
incomplete creative listing still stops, since absence cannot be proven.

## ACL-2744 — Video reuse by content hash, upload size and speed in the log — 2026-11-17

A video already in the ad account is reused by its content hash whatever campaign tag it was uploaded under, so it is not uploaded again across ads, campaigns and runs. Each upload now reports its size, duration and MB/s in the live status and in the run log (`mb_s`), so a slow proxy is visible.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1744).

## ACL-2750 — Connecting an account from the builder links it to a country that has no accounts yet — 2026-11-17

The connect block of a country with spend but no linked account rendered an empty country, so a connect from the builder's "+ Account" saved the account without linking it and the builder lost it after the reload. The block now carries the country name, like the Home view does.

Issue: https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1750

## ACL-2746 — A lost light-tab session or clean upload tab no longer stops a publish — 2026-11-17

The 90 s re-capture bound and the 2-per-run limit (ACL-2344) are gone: a lost Graph session of the light tab is taken again as often as needed. A lost clean upload tab is reopened and the upload retried; if none can be opened the upload continues in the light tab. Checkpoint, login and wrong-origin still stop. Lost session/tab reasons are logged as codes.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1746).

## ACL-2703 — Team library syncs on events, no 15 s pull — 2026-11-17

The read copy of the team library no longer goes to GitHub whenever it is older than 15 s
(ACL-2668 decision #41). Events refresh it instead: page load and Refresh (all three kinds,
in the background, the page does not wait), opening the builder's form picker, the Targeting /
Ad texts / Forms sections, the publish start (targets, ad texts and form templates) and own saves.
Reads during a publish use the copy without network calls. Conflict handling is unchanged.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1703).

## ACL-2668 decision 12 — Profiles start together, no separate start limit or gap — 2026-11-16

MLX `start` requests are no longer sent one at a time: as many profiles start at once as the "Profiles at once" slot
ceiling (`ACL_MAX_PROFILES`) lets through. The 3 s gap after a queued start (`ACL_MLX_START_GAP_S`) is removed.
`ACL_MLX_PARALLEL_STARTS` stays only as an emergency cap (unset = no separate limit). The single delayed retry after an
MLX connection drop (10053/10054) is unchanged.

## ACL-2596 — An Automatic Page with a stored form photo keeps the light work tab — 2026-11-12

When a draft's Page is "Automatic", the work-tab decision now resolves it the way the creator does (the first Page of
the account's Page list) from the list already stored on this computer, with no new Graph reads. If that Page already
has the stored photo id for the form picture, the job stays on the light tab. If the Page cannot be resolved locally
(no fresh stored list, empty list), the safe Ads Manager tab (`fallback_reason: form_photo_upload`) is kept.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1596).

## ACL-2595 — Meta "Please authenticate your account" (31/3858385) stops the account — 2026-11-12

Graph error 31 / subcode 3858385 is now an account security check, not a generic step refusal: the client stops
writing for that account (a checkpoint-kind stop, persisted like the other account blocks), the remaining campaigns of the
account in the job are shown as "Not started: account needs authentication", and the result card and account panel say
"Meta asks to confirm this account (security check). Open Ads Manager in this profile and complete the check, then publish
again. Existing ads keep running." The raw Meta text stays in Recent runs. Other accounts are not affected.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1595).

## ACL-2593 — Form background upload no longer fails on the light work tab — 2026-11-12

A publish job that has to upload a form background picture (template with a picture and no stored photo id for the
Page) now runs its work lease on the Ads Manager tab, decided before the lease starts from the planned forms
(`fallback_reason: form_photo_upload`, not counted as a light failure). Jobs without an upload stay light. If an
upload still reaches a light tab, the lease is switched to Ads Manager first and the upload is sent once there; the
"Ads Manager did not show the session values" refusal can no longer come from a light tab.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1593).

## ACL-2591 — Light work tab on by default for every buyer — 2026-11-12

Publishing no longer keeps a heavy Ads Manager tab open: the light work tab is now on for every buyer by default, with no setup step after an update. `ACL_LIGHT_WORK_TAB` stays only as an emergency off-switch (`0`, `false`, `no` or `off`); when it is turned off explicitly, leases use the Ads Manager tab and report `fallback_reason: flag_off`. The per-lease fallback to the Ads Manager tab on a failed hand-over is unchanged.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1591).

## ACL-2584 — Several texts on an Instant Form ad in Ads Manager's shape, many ads per ad set — 2026-11-12

An Instant Form ad with several texts now goes the way Ads Manager sends it (owner capture 2026-11-11, variant A2):
an asset feed with `optimization_type: PLACEMENT` and two placement rules. Every text carries the main label, text 1 also
the Stories / Reels label; the file, the form link and the headlines are labelled the same way, and the lead form stays in
the feed button. The ad set is no longer Dynamic Creative, so it takes as many ads as Meta allows (the "one ad per ad
set" rule stays only for Website ad sets). Write policy and the page helper accept exactly this shape and nothing else
on an Instant Form; the old dynamic form feed is refused. Read-back checks the texts as a set, the mode, the label
sharing and the rule-to-label mapping. The main rule is always the empty catch-all, like Ads Manager (live 12.11: with an explicit main group the editor showed one text per ad); write policy and the page helper refuse any other main rule. With Manual placements both Feed and Stories / Reels must still be selected. An Instant Form ad without a headline now goes out the way Ads Manager sent it: exactly one empty headline carrying both labels, the headline label kept in both rules (write policy and the page helper accept an empty text only in that exact case; empty primary texts and descriptions stay refused). In Check plan the missing headline is a warning for an Instant Form ad; a Website ad with several texts and no headline stays blocked, because that case is not verified yet. Read-back treats an empty headline on both sides as a match, reads the rule label keys in both spellings (star-label and star-adlabel) and treats one file that Meta stores as two rows (same id, one cropped) as one file. A rule with platforms but no position lists, and an ad set write for an Instant Form ad set that is also Dynamic Creative, are refused. The paused test write with the owner shows whether Meta accepts the empty headline. A Stories / Reels file next to a
form ad is still refused. Live acceptance by Meta is a separate paused test write with the owner. Everything stays PAUSED.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1584).

Republishing no longer stops on a creative Meta stored with the same labels in another order (live 12.11: "expected acl_body_main got acl_body_vertical"): when an earlier creative is checked for reuse, and in read-back, the labels of each asset are compared as a set of names and the lists inside the asset feed (texts, files, rules) as unordered collections; every text, id, label name, button and link is still compared exactly, so a changed text or a missing or extra label still stops.

## ACL-2583 — A failed read of the journal's campaign no longer counts as "campaign gone" — 2026-11-12

Depends on ACL-1856 (#1569) and ACL-2578 (#1580).

When a publish finds an earlier operation in the journal, it reads that campaign by id. Before, any failed read (timeout, rate limit, Meta 5xx) was taken as "the campaign is gone" and a new operation started, which could create a second campaign next to a live one. Now only a campaign row actually read with a DELETED/ARCHIVED status counts as gone (a "does not exist" answer, code 100 / subcode 33, does not: see the last paragraph). A read that fails any other way (timeout, Meta 5xx, code 1/2) is retried 2-3 times over about 30 s; if Meta still does not answer, the publish does not stop: it continues as a new operation under a distinct `<name> copy N` name (a possible duplicate is accepted, the same name is never reused) and says so in a warning. Rate limits (codes 4/17) stay a stop.
Publishing no longer asks the buyer to wait: a campaign that is alive by id with the recorded name is always resumed (no lag window), and a write whose result is unknown is read back once more after the same ~30 s pause and, if Meta still does not have it, written again (a duplicate is possible; objects are PAUSED). Only Meta's own refusals such as rate limits stop a publish.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1583).
If the result of the campaign write itself stays unknown and ACL cannot find the campaign after the second read, it is never written again under the same name (Meta's name search is the part that lags): the publish continues as a new operation under the next `<name> copy N`, records `unknown_rewritten` with the new name in the journal, and warns that a possible PAUSED duplicate of the earlier name may exist. Only the campaign name is protected: ad sets and ads written again inside our own campaign keep their names.
The same holds when the earlier stage was already settled as "not found" by the first run (that readback is the same lagging name search) and for the in-run resend after a network answer lost (ACL-2301): the campaign is resent under the next `<name> copy N` with the duplicate warning, never under the same name. Ad sets and ads still resend under their own names. The readback also accepts an image name that Meta suffixed more than once (`acl-<hash>.png_105_105`).
The next copy number is always above every campaign name the operation has written: a later run never lowers the operation's counter while the campaign stage is unresolved, the readback of that stage searches for the name recorded in it, and a second lost answer inside one run continues under the following copy name (up to 5 tries, then a plain "unknown" stop that asks to check Ads Manager). The same campaign name is never written twice.
When the name search lags but the operation already recorded a copy name (`<name> copy N`), the rest of the run continues under that copy (campaign, ad set names, tag, receipt, journal) instead of the base name, so the tag check matches the adopted campaign and a campaign this operation itself wrote is never taken for a buyer rename.
A Meta "does not exist / cannot be loaded due to missing permissions" answer (code 100 / subcode 33) for a campaign this draft recorded (name receipt or journal) no longer frees the name either: Meta gives that answer for live campaigns it cannot load right now (Doc284 made two campaigns with one name this way). The publish continues as the next `<name> copy N`. Every gone/unknown decision now logs the Graph code, subcode and message (ids masked) as the `campaign_read_decision` event and a publish log line.

## ACL-2528 — Several primary texts on an Instant Form ad (first step, offline) — 2026-11-11

An Instant Form ad with several texts and ONE file now builds an asset feed whose button carries the lead form
(`asset_feed_spec.call_to_actions[0].value.lead_gen_form_id`), as Ads Manager stores it (owner capture 2026-11-11).
The ad set runs as Dynamic Creative, like a Website ad with several texts. Allowed only for on-ad lead ad sets, with
the same numeric-id checks; Python policy and page helper agree on one matrix. Read-back verifies the form id, the
button and the placeholder link. A Stories / Reels file next to a form ad is still refused. Live acceptance of the shape
by Meta is a separate paused test write with the owner. Everything stays PAUSED.
Owner decision 2026-11-12: the rule "choose Primary text 1 first" is gone. An empty Primary text 1, or a library entry with only a headline, never blocks (warning only, as before); texts 2-5 with a body are used in order, and an ad with no body at all is created without a primary text.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1528).

## ACL-2579 — Instant Form with a background is never reused without it — 2026-11-12

A form template with a background picture creates its form with `context_card.cover_photo_id` (unchanged) and the readback still stops a new form whose background does not read back (no picture or another one). New: before anything is written, a form of the same name that is already on the Page is read once; if Meta shows it with no background (or another one) while the template has one, Check plan stops with a plain message ("archive that form in Ads Manager or change the template") instead of reusing it with only a note. A form that cannot be read keeps the old behaviour (reused, with a note). Offline tests now run the posted form body through the Python write policy and the in-page helper mirror.
Round 2 (owner's live check): The owner's live check (Doc284, 12.11): the form was created and its photo read back, but Ads Manager showed no background. Cause: Ads Manager also sends the form's top-level `background_image_option=UPLOAD` (the intro "Background image: Upload image" choice); without it Meta keeps the picture on the card but does not show it. Now every form with a picture (a Page photo or the ACL-2571 local picture) is created with `background_image_option: "UPLOAD"` next to `context_card.cover_photo_id`; a form without a picture is sent exactly as before. The write policy allows the key only as "UPLOAD" and only together with a cover photo (the in-page helper mirrors it and refuses on an old table); the readback and the reuse check now also require the option, so a form with the photo but no option is "missing" (stops, never reused).
Forms with a picture that were already created without the option (they cannot be edited) get a NEW name on the next publish: the name hash of templates with a picture carries a version marker (`cover-v2`); templates without a picture keep their names. A template with a picture and no intro text now still sends its card (the headline stands in for the text).
Risk: after this build a template with a picture creates one new form per Page on its first publish (the old, background-less form stays on the Page; archive it in Ads Manager if wanted). A build older than this one publishes the old name and form.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1579).

## ACL-2178 — Lead form templates: conditions on each answer — 2026-11-12

A multiple choice question of a form template can now carry a condition per answer: continue to the next question, go to a later question, submit the form, or close it. Turn on "Conditional logic" in the Forms tab editor or in the builder's "Create and save form"; each answer gets a "Then:" selector, a question can be marked "Only shown after an answer", and an answer that closes the form needs a "Non-lead end page" (title, text, https link). Jumps go forward only, at least one path must submit, and the limit stays at 5 questions. Custom questions come first on a form with conditions.

Publishing sends the conditions in one create call (`conditional_logic` with `logic_data` keyed `customized_N`, and `end_pages` with the lead and non-lead pages instead of `thank_you_page`), built from the answer text so reordering the options never moves a branch. Both fields are added, fail-closed, to the form write policy and to its in-page mirror. After creation (and when an existing form is reused) the form is read back and its conditions and end pages are compared with the template; a difference stops the run and says the form stays on the Page. Meta's refusal of a form with conditions is shown with its code and subcode. Templates without conditions produce byte-identical requests, content hashes and form names, so no duplicate forms appear on Pages.

Conditions use a separate stored question type (`multiple_choice_logic`), so a build older than this one refuses such a template instead of publishing it without the closing branch. Not yet confirmed live: Meta accepting the shape from the dashboard's own request on a paused write (tracked as a separate live check).
Risk: builds older than this one cannot publish or edit templates with conditions.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1178).

## ACL-2571 — Shared form template: one background picture for every account and Page — 2026-11-12

In the Forms tab and in the builder's "Create and save form", the background picture is now chosen from this computer with no Account or Page selected (the Page-first gate and the "Upload to Page" button of ACL-2533 are gone). Choosing a file only shows a preview from the local file; saving the template keeps the file on this computer (machine config folder `form_covers`, one file per template id + content hash) and writes only its SHA-256 into the template (`cover_local_sha256`). The team library never receives image bytes. "Choose from Page" and pasting a Photo ID stay; a template has one picture, either a Page photo or the local file.

At publish, a campaign whose form is created on its Page uploads the stored picture to that Page from inside the account's profile, before the first campaign object is created, through the same web-session upload, write policy and call budget as ACL-2533 (the creation session now carries the same narrow upload block for its own Page; one extra call is counted per template with a picture). The returned photo id is cached per Page + picture hash, so a second publish to the same Page uploads nothing; the same template on another Page uploads once there. The form name is the template's, identical on every Page. If the upload is refused or its result is unknown the campaign stops with Meta's answer and nothing is created; if Meta later refuses the form with a cached photo id the cache entry is dropped so the next run uploads again.

On a computer without the file (the template came from the team library) the editor says "Background picture is on another computer — choose it again here" and a publish creates the form without a background (a warning in the plan), never with another Page's photo. A duplicated template keeps its picture. The editor preview of a stored picture is served by this dashboard itself (`/api/form-templates/cover-file`, same origin, CSP unchanged). The ACL-2533 route `/api/form-photo-upload` stays but the editor no longer calls it.
Risk: builds older than this one drop `cover_local_sha256` when they validate a shared template and publish the form without a background under the old name.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1571).

## ACL-2578 — Readback accepts Meta's image-name suffix; a re-run reuses its left-over and never repeats a campaign name — 2026-11-12

Depends on ACL-1856 (#1569).

Readback no longer flags an image whose library name Meta stored with a `_<digits>` suffix (a different image still fails). A re-run after a stop now reuses its own left-over campaign and ad set when their settings match the builder, even if the creatives were replaced or added: for a campaign that has no ads yet, Meta's derived placement aggregate (`advantage_placement_state`) is no longer part of that comparison (the ad sets' own placements are still compared, and the aggregate is checked after the writes). The campaign name is never taken twice: a live campaign with the exact name counts as taken whatever its tag, a left-over known from the local name record counts even when the Meta listing misses it, and a failed read of that campaign (not "does not exist") stops the run before any write. The stop message names the real copy name instead of "_2". Not detectable: no local record and a listing miss.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1578).

## ACL-2548 — Background refresh skips held profiles — 2026-11-12

Part B of ACL-2091. While a profile waits for a person (checkpoint, login page, Meta block, frozen tab), the account refresh queue does not read it at all: scheduled 08/13/18 reads, background reads, page-open reads and refreshes after an action are skipped before any call, even when forced. Only a person's Retry reaches the profile. A skip writes no attempt row, so the stored stops and a persisted global halt stay as they were. A refusal with the account-level code `account_blocked` no longer counts as a stop for the text fallback, so its "checkpoint" wording cannot raise a halt for every account. Other accounts are read as before.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1548).

## ACL-2547 — Account blocks: persisted holds, action context, reason texts — 2026-11-11

Part A of ACL-2091. A checkpoint, a login page, a Meta policy block (368, 1404078, 2859015, 1404163) and a frozen Ads Manager tab whose one replacement is spent now become a persisted hold (`account_holds.json`, no timer, survives a restart) kept by the new `fb_api/account_blocks.py`; a person's Retry (or an explicit Read) that finds the page healthy lifts it, and background reads are not queued for a held profile. A token-only logout keeps its 1 minute timer. Refusals name the kind, the profile and the action that found the problem (for example "a background read") instead of "waiting about 10 min", with code `account_blocked`. One classifier now recognises `/hacked-protection` and `two_factor` in all three detectors. No window or tab handling changes yet.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1547).

## ACL-2575 — WebP/AVIF/HEIC image creatives are converted before publishing — 2026-11-12

A WebP ad image passed every check, the paused campaign and ad set were created, and then Meta refused the upload
(error 100/1487411 FileTypeNotSupported) and the buyer was told to "check Ads Manager". Now WebP, AVIF and HEIC images
are converted locally to PNG (transparent) or JPEG in the preflight (the buyer's file is not changed, the converted
size counts toward the same cap) and the conversion is listed in the warnings and in Check plan; an image that cannot
be converted is refused before any write. A definite non-transient FileTypeNotSupported answer is now reported as a
refusal naming the ad and the file, not as an unknown result. The EXIF orientation of a converted photo is applied, so
a phone picture is not published sideways.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1575).

## ACL-1856 — Campaign creation keeps durable progress and resumes only after a check — 2026-11-12

The API campaign creator records every write in a per-operation journal file on the computer
(`api_operations/<operation id>.json`): "sent" is saved before the request goes to Meta, and the result
(created / unknown / refused / stopped) right after. After a restart the earlier progress is checked in Meta
before the first write; a changed object stops the run with a plain message and nothing is written.
- The operation identity is the plan as submitted (before the name choice and before any start-time move) plus the
  draft position in the submit; the chosen name stays in the record. The page's submit key is bound to the draft
  position, so two identical drafts of one submit are two operations (`X`, `X copy 1`).
- A campaign deleted in Ads Manager is not a block: the earlier record is set aside (kept as `.superseded` for 30 days)
  and the publish starts a new operation. A live campaign that the name search does not list yet stops the run
  without a write ("wait a few minutes") only for 10 minutes after the campaign was confirmed; later it counts as gone
  and a new operation starts. A campaign renamed in Ads Manager is taken over by the buyer: the record is set aside
  and a new operation starts, nothing is written into the renamed campaign. A different set or order of drafts in a
  later submit is a new operation (the ACL-2250 name/tag lookup applies).
- A write whose result is unknown and was looked for by readback and not found is sent again on the next publish (the
  ACL-2250 behaviour, no waiting). Only a step left "sent" by a run that died, or one the readback could not settle,
  waits 10 minutes. Uploads (files) still wait.
- Each step carries an owner token checked under the file lock: two processes on one machine folder cannot both send
  the same step.
- The extra reads of a resume check are added to the call budget from the number of confirmed objects, not a flat number.
- Old operation files (any state), `.corrupt`, `.superseded` and orphan lock files are removed after 30 days, at most
  one scan per 6 hours; `.corrupt` files are timestamped. The submit-key duplicate scan reads recent files only.
- The job result carries the stages, the IDs already created and one plain next action that agrees with the error.
  (Showing them in the page is a separate task.)
- After the 10-minute lag window a saved campaign counts as gone only when the read by id says so (read fails, DELETED or ARCHIVED). A live campaign with the recorded name that the name search does not list is resumed, never duplicated. A campaign renamed in Ads Manager gets its own warning.
Objects stay PAUSED-only. `ACL_OPERATION_JOURNAL=0` turns the journal off.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/856).

## ACL-2538 — Different ads always get different names — 2026-11-11

Check plan no longer refuses ads whose creative files have no number in their names. The file's own name (without extension, up to 40 characters) now serves as the creative half of the ad name ("coffee beans - Head"); files with a number and ads with a creative id keep exactly the names they had. If two ads in one ad set still get the same name (same file, same text), the later ones become "Name 2", "Name 3" and Check plan shows a note instead of stopping. Stats note: a stem without a number is read by the dashboard as the creative label (via the dash). Stem digits can no longer be mistaken for a creative number ("IMG_123" becomes "IMG_1 23", dimensions such as 1080x1080 are dropped). A numbered duplicate ("Head 2") has a different text half, so in stats it forms its own text bucket separate from "Head".
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1538).

## ACL-2533 — Instant Form templates: background image, uploaded from the builder — 2026-11-11

A form template can carry an optional background image, shown on the intro screen (`context_card.cover_photo_id`). In the Forms tab and in the builder's "Create and save form" the "Background image" field now has "Upload": choose a JPEG or PNG file (up to 8 MB) on this computer, see the preview at once, then press "Upload to Page". The preview is drawn from the local file only; nothing from Meta is loaded by the dashboard. The file is sent through the profile's own Ads Manager tab, as the chosen Page, with the same web request Ads Manager itself uses (not Graph); the Page must belong to the account. The template stores the photo id, the Page and the file's checksum, never the picture, so a republish on the same Page finds the form and uploads nothing again. "Choose from Page" and pasting a Photo ID stay as a fallback. One press makes one upload (one call in that session's budget), never retried; a failure after sending says the result is unknown. Meta's refusal is shown with the form name. A template without a picture is unchanged (same hash, same request). Changing the Page in the Forms tab clears the picture (a photo never moves to another Page). The upload exists only in its own helper mode, not in the publish helper; it runs as an exclusive write on the profile. A refusal before sending (for example the page showed no session values) is reported as a plain refusal and does not pause the account's reads.
Earlier in this task (ACL-2188 work): the picture needs a Description and belongs to one Page, and a template used on another Page stops at Check plan before anything is written. A changed picture makes a new form on the next publish. A cover that cannot be confirmed on a new form stops the run; on a reused form it is only noted. Clearing the picture now really removes it from the stored template.
Review rework (round 3, found in the owner's live test): a chosen file is never dropped silently. Save in the Forms tab and "Save and select" in the builder first upload a chosen-but-not-uploaded file (one upload, the same route) and then save with the returned pair; if the upload fails or cannot start the save stops with a visible message and the file stays chosen. A missing Page is a visible blocking error ("Refresh pages and choose a Page"). A state label next to the preview says "Chosen (not uploaded yet)", "Uploading…", "Uploaded to Page …" or "Upload failed: …". The preview is hidden when there is no file (an inline display no longer overrides the `hidden` attribute), and dropping a file also clears the file input. The Account and Page come first: one obvious account or Page is preselected, otherwise the file input waits with a hint until a Page is chosen.
Review rework (round 4): with the light work tab switched on (`ACL_LIGHT_WORK_TAB=1`) a photo upload session always runs on the Ads Manager tab (the light page has no session values and reused the previous upload's helper); the light tab stays for every other mode. Switching mode drops the kept tab once, which is fine for a button press.
Risk: the upload endpoint is an undocumented Ads Manager web request (not Graph) and can change without notice; the first live upload was done by the owner on 2026-11-12 on TEST9095 (one POST to the upload route, 200, then the template save); it worked, and the template holds the uploaded Page photo id and Page id. A build older than this one shares the template library; it drops the picture when it validates a template, so it publishes a form without a picture under the old name and does not warn.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1533).


## ACL-2562 — Publish retry keeps the refused campaigns of the first request — 2026-11-12

A resend of Publish after a lost answer (ACL-1399 Retry, same request key) now returns the campaigns that the review refused at the first request, with the same reasons. The builder shows the "Not created" line for them, keeps their tick and gives them no build dot, exactly as after the first answer.

- The refused rows are stored on the job when it is created and returned unchanged by `/publish-jobs` on a resend.
- Lookup of the request key, review check, job start and the `review.confirmed` event now run as one step per key: two near-simultaneous first sends create one job and log `review.confirmed` once. Different keys do not wait for each other.
- What gets created on Meta is unchanged; no new Meta calls.

Needs a dashboard restart (Python changed). [Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1562).

## ACL-2511 — Home State column shows the whole status line — 2026-11-11

The State column on Home no longer clips the read date and the reason / "not refreshed" text: the status line wraps inside the cell and also carries the full text as a tooltip. Compact tile tooltips include the status line too. API mapping, heavier-status fallback and Open refresh are unchanged. Browser test covers both views.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1511).

## ACL-2268 — Builder brings the account profile up on first work — 2026-11-11

When a person adds or duplicates a campaign, or edits one, in the Builder, the account's Multilogin profile can now start by itself (`POST /warm/ensure`, `warm_auto.js`). Off by default: the connection setting `auto_warm` is false until switched on. It opens through the same `prepare_existing` path as Check plan and Publish in a quiet mode: it never waits for memory or a slot, never evicts another window, never restarts a hand-opened window, and refuses quietly when a run is queued, the profile ceiling is reached, memory or CPU is high, the profile is busy, or Meta paused the account. One attempt per physical profile per 30 minutes (kept on disk, every outcome uses it); a failed start is never retried. No page-load trigger, no polling of Meta, no button; the reason of a refusal is in the account chip tooltip.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1268).

## ACL-2353 — Before create review: summary, warnings, frozen snapshot — 2026-11-07

The confirmation window of Publish (ACL-2118) is now the review of what will be created, under the Graph API backend only. The RPA road and its popup are unchanged.

- Each campaign expands to its ad sets and ads (audience, age, languages, placements, Page, texts, headline, button, link or form, Feed and Stories / Reels files). Values that only the local preview knows are marked "not checked with Meta"; currency, Page and pixel are never guessed. One budget total per currency; a lifetime budget is shown as "lifetime" and totalled apart from the daily one. The Page, the manual-Page notice and the Instant Form note are shown; cards with one name count as one campaign.
- Anything that is required and missing blocks that campaign only, not the account or the batch: it is listed under "Will not be created (N)", left out of the request, and stays in the builder with its audit line. Warnings are listed under "Warnings (N): they do not block". A failed Check allows Confirm, with a "Could not check with Meta" row and "Check again".
- The request is frozen on Confirm: the browser sends the reviewed form snapshot as it is (no second preview), together with a per-campaign fingerprint (`review_json`). The server builds the drafts once, compares the fingerprints and runs the job on those drafts, so a later edit of the form, a library text or the account map does not change the batch. A campaign that changed after the review is refused alone ("Review again"); the others go on. A Page or pixel that differs from the reviewed one stops that campaign before the first write.
- A resend with the same request key (ACL-1399 Retry) returns the existing job before any review check. While the review is being prepared the Publish button shows "Checking before publishing…"; "Checked with Meta N min ago" is the age of the verdict. Campaigns refused after the review keep their tick and get no build dot.
- New: `src/web/publish_review.py`, `POST /api/publish-review/event` (counters only), `review_fp` on Check rows, `reviewed` on the job and in the publish history.

Needs a dashboard restart (Python changed). [Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1353).

## ACL-2565 — Tests: vault tests no longer leak ACL_LIBRARY_TOKEN — 2026-11-12

The shared `machine` fixture in `tests/test_token_vault.py` now restores `os.environ` after each test, so
`update_machine_env` / `connection_settings.apply` writes no longer leak `ACL_LIBRARY_TOKEN` into later tests
in the same worker. Test-only change; regression assertion added in the ACL-2330 test file.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1565).

## ACL-2560 — Home: aligned action buttons and Take out of country — 2026-11-11

On Home the account actions now sit in one stack that starts at the same horizontal position on every row, whatever the
length of the account name: "Open profile" on top (accounts with a profile), "Take out of <country>" below it, the Open
profile message line under both. Every Home account row (Expanded) and the Compact tile popup has "Take out of <country>".
It is the same action as the "×" in Manage: the same confirmation ("Take <account> out of <country>?") and the same
`/account-links` unlink request, with no new route. After a successful take-out the country repaints on Home — the row or
tile, the country counters, the filter bar and the total — without a page reload; an error is shown next to the button.
Manage still reloads the page after its "×", as before.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1560).

## ACL-2557 — Home: Open profile for every account — 2026-11-11

Home now has the same "Open profile" action as Manage on every account that has a bound Multilogin profile:
on the Expanded row and in the Compact tile popup. It goes through the same `/warm/open` path and refusals
(memory, busy, hand-opened window with confirm-reopen, held account, cooldown); the button shows progress, ignores a
second click while opening and shows the refusal reason. After a successful open the row, tile and counters repaint
from the saved status once the status-only read from ACL-2419 has finished, without a page reload. Accounts without a
profile show no button. Nothing opens by itself and no live account is polled.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1557).

## ACL-2556 — Home: an evidently active account is not shown as Unknown — 2026-11-11

An account with spend in the period, or whose last good status read was active, now shows Active with a freshness line (`status not refreshed · last read …` / `active by spend · status not read yet`) when its latest status read failed or is missing. Heavy statuses still win; Unknown stays only with no spend and no usable read. The badge and the line under it can no longer disagree (no "unknown · never read" under Active/New).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1556).

## ACL-2367 — Installers pick the newest release merged into main — 2026-11-11

`Install ACL.bat` and `Install ACL.command` now choose the newest valid `acl-release-*` tag that is merged into origin/main, instead of requiring a tag at the exact tip of main. Fresh installs no longer fail while main is ahead of the last release. Tag annotation and CI checks are unchanged; the update gate and launcher are not touched.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1367).

## ACL-2523 — Light work tab: telemetry gaps — 2026-11-11

`fb_api_tab_context` rows of the light work tab (lease and re-capture) now carry `work_tab_mb` (JS heap in MB from
`Performance.getMetrics` `JSHeapUsedSize`) when the metric can be read; otherwise the key is omitted. The
`api_create_campaign` telemetry rows (including the stop/exception row) carry `mode` (`light` or `ads_manager`).
Numbers and codes only; the token never reaches telemetry.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1523).

## ACL-2513 — Profile lease: real two-process tests through the callers — 2026-11-11

Tests only, no product change (follow-up of ACL-2502 / ACL-1862 / ACL-1853). Spawned worker processes now run the real callers — account read (`read_country_split_via_api`), command (`campaign_commands.open_session`, `turn_off`), create (publish lease + `ApiPublisher`), the warm session/checkout side path and warm cleanup (`close_one`, idle close, deferred close after a read) — against synthetic transports and with the real checkout lease on. They prove that read+create, read+command, create+warm cleanup and command+warm checkout on one profile never run at the same time (the second process waits or is refused with an explicit message), that the same pairs on two profiles run independently, that alias spellings of one profile share one owner, that cleanup never stops a profile another process holds, and that cancel, crash, kill and normal exit release the lease while an unknown external write stays unknown and is never replayed. No live profile, activation or budget edit.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1513).

## ACL-2406 — Builder: ads 2+ of an ad set take only Primary text; Headline and Description come from the set's Ad 1 — 2026-11-11

Ad 1 of each ad set defines that set's Headline and Description through its Primary text 1 (ad sets can differ in language and audience). Ads 2 and later in the same ad set show no Headline line in the builder (only Primary texts) and are published with that set's Ad 1 Headline and Description, also for their texts 2-5. Removing an Ad 1 makes the next ad of its set the source. The pre-flight audit requires and measures the Headline only for each set's Ad 1; the card preview of ads 2+ shows their own set's Ad 1 Headline.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1406).

## ACL-2273 — Review follow-ups: slot uuid case, restart cooldown, Publish gate test — 2026-11-11

- A job that holds its own queue slot is now recognised whatever the case of the profile id in the account
  map (`ProfileSlots.holds` and the warm open compare the lower-case canonical id), so it no longer waits
  up to 120 s for itself.
- After the open path waits for a profile that our own job just closed, it no longer records a new stop
  "now" and no longer refuses with `restart_cooldown` on machines with the default 180 s pause.
- Test for the Publish gate with a stored "not checked" verdict on the card.
- Closed with a reason, no code change: a partial plan failure is kept per campaign (false block only, never
  a false pass; "Check again" and every Publish click ask the server again and replace it), and a call with a
  subset of campaigns joining a running check receives the superset answer (cosmetic, stored by name).

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1273).

## ACL-2244 — Stop before the first write when preparation ate the call budget — 2026-11-11

Right before the first write, prepare now checks the calls left against the planned writes, but only when preparation spent more than the budget reserved for it (targeting reads, page and form reads). In that case it stops before creating anything and tells the buyer how many calls are missing and that nothing was created. Campaigns whose preparation stays inside its reserve are never refused by this check.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1244).

## ACL-2510 — Live acceptance: interest lookup on a test account — 2026-11-11

Recorded the owner's live check: "Creative real estate investing" and "Real estate
investing" both resolve in Check plan on an allowed pilot account (TEST9095,
release 2026-11-11.1534). Report only, no code change.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1510).

## ACL-2522 — Lightweight work page for Graph calls (off by default) — 2026-11-10

Account actions can now run their Graph calls from a lightweight page of the same profile instead of the full Ads Manager app (off by default; `ACL_LIGHT_WORK_TAB=1`), which lowers memory use and avoids page-unresponsive stops on low-memory laptops.
The page is written by the browser itself on the Ads Manager address; every request to that address is answered locally or blocked, so the page itself never reaches Meta, while Graph calls still go through the profile's own proxy. The Graph session is taken once in a normal Ads Manager tab, handed over inside the browser, and that heavy tab is closed. If the page loses the session, a new Ads Manager tab takes it again (one load, counted in telemetry); the page is never reloaded. Every Graph request of the lightweight page names the account's Ads Manager campaigns address as its referrer. If the lightweight page cannot be prepared, that action uses the standard Ads Manager tab and the next action tries the lightweight page again; after two failures in a row on one profile, that profile keeps its Ads Manager tab until the dashboard restarts. The lightweight page is closed when the dashboard exits, and one left open by a crash is closed on the next tab open of the profile.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1522).

## ACL-2499 — Check plan: read budget and failure handling of the ad account search — 2026-11-09

With the ad account known, the per-term read budget of Check plan grows by one (the extra `targetingsearch` read), so five or more terms found nowhere no longer end as "Couldn't check all interests - press Check plan again"; the 90-term cap is unchanged. Any error of the ad account search (not only a permission refusal, e.g. code 100) is now a warning without ids or tokens, and Check plan continues with the interest search result.
Python change: restart the dashboard after the release.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1499).

## ACL-2509 — Builder: connecting an account keeps the country — 2026-11-11

Connecting an account from the builder drawer reloads the page, and the drawer came back on the first country of the list (Australia) with no account chosen. The drawer now parks the country (and the accounts it had) before the connect form runs and, after the reload, shows the same country with the newly added account selected. Template-only change: no dashboard restart needed.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1509).

## ACL-2508 — Saved-page notice and Refresh while a profile window is open — 2026-11-11

While a profile window is kept open or a publish runs, the main page serves the saved
version. The notice now says so, why, and what to do (close the window / wait for the
publish, or press Refresh). Refresh used to rebuild the report but not the report of the
page's period, so the reload still got the saved page; it now builds that too (the period
comes from the page URL, or a same-origin Referer for an older saved page; malformed dates or span are ignored and never cached) and the fresh report is
served. No live-account reads added. Python change: restart the dashboard.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1508).

## ACL-2519 — Profile lease: warm checkout fails closed and leaked leases are caught — 2026-11-10

Part of ACL-2502, itself part 2 of the profile ownership work (ACL-1862 / ACL-1853). Taking the robot tab of a warm profile now requires the physical profile lease in the calling thread; without it the action is refused with `profile_lease` and nothing is touched (journal: `profile_lease_refused`, path `checkout`). API reads and commands on a warm tab take the lease themselves when a side path did not, with the same key and re-entrantly, so nested calls neither deadlock nor switch keys. At the end of every read, command and publish job the lease depth is compared with its start: a lease left taken is released and journaled as `profile_lease_leaked` (no ids), so one forgotten acquire can no longer block other processes. Real two-process tests cover read, checkout, warm session and leak against a second process. Restart the dashboard after the release (Python changed).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1519).

## ACL-2504 — Use target replaces the whole target, not only its name — 2026-11-10

In the Country Workbench, "Use target" on an ad set that already had a chosen target changed only the name in the field: the hidden targeting code stayed, so `cbTargetingCommit` exited early. `applyTarget` now clears the hidden code and hint before substituting, so interests and code follow the name. Template change only (`report.html`), picked up by the dashboard without a restart.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1504).

## ACL-2369 — Memory limit no longer stops actions on an open profile — 2026-11-09

Account actions (Check plan and the like) on a profile that is already open are no longer stopped by the memory limit: the first action on a warm profile always goes, and memory limits apply only to opening a profile; a second action at the same time on an already open profile is held only by the action-count limit, not by memory. When the limit does stop something, the message says how much memory to free (for example "free about 600 MB more"). The default and the startup-only reading of ACL_MEMORY_MAX_USED_PCT are unchanged. Restart the dashboard after the release.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1369).

## ACL-2506 — Lifetime form test uses relative dates — 2026-11-10

The Lifetime budget form test in `tests/test_acl1448_israel_time.py` typed the fixed first day 2026-11-10 and failed on that very day, because a start that is already in the past is moved to the current hour (ACL-2462). The test now builds the period from the current Israel-time day (first day = today + 3, last day = first day + 5). New York offset and schedule expectations use the actually selected start and Python ZoneInfo instead of fixed winter offsets. The existing browser scenarios cover the current relative period, winter, summer and mismatched US/Israel daylight-saving dates. Exact date assertions retain the independently selected fixture period even if Israel midnight passes before they run. The "first day is today" behaviour keeps its unchanged test. Test-only change; no application or installer behavior changes.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1506).

## ACL-2495 — Builder no longer lists accounts removed on the Accounts page — 2026-11-09

The Campaign Builder now skips accounts removed with Remove on the Accounts page (such as FacebookMKTOBFLV97 KW and W72 KW); a restored account is listed again. Restart the dashboard after the release.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1495).

## ACL-2491 — Check plan finds interests through the ad account search — 2026-11-09

Interests that the Ads Manager targeting box accepts are now found by Check plan too: after a miss in the interest search the resolver also looks the interest up through the ad account search (`act_X/targetingsearch`, one extra optional read per miss).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1491).

## ACL-2419 — Home accounts: status comes from Meta, a stale "no warning" is never shown as fact — 2026-11-09

Every campaign-list read already fetches the ad account (`account_status`, `disable_reason`); it now also stores that status (no extra request). A `clear` status older than 24 hours, or followed by a failed read, is shown as **unknown** with its date instead of "no warning"/"active"; disabled, restricted, review and blocked statuses stay visible and are marked "not refreshed". Home counts an account with such a stale or failed `clear` as **Unknown** even if it has spend, and the State cell shows the status word, the read time and the disable reason. After **Open** succeeds, one **status-only** read goes through the existing refresh queue (same lease, pause, cooldown and call budget; no timer or polling; a second click while one is queued adds nothing): exactly one request to the ad account itself — no campaign tree, no insights, no country split — and it never replaces the saved campaign list.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1419).

## ACL-1862 — Close/Open profiles take the profile lease — 2026-11-09

"Close profiles" and the fresh start of "Open profiles for today" now run under the physical profile lease (non-blocking). If another ACM operation (a read, a publish, another process) is using the profile, the button answers "busy" / "profile_lease" at once and nothing is stopped or started; one busy profile does not break a batch. The lease is taken after the memory/start-turn waits, so readers are not stalled. Adds the `try_lease` helper (for ACL-2091) and the `profile_lease_refused` journal event (no ids). Remaining parts of the task (checkout fails closed, job-end assertion, mixed-path tests) follow in separate PRs.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/862).

## ACL-2494 — Builder shows accounts whose country is set on the Accounts page — 2026-11-09

The Campaign Builder now takes an account's country from the Accounts page links when the account map has none, and matches the sheet by (account, country), so accounts such as FacebookDoc283 appear in the builder.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1494).

## ACL-2474 — Asset-feed ad without a primary text is accepted — 2026-11-09

Check plan and the write guard no longer refuse an asset-feed ad (several texts or a Stories / Reels file) that has a headline but no primary text: Meta accepted it in the live run of 2026-11-08, so it is now only a "no primary text" warning. The rule `feed_texts` now fires only when the headline is missing; the request leaves out `bodies` when there is no primary text. A primary text without a headline and an ad with no texts at all are still refused (not yet verified live).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1474).

## ACL-2293 — Run limits in Settings and a "ceiling reached" wait — 2026-11-09

Settings → "Run limits" changes the profile ceiling (1-8), heavy actions at once (1-3) and the
memory share that stops new profiles (50-95%) without restarting the dashboard. A change applies to
the next start decision; running jobs are never stopped. More than 3 profiles or more than 80%
asks for one confirmation (the server also requires `confirm: true` for such a raise); "Reset to default" writes the defaults explicitly. A run held by the
ceiling now says so ("Waiting: 5 of 5 profiles in use (ceiling 5)"), and a run held by the heavy-action
limit says "heavy actions in progress" instead of "another account". Telemetry: `run_limits_changed`
(numbers only), `ceiling_reached` and `effective_limit` on `slot_decision`.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1293).

## ACL-2441 — Builder drag: drop on a campaign card, only accounts of the campaign's country — 2026-11-08

A campaign dragged in the Builder drawer can now be dropped anywhere inside another account's block, including on one of its campaign cards; the copy is added as one more campaign and the whole account block is highlighted. While dragging, the grey "Drop here" zones and the account list of the `Copy to…` menu show only accounts of the campaign's country (the dragged campaign's own account is never offered). If there is no other account for that country, a note "No other account for <country>" is shown instead. Copy rules are unchanged. Dashboard only (`report.html`).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1441).

## ACL-2473 — Check plan: refused-lookups note only for terms without candidates — 2026-11-09

The "Meta refused the … lookup … could not be checked there" note is now added only to
targeting terms that have no candidates at all. A term with candidates but no exact name
(for example "Income") shows just the plain reason, so the buyer is not led to blame the
account. Python change: restart the dashboard after release.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1473).

## ACL-2470 — Memory gate waits up to 10 seconds before refusing an unqueued action — 2026-11-09

When free memory is below the reserve, an action that nobody queued (a read, a profile start) now re-checks
every 1-2 seconds for up to 10 seconds before it refuses. A short dip while a profile starts no longer fails the
action; a sustained shortage still refuses with "Not enough free memory - close a profile and retry" and the
same numbers in the log as in ACL-2400. Publish jobs keep waiting in the queue (ACL-2278), the wait for a busy
account gate is unchanged, and the 92 % default and its migration are not touched. Restart the dashboard after release.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1470).

## ACL-2478 — Offline probe tooling for ACL-2344 step 0 — 2026-11-09

Offline probe tooling for ACL-2344 step 0; no behaviour change; the light work tab itself is not implemented. Adds an offline probe (`src/fb_ads_rpa/light_probe.py`, `scripts/probe_2344_p1.py`) for running in-page Graph calls from a light same-origin document instead of the full Ads Manager tab. The probe serves the light document from the browser and fails every other request of its own tab (interception pattern `*`, Network enabled on the probe tab only so service workers are bypassed, the document is inert under a no-script/no-worker CSP, the tab is set offline as a last line, interception stays on while the tab lives; a service worker acting on its own outside the probe tab is not controlled); a dummy string is handed over through a BroadcastChannel. The probe script is gated to the Doc120 profile (loopback CDP url plus an explicit `--profile-id` equal to Doc120's in the machine's account map). `RawCdp.call` and `PageTab.call` gained an optional `on_event` hook, and `RawCdp` queues messages that nested calls from a handler would otherwise drop; callers that do not pass it behave as before. No publish, read or write code path uses the probe, and the `ACL_LIGHT_WORK_TAB` mode does not exist. The live probe and the implementation stay in ACL-2344.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1478).

## ACL-2397 — Builder: a drag always copies, bigger handle — 2026-11-05

Dragging an ad or a campaign in the Builder now always makes a copy; the original is never moved or removed (Ctrl/⌥ no longer matter). Undo removes exactly that copy. Dropping a card on its own place does nothing (use Duplicate); the `Copy to…` menu (formerly `Move to…`, no Move|Copy switch) may still copy in place. A card whose campaign is being built can be dragged out; the destination account/campaign lock stays. The drag handle is now a 32×32 px target on ad cards and campaign rows, with a hover state, and a click on it opens `Copy to…`. The builder never writes a `copy n` suffix (that is the publisher's, ACL-2250). Dashboard only (`report.html`).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1397).

## ACL-2393 — Warning when the campaign name and the targeting differ — 2026-11-05

The builder now warns when a campaign name mentions a targeting preset (for example Green) and a different one is selected (for example Mix2). It is only a warning; you can still publish.
A line under the name shows `Name says Green, targeting is Mix2 – fix one of them` (or `…but no targeting is selected – pick one`), with a `Use Green` button when the name has exactly one preset. The same text appears in the Publish confirmation (button "Build anyway") and as a note above the Check plan result. Presets are matched as whole words of the name; the card's own parts (country, OS, creative type, asset, age, date) never count, and any ad set's targeting satisfies the name. Dashboard page only; nothing is sent to the server.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1393).

## ACL-2392 — Builder: short plain-language errors, raw Meta text only in the details — 2026-11-05

Publish failures now show one short English line with the next step (for example "Targeting options were merged by Meta - replace the interests and republish") instead of raw Meta text, codes and ids. Unknown, unconfirmed and timed-out steps name the stage (for example "while creating ad set \"X\""). The raw text, codes, stage and readback lines now live in the header "Recent runs" popup (Show details expands per run, with a Copy details button; older history lines still render); the builder shows only the plain line, what was left in Meta and a "Details in Recent runs" link. `publish_history.jsonl` lines gain `failure` and `error_details`. New table and classifier in `src/fb_api/plain_errors.py`; `result_dict`/`dry_run_result` carry a `failure` object, `job["errors"]` holds the plain line and `job["error_details"]` the raw. Meta subcode 1870226 (reported by Meta as code 1 / http 500) is now worded as a rejection with what was left in Meta; the stop itself is still an unknown write for gating, so the job stays blocked as before. Readback mismatches show as one summary line. Gating (`publishable`, `blocking_failures`, `WritesBlocked`) and the event log content (`publish.result` keeps the raw error and readback lines) are unchanged. Python changes need a `serve.py` restart; the template loads without one.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1392).

## ACL-2471 — Targeting resolver: category in parentheses — 2026-11-08

Targeting resolver: an interest name that Meta returns with a category in parentheses, for example "swing trading (investing)", now matches exactly when it is the only one with that base name; two or more stay candidates for a human.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1471).

## ACL-2467 — Builder: Publish buttons show a spinner while the plan check runs — 2026-11-08

Builder: after Publish is pressed both Publish buttons show a spinner and the elapsed time while the plan check runs, and stay disabled until the confirm window opens, the gate blocks or an error happens.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1467).

## ACL-2465 — Builder: Lifetime start of today that passed in the queue is moved forward — 2026-11-08

The server no longer refuses a Lifetime job whose start of today passed while it waited in the queue (owner's run on Doc280: sent 17:51 with start 18:00, checked at 18:06). Such a start moves to the next quarter hour that is at least 5 minutes ahead (seconds count: 09:10:30 gives 09:30), and the run result and Check plan say so ("start 18:00 had passed ... moved to 18:15", Israel time). A repeat or resume of the same draft recognises the moved start in Meta and reuses the campaign instead of creating "copy 1"; any other start edit is still a difference. A start on an earlier day is still refused, Daily is unchanged. Needs a server restart.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1465).

## ACL-2400 — Memory threshold 92 % on every dashboard, and an immediate memory message — 2026-11-08

- **Default 92 %.** `ACL_MEMORY_MAX_USED_PCT` now defaults to 92 (was 75). With the usual work open (Claude sessions, a
  browser, one or two Multilogin profiles) memory in use stays at 86-89 %, so with 75 or 85 Check plan and campaign reads
  waited about 5 minutes for memory and then failed. At least 1 GB always stays free on small laptops.
- **One-time update migration.** On the first start of this version a machine `.env` that holds an explicit
  `ACL_MEMORY_MAX_USED_PCT` below 92 (75 or 85 from earlier releases, or set by hand) gets 92. The old `.env` is kept in
  `backups\memory-92-<time>\` inside the settings folder. The edit is made under the `.env` lock, byte for byte (line endings, BOM and other text stay; `export`, quotes
  and a trailing comment are handled). The migration is recorded in `migrations.json`, so it runs once:
  a value set later in Settings (even 75) is never overwritten, and a machine without the key is left alone. Values of 92
  and above are not touched. A package copy of the settings never brings an old default (75/90) back.
- **Immediate memory message.** When memory holds an action nobody queued on a profile that is already open (Check
  plan, a campaign read) or the memory check before a profile start fails, it says at once
  `Not enough free memory - close a profile and retry` instead of waiting 2-5 minutes and then showing a generic read
  error. Check plan's response and its `api_plan_check` record carry the memory code and text, and the log keeps the
  numbers (free GB, used %, limit). Publish jobs still wait queued for memory (ACL-2278). Not changed: a closed
  profile that must wait for a free slot in the profile queue (a read or a start without a job) still waits there
  as before. The gate maths is unchanged.
- `.env.example` shows `ACL_MEMORY_MAX_USED_PCT=92`.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1400).

## ACL-2403 — Primary text and headline are optional — 2026-11-05

An ad can be published without a primary text or a headline: Check plan only warns, and the ad is sent without the empty field. An ad with several texts or a Stories / Reels file still needs both (new Check plan error "Several texts or a Stories / Reels file need a primary text and a headline", instead of a refusal at Publish). The RPA flow with empty texts is unverified.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1403).

## ACL-2462 — Builder: Lifetime start time for today no longer goes stale — 2026-11-08

Lifetime form: the start time for "today" is recomputed on every sync and once a minute, so the form no longer says "First day is in the past"; the Lifetime summary updates as the budget is typed. Template only: reload the page.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1462).

## ACL-2457 — Dashboard: bulk edit of budget, age, gender, languages and placements — 2026-11-08

On the Home campaigns table, tick several campaigns of one account and press "Bulk edit": budget (daily or lifetime, as each campaign has it), age range, gender, languages and a placements preset (Advantage+ or the ACL default). A preview shows before and after per campaign and nothing is written until you press Confirm. Only the fields you filled in are written, through the same human-confirmed command path as ACL-1800 (re-read before writing, one write per object, readback after). A failed or skipped campaign is listed with its reason and does not stop the others. API backend only; with the RPA backend the control is disabled with the reason "API backend only". The in-page write policy now also allows `lifetime_budget` and a validated `targeting` object on an existing object (ad sets keep every other targeting setting as read). Restart the dashboard after release (Python changes).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1457).

## ACL-2456 — Builder: copy a campaign to other ad accounts — 2026-11-08

"Copy to accounts" on the campaign card now works with the API backend (it is disabled with the reason "API backend only" on RPA). Pick one or more other accounts; the dialog reads the account map and the cached account readings (no Meta call) and shows the target pixel. The copy goes into the target account's own builder form as an ordinary draft: its tracking link, Page Automatic, Instant Form ids cleared. When the target currency differs from the source, or either is unknown, the source amount is not copied; the buyer types the budget for the target. Nothing is created by the copy: Preview and Check plan still apply and campaigns are created PAUSED. One Undo takes back all copies of one action. Python change: restart the dashboard after the release.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1456).

## ACL-2455 — Lifetime run is a range of days, hours are picked for every day — 2026-11-08

The owner found it confusing that a Lifetime campaign's Start and End carried a time of day, which read
as the hours the ads run. The builder now asks for a First day and a Last day (date only, Israel time):
the run starts at 00:00 on the first day (at the next full hour when the first day is today) and ends at
the end of the last day. The hours grid ("Hours (every day, Israel time)") is always shown under the dates
with every hour on; switching hours off makes a schedule that repeats on every day of the run, and with
all hours on no schedule is sent. The form still sends `start_time`/`end_time`/`schedule`/`schedule_on`
as before, so the server, drafts and plans are unchanged; drafts with a time of day show their dates.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1455).

## ACL-2443 — Builder: lifetime budget and delivery schedule in the account time zone — 2026-11-07

The Builder budget block now has a Daily / Lifetime switch. Lifetime takes a start and an end date-time in the ad account time zone (read from the new `GET /api/account-facts`), and an optional 7x24 hour grid that is sent as `adset_schedule` (`pacing_type` ADVERTISER time zone). Write policy, draft, creator, Graph calls and preflight know the lifetime fields; the plan cache schema is now 2, so cached plans from older versions are rebuilt. A live Lifetime publish in Meta and non-USD minimums are not verified yet. Python changed: restart the dashboard.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1443).

## ACL-1448 — Lifetime start, end and hours are entered in Israel time — 2026-11-07

In the campaign builder the Start and End of a Lifetime budget and the hours grid are now Israel time
(`Asia/Jerusalem`; `ACL_TEAM_TIMEZONE` overrides it, an invalid name falls back with a warning in the log).
Before this they were read as wall-clock time of the ad account. Check plan and the build convert them to the
account time zone: Start and End by their own dates, the grid by the difference between Israel and the account
at the campaign start (shifted hours cross midnight into the neighbouring weekday, Sunday and Saturday wrap
around). A difference that is not a whole number of hours is refused. If the difference changes inside the
term (Israel and the account change clocks on different dates), Check plan shows a warning with the first date
(and "until <date>" when it returns) and does not stop. The read-back compares what Meta stores with the
converted windows. The grid has a preset "Don't run 01:00-05:00 every day" and a line under it that shows what
Meta gets in account time. The zone is set by the server (`ACL_TEAM_TIMEZONE`), not by the form, so slots and
drafts have no new keys and Daily campaigns are unchanged. Lifetime drafts saved before this change keep their
times, which are now read as Israel time.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1448).

## ACL-2334 — Package shadow config no longer overwrites the real machine config — 2026-11-06

The merge of the Claude MSIX package copy is skipped when ACL_CONFIG_DIR is set explicitly. A shadow value never turns an absolute path into a relative one or an explicit setting into a code default. Each merge logs the key names only (no values).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1334).

## ACL-2250 — Duplicates get a `copy 1, 2, 3 …` counter and always publish — 2026-11-04

A campaign name that is already on the ad account no longer stops the run or becomes `NAME_2`: the robot
publishes `NAME copy 1`, `copy 2`, … (highest live number + 1) on the campaign and every ad set, with no
limit on the count. A finished job published again always makes the next copy; a stopped run is finished
(not copied) by a small local name record that lives until the end of the job, so Publish all after a
stopped job does not copy the finished campaigns. A copy reuses the uploaded video. A name over the limit is
a clear `name_too_long` stop (also an ERROR in Check plan). The stats parsers ignore the counter.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1250).

## ACL-2330 — Vault migration cleans up clear-text secret lines — 2026-11-06

The migration now drops an earlier duplicate of a secret key (dotenv ignores it; the encrypted backup keeps it). A connection-sheet sign-in or startup refresh rewrites a clear-text secret line even when the value is unchanged, so it gets encrypted. The migration notes now match each case and point to Connections -> Sign in with Google.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1330).

## ACL-2243 — Failed read of the confirmed targeting store is not an empty store — 2026-11-06

A damaged or unreadable confirmed-targeting file is now reported as a read failure with a plain-English message and is never overwritten; a missing file is still an empty store. Resolution stops instead of guessing, and the `/targeting-resolver/cache`, `confirm` and `clear` routes answer 409. Python changed: restart the dashboard after deploy.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1243).

## ACL-2439 — Event log tests no longer depend on a fixed date — 2026-11-06

The event log store tests built their events with a fixed date (2026-10-30) while asking for the last 7 days against the real clock, so three of them failed on every branch after that window passed. Fixture timestamps are now computed from the current time (one day ago for events that must stay in the window, 30 days ago for the one that must be dropped). Tests only; no production code changed.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1439).

## ACL-2267 — Check plan remembers resolved targeting for 60 days — 2026-11-02

Countries, audience languages and library terms that Meta matched exactly are now remembered on the
machine for 60 days (`facts_cache.json` next to the machine config; `ACL_FACTS_CACHE_DAYS`, `0` turns it
off), so a repeated check, or the first check of another account, does not search for them again.
Interest ids from this cache are still confirmed by Meta on every check in the same batch that
already runs; an id Meta rejects is dropped and the term is searched again, so a removed interest never
fails the check. The ad account, pixels, Pages, currency and timezone are always read fresh, and an
answer without an account id now counts as a different account. "Clear" on a term in Check plan
forgets it in both caches. [Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1267).

## ACL-2084 — Square file in the Stories / Reels slot — 2026-11-04

The Stories / Reels file may now be 9:16 or 1:1 (images and videos); the main file stays 1:1 or 4:5, so
4:5 or 1:1 in Feed with a separate square file in Stories / Reels publishes as a two-file pair.
The same file in both slots (the same path, or a copy with the same bytes under another name) is used once
as the main file with a warning: Meta refuses one asset under two placement labels ("All ad asset values
must be unique", live run on Doc120, 2026-11-04). Changing or clearing the main file clears a slot that
still held it. Check plan shows the Stories / Reels file of every pair. A restored Video ad now searches
videos, not images.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1084).

## ACL-2266 — Check plan asks Meta only about changed campaigns — 2026-11-02

Check plan now remembers the clean result of every campaign on the server (in memory, 60 minutes by
default, `ACL_PLAN_CACHE_TTL_MIN`, `0` turns it off). A campaign counts as unchanged when its draft
as the server builds it (library texts, link, pixel, Page, interests) and its creative files
(size and modification time) are the same, for the same ad account, country and day. Unchanged
campaigns are answered at once without opening the Multilogin profile or calling Meta; only edited
ones are read. The panel says how many campaigns were served from the saved result, shows "Checked
at HH:MM" on the campaign card (also after a page reload) and offers "Re-check all". Publish still
runs its own full pre-flight and refuses on a real error. A finished publish job for the account and
a confirmed or cleared targeting term drop the saved results. The 10-minute memory of the page
(ACL-2003) is removed: the server is the only place that remembers a result.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1266).

## ACL-1345 — Builder: drag an ad or a campaign to another place (move, Ctrl = copy, Undo) — 2026-11-01

An ad card can be dragged by its ⋮⋮ handle onto a campaign in the tree (it lands in Ad set 1) or onto one of
its Ad set nodes; a campaign can be dragged onto another account, including accounts with no drafts yet.
Plain drag moves, Ctrl (⌥ on a Mac) copies. The same actions are on the "Move to…" button of every ad card and
campaign row (keyboard; on a campaign row it appears on keyboard focus so the narrow tree keeps its width). A moved card keeps all its fields but takes the destination account's
tracking link, ad account and profile; the Facebook Page and Instant Form of the old account are cleared; a
cross-country move asks first. A toast says what happened and offers Undo (10 s, last 10 moves, Ctrl+Z);
a same-name campaign in the destination is kept with a warning, a campaign left without ads gets a blank ad.
Cards of a campaign that is being built cannot be dragged and accounts that are being built cannot receive
cards. Draft-only change in the Builder page; no server, robot or Meta call.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/345).

## ACL-2347 — Shared action log (event log) — 2026-10-30

Every API publish, plan check, account check and budget/status command now leaves events in a
local outbox (`event_outbox/` next to the machine config). A background thread ships them in
batches to a Cloudflare Worker (Cloudflare KV storage, written with the team library token); the owner
downloads them into a local SQLite with `scripts/acl_log_pull.py` and reads them with
`scripts/acl_log_report.py`. Nothing is shown to the buyer, the log never makes a new Graph or
Multilogin request, a failing log never changes a publish result, and `ACL_EVENT_LOG=0` turns it
off. Sending stays off until the Worker address is filled in (`DEFAULT_URL`). Meta ids and ad copy
are kept; tokens, passwords, proxy credentials and link parameter values are never written.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1347).

The telemetry now records when a job starts waiting for memory or a slot and every real reason of that
wait, the size, hash, mode and time of each video upload, and marks silence during an upload as waiting,
not as a hung tab. Results and the dashboard do not change.

## ACL-2345 — A tab that died resumes the publish once by itself; a profile starts below 75% memory — 2026-10-30

A publish job stopped by `page_unresponsive` / `page_failed` now closes its profile, waits (up to
`ACL_AUTO_RESUME_WAIT_S`, default 600) until the memory gate admits a new profile, reopens it and runs the same
campaign again, once per job. The panel shows "Paused: the computer is short of memory, will continue by itself".
It never resumes after an unknown write, a login / checkpoint / policy stop, a readback mismatch, an owner Stop, or a
`page_failed` with a write possibly in flight; nothing is resent (the rerun reuses what exists). Telemetry: a
`job_phase` row with `note: auto_resume` and the final `api_create_campaign` row with `auto_resumed: true`.
`ACL_MEMORY_MAX_USED_PCT` now defaults to 75 (was 90); the env override stays.

## ACL-2328 — Staggered profile start no longer held indefinitely by 70-85% CPU — 2026-10-30

The ACL-2283 staggered start waits for the CPU to settle below `ACL_LOAD_CPU_PCT`, which ACL-2316 lowered to 70,
and that wait had no upper bound. The CPU part of the wait is now capped by `ACL_START_MAX_HOLD_S` (default 180 s):
after it the next profile starts even on a busy CPU. Only the CPU condition is waived: the ACL-2255 memory gate
(more than 90% memory used) is checked outside this wait and still holds the start, profiles still warming up keep
the turn, Stop still cancels, and the waiting job keeps its live CPU/memory numbers and silence-watcher beats.
The tab patience of ACL-2299/2316 still uses `ACL_LOAD_CPU_PCT` (70).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1328).

## ACL-2321 — Proxy or TLS error at the first navigation is retried once — 2026-10-29

A proxy or TLS network error (ERR_SSL_PROTOCOL_ERROR, ERR_PROXY_CONNECTION_FAILED, ERR_TUNNEL_CONNECTION_FAILED, ERR_TIMED_OUT) at the first navigation of a tab is retried once after about 30 s; the job stays alive for the silence watcher during the pause. If it fails again the job stops with "The profile's proxy did not connect (SSL error for ERR_SSL_PROTOCOL_ERROR, otherwise network error <code>). Check the proxy of this profile in Multilogin, then try again. Nothing was sent by this attempt." Later navigations and writes are never retried. Telemetry records only the error code and the retry outcome, never the proxy address.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1321).

## ACL-2318 — Library token and BI password in the Windows vault — 2026-10-29

`ACL_LIBRARY_TOKEN` and `BI_MYSQL_PASSWORD` now go through `config.token_vault` (Windows DPAPI, current user) exactly like the Multilogin automation tokens: the machine `%LOCALAPPDATA%\ACL\.env` holds `dpapi:v1:...` instead of clear text, `load_env` opens the value into the process environment (so team library and BI readers are unchanged), and the connection-sheet sign-in and the manual fields write through `update_machine_env` into the vault. An older install with clear-text values is migrated once on the next start (encrypted backup kept, verified before replacing) and the .env keeps no clear-text copy. The values are also hidden by the existing log/telemetry/support-bundle scrubbers. Where DPAPI is absent (Linux/macOS/CI) the old clear-text behaviour stays. A line the app reads differently from the migration parser (for example a hand-written double-quoted password with a backslash escape) is left in clear text with a note instead of being sealed as a different value. A manual rollback to any build older than ACL-2318 first needs `scripts/acl_migrate_config.py --unprotect` (older builds do not open these two keys). The in-app updater is covered by `ACL_DEFER_TOKEN_PROTECTION`, and builds with ACL-2306 heal themselves through `refresh_on_start`.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1318).

## ACL-2316 — A silent tab is waited for below the busy line, then one replacement tab — 2026-10-29

Live runs at 59-76 % CPU (below the old 85 % busy line) still stopped with `page_unresponsive`. Now, on ANY machine:
- Check plan (the open/read path of account_spend, outside the warm registry too): a silent tab is waited for up to `ACL_READ_IDLE_WAIT_S` (75 s) when the machine is idle, or the ACL-2299 patient budget when busy; then ONE replacement tab; a second freeze stops with the same message and keeps the window open as before.
- Publish: a tab that stops answering before a call was sent waits the same 75 s on an idle machine. Nothing written for the current campaign: one ACL-2262 replacement tab, then the job goes on. A write already sent is reconciled first (ACL-2301) and never resent or replaced. If the replacement tab freezes too on a machine that is not busy, the stop and the ACL-2262 pause stand (no queue wait).
- The idle waits of one lease never add up to more than 75 s. Waits beat the silence watcher (no `step_stuck`). Stop rows log `cpu_pct`, `memory_pct`, `busy`, `page_count_*` and `waited_s`, including `spend_profile_kept_for_problem`.
- `ACL_LOAD_CPU_PCT` default 85 -> 70: the three freezes of 2026-10-29 were at 59, 74 and 76 %; 70 puts two of them under the long busy wait and the staggered start, the 59 % one is covered by the 75 s idle wait. Override with the env variable.

Bound on the wait: idle machine 75 s per lease (plus the 75 s open wait of the same attempt), at most two leases (original + one replacement), so about 5 min; busy machine as ACL-2299 (`ACL_PATIENT_READY_S`, 480 s per lease).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1316).

## ACL-2311 — Publish button in Connections, and Connections on the cached page — 2026-10-29

The Connections dialog has a new "Publish my connection settings" button for the
team lead. It asks for confirmation, calls the existing publish endpoint and lists
one line per connection (team library, BI) plus plain-words notes such as "This
computer has no BI connection to share"; errors like "no connection tab" and "no
edit access" are shown as they are. The publish guards are unchanged.

The dialog code moved from `report.html` to `src/web/static/connections.js`. The
saved page that is shown right after a restart (up to about 15 minutes while the
report rebuilds) now gets a Connections button in its state bar and loads that
script, which always belongs to the current build, so Connections works before
the rebuild finishes. The loading screen without a saved page is not changed.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1311).

## ACL-2300 — Release a stale Multilogin lock before starting a profile — 2026-10-29

After the owner stopped a profile by hand, Multilogin X showed it as "Locked" and our start failed with "HTTP 500: can't lock profile". When a start answers "can't lock", no browser process of the profile runs on this machine and Multilogin (`GET /api/v1/profile/statuses`) reports the profile as stopped (status "stopped" or absent; running-like or unknown statuses never release), the robot now releases the lock once through the launcher's documented stop call and starts the profile once more, inside Multilogin only. If the release fails or the profile is still locked, the run stops with a message asking to open the profile once in MLX Desktop (click "Locked"). A profile running here keeps the "opened by hand" rules; other start errors are unchanged. The release is written to telemetry (`profile_lock_released`) and shown as a step.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1300).

Owner decision 2026-10-29: when Multilogin lists the locked profile as browser_running, the robot stops it once through the launcher stop and starts it again (the existing soft stop and reopen path), then ends with a message if it is still refused. An unknown status is never touched: the message asks to click "Locked" in MLX Desktop. Telemetry `profile_lock_released` carries the reason (`stopped` or `browser_running`). The live "Locked" check moved to ACL-2323.

## ACL-2319 — Empty Google sign-in client is never bundled, copied or preferred — 2026-10-29

An `oauth_client.json` now counts only if it is JSON with `installed.client_id` or `web.client_id`.
The installer spec skips an invalid file, the migration copies only a valid one and lets a valid bundled
file replace an invalid local copy (machines that ran release 1315 repair themselves on the next update),
and a valid local copy is never overwritten. Sign-in with an invalid client says "Google sign-in is not set up on this computer".
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1319).

## ACL-2314 — Desktop notification when Check plan or Publish finishes — 2026-10-29

When the dashboard tab is hidden or the window is not focused, the end of Check plan and of a Publish run now sets a badge on the tab title and favicon ("Ready to publish" / "Needs attention") and, if the manager pressed "Notify me when done", shows a Windows notification ("Check finished: N accounts ready" or "N ready, M need attention"; "Publish finished: X of Y campaigns published"; "A job is waiting for your action", once per waiting episode). Clicking it focuses the tab and shows the result. Permission is asked only from that button, never on page load; if it is denied or the API is missing, only the tab badge is used. Optional sound is off by default. The preference is stored per viewer in localStorage. All icon links are swapped (Chrome uses the SVG). The text carries counts only.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1314).

## ACL-2312 — Load the Google OAuth client in Windows release builds — 2026-10-29

The release workflow writes the Google desktop OAuth client from the
`ACL_OAUTH_CLIENT_JSON` Actions secret into the temporary packaging directory
after setup tests and before the onedir build. Automatic delivery forwards the
same optional secret to the reusable publisher. The JSON contents are never
committed. Packager support and Google sign-in are supplied separately by
ACL-2306 (PR #1307); this change does not publish a release.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1312).

## ACL-2299 — Tabs that freeze under load: restored tabs closed, busy-machine waits — 2026-10-29

At every robot tab open (a fresh start, attaching to a profile the owner opened, and every replacement tab) the Ads Manager tabs the profile restored are closed, before the first Graph call. Only Ads Manager pages of the profile's own browser context are closed; the tab we drive, any page with a debugger attached, any tab driven by this process or listed in the warm store (the other server on this machine) and every non-Ads-Manager tab are kept. The browser always keeps at least one page besides the one we drive: nothing is closed when there is only one other page, and at most all-but-one of the others are (a lone restored page closed on the live run made the browser exit). An owner's own Ads Manager tab with unsaved edits is the one remaining risk. `page_count` before/after, closed, `skipped_attached` and `skipped_owned` are logged in `fb_api_tab_context`.

A tab that stops answering in the middle of a job while the machine is busy (same CPU reading as ACL-2283 B) is waited for instead of stopping at once, from ONE budget per lease (`ACL_PATIENT_READY_S`, 480 s); a read is asked again (at most twice), a write only waits before it is sent and is never resent. If nothing was written for the current campaign and the wait ran out, the ACL-2262 replacement tab is used once, then the job goes back to the queue (yellow, no attempt limit) with the campaigns that are left. Campaigns a stopped job never began show "Not started", not failed. On an idle machine the ACL-2262 stop and pause stay. Check plan, which writes nothing, waits the short `ACL_READ_IDLE_WAIT_S` (75 s) on an idle machine and the full budget on a busy one, then tries one replacement tab. Waits beat the silence watcher (no `step_stuck`). Stop rows carry CPU %, memory % and page counts.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1299).

## ACL-2306 — Connect the team library and BI with Google sign-in — 2026-10-29

The library token and BI credentials live in one private Google Sheet shared by the team lead. Setup and the dashboard (Connections) get "Sign in with Google": the dashboard reads the sheet as the employee, saves the values only in the machine settings, and shows one check line each for the team library and BI. Machines re-read the sheet at start, so rotating a value means editing the sheet. Unsharing the sheet only stops the next refresh: to cut a person off, unshare the sheet AND rotate the library token and BI password (a machine keeps the last values it saved). The Google sign-in client is bundled from a CI secret, never from git. With BI connected the Stats workbook is optional and accounts come from BI. The lead can publish the values the running dashboard loaded, with a clear message when nothing is there to share. Nothing is forwarded by hand and no secret is shown, logged or built in.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1306).

## ACL-2301 — A Graph read timeout no longer stops a half-built campaign — 2026-10-29

A Graph read that fails with `network`/`network_timeout` is now retried per call (3 attempts, 5/10/20 s backoff, job kept alive for the silence watcher, `graph_retry` rows in telemetry) instead of once per Graph session, so one early blip in a long video job no longer uses up the only retry. A session-wide cap of 30 retries remains. A write whose reply was lost to a network timeout is checked by readback twice; if the object exists it is used, if not the write (without a file) is sent once more. Media uploads and unclear Meta replies (5xx, codes 1/2, non-JSON) still only reconcile and stop. Other errors are unchanged.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1301).

When a Graph stop still happens after the campaign was created, the message now says what stays in Meta ("Publish again" reuses it, no duplicates) and lists the ads not reached as "Not created"; the next campaigns of the job already show "Not started". The wait before a write resend is about 20 s. Not changed: `timeout_ms` stays 15 s (30 s cap) because there is no slow-proxy data yet; revisit after `graph_retry` rows show it.

## ACL-2283 — Staggered profile starts, patient readiness and memory by share — 2026-10-28

Starting several accounts at once on a loaded machine no longer stops jobs with page_unresponsive or "profile closed while the action was starting".
- Staggered start: profiles of jobs start one at a time. The next start waits (job queued, yellow, live CPU / memory numbers) until the previous profile's tab answered and the CPU has been below `ACL_LOAD_CPU_PCT` (85) for `ACL_START_CPU_SETTLE_S` (5 s). No attempt limit; Stop cancels.
- Patient readiness: on a busy machine (CPU at the level or other profiles still warming up) a tab that has not answered yet is waited for up to `ACL_PATIENT_READY_S` (480 s) instead of the short limit. On an idle machine today's limit and the ACL-2262 frozen-tab rule stay.
- Memory by share used (checked again right before the start, after the start turn is obtained; over the line gives the turn back and waits queued): the start gate of this flow follows the ACL-2255 rule (a profile starts while up to `ACL_MEMORY_MAX_USED_PCT`, default 90, percent of memory is in use); a job that waits for memory stays queued with live numbers.
- Fallback: "profile closed while the action was starting" with nothing sent to Meta goes back to the queue when any local sample (before the start, at the failure, a few seconds after) shows a busy machine; the pause before the next start grows 15 s, 30 s, 60 s ... up to 5 min. A failure on an idle machine or after a write to Meta still stops.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1283).

## ACL-2292 — Publish run history that survives a restart — 2026-10-29

When a publish job ends (done, failed or cancelled) the dashboard appends one JSON line to `publish_history.jsonl` in the ACL config dir: job id, account, times, build, and per campaign the name, verdict, campaign / ad set / ad / creative ids, warnings, blocking failures, error and steps. Tokens, cookies, passwords and URL query strings are removed before writing. `/publish-jobs/<id>` reads this file when the job is no longer in memory, and a new "Recent runs" button in the header lists the last 50 runs. The file rotates at 20 MB and keeps 3 old files.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1292).

## ACL-2290 — Readback accepts what publish accepted — 2026-10-29

The post-publish readback of a creative (`verified_content`) now uses the same acceptance as publish: an earlier upload of the same video (equal or unreadable length, ACL-2271) and the same labelled files in another order (ACL-2284) are verified. Whitespace-only primary texts, headlines and descriptions (Meta returns `[' ']` for none) count as empty on both sides. Any other difference is still a mismatch.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1290).

## ACL-2000 — Graph API video upload: compress first, resume a slow chunk — 2026-10-29

Heavy videos (over 45 MB) are re-encoded with the same ffmpeg compressor and cached copy as the RPA path
(`creative_compress.ensure_uploadable`) before the in-profile Graph API upload; the cached copy is
deterministic per source, so repeats upload the same bytes and find the video already in the ad account.
No ffmpeg or a failed encode uploads the original with a warning. A chunk that the page does not answer
(`no_file: ... did not answer`) is retried from the same offset in the same upload session, up to 3 times
with 10/20/40 s pauses, with job activity beats; the page staging call now waits 90 s instead of 30 s.
After the last attempt the job stops with the original message. Dry run never encodes.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1000).

## ACL-2272 — Reads never open a closed profile — 2026-10-28

Correction to ACL-2262: "reads ... only adopt a profile that is already open" was true for the warm path only.
The older cold read path (`_open_gated`, ACL-1580/1603) still started a closed profile for every read, so the
page-open refresh (ACL-2260), the 08/13/18 sweeps and the row-expand refresh could open every dashboard account.
Now page load, background and scheduled reads use only a profile that is already open; for a closed one the row
shows "the profile is closed, so nothing was read" with the last saved list kept and Retry offered, and nothing is
started, queued for memory, or sent to Meta. Actions the person starts still open the profile: Read spend /
countries / campaign read, Retry, shut-off, campaign commands, Page and forms reads, Check plan and Publish
(Check plan keeps the window `plan_keep_open_s()` as before).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1272).

## ACL-2255 — Parallel runs follow the share of memory in use — 2026-10-28

The gate that decides how many profiles may run at once no longer asks for "3.5 GB per profile + 3 GB reserve" (6.5 GB for every next profile, which capped a 31 GB laptop with 7 GB free at 2 runs although the ceiling was 5). A profile may start while at most 90% of the memory is in use (`ACL_MEMORY_MAX_USED_PCT`, default 90; at least 1 GB always stays free on small laptops). Running profiles are already in that share; only a profile that has just started and not yet taken its memory is charged by the measured size (or the estimate). The same rule is used by the queue, the account-action gate and the warm-start memory wait; the dashboard says "N% in use, a new profile starts below 90%". The ceiling default is unchanged.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1255).

## ACL-2284 — A found creative with other media no longer stops the publish — 2026-10-28

When the creative found for an ad (by receipt or by tag) is of the same account and identity but carries other
media (image hash or video id not accepted by the same-length rule), it is stale: it is not reused and the
requested content gets a new creative, with the warning "An earlier creative with other media was found and not
reused; a new creative was created." A matching creative elsewhere in the listing is preferred over writing, and
the same files in another order (main vs Stories/Reels) are accepted. A creative found by receipt that carries an
earlier run's tag is handled the same way. Foreign account, other Page, unreadable creative and any text, CTA or
link difference still stop. [Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1284).

## ACL-2279 — Show the first differing field when a repeated creative is not confirmed — 2026-10-28

When a repeated creative is found but not confirmed, the stop message now ends with
"First difference: <path>: expected '<a>' got '<b>'" (values trimmed). The new
`creative_recovery.first_diff` only explains the refusal; which creatives are accepted
or refused is unchanged.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1279).

## ACL-2278 — A job waiting for memory or the account gate stays queued — 2026-10-28

A publish or Check plan job no longer fails with "Not started: 1.6 GB free, 3.9 GB needed ..." (2 min)
or "Another account action is still running ..." (gate wait). It now stays queued (shown as queued in the
Builder with free and needed memory) until it can start or the user presses Stop, like the existing
`memory_low` slot queue. The message lists the finished/kept windows of other accounts, each with a
"Close window" action (`POST /publish-jobs/kept/close`, soft Multilogin stop, refused while a run uses
the profile). The connection-prepare request no longer waits for memory: it defers and the job opens the
profile itself under the queue. Memory checks stay local; no account is polled. Gate sizing is a separate
task (ACL-2255). [Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1278).

## ACL-2271 — Repeat publish follow-ups: earlier video upload, partly returned creative, preparation budget — 2026-10-28

Three small fixes found by live repeat-publish runs after ACL-2258:
- A creative reused from a confirmed receipt that points at an earlier upload of the same video is accepted when everything else matches; it is refused only when both video lengths are known and differ.
- An earlier creative that Meta returns only partly no longer stops the repeat with "An existing creative could not be fully read". It is read once by id: a creative that really exists and matches is still reused, and only one that stays unreadable is skipped.
- The connection preparation budget cap is 150 s instead of 45 s, so a slow profile start on a loaded machine no longer fails with "Connection preparation time budget exhausted".
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1271).

## ACL-2262 — Check plan and Publish open the account profile by themselves — 2026-10-28

Check plan and Publish (and the /connection/prepare call before Publish) bring up a closed Multilogin
profile through the existing warm path, not earlier than the first campaign. Reads, the 08/13/18 refresh
and shut-off commands only adopt a profile that is already open; adding an account to the Builder opens
nothing. A registered profile whose process vanished overnight or after a restart is re-adopted or reopened
instead of failing with "profile was closed ... Open profiles for today ... about 3 minutes"; those texts
are gone, and a profile that the previous job has just closed is waited for (bounded, local look) before it
is started. A hung Ads Manager tab (`page_unresponsive`) gets one tab replacement per freeze episode instead
of failing the job; if the replacement hangs too, the full 10-minute pause stands. The Publish row shows
"Opening the profile…". `ACL_PROFILE_RESTART_COOLDOWN_S` is unchanged; "Open profiles for today" stays as
an optional warm-up.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1262).

## ACL-2221 — Instagram identity from the Facebook Page — 2026-10-28

Pages without a linked Instagram now use an already existing Page-backed Instagram identity when one can be read. If the Page has none, Check plan and Publish stop before any write with a clear instruction: press "Use Facebook Page" for this Page in Ads Manager, then run Check plan again. The identity is never created automatically and a Page id is never used as an Instagram id. Facebook-only plans are unaffected.

## ACL-2003 — One pre-publish check per unchanged draft — 2026-10-28

The same unchanged campaigns were checked up to 10 times in a row, each time reopening the profile.
Check plan, the audit card "Check" and Publish all now share one in-flight check per form; the server
merges identical concurrent `/publish-plan` requests; a campaign not edited since its last successful
check (same draft revision and slot set, under 10 minutes) is shown from the stored verdict ("Checked N min
ago" with a "Check again" action) and Publish all uses it too. The UI now says that publishing never starts
by itself after a check. Where the ~140 s goes: `docs/system/PLAN_CHECK_TIMING.md`. Keeping the profile
warm after a check (ACL-2117 already does it for 10 min) is out of scope and awaits the owner decision.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1003).

## ACL-2260 — Report does not rebuild during a publish; banner no longer moves the Builder — 2026-10-28

The report no longer starts a rebuild of its own (new BI revision, restart, page open) while a publish job is live or a profile window is running, waiting or kept open: it keeps the report already in memory or the saved page, which says the rebuild is waiting, and rebuilds by itself once everything is idle. Refresh is never deferred. Scheduled account reads also wait for the same condition (the window is not marked done, so the next page open retries). The OUTDATED / "from cache" bar is now out of the page flow (fixed, bottom-left, under the Builder drawer), so the header and the Builder look the same with and without it. `ACL_AUTO_REFRESH` keeps its default (on for the packaged build and port 9090, off elsewhere): it only controls scheduled account reads, not report rebuilds.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1260).

## ACL-2258 — Repeat publish of the same campaign — 2026-10-28

Publishing a campaign twice with the same names no longer stops. A creative receipt of the same ad with another content fingerprint is treated as stale instead of an error (unreadable or foreign-account receipts still stop). When Meta answers a creative write with the earlier tagged creative and the only difference is `asset_feed_spec.videos[].video_id`, it is accepted with a warning unless the `length` of a differing video pair really differs (read-only GET of `length` only; an unreadable video is accepted). An interest id that Meta rejects as `Invalid id` in the batch `adinterestvalid` check is dropped from the confirmed cache and the term is searched again instead of failing the plan check.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1258).

Also: several identical creatives left by earlier repeats are no longer ambiguous (the oldest is used, ACL-2250); an old unknown-send creative receipt blocks only 15 minutes (`RECEIPT_UNKNOWN_S`); a re-uploaded video id is accepted even when the video cannot be read, and the pair is refused only if the lengths really differ (this relaxes the earlier rule).

## ACL-2249 — Accept the identical creative Meta returns on a repeated write — 2026-10-27

When a creative is written again with the same content, Meta answers with the id of the existing identical creative, which still carries the tag of an earlier run; the run used to stop with "Meta did not keep the ACL tag". Now a creative just written whose row has an `acl-` tag of another run is accepted when `creative_recovery.matches` confirms account, Page, form and full requested content, with the warning "Meta returned an existing identical creative (tag of an earlier run)". Mismatching content or another account still stops, a creative found only by name or tag is never adopted, and the current tag is never written onto the shared creative.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1249).

A resumed run of the same plan (for example after a failure on the ad write) accepts the same shared creative again: the local receipt is marked at acceptance and `matches` is re-checked on resume; a foreign-tag id from a receipt without that mark is still refused. The shared creative is reported as reused, not created.

## ACL-2248 — BI and Stats workbook count days in Israel time by default — 2026-10-27

Owner decision: BI and the Stats workbook use the time zone `Asia/Jerusalem` (IANA name, so summer time is handled) and the `calendar_day` boundary when the source declares neither. The yellow source notice now reads "time zone: Asia/Jerusalem (default); day boundary: calendar day (default)" and no longer says "Missing source metadata" for these two fields, so buyers need no machine `.env` keys. An explicit `BI_TIMEZONE` / `STATS_TIMEZONE` / `BI_DAY_BOUNDARY` / `STATS_DAY_BOUNDARY` or a `DATE_TIMEZONE` / `DAY_BOUNDARY` row value still wins; rows that declare different values stay unknown. The account's own time zone is still compared with the source's. Docs: ACL-103 "Currency and day boundary (103e)".
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1248).

## ACL-2092 — Shared connection preparation — 2026-10-27

Read, Check and Publish reuse healthy managed tabs, apply bounded readiness and
GET recovery, and support explicitly authorized graceful reopening of hand-opened
profiles. Lost dashboard replies retain the original publication request ID. Publishing prepares the connection only on the API backend; RPA publishing goes
straight to the job as before (an RPA `rpa_backend` answer never stops an action).
A refused or unanswered preparation settles only that account as "Not submitted: <step>" without halting the batch; a profile busy with
another operation (or a dashboard not bound to loopback) no longer fails Publish or reads before dispatch.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1092).

## ACL-1816 — Local rules evaluation and event triggers — 2026-10-23

Pure evaluation covers S1–S4 from supplied evidence, distinguishes matched,
not-matched and blocked results, and refuses S5 or unsupported actions. Missing
mapping, immature or insufficient outcomes, undefined ratios, target, manual hold,
parent pause and cooldown retain their explicit reasons. Priority arbitration is
deterministic: pause and scale-block decisions suppress related scaling, with one
mutation suggestion per object and no duplicate proposals for unchanged evidence.

A single queued worker runs after a new BI workbook, Evaluate now, or a completed
human Read campaigns. It reads local workbook/inventory/goal data and writes local
evaluation/suggestion journals; it never opens a profile, polls Meta or performs an
advertising mutation. Observe records only, and Suggest creates proposals for a
separate human command flow. Existing API/backend/loopback guards are preserved.

The refreshed source preserves current main's visibility checks and the original
asset-goal preservation fix. A confirmed human Undo now counts as an executed
action for cooldown. Re-evaluation cannot immediately propose another pause after
Undo, and an existing manual hold stays in force. Regression cases exercise the
complete gather/evaluate/worker path with and without that hold.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/816).

## ACL-2242 — Remove the Pause RPA button from the builder — 2026-10-27

The campaign builder no longer shows the "Pause RPA" button and its `rpaTakeover` handler: publishing runs through the Graph API inside the profile and never reads the takeover flag, so the button did nothing for a publish. The `/rpa-takeover` backend and `pacing.py` stay because Teach mode still uses the takeover flag. "Stop the run" is unchanged. A test asserts the builder has no Pause RPA button.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1242).

## ACL-2125 — sourced checks before API upload — 2026-10-27

The Meta registry now checks the documented 1000-character destination URL
maximum, the six Instant Form buttons, and the explicit right-hand-column
restriction for Instant Forms using LEAD_GENERATION. The existing pre-upload
adapter supplies the actual creative URL and targeting; refusals name the field
and corrective action. Unused form website links, recommended copy lengths,
unknown placements and website conversion combinations are preserved.

See `docs/system/META_RULE_COVERAGE.md` for coverage and official sources.
Verification uses synthetic Meta transports only; no profiles, campaigns or
publication actions are performed.

## ACL-1358 — Tokens in Windows protected storage — 2026-10-25

Multilogin automation tokens (machine `.env`, stored as `dpapi:v1:...`) and the
Google token files (`token_accounts.json`, `token_telemetry.json`, `ACLDPAPI1` header)
are encrypted with Windows DPAPI for the current user. Plain files are protected
once: encrypted backup in `protected-backup/`, verification, then replacement under a
lock; a failure leaves the file untouched. The dashboard (`serve.py`, so the installed
`ACL.exe` too) protects them about 15 seconds after its own `/health` first answers as the updater accepts it (app ACL, ok, this version), not
at start, so an update that fails before it is healthy and is rolled back by the updater
leaves plain files for the old version. Other entry points (`ensure_machine_config`,
`acl_migrate_config`, scripts calling `load_env`) protect immediately. `load_env` decrypts
into the process environment only. A value that cannot be opened (another Windows user) is
dropped and the app asks to reconnect.

Way back: before going to a version older than this one, stop the dashboard
(`ACL.exe --stop-server`) and run `ACL.exe --unprotect-tokens` (source checkout:
`python scripts/acl_migrate_config.py --unprotect`). A file that cannot be opened is
restored from the newest encrypted backup; `--from-backup` forces that and puts back only
the token lines of `.env`. A current version protects the tokens again on its next start.
Last resort: reconnect Multilogin and sign in to Google again. The default
`%LOCALAPPDATA%\ACL` is shared by all instances on the machine, so an older instance on the
same folder (for example 9090/main) reads ciphertext once a current version has protected
the tokens; give a test instance its own `ACL_CONFIG_DIR`. See `docs/runtime/DELIVERY.md`.
`protected-backup/` is skipped by the config folder merge.

No token value reaches Sentry, telemetry or a page capture: the scrubbers hide the
machine's own token values (environment and token files, also from protected storage)
in Sentry events, telemetry records, sheet rows, upload errors, capture `context.json`
and fixtures cut by `capture_to_fixture.py`; tests cover each export plus the support
bundle. Not done here: the Google telemetry scope question is split into ACL-2175
(owner decision 2026-10-25); the baked-in `ACL_UPDATE_TOKEN` is treated as public and
reviewed there. Needs a check on an installed app on Windows.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/358).

Known secret values are also removed when they cross the size boundary of a
telemetry diagnostic, page capture or support-log tail. Matching uses only the
retained region plus a bounded known-value overlap; existing capture/log limits
and cached secret collection remain in place.

CI preflight assertions retain their expectations and collect only a bounded,
synthetic audit-name/revision-match snapshot if they fail; successful browser
scenarios perform no added DOM read or wait.

## ACL-2237 — Use the docked Builder lane height — 2026-10-27

The docked Builder starts below the saved-report banner instead of leaving an
unused header-sized region in its separate right lane. Overlapping layouts still
start below the header so its controls and calendar remain accessible. Country
headings and the account button wrap inside narrow campaign trees, including
native scrollbar gutters. Stored drawer width and drafts are preserved.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1237).

## ACL-2039 — Keep ad-set controls within the Builder editor — 2026-10-27

The ad-set selector, action buttons and ad links now share one wrapping row in the Builder editor. Long generated set names stay within normal and resized drawers; actions and ad links remain compact chips. The full row stays aligned when space allows and wraps within narrow editors. Existing Ad N labels and draft restoration remain unchanged.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1039).

## ACL-2233 — Keep native child readiness independent of optional Scheduler state — 2026-10-27

The two-standard-user Windows acceptances retain their real registered task and nonzero instance receipt, then use the existing child preparation and PID/identity proofs for readiness. They no longer synchronously read an unused running-instance State property that blocked two hosted runs after task launch. All native scenario assertions, standard-user constraints, status diagnostics, cleanup and budgets remain. The underlying Scheduler service cause is unproved; fresh full native acceptance is required.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1233).

## ACL-1990 — Builder: pre-flight audit as topics, Check with Meta, "could not check" — 2026-10-23

- The audit card shows seven topics instead of ~25 rows: Account & access, Audience & targeting,
  Budget, Link & Instant Form, Creatives & texts, Names & duplicates, Meta plan check. Each rule
  carries its `topic` in `preflight_rules.py`; the topic list is exported with the rules.
- Topic status is the worst of its checks (error › warning › not checked › ok). A topic with an
  error, a warning or a "Retry" opens by itself; a click opens or closes it and is remembered until
  its status changes. A check inside still jumps to its field.
- "Check with Meta" sits in a strip at the top of the card with what the last check found
  ("Checked with Meta at …", "Edited since the check", "Could not check: …"). While it runs it says
  that the Multilogin profile is being opened (30 s – 3 min) and counts the elapsed time; the
  drawer-foot "Check plan (no writes)" became "Check N campaigns with Meta" and counts time too.
- `/publish-plan` returns `error_kind`: `not_checked` when the read session fails before any campaign
  is checked (profile busy, connection reset, proxy sign-in, CDP timeout, rate limit), `account` for
  an unavailable ad account, `plan` for a draft that cannot be built. `not_checked` shows as
  "Could not check" with Retry in Meta plan check and no longer switches Publish off; the publish
  job meets the same cause and reports it. `account` and `plan` still block.
- A later campaign/session teardown failure preserves all completed campaign results and audit
  verdicts. Campaigns left unfinished after a partial check remain blocking; a known invalid
  local draft also stays blocking when the read session never starts. No check writes to Meta.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/990).

## ACL-1907 — Language groups equal their Meta expansion — 2026-10-23

Doc120 live finding: the API publish succeeded, but readback called the ad set languages a mismatch (expected 1002 "Spanish (All)", Meta returned 7 and 23), and a re-run stopped with "Existing ad set ... differs from the builder: languages". A locale group now equals the locales Meta expands it into, in readback and in the existing-object comparison. The members come from the same `adlocale` search result the resolver already reads (no hard-coded ids); a different language is still reported. If the search did not list the members, the comparison stays strict and the message says so. Read-only; no new writes.

The 2026-10-24 follow-up requires the complete known expansion: a proper subset is a genuine mismatch in both readback and re-runs. It preserves unknown-member strict fallback and existing campaign-name collision handling, which leaves a differing earlier campaign and its ad sets unchanged. Two Doc120-number regressions cover the missing-member readback and re-run cases. No new Graph calls or writes are introduced.


The 2026-10-27 continuation normally merged current main while retaining the existing TermResolver and locale-name behavior. All nine locale regressions and 613 affected API regressions pass; replacing the language helper with strict list comparison makes both original positive Doc120-number cases fail. Saved real test-dashboard records also show the exact Spanish group/full expansion and a same-plan rerun reusing the same campaigns and ad sets without new creations. Relevant locale functions and caller nodes match those tested compositions by normalized AST; private provenance remains in the handoff. No live calls or writes were repeated. Independent source review, new applicable CI and actual package delivery remain required; unrelated video-ID findings are not claimed fixed.

## ACL-2228 — Expose bounded native Windows acceptance task phases — 2026-10-27

The ACL-1309 native task controller now flushes fixed phases around COM boundaries,
including separate instance GUID/state reads, using the existing redacted 30-second
controller. A primary failure retains its own phase when owned cleanup also fails;
all existing cleanup remains attempted. Portable contracts verify observability,
redaction and preserved completion/instance assertions. This diagnoses an unknown
native hang; it does not establish a COM repair or waive Windows acceptance.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1228).

## ACL-2224 — Verify creative video content when returned IDs differ — 2026-10-26

Video readback accepts a different returned video ID only when that video's deterministic title matches the requested file fingerprint. Both single-video and main/Stories/Reels asset-feed paths use the same check. Missing/unreadable or wrong content, missing slot binding, incorrect placement, object tags and creative/ad IDs remain guarded; image hashes are unchanged. Uploaded and returned video IDs plus verification evidence stay in readback diagnostics. No extra API reads or writes. The original Doc123 capture had matching file titles and placements but different video IDs; a reuse-only success did not exercise that creation check. This is title-based application identity evidence, not a downloaded byte comparison. Existing live campaigns were not recreated for this fix.


## ACL-2217 — Preserve the profile context for owned Graph tabs — 2026-10-26

- Owned Graph tabs inherit a uniquely identified profile browser context; ambiguous or failed discovery stops before opening a tab. Context telemetry contains only a mode and page count. The reported live SSL differential still requires verification on the affected profiles.

## ACL-2124 — Keep header controls accessible with Builder open — 2026-10-26

Builder starts below the actual header and follows wrapping, window resizing and page scrolling. Date range, buyer, theme and Refresh remain reachable with the drawer open; the calendar appears above the drawer. Existing drawer state and width controls stay intact.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1124).

## ACL-1772 — Per-ad-set placement editor — 2026-10-26

Builder now saves Advantage+ or Manual Facebook/Instagram positions independently for every ad set, including copies, reloads and returning from Advantage+ to the saved manual choice. Existing drafts retain the previous seven manual positions. Selected positions reach API targeting and per-ad-set readback; Facebook-only no longer requires an Instagram identity. Manual Facebook Feed supports Desktop, subject to the existing OS rules. Stories/Reels without a separate vertical file warn instead of blocking; Feed-only avoids the vertical warning. RPA refuses saved custom placement fields and disables the editor.

Two-file mapping keeps only the selected supported positions. The current app mapping explicitly refuses pairs with Advantage+ or only one placement family before writes; the draft files remain intact. Unknown placements refuse before writes. Campaign PAUSED / child ACTIVE guard is unchanged.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/772).

Campaign placement readback expects ENABLED only when every ad set has automatic positions and unrestricted device platforms. Manual positions or a mobile/device OS restriction keep DISABLED as the expected aggregate, including mixed sets; the same device-platform helper constructs targeting and determines that expectation. Exact per-ad-set targeting checks remain mandatory. Missing state stays visibly unverified; contradictory, unknown or empty values remain mismatches. This follows Meta's [automation criteria](https://developers.facebook.com/docs/marketing-api/advantage-campaigns/) and [placement/device targeting reference](https://developers.facebook.com/docs/marketing-api/audiences/reference/placement-targeting/).

Facebook Stories requires Facebook Feed or Instagram Stories. Invalid combinations refuse before writes and show an inline reason without changing saved choices. A valid Stories combination without a vertical file still only warns. RPA refuses explicitly provided placement payloads even when parsed as falsey values, while omitted/blank legacy fields remain compatible.

## ACL-2211 — Consistent creative media selection — 2026-10-26

Restored creative fields show the actual saved file, including legacy drafts with blank or stale display text. Clearing a selection remains effective after reload. Selecting the same file for Main and Stories / Reels uses the existing single-asset path with a visible warning; distinct media pairs retain their validation and placement rules.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1211).

## ACL-2206 — Creator: re-read the ACL tag before stopping with label_missing — 2026-10-26

Meta sometimes shows the ACL tag on a freshly created object late (Doc120 creative 26.10, Doc122 22.10, Doc120 18.10), so the run stopped with "did not keep the ACL tag" although the tag was there. `CampaignCreator._verify_label` now re-reads the object up to 3 times (pauses 2 s, 4 s, 6 s through `self.sleep`; GET only, no write is repeated) and stops with the same refusal only if the tag never shows up. The re-reads go through the Graph client and count against the call budget (a late tag costs up to 3 extra calls on that object; the 150-call ceiling still stops loudly).
Known follow-up: a creative left without a visible tag stays "not ours" (`_find_creative` needs name + tag), so a retry creates a new one. Durable recovery and the resulting duplicate-creative risk remain a separate follow-up; `_find_creative` is not changed here.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1206).

## ACL-2207 — Dashboard keeps the last finished report on disk — 2026-10-26

After a restart the dashboard used to show an empty "getting ready" screen for minutes. It now shows the last finished page at once, marked "From cache, refreshing…", and swaps in the live report when the rebuild is done. If the code, the data (BI revision / stats workbook) or the settings that change numbers (currencies, timezones, hidden accounts, account map) differ from when the page was saved, it is shown with a red OUTDATED marker that says why. A failed rebuild keeps the saved page and shows the error. The page is stored as checksummed gzip JSON in `%LOCALAPPDATA%\ACL\report_cache` (14 days, 12 views, 150 MB; `ACL_REPORT_DISK_CACHE=0` turns it off).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1207).
Rendering is pinned to the manager selected when the view was requested. Switching managers while the report waits for a worker or is being rendered cannot save another manager's numbers under the original view key; ordinary requests still see the saved machine selection.

## ACL-1920 — Check plan skips optional targeting lookups that Meta refuses and names them — 2026-10-26

On the API backend, "Check plan" no longer fails for the whole campaign when Meta answers
"Permission Denied" (Graph code 10, also 200-299 such as 294) to ONE optional targeting lookup.
Built on top of the ACL-1771 resolver: exact-or-explicit-candidate matching, the confirmed-pick
store, the read budget and the SearchCache are unchanged.

Rule (optional vs required):

- **Optional** (a refusal is skipped for the rest of the job, with no retry, and shown as an English
  warning naming the lookup): the exact-name interest check (`adinterestvalid`; interests then match
  through the `adinterest` search), behaviors (`adTargetingCategory`), work positions and employers
  (`adworkposition`, `adworkemployer`), education schools and majors (`adeducationschool`,
  `adeducationmajor`). Every page consumed before a permission refusal, including the refused page, still counts against the read budget.
- **Required** (a refusal still fails Check plan, and the message names the search, e.g.
  "(search: adinterest)"): `adinterest`, `adgeolocation`, `adlocale`. Other Graph errors, rate limits
  and stops are never treated as a skippable refusal.
- A term the user typed is never silently dropped: if it is not found in a working lookup and a lookup
  that could have matched it was refused, it stays unresolved with the reason "Meta refused the … lookup
  … so the term could not be checked there", and Publish stays blocked. A close candidate is still only
  a "picked X for Y?" question. Confirmed interest picks that cannot be re-checked because
  `adinterestvalid` was refused are kept and flagged with a warning.

Check plan stays read-only. The warning is shown in the plan warnings and on the
"Detailed targeting found in Meta" audit row (status warning, not blocking).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/920).

## ACL-2204 — BI and stats workbook money figures show $ by default — 2026-10-26

Owner decision: BI and stats-workbook money figures are USD when the source declares no currency. Home "You vs Others", country and account rows now show `$` instead of "currency unknown", and the yellow source notice reads "currency: USD (default)" (time zone and day boundary stay unknown when undeclared). An explicit `BI_CURRENCY` / `STATS_CURRENCY` still wins; rows declaring different currencies stay unknown and are never merged; per-account Meta reads with an empty currency keep their wording. Docs: ACL-103 "Currency and day boundary (103e)".
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1204).

## ACL-1903 — Builder: clearing a file box removes the file from the plan — 2026-10-26

- The "File" and "Stories / Reels file" boxes of an ad are search inputs; the chosen file lives in a hidden
  field that the plan, the pre-flight audit and the server read. Erasing the text used to leave the old file
  there: the box looked empty but publish still uploaded it (live on TEST9095, 2026-10-14).
- Now any edit that makes the text differ from the chosen file (including an empty box) clears the choice,
  for the main file and for the Stories / Reels file. Picking again works as before.
- Text put by code (filling a creative from another screen) also drops a previous choice that does not match.
  Values placed as a whole pair (Send-to-Builder, Duplicate ad) are copied as they are; the Stories / Reels
  prefill from the `_story` partner (ACL-1774) happens only when a main file is picked, so a cleared box stays cleared.
- Ctrl+Z after clearing puts the file name back in the box; the choice comes back with it, so the box never looks filled while the plan has no file.
- Regression browser test: `tests/test_acl1903_builder_file_clear_browser.py`.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/903).

## ACL-1768 — Builder: several ad sets in one campaign — 2026-10-25

A campaign now holds several ad sets (up to 10) with explicit ad set indexes in the builder slots and `CampaignDraft.ad_sets[n]`; slots are no longer merged by name into one ad set. Audience, devices, languages, start time and pixel are per ad set; budget stays on the campaign (CBO). The API plan checks unique ad set names and that every ad set has ads, and sizes the call budget from the plan. Old local drafts load as one ad set. The ad set buttons sit in the picker row as compact chips (ACL-2020). RPA-backend behaviour is out of scope (owner decision 2026-10-25).
The call budget of a campaign now includes a reserve for the targeting reads of all ad sets, and large-video chunks plus the writes of every ad set are checked against it before the first write. Check plan reports the unconfirmed targeting terms of all ad sets at once. An ad set's own pixel is checked even if the account lists no pixels. Note: an older page (draft version 3) does not open version 4 drafts, so a draft saved with several ad sets disappears if an older build is opened against the same draft store.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/768).

## ACL-1175 — Setup guide for a new manager, shipped with the installer — 2026-10-25

New `docs/SETUP-NEW-PC.md`, rendered to `setup-guide.html` at build time and shipped
inside the installer (Start-menu shortcut, last installer page, wizard button). It
covers install, first-run setup, Connect Multilogin, Update, and a table of every
message the wizard, Connect and the Update button can show. Brought up to date with
current main: port fallback (9090-9109), prefilled Stats workbook, "Did you mean" name
hint, and rows for each Update-button failure (checked by `test_setup_guide.py`).
Per the owner decision of 2026-10-25, the guide inside the installer meets the reach
criterion; publishing it as a Release asset is ACL-2035. The live pass by a new
manager happens after release.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/175).

## ACL-2197 — Builder keeps the Instant Form source (existing form or template) after a page reload — 2026-10-26

After a reload an ad whose Instant Form comes from a template fell back to "Use existing form", the template
field was switched off, and the pre-flight audit reported "Instant Form chosen: error". The source is now stored
per ad in the builder draft and restored with it. An ad the person switched to "Use existing form" stays that
way. Drafts saved before this change are read by their content: a template without a chosen form means template mode.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1197).

## ACL-2194 — Form template publish: pinning the Page installs the helper in a new world — 2026-10-26

Publishing an Instant Form from a template created the campaign, ad set and image, then refused the form
("the page refused the write (write_refused: form_no_page)"). Pinning the Page re-installed the page helper
in the same isolated world, so the old helper without a Page stayed in place. The helper is now installed
in a fresh world with the pinned Page in its policy. No other write path changes.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1194).

## ACL-2192 — Form template publish: resolve the automatic Page before pinning it — 2026-10-26

Publishing an Instant Form created from a template failed before any write ("the Page to pin must be a
numeric Page id") when the draft had no Page chosen (Automatic): the Page was pinned before the creator
picked the account's Page. The Page is now resolved first; if none is available the run is refused with
"… Nothing was created." Follow-ups: the "Automatic Facebook Page" note chosen by that early step is
carried into the result warnings; a Graph stop raised while choosing the Page is returned as a refusal
and sets the publisher stop and cooldown like the creator path (preflight already reads the profile's
Pages, so this is a rare path). Check plan is unchanged; explicit Page ids behave as before.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1192).

## ACL-1771 — Resolve library targeting with explicit candidate confirmation — 2026-10-25

The API Builder now resolves case-normalized interests, paged behaviors, work
positions, employers, schools and majors within each job's read budget. Check plan
shows unresolved terms and candidate names; near matches and split targets require
explicit confirmation before creation. Confirmed choices are saved locally and
can be cleared. A fresh check invalidates obsolete candidates, and education names
are searched even when no similar interest was found. The read budget grows with the number of terms (up to a fixed ceiling) and search results are kept for ten minutes, so pressing Check plan again goes further. A term written A/B no longer matches an interest named A B automatically. Language and device audience fields from ACL-1767 keep working beside it.
Existing guarded read sessions and current campaign creation rules remain in force.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/771).

## ACL-2192 — Form template publish resolves the automatic Page before pinning it — 2026-10-25

Publishing an Instant Form created from a template failed before any write ("the Page to pin must be a
numeric Page id") when the draft had no Page chosen (Automatic): the Page was pinned before the creator
picked the account's Page. The Page is now resolved first; if none is available the run is refused with
"… Nothing was created." Check plan is unchanged. Explicit Page ids behave as before.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1192).

## ACL-2189 — Builder: existing-form select shown in Use existing form mode — 2026-10-25

In the builder ad row the existing-form select and "Refresh forms" were hidden in "Use existing form" mode and shown in "Create from template" mode (inverted toggle in `cbSyncDestination`, since ACL-1776). Now they are visible for "Use existing form" and hidden for "Create from template". The forms harness covers both modes. Test-only addition: the Forms tab harness now covers the ACL-2177 legacy conversion (an old template with contact fields name + email opens as First name, Last name, Email and saves as email, first_name, last_name).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1189).

## ACL-2185 — Multilogin token: warning an hour before expiry and a "Sign in again" button — 2026-10-25

The Multilogin automation token expires silently after a month, and every profile start then fails with
401. The dashboard now reads the expiry from the saved token (offline, no Multilogin call, the token is
never shown or logged) and, from one hour before it, shows a banner with the exact expiry time; after
expiry the banner turns into an error. "Sign in again" opens the existing Multilogin connect form on the
Accounts page (also while the token is still alive) and the banner clears once the new token is saved.
A 401 on profile start is now reported as "Multilogin token expired — sign in again" on both slots
instead of a generic profile failure.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1185).

## ACL-1774 — Complete text variants and Stories/Reels source behavior — 2026-10-23

- The API builder supports up to five primary texts through Dynamic Creative, or a separate
  Stories/Reels file with one text, following the recorded 20 October decision. Unsupported
  combinations are refused before writes. Old drafts keep their defaults; the RPA backend is out of scope.
  Picking a square post file with a story partner prefills the empty Stories/Reels field.
- Campaign copies retain ad counts; Website CTA and vertical-media fields remain visible outside
  the Instant Form section. Distinct headlines/descriptions survive repeated bodies and sparse
  text slots keep their original field numbers.
- Feed creatives preserve Instagram identity, strict media-label/ID readback and safe reuse after
  a partial run. Both videos in a pair retain the current bounded/chunked upload path.
- A text over the length limit is refused before writes with a message naming the length, and the
  vertical file upload has its own progress label.
- The current confirmed-PAUSED campaign guard remains unchanged. ACL-1767 is merged. The live
  Ads Manager checks and Instant Form asset feeds remain recorded conditions; offline checks do
  not establish live or package delivery.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/774).

## ACL-2183 — Reads keep a problem profile open (step 1) — 2026-10-25

A read (Read spend, Read all, the country read, the API read inside the profile)
no longer closes the Multilogin profile it started itself when the account has a
problem only a person can solve: logged out of Facebook, checkpoint, an Ads Manager
tab that stopped answering, or a Meta policy block (error 368 and the related block codes 1404078, 2859015, 1404163). Before, ACL-1580
closed it on every outcome, so "log in inside Multilogin, then Read again" pointed
at a window that was already gone. The profile slot is kept as a "review" window
(like a Publish with a problem, ACL-1603), so the queue still counts it and idle
eviction does not close it. Telemetry: `spend_profile_kept_for_problem`. Other
failures still close the profile; an already-open profile is left as before.
Bringing the window to the front, Retry and visible blocks are later steps.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1183).

## ACL-2180 — Instant Form locale: Auto from the ad set language and country — 2026-10-25

Form template Locale gets a first option "Auto (from the ad set language and country)", the default for new templates. At plan time (Check plan and publish) the ad set Language and the campaign country pick Meta's Instant Form locale from one shared table (`src/fb_api/form_locale.py`, mirrored in `report.html`): Spanish ES_LA for Latin-American countries and ES_ES for Spain, Portuguese PT_BR for Brazil and PT_PT otherwise, English EN_GB for the UK and EN_US otherwise, Chinese by country (CN/HK/TW), the rest by their single entry in the allowed list. A pair with no locale, a missing country where it matters, or countries that need different form languages stop the plan before any write with a message naming the language and country. With several languages in the ad set (ACL-1767) the primary Language drives the form; extra languages are ignored. The resolved locale is part of the form hash and name, so one template gives one form per language and never a second form for the same language and country; Check plan shows "Form locale: ES_LA (Spanish, MX)". The Forms tab Locale is now a dropdown with readable names (as in the builder panel). Templates with an explicit locale (including old ones outside the list) behave exactly as before.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1180).

## ACL-2177 — Forms editor: Description label, no Full name, all four contact fields on by default — 2026-10-25

In the Forms editor the question-field label is now "Description", the "Full name" contact field is removed, and all four contact fields are on by default.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1177).

## ACL-1767 — Builder: gender, languages, CTA list, devices, multi-advertiser off — 2026-10-25

Builder 1 on the API path: gender, several languages, devices and minimum OS version, optional ad set start time (in the ad account time zone), a CTA list per destination, and Multi-advertiser ads sent explicitly OFF (`contextual_multi_ads` OPT_OUT, with write policy and readback). Check plan and readback show every new field; empty fields leave the plan of an old draft byte-identical (apart from the explicit multi-advertiser OFF); local draft storage migrates v2 to v3. The default CTA stays Learn more. For an Instant Form the CTA list is exactly the six buttons Meta documents for `link_data` with a lead form (Apply now, Download, Get quote, Learn more, Sign up, Subscribe); Contact us, Get offer, Book now and Request time are no longer offered there. Book now, Order now and Request time are also dropped from the website Leads list: Meta documents them nowhere for website Leads. Minimum OS version must be one Meta lists (static allowlist incl. Android 2.1-16 and iOS 2.0-18, refused before any write); "Desktop only" is disabled in the builder (Instagram, Stories and Reels placements need mobile) and Check plan still refuses it. Ad sets and ads follow the ACL-2114 contract (ACTIVE under a PAUSED campaign). RPA-backend behaviour is out of scope (RPA retired for campaigns).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/767).

## ACL-1529 — Copy for group copies a sharp, cropped screenshot without the header band — 2026-10-23

Owner feedback on 2026-10-03 (Facebook_9943, Account Disabled): the red band from
ACL-1520 covered the top of the picture, and the picture was small. The Multilogin
window is larger than the rendered page, so at scale 1 Ads Manager sat in the top-left
~1920×1080 of a 3837×2157 shot and the rest was white.

- "Copy for group" copies the screenshot itself. No band and no 960 px canvas; the
  account name and status stay on the dashboard row, the ad account number is in Ads
  Manager's account selector inside the picture. `data-head` remains only as the title
  of the fallback tab.
- The status shot (`account_spend._status_shot`) is now a plain CDP
  `Page.captureScreenshot` of the visible area, with no `clip` and no `scale`. The frame
  (the visible area, cut below the last text of the top campaigns table plus 24 px) is
  cut out afterwards in Python (Pillow), then empty white columns on the right and rows
  at the bottom are trimmed, and the result is capped at 2600 px wide. The top (account
  selector, Meta's banner, table header) is never cut; without a table the whole visible
  area is kept. Pixels per CSS px are taken from the image itself (image width / visible
  width): with a DPR override held by the profile, Chromium returns host pixels, not the
  page's devicePixelRatio.
- Why no clip (owner decision 2026-10-03, review of PR #530): any `clip` from a new CDP
  session — with or without `scale` — and the old `page.screenshot(full_page=False)`
  permanently reset a device-metrics override that another DevTools session holds
  (measured on Chromium 149: DPR 1.5 → 1, screen 1920×1080 → the real window size). The
  earlier note here that "Chromium restores the scale itself, no override is set or
  cleared" was only true when no override exists. A capture without a clip leaves the
  override, screen size, DPR and resolution media queries unchanged (tested with a
  foreign override held by a second session). For the same reason a failed capture no
  longer retries with `page.screenshot`: no shot is better than a reset profile screen.
  `page.screenshot` is kept only for a page without CDP at all.
- The capture never hangs a read: a page whose `document.visibilityState` is not
  `visible` (minimised or occluded window) is not captured, and the frame read plus the
  capture are bounded by a 10 s deadline. Which path was used (`full`, `fallback`,
  `none`) is recorded with `run_telemetry.record("status_shot", …)`; a failed capture is
  reported as a scrubbed Sentry warning, at most once per account every 6 hours.
- Pillow moves from `requirements-dev.txt` to `requirements.txt`. Without it the shot is
  saved uncropped and `amapTrimShot` trims it on copy.
- Not yet proven live: the unclipped capture inside a Multilogin profile has not been
  measured with the window restored (ACL-1532 found it minimised). Status shots are off
  by default since ACL-1535 (`ACL_STATUS_SHOT=1`).
- Shots already stored are trimmed on copy: empty white columns on the right and rows at
  the bottom are cut (`amapTrimShot`). Measured on the stored 9943 shot: 3837×2157 →
  1938×1098; 6540: 2561×1331 → 1933×1011; Doc20: 2528×1314 → 1909×999.
- Unchanged: the disabled button without a shot, the new-tab fallback ("Right-click →
  Copy image", then the `/view` page), and nothing is sent or stored besides the
  clipboard.

## ACL-1273 — Each manual problem report is its own Sentry issue — 2026-10-23

`report_problem()` used a constant fingerprint, so every "Report a problem" from every
machine landed in one Sentry issue titled after the first test message, and Sentry's
new-issue alert never fired again. Each report now carries a per-call id (`r` + uuid4
hex, also sent as the `report_id` tag) in its fingerprint, so two reports — even with the
same text — are two issues. The `r` prefix keeps the scrubber from turning an all-digit id
into `<digits>`. Automatic step failures keep grouping by step and reason. The dashboard
form, `/report-problem` route and scrubber are unchanged. Whether an alert rule and team
membership exist in Sentry remains an owner-side check; no live Sentry verification yet.

## ACL-123 — Account Disabled says what a person must do — 2026-10-19

`src/analysis_agent/account_next_step.py` maps the Meta `disable_reason` (read from the status text of the Graph read) to one plain-English next step shown under the status word on the account row, also after a live Read. Page reads carry no reason, so they say the reason was not reported; an unrecognised code says the cause is unknown. Nothing is diagnosed beyond what Meta reported and no automatic recovery is promised.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/29).

## ACL-2167 — Preserve real Windows stress-writer diagnostics — 2026-10-25

Retain bounded per-writer identity, last progress and an actual delayed child
trace before the existing 180-second failure limit. Preserve the original error,
four concurrent writers, twelve writes each, all-core stress, real file locks
and exact data assertions. Reap already started children when a later start
fails, and report missing or partial diagnostics honestly. Add real-spawn
regressions for failed, blocked and completed children and cleanup. Include the
declared existing Server 2022 acceptance prerequisites without importing the
unfinished ACL-2164 Source or fragment. This adds observability; it does not
claim to repair the unknown underlying sporadic writer stall or COM cause.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1167).

## ACL-2164 — Isolate native Windows acceptance on a verified host — 2026-10-25

Run the complete Windows acceptance suite on supported Windows Server 2022,
with an early native check that refuses any host other than Server 2022/build
20348. Keep all real standard-user tests, assertions, Python versions, job names,
timeouts and release checks. Align the existing workflow-layout guard and host
documentation. Preserve the two Server 2025 Task Scheduler/COM failures without
claiming their unknown underlying cause is repaired. Both subsequent Server 2022
failures also remain traceable. Pinning alone was insufficient: isolate the two
real standard-user files and the intentional all-core stress file into separate
sequential phases after the general parallel suite. Validate the exact original
file multiset and execute each member once, preserving all internal concurrency,
native controls and deadlines. This changes test scheduling, not product behavior.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1164).

## ACL-2162 — Deterministic shared dashboard-window regression — 2026-10-25

The two-process dashboard regression now controls both orders between real machine admission and the separate local dashboard transaction. It records the actual admission results and checks one machine window, both distinct account bindings, the exact shared-settings owner and both local queued accounts. Reverse ordering legitimately reports joined/already_done; negative observations reject duplicate or missing work and wrong isolation. Product storage, locking, settings, permissions and delivery policies are unchanged.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1162).

## ACL-2158 — Reliable test IPC and module-reset guards — 2026-10-25

The two real standard-user acceptance fixtures and their controller commands
reuse ACL's existing bounded atomic replacement helper when a synthetic JSON
file is briefly open for reading. Persistent permission failures still fail;
application behavior, file permissions, locks and acceptance assertions remain
unchanged. Deterministic regressions cover recovery, the failure bound and
standalone early boot imports; real user behavior remains checked on Windows CI.
Mutable synthetic status, command, trace and diagnostic reads also tolerate only
brief PermissionError sharing collisions, with a ten-attempt bound. Permanent
denial retains its error; malformed/missing files never become stale/empty data.
Product file readers and original polling deadlines/transitions remain unchanged.

The RPA module-reset guard captures genuine current functions before its mock/undo
cycle, so a legitimate earlier module reload cannot invalidate a collection-time
reference. Strict post-undo object identity, TLS and existing container checks
remain; isolated regressions prove leaked mocks/TLS and spoofed baselines fail.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1158).

## ACL-2156 — Published Task Tracker workflow provider — 2026-10-24

ACL selects the independently reviewed standalone Task Tracker3.14.1 provider,
with matching immutable engine, source-owned private-provider checkout and
complete canonical export. A separately authorized dedicated read-only key
connects public ACL to private Task Tracker; trusted validation executes no
consumer code.
The genuine92-file pristine ancestry and two explicit local adaptations are
preserved. Master1.8.0 remains the unchanged documentation reference. Native
configuration, adopted policies, product behavior, checks and required verified
package delivery remain unchanged; no optional policy is activated.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1156).

## ACL-2063 — Scheduled, attention and action account structure refresh — 2026-10-24

Account/campaign lists remain available for every workbook period, including Maximum. Dates change BI numbers and do not start a profile read. The dashboard removes manual spend/campaign/country read controls and Meta Insights columns; each account shows its list time, updating state or failure with one Retry.

The first ordinary page opening in each local 08:00/13:00/18:00 window queues the dashboard's current accounts serially. A persisted shared queue and OS leases prevent duplicate sweeps and concurrent reads across processes. Missed windows are skipped; successful lists (including empty accounts) younger than one hour are reused. Explicit settings override working-install defaults; development reloads default off.

Expanding stale structure requests attention refresh without hiding the cache. Commands keep their live hand-edit checks and refresh through the same successful session; confirmed API publishing refreshes before releasing its session. Account failures continue the sweep; global stops, checkpoint/cooldown, call limits, API/MLX refusals, writer/profile leases and profile ownership remain enforced. Trigger and fresh-skip telemetry use the existing read records.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1063).

Interrupted structure reads retain the saved campaigns but expose the failure and Retry, stay outside the one-hour freshness shortcut and preserve unresolved Meta stops. Multilogin refusals at page opening, attention or Retry remain visible until a new explicit action is admitted; local status polling does not dismiss them or replay work.

A later failed attempt keeps its error and Retry even when the retained successful list is younger than one hour. Existing account-map, responsive, comparison and failure-display checks follow the current BI/list controls while retaining the legacy reader safety and formatting coverage.

The campaign-table browser fixtures distinguish an unread cache, admitted attention work and an actual persisted terminal failure. They retain compact command-error details and verify one Retry without inventing a pending read or starting an external profile.


Machine coordination now uses one fixed operating-system namespace across dashboard ports, private configuration directories and Windows users. The active window unions all participating maps; matching ad-account/physical-profile bindings share one bounded structure result with its original timestamp. Distinct accounts and late map additions still receive their own list. Shared revisions keep a newer local failure visible, and an admitted read is committed before another reader can enter. A per-target interlock also covers publishing and allows different targets to publish independently.

The new shared namespace carries only allow-listed campaign structure and coordination metadata. Existing account maps, credentials, BI data and private snapshots stay in place. On Windows, newly created objects grant local Authenticated Users the access needed for this structure relay; stable lock files cannot be deleted with that grant. Existing unsupported permissions or corrupt/missing initialized state refuse reads instead of falling back to a private lock. This shared local-user contract is not application authentication against another process running as an authenticated OS user.

Interrupted reads and legacy consumed windows without a bound result remain visibly failed until an explicit Retry; they do not become a fabricated successful list or an automatic second sweep. Shared checkpoints, cooldown deadlines and explicit recovery survive process/configuration changes. Upgrading requires restarting old dashboard processes: an older binary cannot participate in the new coordination protocol. Controlled process and two-standard-Windows-user acceptance uses synthetic transport and only uniquely owned test accounts/tasks; it does not exercise live Meta or Multilogin.

Actual cold, warm and confirmed inline sessions carry their immutable ad-account/profile identity into the machine read scope; a changed map or a prefetched peer result cannot be relabelled as another account. Active legacy stops migrate even before the first daily window. Peer failures retain a bounded safe reason (for example proxy login, Facebook login or transport) and Retry without exposing raw errors, URLs or credentials.

Cooldown lookup and updates use that same immutable actual profile. An unknown proxy/network timeout stays a connection failure; it is not presented as a proven wrong proxy password.

A missing account-map profile retains its specific setup message before any target lock or browser operation; invalid non-empty identities still fail the UUID guard. Test isolation keeps the existing RPA reset and mock-restoration order, preventing one synthetic capture refusal from disabling later evidence checks. Draft-status fixtures use stable synthetic physical identities with the real target interlock.

Controlled Windows acceptance retains the original task failure if owned cleanup also fails, and records fixed Task Scheduler phases and numeric errors without credential payloads. The same 30-second operation bounds, two real standard users, profile checks, scenario assertions and exact-owned cleanup remain; this improves failure diagnostics without claiming a runtime fix for a Scheduler timeout.

## ACL-1897 — Automatic Page parity for API and RPA — 2026-10-24

Automatic uses the first merged usable Page, with ad-account Pages before profile
Pages; a saved map does not override an empty campaign-local choice. The selector
shows the resolved name and ID and updates after refresh. An explicit campaign
choice remains local to that campaign.

RPA now passes the resolved Automatic Page to the existing recorded Identity
selection and verification. Profile Pages require the same constrained account-
and-Page-bound no-creation proof before the RPA flow starts. Failed discovery,
unknown/refused proof and unsupported Identity engines stop before creation.
The result names the selected Page and its origin without changing the verdict.

API Website manual-completion shells, Instant Forms refusals/resolution and
promoted_page/creative Page readback retain their guards. A confirmed-empty
Automatic Website RPA list keeps its existing Identity behavior; legacy non-builder
map fallback remains. No live advertising or Multilogin operation was performed.

## ACL-1309 — Concurrent first launch and bounded port recovery — 2026-10-24

Competing first launches now use the result of the exclusive shared-port claim.
A lost claim or an unfinished JSON mark cannot become the selected own port,
including when old local memory names it. Existing stable ports and temporary
detours remain; a neighbor's mark is never overwritten.

If another process binds after selection, the child removes its own state and
reports the collision. The parent tries different candidates within the existing
startup deadline, then opens only the matching configuration's actual health
address. It never stops the winning listener or silently records a scanned port.

Server/setup exclusivity reuses the canonical configuration's native process
file lock, avoiding reliance on the Global named-object namespace. Each active
process also retains the original fixed installer presence marker, with
shared open-only access, so parallel configurations do not disable the existing
installer guard. An inaccessible presence marker remains a refusal, not an
unprotected startup.

Added real competing-file, partial-mark, late-bind and state-cleanup regressions,
plus a Windows-only acceptance test using two temporary standard OS accounts and
their actual profiles/permissions. The latter uses synthetic wizard/HTTP bodies
and must run in the normal Windows job; local logic tests do not replace that
platform acceptance or the package's physical installation/update checks.

## ACL-1309 — Each person gets their own dashboard, not whoever holds port 9090 — 2026-10-23

During the team rollout on 2026-09-24 a second person started the launcher on a machine
where the owner's dashboard was already running. The launcher saw a live ACL on port
9090, took it for its own, and opened a browser at it: the owner's accounts and numbers,
with nothing to say anything was wrong. Stopping the owner's dashboard was all it took
for the second person's own to come up. The owner had hit the other half of it that
morning — a fresh install opened his running dashboard instead of the setup wizard.

`/health` said *what* was running, never *whose*. It now carries `config`, a short hash
of the configuration directory (`config.paths.config_identity`). A hash rather than the
path, because `/health` is reachable by any process on the machine and the path would
give away another Windows account's name.

The same blind check sat in four places, all now asking "is this mine" through
`packaging/windows/local_dashboard.py`:

- the launcher opened any ACL on 9090 — it now opens only its own, wherever it runs, and
  otherwise starts beside whatever holds the port, on the next free one of 9090-9109;
- the launcher skipped setup whenever 9090 answered, and refused to run it whenever 9090
  was taken — only the person's own running dashboard blocks setup now;
- the wizard's System check failed with "port 9090 is already in use", which would have
  stopped a second person on step 2 of 6 — it now names the port the dashboard will use;
- the updater waited for the dashboard on 9090 to stop and then to start — on a shared
  machine that would have been the neighbour's.

Nothing that holds a port is ever stopped. Two dashboards side by side is the intended
result, not an error.

The first version of the lookup asked every port over HTTP. On Windows a closed port does
not refuse, it waits: twenty ports took **19 seconds** on every cold start and again on
every turn of the wait-for-startup loop. Occupancy is now checked by trying to bind the
port — exclusively (`SO_EXCLUSIVEADDRUSE`, or Windows lets you bind on top of a live
listener and "free" would be a lie), on `0.0.0.0` (or a program listening on every
address goes unseen), and without `listen` (so the Windows firewall asks nothing). Only
occupied ports are asked over HTTP. 19 s became about 50 ms, and a test holds it there.

A dashboard from before this change reports no `config` and therefore counts as someone
else's. That cannot strand a person's own old dashboard: the installer holds the same
session mutex (`AppMutex=Local\ACL-Campaign-Launcher-Server-v1`) and refuses to install
while it runs, and the in-app update stops it first.

Review of the first version (PR #310) found three gaps, fixed on 2026-10-15:

- **The port belongs to the person, not to whoever started first.** Before, the first person to
  start took 9090 and the other took 9091, so the address changed from one day to the next. Each
  person now remembers their port (`dashboard_port.json` in their configuration directory). The
  port is also marked in a machine-wide registry, `%ProgramData%\ACL\ports\<port>.json`, which
  holds the configuration hash, not the path. A newcomer who starts while the owner of 9090 is
  away therefore does not take 9090. A neighbour's mark is never overwritten. When every other
  port is busy, a neighbour's free port is used for that run only. The wizard's System check
  names the same port the launcher will take, and does not claim it.
- **A listener on `[::]` is now seen.** An exclusive bind on `0.0.0.0` alone missed it, and
  Windows would have let us bind on top of it. Occupancy now also tries an exclusive dual-stack
  bind on `::` with `IPV6_V6ONLY=0`.
- **The tests now catch the bug they are named after.** The launcher and setup tests used to
  replace `find_own`. On a clean machine they still passed when the original bug was put back.
  They now run the real launcher against real stub dashboards on real ports. Each of the
  reviewed bugs was restored in turn, and each one turns the suite red.

## ACL-142 — Account connection and complete local removal — 2026-10-24

- Connect now uses an in-page dialog with a "Read from the open account" button. The detected
  account name and number are shown, editable, and an unedited read needs an explicit tick because
  Ads Manager redirects to the profile's default ad account. The probe answer carries
  `needs_confirmation`. Existing connection behavior and Multilogin naming are unchanged.
- Country rows: `x` asks before taking the account out of that country; a separate "Remove from ACL"
  deletes this computer's map row and all placements (`/account-map-remove`, `also_unlink`).
  Shared sheet, history, Meta campaigns and Multilogin profiles are untouched.
- Review fixes: "Remove from ACL" also works for an account that is placed in a country but has no
  map row (the route answers 404 only when there is neither a row nor a placement), so a retry after a
  partly failed removal completes. The dialog keeps the "leave this empty to connect now" guidance and
  disables its field during the automatic first read.

The current-main refresh also keeps page confirmations and inline removal errors,
removes the machine-map row under the same case-insensitive identity as placements,
and verifies reconnect does not restore removed country/asset placements.

## ACL-103 — Preserve selected-period sources and comparable units — 2026-10-24

Workbook-only history keeps its workbook identity, mixed periods identify both sources, and
SQLite preserves source metadata without replacing old rows or year history. Unknown units
or day boundaries remain explicit; a confirmation flag no longer invents USD/timezone facts.
Account readings retain canonical ISO currency/timezone separately from display signs using
their existing read. Source/account differences require known matching currency and day bases.
Source captions and financial cells retain known ISO units or explicit unknown units;
account amounts and Builder budgets retain their independent contracts. Unmapped CM coverage
is visible without including other teams. Available-account spend keeps its own activity
window/alias units when the selected report shows a different historical period. Optional explicit warehouse metadata is read through SELECT only; unavailable metadata does
not hide the underlying statistics. The installed bundle includes the runtime BI manager mapping;
empty-period guidance distinguishes workbook, BI and mixed/unknown sources without hiding the
account map or blaming a manager for a source-wide gap. A collapsed saved comparison in the
existing account map shows both source and account figures with their own units, dates and
recorded time, without adding a primary column, a manual read or an on-open request. Missing,
unknown or unlike readings remain explicit instead of becoming a misleading difference.
Open-ended periods retain each actual bound without borrowing a single-day account reading.
The API resolves unique explicit account-name aliases; ambiguous matches keep their original
figures and do not produce a difference.
Report and workbook caches share the archive's file-version identity, so replacing a workbook
while preserving its modification time imports the actual replacement rows once.
All original ingestion, period and delivery requirements remain.

The earlier dated entry below is retained as history; its former USD-assumption/confirmation
behavior is superseded by this correction.

## ACL-103 — Dashboard reads statistics from the company BI — 2026-10-23

The dashboard reads spend, leads, FTDs and net from the BI table `BI_Export`.`UF.Export`
(read-only, columns mapped to the Stats workbook schema in `COLUMN_MAP`) and keeps a local
archive of the days BI has served; the workbook remains the fallback when BI does not answer.
The BI address, login and password come only from the machine `.env`.

When BI is unreachable or refuses the login, the dashboard warning, the server log, the error
page and Sentry events show only the error class and the numeric driver code (for example
`OperationalError 2003`), never the driver text, which contains the host and the login. The
shared telemetry scrubber also hides the configured `BI_MYSQL_HOST`, `BI_MYSQL_USER` and
`BI_MYSQL_PASSWORD` values wherever it runs. Tests use fake values only.
Currency and day boundary are carried with every BI figure: the BI table has no such columns, so the
code states a documented assumption (USD, the BI calendar day) that the header ("BI · USD (assumed)"),
the report warnings and `/api/source-vs-account` all name as an assumption until a live BI read confirms
it (`BI_ASSUMPTIONS_CONFIRMED=1`, overrides `BI_CURRENCY` / `BI_DAY_BOUNDARY`; no code change).
`/api/source-vs-account` shows source spend and the spend read from the account side by side, never merged;
a different account currency is flagged and not subtracted. The field and granularity mapping is
`docs/ACL-103-bi-field-mapping.md`. Still to confirm with a live BI read: currency, time zone, row
uniqueness of the granularity, the CM code list.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/13).

## ACL-2146 — Linux browser checks resolve the hosted Ubuntu mirror list — 2026-10-23

Chromium dependency preparation now redirects the active Ubuntu Azure archive
both in direct apt source URIs and in their local `mirror+file:` lists. Security
URLs, third-party repositories, signing settings and mirror metadata are preserved.
Offline fixtures use temporary apt directories. Existing test/platform coverage,
three bounded install attempts and installer/admission gates remain unchanged.

## ACL-2138 — Ship account name rules in the installed build — 2026-10-23

`config/account_name_rules.json` was not packaged, so installed buyer builds lost explicit account-name matching (e.g. FacebookMKTOBFL<id> = KLD_BFL_<id>). The file is now bundled and checked by `test_bundle.ps1` and the packaged smoke check; a missing or broken file logs a clear warning and shows in the diagnostics summary; a guard test fails CI when `src/` reads a `config/*.json` that is neither packaged nor allow-listed as dev-only.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1138).

## ACL-2123 — Meta API version comes from the rules registry — 2026-10-23

The Graph API version is now read from `config/meta_rules/meta.json` (currently v26.0);
an environment value only wins when it is strictly newer. `.env.example` no longer pins
the unsupported v22.0, and on update a leftover `META_GRAPH_API_VERSION=v22.0` in a
machine's `.env` is cleared once, with a note in the update log.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1123).

## ACL-2122 — Ship the Meta rules registry and fail closed — 2026-10-23

The Windows build did not package `config/meta_rules/`, so on installed builds the Meta rules loader failed and the pre-upload check silently skipped the rules. The registry is now bundled via `acl_windows.spec`, verified by `test_bundle.ps1` and the packaged smoke check, and a registry that cannot be loaded blocks every campaign with "Meta rules registry is missing — reinstall or update ACL".
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1122).

## ACL-2038 — Connect the team library from the dashboard — 2026-10-23

The team library defaults to MojoTheApe/acl-lib on main while explicit machine
repository and branch settings still win. A token alone is a complete setup;
without a token, Targeting and Ad titles offer Connect team library. The dialog
has one masked token field, validates it with one authenticated repository read,
stores it in machine-local settings and adds the machine's missing targets and
ad texts without overwriting or deleting team data. Counts, partial failures and
retry outcomes remain visible. Wrong or revoked tokens receive a plain English
reason; Disconnect removes the token and retains local targets and ad texts.
Updating or disconnecting also removes obsolete duplicate assignments for the
updated machine setting, so reloading cannot restore an older token. Unrelated
machine settings remain intact.

The token is not returned, logged, included in errors or URLs, or sent to
telemetry, Sentry or capture artifacts. No Meta account action is performed.

Shared add-missing logic lives in the runtime package for installed dashboards.
The CLI wrapper retains the existing form-template seed kind, duplicate and
Recently deleted protection, and idempotent repeated seeding. The dashboard's
connection import keeps its original targets-and-ad-texts scope. Regression
checks use synthetic credentials, temporary machine settings and an in-memory
library, preserving local originals and remote records.

Partial imports retain the masked Connect retry; connected views also offer
Add local items after reloading. Retry combines retained failed originals with
new local records, while keeping team and Recently deleted records unchanged.
Disconnect keeps its confirmation and recoverable inline errors through the
current page dialog or the shared asynchronous dialog when available.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1038).

## ACL-1998 — Long video uploads report progress steps — 2026-10-23

While a video over 200 MB goes up in chunks, the robot now records a step `ad N: uploaded X/Y MB` at most every 12 s and at least every 10% of the file. Each step resets the dashboard's "no new step" timer, so a long upload is no longer flagged as stalled. The percent model and the upload result are unchanged.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/998).

## ACL-1945 — Dashboard: turn a campaign off through the Graph API by id — 2026-10-23

- Under `ACL_FB_BACKEND=api`, `POST /account-spend/turn-off` no longer clicks a switch in Ads Manager.
  It sends `POST /<id>` with `status=PAUSED` from the account's own Multilogin profile, then reads the
  object back and reports "off" only when the read-back shows `status=PAUSED` and the delivery is not
  still active. The RPA backend keeps the old switch path.
- The name shown on the dashboard must match the name Meta returns for that id, and an ad is turned off
  only when Meta confirms its parent campaign. Same-name campaigns are told apart by id.
- A publish job running or queued in the same profile refuses the turn-off (HTTP 409, "The robot is
  building campaigns in this profile"). Every outcome, refusals included, goes to `turn_off_log.jsonl`
  with `route: api` and `matched_by: id`.
- Turning back on stays out of scope.

## ACL-1896 — Instagram identity for Instagram placements — 2026-10-23

Check plan now refuses a plan with Instagram placements when the chosen Facebook Page has no Instagram account (Doc120 live finding: Meta 100/1772103 after the campaign, ad set and creative were already written). New server rule `instagram_identity`; at most two read-only Graph calls per Page, cached for the run; a failed read is a refusal, not a pass. When an account exists it is sent as `object_story_spec.instagram_user_id` and read back. The write policy allows that one numeric field in both layers (Python and page helper), refuses `instagram_actor_id`, and creates no Page-backed account. Details and the live-check list: `docs/system/PROJECT.md`, ACL-1896 ([issue](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/896)).

## ACL-1853 — Physical profile ownership across ACM processes — 2026-10-23

- The main Read Spend/country/RPA boundaries now share an OS-backed lease per
  physical Multilogin UUID across processes of the same OS user, independent of
  dashboard port and instance configuration. Dolphin IDs retain a separate namespace.
- Waiting is bounded and cancellable (reads 120 s; a publish job waiting for the
  profile 30 min, stopped promptly by Stop), nested same-profile calls reenter, and process
  termination releases ownership. Missing identities, lock failures and changed map
  targets refuse browser entry; publishing reports a finished error.
- See [scope and downstream warm/API integration](PROFILE_OWNERSHIP.md). This source
  change does not claim live verification. Covered after the merge with main: Publish
  jobs (RPA and API), plan check, forms read, campaign commands and warm adoption. The
  Graph API reads and the warm open/close/checkout lifecycle (ACL-1760/1761/1812) still
  take no lease across a session; that is the follow-up #862.

## ACL-1841 — Responsive account tables and grouped campaign controls — 2026-10-23

Expanded Home country cards and country Manage share a keyboard-focusable account
table scroll region. Account names and metric headers wrap at a readable minimum
table width; read, profile and unlink actions stay reachable. Campaign sections,
history/footer and connection forms remain outside that horizontal scroller.

The campaign toolbar keeps search/filter, metric navigation, expand/collapse,
column settings and selected-row commands in coherent accessible groups. Groups
reflow without splitting the expansion pair or shrinking command labels. The
column selector stays within its group at narrow widths. Country read controls
and the Home add-country controls also wrap with bounded long values.

The closed Builder handle has a reserved gutter, so focusing a far-right table
action cannot place it under the fixed handle. An open non-overlay Builder retains
its existing reserved width. Data, metrics, inventory, ordering and command/read
handlers are unchanged; there are no automatic advertising operations.

Full offline Home/Manage route regressions cover 1280/1024/768/390 px, both themes,
empty/populated cached inventory, keyboard access, internal scroll reachability,
footer/form order and actual hit testing beside the Builder.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/841).

## ACL-1836 — Recover one detached Graph browser session without replay — 2026-10-23

- The 2026-10-12 incident had already created a PAUSED campaign and ad set when an
  upload became uncertain. Readback then escaped with `Session with given id not
  found`, bypassing the pending creator's partial-result handling. The original
  reason for browser detachment remains unknown.
- `PageTab` now identifies session loss without retrying the command. Only the
  local helper boundary can reattach once, to the exact owned target through the
  existing browser socket. The target and newly attached main frame must retain
  the expected Ads Manager page/account. The isolated helper is re-established;
  tokens stay in-page and uncertain calls are never replayed.
- Lost targets, identity changes, unavailable transport and repeat detachment
  produce a sticky typed stop. Login/checkpoint remain distinct stops; missing
  tokens after recovery do not trigger a reload. Read clients retain the stop.
- Behaviour change: the readiness check now turns any browser-transport error
  (`CdpError`/`OSError`), including an ordinary page error without session loss,
  into the same sticky `PageFailed` instead of letting the raw error propagate.
  Warm reuse still catches it and replaces the robot tab once.
- Review found that warm mode changes create a new helper without navigating.
  The tab now retains successful explicit navigation intent and its recovery
  guard for replacement helpers. Failed navigation cannot rebind the expected
  account, and the current page URL is never adopted as trusted identity.
- An anonymized transport fixture and offline regressions cover setup, later
  reconciliation, non-replay, identity, liveness and interruption. No live Meta
  calls, runtime configuration changes, package delivery or rollout are claimed.

## ACL-1739 — Busy tab is no longer counted as a frozen episode — 2026-10-23

- Doc124 CO_bnc runs (df8549045b4a, e3f55897e533, 6331d5e85536, dbe5e7c04048, ecc2e3e54784,
  208f67a4b2aa; 07-08.10) ended at `tab_frozen_budget_exceeded` or lost steps to `tab_frozen`.
  Telemetry: the profile window was covered by 4-7 other windows (`window_hidden_woken`
  reason `covered`, not foreground), the 5 s liveness probe missed, yet a minute later
  `stall_evidence` read `responsive: true` (JS heap about 500 MB, 6.3k nodes - normal for Ads
  Manager). Episodes fell on all steps (objective, create, ad copy, upload), not on video upload.
- `_tab_frozen` now asks once more with the long probe (`FROZEN_CONFIRM_S`, 10 s) after a missed
  short probe that the wake did not rescue. If the long probe answers, the tab is busy: no episode
  is counted (telemetry `tab_frozen`, note `confirm_answered`). A tab that does not answer the long
  probe either counts as before, so the ACL-1702 budget and the hung-tab watchdog are unchanged.
- The objective-wait loop keeps its timing: no long confirm probe inside its own repeated polls.

## ACL-1681 — Keep Builder drafts on the dashboard machine — 2026-10-23

Builder campaigns, drawer open/wide state and publish-job memory now have
debounced machine-local copies as well as the browser cache. Atomic writes,
corruption preservation and newer-copy reconciliation retain the displaced copy.
Drafts survive a fresh browser profile, a localhost/127.0.0.1 switch, clearing
localStorage and a dashboard restart.

Normal saves are serialized per document. A delayed acknowledgement or refusal preserves
edits made after its request and sends the latest queued copy with the acknowledged
server base instead of silently rolling the active draft back. Focused regressions
cover delayed replies, an immediate closing-page keepalive flush (including replies
in reverse order) and restoration/conflicts.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/681).

## ACL-1642 — Already open profiles do not reserve memory twice — 2026-10-23

- Publish jobs reuse an already open Multilogin profile without requiring memory for
  another profile. The configured concurrency ceiling, profile ownership and current
  kept-window rules still apply; the queue check never starts or closes a profile.
- The first eligible job with an open profile can pass a job waiting for memory.
  Queue details explain the order, show free and needed memory and suggest closing
  an unneeded Multilogin window. Current idle-window waits and build progress remain visible.
- Detection shares the robot's read-only long/short-folder and profile-ID check. Only
  a fresh answer bypasses memory checks; failed, stale or superseded probes cannot do so.
- A pending background answer gets at most five seconds before a memory-only idle-window
  close. An already open target avoids the unnecessary close. Closed/failed checks,
  a hung check past that bound and actual capacity limits preserve the existing policy;
  waiting stays cancellable and never holds the queue lock.
- Offline regression tests cover queue ordering, limits, kept-window composition,
  process detection, stale probe replies, telemetry and the rendered dashboard.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/642).

## ACL-1558 — Scrubber catches bare tokens, proxy credentials and id/email dict keys — 2026-10-23

The shared telemetry scrubber (`run_telemetry.scrub` / `scrub_diag`, used by telemetry rows,
Sentry contexts and the Run summary attachment) now also hides:
- a bare Graph API token `EAA…` with no `token=` or `Bearer` before it (`<token>`);
- proxy credentials `user:pass@host[:port]`, also after `http://`/`socks5://`: login and
  password become `<user>:<hidden>@`, host and port stay visible;
- dict keys that are ids or emails (`act_1234567`, a 6+ digit account id, `name@example.com`)
  in `scrub_diag`, so Sentry contexts no longer carry them; keys that collide after scrubbing
  keep both entries (`key`, `key#2`). The Graph pilot's `scrub_value` uses the same key rule.
Secret matching preserves the existing no-hang safeguards.

### Review corrections — 2026-10-24

Proxy masking also covers local hostnames without a port and passwords beginning
with `/`, without leaving long credentials open at a fixed length cutoff. It
scans each word once while preserving schemes, Windows paths, ratio text and URLs whose
email-like text is in a path. These cases are checked through the shared scrubber,
Sentry context, Run summary attachment and Graph telemetry boundaries.
Explicit proxy URL credentials also take precedence over ordinary email-label,
Windows-path, nested-scheme and ratio-text exceptions, while those ordinary forms
remain unchanged outside proxy userinfo. Long exceptional passwords retain the
same masking and bounded processing.
Colliding scrubbed dictionary keys retain every entry and existing suffix names;
per-dictionary suffix progress removes repeated rescanning as the dictionary grows.

## ACL-1305 — Explain the Stats workbook and check the setup name — 2026-10-23

First-run setup checks the campaign manager's name against the selected Stats
workbook before accepting the configuration. Case and surrounding spaces are
ignored; an unknown name gets close matches and instructions for correcting it.
The file step explains what the workbook contains and asks the manager to obtain
it from their team lead or support. This help is available with no readable file,
and an existing workbook in the usual location is offered automatically. Existing
workbook validation remains in place.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/305).

## ACL-1142 — Account-specific teach waits during parallel builds — 2026-10-23

A Website teach wait belongs to its publish job. The banner names that account,
and Continue releases only the selected job; other accounts keep their own wait
or keep building. Both status and campaign-progress responses carry the same
job-specific teach state, so the waiting campaign shows an orange attention dot.
Ordinary builds retain the grey pulse, finished failures solid orange and clean
results solid green; reduced motion keeps the visible dot without animation.

Cancellation, timeout and an exception clear only the departing job's teach wait.
A successful answer remains available to that job, and the manual Pause button
continues to pause all jobs. The existing profile cap (default two) and exclusive
profile leases remain in force for parallel builds and reads.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/142).

## ACL-1138 — Refuse a Multilogin profile that has no proxy — 2026-10-23

Before the robot attaches to or starts a Multilogin profile (Ads Manager publish through
every Multilogin provider, `attach_existing_only` spend reads, the "open profile" button,
Graph-API-in-profile `fb_api.profile.open_profile` (API publish, API spend), and the warm
pool both when it opens or adopts a profile and at every checkout),
it reads the profile's proxy configuration from the MLX API (`POST /profile/search` with `profile_ids`; works
in both workspaces, while `/profile/metas` answers 501 in workspace B). A profile with
no proxy stops the account with `profile_no_proxy` ("Add the proxy to the profile in
Multilogin"), before anything touches the profile or Facebook. A failed or unavailable
check logs a warning, records `proxy_gate_unchecked` telemetry and lets the run continue
(5 s timeout, held for 60 s); a passing result is cached for ten minutes, a refusal is
not. Without a known workspace both A and B are asked. `FB_RPA_PROXY_GATE=0` turns it off. The browser command
line's `--proxy-server` flag is logged after attach/start as evidence only, because
MLX may apply some proxy types through its agent. Read-only survey on 2026-10-16:
34 of 1848 profiles in workspace A and 3 of 520 in B have no proxy configured. The gate
was checked read-only against real http, socks5 and no-proxy profiles in both
workspaces; an attach on a live run has not been observed yet.

## ACL-141 — Dialogs and errors within the page — 2026-10-23

- The dashboard no longer calls the browser's `alert`, `confirm` or `prompt` (the grey
  "127.0.0.1:9193 says" box). One in-page `<dialog>` in `templates/_acl_dialog.js`, inlined into
  `report.html` (so offline page tests that stub every request still have it), gives
  `aclAlert`, `aclConfirm` and `aclPrompt`. They return promises; a second call waits until the
  first dialog is closed.
- Each dialog has a title, body text, a primary and a quiet button, and takes the shared `dialog`,
  button and field styles. Escape cancels (confirm = no, prompt = nothing entered). Focus goes to
  the field (text selected), to the primary button, or to Cancel for destructive actions, which
  also get a red primary button. Focus returns to where it was when the dialog closes.
- Prompts (connecting an account: name, ad account number) have a labelled field and Enter
  submits. Every confirmation keeps its old meaning: cancelling does exactly what cancelling did.
- Failures that belong to one button or field are a red line next to it (`aclInlineError`,
  `role="alert"`), replaced by the next error and cleared on the next try: Refresh, Update, the
  date calendar, opening a profile, profile search and saving a profile to an account, the goal form,
  "Nothing is being assembled yet". Errors without a place on the page stay a dialog, now the
  dashboard's own.
- Manual profile-ID save and automatic profile-link refusals stay next to the
  visible form/list. The helper returns the actual save result; success is shown
  only after the server accepts it, so the former 800ms timer cannot hide a failure.
- Missing creative files still stop Publish and Publish all before any submission.
  The refusal stays beside the visible action, including the drawer footer when
  the form button is hidden; named row markers and selected-campaign scope remain.


Current-main refresh also migrates the Forms library deletion confirmation. Cancel
and Escape leave templates untouched; acceptance rechecks the current row and list
before deleting. Existing Page forms and Recently deleted/restore behavior remain.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/71).

## ACL-110 — Compare the dashboard with another period — 2026-10-23

The date-range popup has a "Compare with" choice: nothing, the previous period of the
same length, or a custom range. With a comparison on, the account map (accounts,
country rows, totals, campaign managers), CM Comparison, Optimization ad sets and the
Builder's open recommendations show earlier values and changes. The same six report
metrics also compare Assets, Landings, Trend, Top combos, Targeting and Creative
breakdowns, including nested landing/creative variants, Home You/Others and
Country Workbench slices.
The change is a percent of the earlier value; it is "—" when the earlier value is zero
or missing. A row present in only one period is marked "new" or "gone". The selected
period itself is unchanged and the comparison is kept in the address (`compare`,
`cmp_from`, `cmp_to`). Without a comparison nothing on the page changes.
Recorded zero-valued rows remain present; explicit no-data account placeholders
remain absent. Earlier-only countries, Home campaign managers, account and
recommendation groups, breakdowns, assets and Workbench rows remain visible as
read-only results. These records do not restore assignments or acquire campaign
controls; current Workbench action indices remain intact. Read-only evidence
also retains exact creative-version rows when a whole country or Workbench is gone;
new nested creative versions and Home manager-country groups get the same markers.
Historical campaign managers retain their Net and ROI alongside the six metrics.
Workbench volume includes earlier spend and changes for you, others and spend
without an assigned manager, including a current zero after earlier spending.
Measured FTD summaries in row You tags, asset chips and sidebar country/asset
counters compare the same cohorts; attributed totals and historical-only own
results remain explicit. Navigation names and current reuse indices are preserved.
Map summary requests
carry both comparison modes and their validated dates, use the selected report
and preserve cached data. The comparison chip wraps below the full date control
without covering the buyer selector. Verification uses synthetic workbook/model
and browser transport, with no live account or Meta actions.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/18).

## ACL-2119 — Sidebar: country views above the brand asset list — 2026-10-22

Under each country in the left sidebar the order is now: "All assets" row, then the country views (Workbench, Manage, Assets, Landings, Trend, Combos, Targeting, Creatives, Optimization) always visible, then the per-brand asset rows separated by a thin divider. The "More country views" collapsible is removed. Asset rows, view links and active highlighting behave as before.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1119).

## ACL-2118 — Compact "Publish all" confirmation — 2026-10-22

The "Publish all → PAUSED campaigns" confirmation now fits a 1366×768 screen: the title, the summary line and the Cancel/Publish buttons stay put and only the middle scrolls. The top line reads "Publish N campaigns on M accounts — campaigns PAUSED"; accounts are listed with their campaigns as chips (collapsed when there are more than 6 campaigns); repeated pre-flight notices become one expandable line with a count (grey for information, amber for warnings, red for blockers); the help paragraphs moved behind an ⓘ tooltip; the window is `min(900px, 90vw)` wide with two columns. Blocking behaviour is unchanged ("Not ready" accounts still need "Run anyway").
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1118).

## ACL-2117 — Profiles: never reopen a profile while MLX is still saving it after a stop — 2026-10-22

Live runs on 22.10 lost Facebook sessions after Check plan → profile stop → Publish reopening the same profile about 2 minutes later. Now:

- **Waiting instead of failing.** After any stop an action that needs the profile waits for the restart pause (default 3 min, `ACL_PROFILE_RESTART_COOLDOWN_S`) and shows "Waiting for the profile to finish saving (cloud sync)". The MLX launcher client has no profile sync/cloud status call, so the pause after the process is gone is the signal. `ACL_PROFILE_RESTART_MAX_WAIT_S` caps the wait (`0` = refuse at once, as before). A profile that was never stopped, or is already open, does not wait.
- **"Closing" waits.** An action that finds the profile closing waits up to 30 s (the stop rule from ACL-2095) for the process to go, instead of failing after 6 s.
- **Check plan keeps its window.** A profile that Check plan started stays open so Publish reuses it without a stop and restart. With keep-open on (the default since ACL-2113) it is a `convenience` kept window governed by the idle/LRU eviction; with `FB_RPA_KEEP_PROFILES_OPEN=0` it is held for `ACL_PLAN_KEEP_OPEN_S` (default 600 s, `0` = old 30 s); its read slot is marked kept, so Publish takes it over without queueing; if nobody uses it, it closes by that term. It is held only after a clean plan (no Meta stop). Publish waits out the pause before it takes a queue slot and a profile lock, and Stop cancels the wait.
- **Telemetry** (pilot log): `fb_api_profile_stop` (stop and process-exit time), `fb_api_profile_sync_wait`, `fb_api_profile_reopen` (stop age, waited), `fb_api_reopen_graph_session` (did the first Ads Manager page have a Graph session) — to confirm or drop the cloud-sync hypothesis.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1117).

## ACL-2114 — Ad sets and ads are created ACTIVE under a PAUSED campaign — 2026-10-22

Campaigns published through the Graph API are still created PAUSED, first, and never ACTIVE by the robot.
Ad sets and ads are now created ACTIVE, so nothing delivers while the campaign is paused and the buyer starts
everything with one switch on the campaign. Reused ad sets and ads from a previous run get no status writes.

Safety: before the first ad set or ad write the creator re-reads the campaign; if Meta does not report PAUSED,
the run stops (`campaign_not_paused`) before any child is written. The write policy allows `status=ACTIVE` only
on `adsets` and `ads` and only when the caller passes `children_active` (parent confirmed PAUSED); in the Ads
Manager page helper too. Campaigns, creatives, uploads, nested statuses and every other ACTIVE write stay refused.

Readback expects PAUSED on the campaign and ACTIVE on created ad sets and ads (reused ones may be ACTIVE or PAUSED);
the children's CAMPAIGN_PAUSED effective status is the expected state, not a mismatch. Messages, the plan preview
and Check plan now say "Campaign PAUSED — ad sets and ads are active and start when you turn the campaign on".
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1114).

## ACL-2113 — Profile stays open after a clean publish; idle kept windows give way to new jobs — 2026-10-22

- After a clean publish the profile the job started now **stays open** by default (the buyer keeps
  working in it). `FB_RPA_KEEP_PROFILES_OPEN=0` (ACL-1444) restores closing it.
- Two kinds of kept windows in the profile queue: **convenience** (clean publish) and **review**
  (readback not confirmed, manual completion, account problems — ACL-2091). Review windows are
  never closed automatically and block the queue as before (Close profile / Release).
- When a new job needs a slot or memory, the dashboard closes the **least recently used idle
  convenience window** (idle at least `ACL_KEPT_IDLE_CLOSE_MIN` minutes, default 10; no job on it, no
  read holding the profile). The stop is the usual MLX stop and waits until the profile process is
  gone (ACL-2095). The new job's panel says "Closed KLD_BFL_Bxx to make room"; the closed window's
  panel says why; telemetry `kept_window_auto_close`.
- A window not idle long enough shows "waiting: ... closes by itself to make room" in the queue line.
- A job for an account whose window is already open reuses it (no restart); a review window stays
  review after reuse.
- A window counts as convenience only after a real clean run: no stop, no errors (checkpoint,
  logout, preflight/plan errors stay review); in RPA only after the same checks as the close path
  (draft saved, window owned by the robot). A stop whose process is still alive after the wait is a
  failed auto-close; reads refresh a kept window's idle time; telemetry names the account and idle time.
- Tests: `tests/test_acl2113_keep_profile_open.py`.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1113).

## ACL-2110 — Profile Pages: new Page experience tasks count as advertise rights — 2026-10-22

Pages that use the new Page experience report their tasks with a `PROFILE_PLUS_` prefix (for example
`PROFILE_PLUS_ADVERTISE`), so ACL-2105 dropped them and found no profile Page. A single helper in
`src/fb_api/pages.py` now treats `PROFILE_PLUS_X` as `X` for every Page task read; `ADVERTISE`, `MANAGE`
and `FULL_CONTROL` (classic or prefixed) grant advertise rights, unknown tasks are still ignored.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1110).

## ACL-2107 — Preserve exact-tree CI proof through transient GitHub failures — 2026-10-22

Release validation now fetches the reused runs named by the recorded main run directly by ID. New scope
jobs record these IDs in an `acl-reused-runs` annotation; older runs can supply them through the JSON result
in their own successful classifier step's retained log. Unrelated log links and invalid scope payloads do
not supply IDs. Every candidate still requires the original repository, workflow, event, exact Git tree,
merged-PR binding and tested-tree annotation where applicable, and successful required jobs.

Once direct-ID coverage proves the complete Linux 3.11/3.13 and Windows matrix, validation returns without
the optional `head_sha` listing. A partial reused run can combine with successful jobs from the recorded
main run directly. Discovery retries empty lists with a pause; PR-binding API errors retry and then fail
as "could not be proven". Combined batch PRs also always select the full matrix and run their own jobs;
source PRs retain the affected-check rule and existing check names. Release acceptance still requires the
complete matrix of the exact released tree.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1107).

## ACL-2105 — Facebook Pages: fall back to the profile's own Pages — 2026-10-22

When `/{act}/promote_pages` is empty or omits the draft's Page, ACL also reads `/me/accounts` and keeps
Pages with ADVERTISE or MANAGE. Ad-account Pages stay first; the picker, plan and result retain each
Page's source. Refresh pages and Instant Forms use the same merged list; `api_pages_sources` records
counts from each source.

A profile Page now needs one account-bound creative `validate_only` call before any campaign, ad set,
media upload or form creation, in both Check plan and the actual run. Generic published/promotable
flags are not proof. Only an explicit successful Meta response without an object ID or error passes;
refused, unavailable or unknown validation stops with the Page and reason. The helper builds its own
fixed Page/link creative and validate-only option for the navigated ad account; ordinary creation
permissions and their execution_options prohibition stay unchanged. Each run obtains fresh proof.

The minimal link creative uses supported SDK fields but is not guaranteed to be accepted for every
Page or plan without uploaded media. Any missing-media/unsupported response is shown and blocks
creation; no extra asset reads or fallback writes are attempted. Verification used synthetic transports
and the native helper offline; no live Meta/profile pilot was performed.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1105).

## ACL-2101 — Meta docs watcher uses the shared Obsidian folder — 2026-10-22

The watcher now uses the existing Obsidian resolver, including `ACL_OBSIDIAN_DIR`
and real/legacy folder fallback. Missing default or requested vaults emit the
shared actionable warning on stderr. Explicit `--vault`, `--no-obsidian`, dry-run
and valid-note append behavior are preserved with isolated CLI regressions.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1101).

## ACL-2095 — Parallel profile launches: paced MLX starts, cold-start budget, no reconnect to stopped profiles — 2026-10-22

Check plan, reads, Publish and "Open profiles for today" already share one profile slot
queue (ceiling `ACL_MAX_PROFILES`, default 2, plus the memory check). What broke parallel
runs on TEST9095y (22.10) was the launch itself, and it is fixed for every API path that
starts a profile:

- MLX `start` requests go one at a time (`ACL_MLX_PARALLEL_STARTS`, default 1, up to 4);
  a start that had to wait pauses `ACL_MLX_START_GAP_S` (3 s). Profiles still run in parallel.
- A launcher connection error on start (WinError 10053/10054) gets one delayed retry. If the
  profile came up despite the dropped request, it is taken as ours (holds its slot, is closed
  by us) instead of being started twice. Timeouts, proxy auth on the start call, MLX session
  loss, checkpoints, logouts and Meta stops are never retried.
- The first CDP calls after we start a profile (connect, new tab, `Page.enable`) get
  `ACL_CDP_COLD_START_S` (40 s) instead of 10 s; later calls keep today's limits.
- After a profile is stopped, its port is forgotten (warm registry, cold-start mark), and a
  Chrome process that survived our stop is treated as "closing" — no more `CdpTimeout:
  connect` to a dying browser; MLX listing the just-stopped profile as running is refused too.
- Proxy auth race after a cold start (B97/Doc120/Doc122, 22.10): before the first Facebook
  navigation the new tab loads a neutral probe page (`ACL_PROXY_PROBE_URL`, default
  api.ipify.org); `ERR_INVALID_AUTH_CREDENTIALS` there gets one retry after 12 s, a second
  failure is final, and Facebook is never asked through a proxy that is not ready yet. A warm
  profile's proxy auth error is final as before.
- Start/stop races: after a start the profile counts as ready only when `/json/version`
  answers (cold budget); a stop waits until our start has settled (or its budget is over)
  and then waits up to 30 s for the profile's process to exit instead of trusting MLX status.
- Check plan shows "Waiting for a free profile slot" for accounts queued behind the ceiling.
- Telemetry (`fb_api_pilot.jsonl`): `fb_api_mlx_start` (duration, queue wait, concurrent
  starts, retry, failure kind), `fb_api_cold_open` (ready / connect / `Page.enable` timings),
  `fb_api_proxy_probe` and `fb_api_stop_gone` — the
  data for tuning the ceiling per machine; no live measurement was done.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1095).

## ACL-2090 — Ad names take the creative variant from the end of the file name too — 2026-10-22

The builder and the publisher now read a trailing 1–2 digit variant when the file has no leading one (`2175_ARM22.png` → `2175 22 - Text`); frame sizes and aspect ratios at the end (`1080x1920`, `9x16`, `9:16`) are ignored, and a leading variant keeps priority. Ads built from `2175_ARM22/21/16.png` with the same text no longer fail "Ad names are unique". Report backfill of VariantId from the robot log follows the same rule; already published names are not changed.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1090).

## ACL-2086 — Publish-button focus browser test no longer flaky — 2026-10-22

Tests only. The checkbox-scope test clicked a campaign checkbox it had resolved a moment
earlier; the drawer's debounced repaint could detach that node first, so the click fired no
`change` and the scope text never updated. The click now looks the node up and clicks it in
one page task. Assertions are unchanged; no product code changed.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1086).

## ACL-2054 — Shared team library of Instant Form templates and a Forms tab — 2026-10-22

- Form templates become a third team library kind (`form_templates.json` in the data repository,
  keyed by template id) with the rules of targets and ad texts: every change goes straight to the
  repository with a sha check and retry, delete is soft with Recently deleted and Restore, publishing
  reads a local copy (`form_templates_library.json`), and without `ACL_LIBRARY_REPO`/`ACL_LIBRARY_TOKEN`
  everything works on the machine-local `form_templates.json` as before. `save`, `load`, `get` and
  `delete` keep their signatures, so plan building is unchanged. Existing-template edits require
  the revision returned with the Forms row that the editor opened. A stale or unversioned edit is
  refused without saving, including a same-template change during a file-sha retry; changes to
  other templates still retry safely. The editor retains unsaved input and explains how to reopen
  and compare the latest version. This edit revision never enters publishing content or form names.
  Forms Edit exposes full name, first name and last name alongside email/phone, preserves the order
  of retained contact fields, and permits only the existing saved legacy locale to stay unchanged;
  new or changed unsupported locales remain invalid.
- A missing `form_templates.json` in an existing data repository reads as empty and is created by the
  first write; only a real 404 counts as missing. `scripts/seed_team_library.py` knows the kind.
- Entries that fail validation are never dropped or erased by a later write: they stay in the file,
  show as invalid and are not used by the builder or the robot until fixed. Stored entries accept a
  legacy locale outside the closed list (ACL-2053). Ids are lowercased as before; author/time
  metadata never enters the content hash, so form names do not change.
- New Forms tab: list (name, author, last change, locale, contact fields and question count), New,
  Edit, Duplicate, Delete, Recently deleted/Restore; the editor states that forms already created on
  Pages do not change. When the library is connected, machine-local templates are offered for
  explicit upload; duplicates, name clashes and names deleted in the team library are skipped with a
  reason, and the local file is kept. The builder picker reads the same list.
- Import of a Page form into a template is ACL-2062.
  [Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1054).

## ACL-2053 — Builder: form templates match buyer-made Instant Forms — 2026-10-22

- Compared with a live buyer form (account D71, 2026-10-20) and brought templates to parity. New optional
  template fields (old saved templates load unchanged, with the same content hash and form name):
  first name / last name contact fields (refused together with full name), `questions_first` (custom
  questions before the contact fields), `intro_title` (own title of the intro card; the headline is used
  when empty), `follow_up_action_url` (https, up to 1000 characters; the thank-you text becomes optional
  when it is set, the thank-you screen is then skipped), `form_type` (More volume by default =
  `is_optimized_for_quality=false`, or Higher intent), and a locale chosen from the 32 languages Graph
  accepts on create (default EN_US; an unknown one gives "Unknown locale").
- Every created form now also sends `is_optimized_for_quality` and `block_display_for_non_targeted_viewer=true`.
  The rest of the request body for an old template is byte-for-byte the same (golden test).
- Existing forms found on the Page by name are reused unchanged and keep their old settings; only newly
  created forms get `is_optimized_for_quality=false` and `block_display_for_non_targeted_viewer=true`.
  Templates saved earlier with a locale outside the list (any XX_YY) keep loading and keep their form name;
  the list applies to new input. Contact order of legacy templates (name/email/phone only) stays canonical.
- Write policy: only the three new top-level keys (`is_optimized_for_quality`, `block_display_for_non_targeted_viewer`
  must be real booleans; `follow_up_action_url` https and length-checked) and the question types
  FIRST_NAME / LAST_NAME were added, in Python and in the page helper. Any tos/terms key is still refused.
- Not done, on purpose: `allow_organic_lead` - the Graph create reference lists only the deprecated
  `allow_organic_lead_retrieval`, "no organic display" is `block_display_for_non_targeted_viewer`.
  `context_card.cover_photo` - the reference describes it as a FILE upload (needs `pages_manage_posts`) next to
  `cover_photo_id` (id of an already uploaded photo); that needs an upload edge and files, which the closed
  policy forbids, so the cover image stays out. Reference:
  https://developers.facebook.com/docs/graph-api/reference/page/leadgen_forms/
- Multiple-choice output (`type CUSTOM`, `options [{key, value}]`) already matched Meta's shape; the keys are
  our `question_N` / `qN_option_M` (Graph accepts any key), unchanged to keep old form names stable.
- Tests: `tests/test_acl2053_form_parity.py` with the sanitized live form in
  `tests/fixtures/meta/acl2053_d71_form_sanitized.json`.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1053).

## ACL-2028 — Plan check snapshot test for Graph read diagnostics — 2026-10-22

Added an offline test that runs the real `publish_api.check_plan` against a fake Meta denying the `/search` and `/campaigns` reads with the anonymized permission-denied fixture. It proves the public result names the denied operation, success and publishable stay false, and no writes or network calls happen. Tests only, no production change (durable proof for ACL-1886 criterion 5).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1028).

## ACL-1845 — Publication controls match dashboard primary actions — 2026-10-22

- The footer owns one primary all/selected campaign action; the open campaign's
  action is secondary. Labels stay at 14 px with a 38 px minimum height and visible
  keyboard focus. A live scope describes the checkbox selection; the action count
  excludes accounts already building, matching the existing dispatch guard.
- Unavailable bulk publication has a soft blue fill, distinguishable border and
  an explanation. Zero unlocked campaigns disables that action while other accounts
  remain enqueueable. No selection still means all campaigns and all selected keeps
  the established all label. Confirmation retains its existing payload semantics.
- Queue progress exposes `aria-busy` on individual and bulk publishing controls.
  Existing duplicate explanations and the ability to queue other accounts remain;
  this visual state adds no lock. Unknown status still uses the existing disable gate.
  A focused footer select survives checkbox updates without node replacement.
- Synthetic browser checks cover both themes, the production 360 px drawer and
  480/720 px width-token compatibility previews, preview invalidation, confirmation,
  running, queued and lost-status states. Existing selection, retry, Stop and draft-only
  request tests pass. No live profile, advertising operation or installed-package
  delivery is asserted by these source checks. Supplemental checks use the newer
  production Adopy tokens, docked/expanded two-column CSS and sanitized markup;
  they prove CSS compatibility, not adoption of the newer expanded/API runtime.
  The preflight gate (`applyGate`) and the queue renderer (`showQueue`) keep the zero-count
  exclusion, so a queue update cannot re-enable the action when nothing is available.
  The PAUSED/drafts wording comes from main's ACL-1761 label; this change only switches
  the count to the campaigns that can actually be sent.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/845).

## ACL-1840 — Country campaign footer shares the connection-form inset — 2026-10-22

- The pending campaign table's per-country explanation and change journal receive
  scoped padding from the country-card stylesheet, aligned with the workbook
  notice and connection form. The footer has explicit space above and below;
  long history text and disclosure labels wrap inside narrow cards.
- The rule applies to the campaign footer that ACL-1798 mounts in the account page (`<section class="hc hc-after" data-hc-after>`); it is no longer dormant.
  Verification uses sanitized markup/CSS from preview
  `5542e6ffb33512cb8a3c5572e1b56f8aaf3d519d`, real Chromium geometry and keyboard
  disclosure at 1280, 1024 and 320 px in both themes. It does not import the
  preview's unrelated changes or assert full integrated/installed verification.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/840).

## ACL-1827 — Design parity: Home KPI row, sidebar per prototype, Robot health popover — 2026-10-22

Home gets a "You vs Others" KPI row (FTDs, CPA, Leads, CPL, Spend, Lead->FTD) above the account map. The left sidebar follows the prototype (no emoji icons, "Target library", per-country You/all FTD counters, Find country search, asset sub-rows). Robot health opens as a header popover; the page stays for direct links.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/827).

## ACL-1710 — Bounded Chromium install in CI — 2026-10-22

- The "Install Chromium" step in the Linux and Windows test jobs now runs through `scripts/ci_retry.sh`: 3 attempts (300 s Linux, 180 s Windows), apt locks cleaned between attempts, apt sources moved off the stalling Azure mirror, hard step limits of 16 / 12 minutes. The Playwright browser download is cached by Playwright version. Test job ceilings: Linux 32, Windows 30 minutes (an `apt-get update` hang used to burn 35 minutes per job).

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/710).

## ACL-1708 — Rebrand leftovers — 2026-10-22

- The account-unreachable error says "Check the Adopy Campaign Manager window." and the Update button refusal says ACM "was not started from its desktop shortcut" (was "launcher"); no visible "launcher" wording is left in the dashboard (Multilogin's own "local launcher" in robot failure text is that product's term and stays).
- Deleted `scripts/convert_favicon_to_ico.py`: it drew the old ACL mark, and the repo has no SVG renderer, so rebuilding from the kit SVGs would need a new dependency. `assets/dashboard.ico` and `favicon.ico` are the committed brand-kit files; nothing can regenerate the old mark.
- `report.html` gets `<meta name="viewport">` so phones use the responsive layout.

[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/708).

## ACL-144 — RPA: a profile's folder is found by its address — 2026-10-22

- `browser._find_mlx_profile_dir` no longer runs `rglob` over every Chrome profile in `~/mlx/profiles`
  (about 10 s per call, paid on every publish run). It looks up `profiles/{workspace}/{folder_id}/{profile_id}`
  by name, also accepting `profiles/{workspace}/{profile_id}`, at most two levels under a workspace.
- There is deliberately no recursive fallback: a profile outside the known layout, a missing root or an
  unsafe id (empty, `.`, `..`, with a path separator) returns `None` (the callers already treat that as
  "folder not found"), and only an exact folder name matches, so another profile's folder is never chosen.
- The dashboard's `account_spend._mlx_profile_dir` now calls the same function instead of keeping a copy.
- Not changed: `fb_api.profile.find_profile_dir` still scans recursively (separate path, separate task).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/73).

## ACL-106 — Empty period says whose emptiness it is — 2026-10-22

For the chosen dates the dashboard now distinguishes a period with no workbook rows for
anyone (the workbook may need updating) from one where only the selected manager has no
rows while others do (nothing to review). The notice names the manager and dates; the
account map and account-reading controls stay available in both cases.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/19).

## ACL-2066 — CPL in the default Optimization columns — 2026-10-21

The account campaign table's default Optimization preset now shows CPL (BI spend /
leads) right before CPA (FTD). Layouts already saved in the browser get CPL inserted
before CPA once (flag `cpl_seen`); a user who removes it afterwards keeps that choice.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1066).

## ACL-2065 — Faster cold morning report build — 2026-10-21

On the full-year Stats workbook (about 258k rows) the first build of the morning
report took about 12 minutes, mostly in the country workbench, which filtered the
frame once per group. The workbench now aggregates each tab with one groupby,
computes buyer columns once per country, and the report parses interest buckets
and ad titles once per unique value. A local cold build now takes about 100 s;
the default-period report is identical (before/after JSON comparison).
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1065).

## ACL-2052 — Meta rules registry: value rules, account controls, placement soft opt-out — 2026-10-21

Record Meta's new placement controls in the rules registry and add their four
documentation pages to the docs watcher: value rules (DECREASE capped at 90, only
LOWEST_COST_WITHOUT_CAP / COST_CAP), account controls placement exclusions,
legacy bid_adjustments retirement, placement_soft_opt_out (up to 5%), and the
live fact that non-Advantage+ Leads campaigns via API still accept classic
publisher_platforms. Entries are limited/test/deprecated and scoped so existing
builder checks are unchanged. Facts the builder cannot check yet use a new
documentation-only `fact` kind that `check_job` skips. No builder behavior change.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1052).

## ACL-1839 — Account connection panel contains long metadata — 2026-10-21

- The shared country/Accounts/builder connection form wraps long Multilogin status
  text and bounds input/select widths to their host. A synthetic 280 px host
  previously grew to 975 px; the same rendered production partial now fits.
- Hidden profile results stay out of layout even though the visible results use
  flex. Account selection and profile search have accessible names; the existing
  Add sibling lookup and workspace/filter handlers remain unchanged.
- Real-Chromium layout regressions cover three hosts, both themes and 280/720/1040 px
  with synthetic long values. This source change does not claim stable delivery.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/839).

## ACL-1668 — Builder marks a chosen creative whose file is missing — 2026-10-21

When the refreshed creatives list no longer contains a creative chosen on an ad row,
the Builder marks the row "File missing — pick again" in the error colour and keeps
the name visible. Publish and Publish all refuse such rows and list them in the
confirm; the publish-time enrichment message for a missing file is clearer. The
refusal runs before any preflight decision is recorded. Existing offline browser
fixtures now list the files they select. No ad account is touched.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/668).

## ACL-2046 — Batch integration folds CHANGELOG fragments — 2026-10-20

Fold the complete per-task changelog fragment set once on an ordinary frozen batch,
after all approved source tips merge and before the combined PR. The assembler uses
its reviewed producer, creates one separate deterministic terminal commit and verifies
it with the unchanged published native Git proof. Independent combined review names
that exact commit; detached rebuilds preserve old evidence and generate one fresh fold.

Preserve the newer strict one-policy singleton selection's exact five governance files
and authentic own fragment only after its complete native selection proof, actual Issue
binding and source-identical tree succeed. This sole typed case validates with
`--check`; malformed/mixed selections stop. No general skip, weakened receipt or policy
activation is introduced. The delivered ACL-2156 standalone provider supplies the
canonical support; Master Repo stays a reference. ACL-2046 itself retains its ordinary
fold, independent review, checks and required verified release before ACL-2099.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1046).

## ACL-2037 — Per-task CHANGELOG fragments — 2026-10-20

Each task now adds `docs/system/changelog.d/ACL-NNNN.md` instead of prepending to
`docs/system/CHANGELOG.md`, so merges into main no longer make every open PR
conflict on the same top lines. `scripts/fold_changelog.py` folds the fragments into
`CHANGELOG.md` (newest first) at batch or release time. Open PRs are not migrated; one that still edits the top of
`CHANGELOG.md` may conflict once fragments have been folded.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1037).

## ACL-1891 — Videos over 200 MB upload in chunks through the Graph API — 2026-10-20

A video up to 1536 MB can now be published PAUSED through the API path. Files over 200 MB use Meta's resumable upload (start, transfer in chunks of at most 8 MB, finish); the server reads only chunk-sized slices from disk, so memory stays flat. A failed chunk resumes from the offset Meta reports; an unknown result is reconciled by readback on the title tag and never uploads the video twice, and a re-run reuses the finished video. Chunk calls are counted against the run's call budget, and a plan whose chunks cannot fit it is refused up front. The closed write policy gained exactly the three upload phases in both layers (Python and page helper), strictly validated. The `Media within Meta limits` rule now allows video up to 1536 MB. Details and the live-check list: `docs/system/PROJECT.md`, ACL-1891 ([issue](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/891)).

## ACL-1854 — Current build verdict survives cancellation and concurrent completion — 2026-10-20

- Starting a new accepted job durably invalidates the account's previous ready
  badge before a worker runs. The old success remains labelled history; duplicate
  requests do not change the current job's verdict. Every new record identifies
  its job and a hash of the intended campaign plan.
- Partial results, failure, cancellation and deadline abandonment are persisted.
  Unfinished records without a live job in this process display interrupted;
  missing/corrupt storage and failed writes display an explicit unverified error.
  Corrupt files are preserved, and failed admission starts no browser work.
- A thread lock plus the existing machine-file lock protects the whole JSON
  transaction. Atomic replacement preserves unrelated accounts; job identity and
  monotonic status revisions reject late writes. Storage I/O does not hold the
  job lock or delay abandonment's slot release. Existing profile/slot ownership,
  cancellation deadlines and draft-only controls remain in force.
- Failed admission errors also retain the predecessor's observed revision: their
  delayed bookkeeping cannot mask that accepted job's later saved success. The
  same error stays visible when the predecessor has not advanced.
- Offline regressions use the public job caller, real persistence and rendered
  report, with gated synthetic publishers and isolated files. The initial seven
  cases failed on main `3327465f`. No live profile or deployed runtime is verified.

## ACL-1805 — API creator: Meta rules checked before the first write, Meta refusals through the error catalog — 2026-10-20

- The API creator runs the Meta rules registry (ACL-1781 `check_job`) on the exact campaign, ad set and
  ad values before the first POST - fresh runs, reruns and dry runs. A violation stops the run with an
  English "Meta rules: ..." message and creates nothing. If the registry cannot be loaded the check
  fails open and logs the reason.
- Meta refusals (`GraphError`/`GraphStop`) on the API path go through the error catalog (ACL-1786): the
  dashboard problem list shows the catalog message and the suggested action; an unknown code shows the
  raw (scrubbed) text. The API status/readback panel stays visible next to the list.
- `graph.py`: codes 1404078, 2859015 and 1404163 (as code or subcode) stop the client like a policy
  block; the catalog lookup also accepts a specific subcode. No new write path, no live calls.
  [Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/805), PR 1019.

## ACL-402 — Repeated failures grouped into a report — 2026-10-20

The telemetry summary gains a "Повторяющиеся отказы" section: failures are grouped
by step and normalised reason, with machines affected out of those reporting,
incident and run counts, flow versions, period, a confidence level (high/medium/low)
and the latest examples. It is a report only — no rule is proposed, approved or
distributed; turning a repeat into a rule remains a manual owner decision.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/53).

## ACL-1992 — API publish: build percent counts created objects — 2026-10-18

The percent next to the campaign being built was a time-based estimate from robot
step names (ACL-1347). The Graph API path writes every step as `api_create_step`,
which the model does not know, so the percent stood at one number for the whole
run. API jobs now report `units: {done, total}` per campaign on the job poll:
`total` from the plan (preflight, campaign, ad sets, per ad media — video counts
upload and processing — creative and ad, readback; forms are added as they come),
`done` from the creator's existing progress lines (`src/web/api_build_progress.py`).
The page shows `done / total`, at most 99 % before the result, never going back,
and the latest progress line as "Building: …". Robot jobs keep the old model.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/992).

## ACL-2040 — Closing a profile survives one failed launcher request — 2026-10-16

`MultiloginLauncher.stop_profile` asks the main address (`v1/profile/stop/p/{id}`)
up to three times when the request drops or the launcher answers 5xx (not "already
stopped"), two seconds apart. Before, one dropped request sent the stop to the
legacy addresses, which all answer 404, so a read left the profile window open
and the error showed the last 404 instead of the cause (TEST9095, Doc120,
2026-10-16 23:10). The raised error now names the main-address failure. 404 on the
main address still falls through to the legacy tail; other 4xx still stop at once.
A timeout (connect or read) is not retried (a hung launcher would otherwise hold the profile lock for
several more timeouts). A 5xx from an older address now moves on to the next address
instead of ending the search.

## ACL-1855 — Campaign commands: no write to Meta unless the operation history is saved first — 2026-10-15

- Before every write (on/off, budget, bid) the command now must save its record to
  `campaign_command_history.jsonl` and wait for it to reach the disk (append, flush, fsync). If
  that fails before the first write, the command is refused with "The operation history could not
  be saved on this computer ... Nothing was sent" (HTTP 503, code `storage`) and Meta receives
  nothing. If it fails before a later object, that object and the rest are not sent; the objects
  already written stay visible as a partial result. Before this, a disk error was ignored: the
  write went out and the command could show "Succeeded" with no history at all.
- If the history fails after a write may have left, the last saved record (the intent, "sending")
  is kept and the result is shown as "Outcome unknown", never "Nothing was written"; one missed
  line is healed by the next successful one, because every line is a full snapshot.
- Restart after readback no longer turns confirmed objects into "not sent": an operation stopped
  after its readback is restored from the per-object results. A torn last line is not glued to the
  next record. Lost answers are still reconciled by reading, never by sending again; the same
  idempotency key after a restart writes nothing.

## ACL-2050 — API builder verifies Meta kept manual placements — 2026-10-21

After the API builder creates a campaign, the post-create read-back now also reads the campaign's
`advantage_state_info` and each ad set's `value_rules_applied`/`value_rule_set_id`. If Meta reports
`advantage_placement_state=ENABLED`, or the ad set lost the manual platforms/positions or holds a different
list, Check plan stops with a blocking English error (no auto-fix). A missing `advantage_state_info`
is not blocking and is flagged `placement_state_verified=false` in the diagnostics. `advantage_audience_state` at campaign level and applied value
rules are reported as warnings and in `readback.diagnostics` only. Read-only: no new write keys, no value
rules or account-level exclusion writes. Review fix: the placements check compares platforms, positions and devices
order-insensitively, so Meta returning the same lists in another order no longer stops Check plan; a genuinely
different set or automatic placements still stop. A missing `advantage_placement_state` is now also shown as a
warning ("placement mode was not verified"). Tests: `tests/test_acl2050_placement_readback.py`.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/1050).

## ACL-1626 — Account notes: damaged notes file is reported — 2026-10-21

When the account notes file is damaged and set aside, the dashboard now logs a
warning, returns the set-aside notice in the save response and shows a one-line
banner on the account map. The backup name has millisecond resolution plus a
collision counter, so two corruptions in the same moment keep both copies.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/626).

## ACL-1381 — Consistent Builder ad-text wording — 2026-10-18

Complete the older text-label request while preserving ACL-1769's later numbered
Primary text 1/2 interface and separate Headline display. Search/help and empty/error
messages now refer to ad texts consistently. Library keys, copy/copy2 fields,
selection, draft restoration and submission behavior are unchanged.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/381).

## ACL-1971 — Explicit tooling fast/full plan — 2026-10-17

Document the existing tooling check's exact commands, omissions and correction
workflow while retaining full applicable ACL/installer admission. Add the missing
parsed-workflow activity regression: PR metadata edits run linkage only, while a
new code head retains candidate verification. Existing aggregate negatives,
producer names, triggers, policies and runtime behavior stay intact. This records
project verification behavior; it does not establish a cost saving or delivery.
[Task](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/971).

## RPA: the first of two attach attempts is no longer logged as a verdict - ACL-1165

- A failed strict attach attempt now logs "strict attempt found no own CDP port (not final: a lenient attach
  may be tried next)"; a failed lenient attempt logs a neutral "lenient attempt found no CDP debug port either".
  Both stay at INFO and no longer contain "attachment unavailable".
- "attachment unavailable" is logged once, at WARNING, only when every path is exhausted: when DirectCDP
  refuses to relaunch an open profile that has no CDP port. The message points to opening the profile in
  the Multilogin Desktop app.
- Log text only. The relaunch refusal, its error text and the `FB_RPA_ALLOW_UNPROXIED_RELAUNCH` gate are unchanged.

## API publish: no review window when there is nothing to review — ACL-1784 — 2026-10-17

With `fb_backend=api` a finished job keeps the Multilogin profile as a review
window (holding a queue slot) only when Meta received writes and the readback
did not confirm them all. A job that wrote nothing (plan or preflight error,
stop before the first write) or whose every campaign is created and verified
frees its slot; it stops the profile only if the job started it, never one the
user opened. The job panel states in English why the window was or was not
kept. If a profile the job started stays open anyway (Stop, the keep-open
switch, a dry run, a failed stop), the slot stays taken and the panel says the
profile is still open. The RPA path is unchanged.

## ACL-1924 — Published-package acceptance continuation — 2026-10-15

Add a durable authorized release workflow using the maintained installer publisher
and updater. Its isolated Windows acceptance downloads the actual signed-channel
previous/current packages, verifies the frozen release SHA/tasks, runs real
installation/update/restart/recovery and data preservation, and emits the native
receipt only on success. Existing same-candidate mechanism tests and employee
update behavior are preserved; live rollout and business pilot are not asserted.
Parent ACL-1923 retains actual activation and publication verification.

## API backend: campaign name gets _2, _3 ... when a different campaign has that name - ACL-1902

- Owner request: instead of blocking when a campaign with the same name already exists (for example a
  PAUSED leftover of a failed run with other settings), pick a free name automatically.
- The creator resolves the name before any write, in the publish run and in Check plan, with one function:
  `NAME`, `NAME_2` ... `NAME_20`. Free -> use; ours and identical -> reuse (resume, no duplicate); ours
  but different or same name without our tag -> next. Suffix goes on the full name (`X_2` -> `X_2_2`).
  Ad set and ad names are unchanged; the tag is derived from the chosen name. All 20 taken -> stop
  before any write with a clear message.
- Check plan: the preflight rule `existing_diffs` is now a WARNING ("Will be published as 'NAME_2': ...")
  when a suffix is chosen, an ERROR only when all 20 names are taken.
- `campaign_name` in results, job progress and draft status stays the builder name (so dots and verdicts
  keep matching); the chosen name is the new field `published_as`, shown next to the name in the plan and
  job panels. Statistics and reports in Meta show `NAME_2`; each NAME_k has its own tag (creatives are
  recreated, a video may be uploaded again); an older partial campaign stays PAUSED, untouched.
- Safety: a full (200 rows) search is not trusted (exact lookup, else stop); `X_2` reuse requires matching ads; at most 6 own
  candidates are diffed; names over 400 characters stop (conservative guard). Removed the dead "A publish would stop" block.
- Reads: one campaigns search on the base name for all candidates, plus the previous diff reads per own
  candidate. No extra writes.

## API backend: no time limit on file uploads, upload progress on the dashboard - ACL-1899

- Bug (live 2026-10-14): a video upload hit the generic 120 s write timeout, Python stopped waiting
  (`call_unknown`), one readback 5 s later found nothing and the run stopped, while the page's request
  could still reach Meta. Owner decision: no time limit for file uploads.
- File writes (`advideos`, `adimages`) now run as a job in the page helper (`XMLHttpRequest`); Python polls it ~once per second with a short per-poll CDP timeout and no overall
  deadline. Network, HTTP and Meta errors, a lost page, or Stop end the wait. Writes without a file are
  unchanged (short timeout). The write policy and the size + SHA-256 check before sending are unchanged.
- Dashboard: the job panel shows `ad 1: uploading video (180 MB), 1m 20s` (images too), at most once per
  second. There is no byte progress: a listener on `xhr.upload` makes the browser send a CORS preflight,
  Graph answers it with `Access-Control-Allow-Origin: *` and no `Allow-Credentials`, and the credentialed
  request is blocked (live failure on TEST9095: `network`, body never sent). So the helper registers no
  upload listener; a real percentage comes with chunked upload (ACL-891).
- Stop during an upload aborts the request in the page, reads back once and stops; a re-run reuses an
  already uploaded video and never uploads twice.
- After an unknown upload result the readback is repeated (6 reads with waits of 5, 10, 20, 30, 30, 30 s,
  about 2 minutes), counted in the per-campaign call budget; other writes keep one readback.
- Redirects: the old `fetch` used `redirect: 'error'`; XHR follows redirects. The helper aborts the
  request as soon as the response URL differs from the requested one and reports `redirected`, which
  counts as an unknown result (reconcile), never as not sent. Residual risk: the browser may already have
  re-sent the body to the redirect target before the check. Graph hosts do not redirect.
- Review fixes: up to 3 consecutive poll timeouts are tolerated (never a re-send); Stop during the
  readback ends the run as cancelled and keeps the write marked unreconciled; Stop during an upload reads
  back twice (5 s, 20 s) and tells the buyer to wait a few minutes before publishing again; repeated
  readbacks read at most 3 pages.
- Stacked on ACL-1776 (depends on the ACL-1761...1776 stack). Chunked upload for files over 200 MB
  (ACL-891) can reuse the job / progress plumbing.

## Builder: Instant Forms - the robot creates a form from a template (API backend) - ACL-1776

- Owner decision 2026-10-12: the robot MAY create an Instant Form on a Page from a saved template. It
  never accepts the Lead Ads terms (`tos_accepted` is not allowed anywhere, in either policy layer). A
  Page that has not accepted the terms stops the campaign before any write with a text that tells the
  human to accept them in Meta.
- Forms library: templates live in `form_templates.json` in the machine config folder
  (`get_local_config_dir()`), not in git. A template has a name, headline, optional intro, contact fields
  (name / email / phone), up to 5 custom questions (short answer or multiple choice), an https privacy
  policy URL, thank-you text with an optional https website link, and a locale. The same checks run on
  the page and on the server.
- Builder: with Instant Form every ad has "Use existing form" (ACL-1775) or "Create from template" with
  a "Create and save form" panel (Save and select / Back to ad). Saving only stores the template on the
  computer. With `ACL_FB_BACKEND=rpa` the template path is disabled with "API backend only"; a stored
  choice is refused out loud.
- Creation: `POST /{page_id}/leadgen_forms` runs in its own narrow write-policy chain
  (`write_policy.check_form_create`, mirrored in the page helper): only that edge on the plan's Page; only
  the keys name, questions, privacy_policy, thank_you_page, context_card, question_page_custom_headline,
  locale, follow_up_action_url; nested keys and values are checked; no terms, no DELETE, no other Page
  edge, no files.
- Idempotent: the form name is `<template> · ACL <6-hex content hash>`. The Page's forms are searched by
  the exact name first; an ACTIVE match is reused (also by another campaign), an archived one stops with
  a clear text. The write happens once, right before the creative that needs the form. A timeout is
  reconciled by reading the forms list; nothing found means a stop and no blind retry. The created form
  is read back: ACTIVE, on this Page, questions match.
- Check plan makes zero writes and says "form will be created: <name>" (or "form found on the Page,
  reused"). Pre-flight audit: privacy URL present and https, at least one contact field, Lead Ads terms
  accepted (when readable).
- Open: whether the captured Ads Manager token may create forms on a Page is only known from a live
  attempt (`pages_manage_ads`). `/me/permissions` is read as a hint (warning, not a block); a Meta refusal
  becomes a clear English stop that points to "Use existing form". The robot never asks for or stores
  another token.

## Builder: pre-flight audit card that blocks Publish - ACL-1819

- Every check is defined once in `src/fb_api/preflight_rules.py` (id, label, severity, field, hint,
  client or server side). The same table is exported to `preflight_rules.json` and rendered into the
  page (`window.CB_PREFLIGHT_RULES`); a test fails if the file drifts from the table.
- The editor has a "Pre-flight audit" card for the selected campaign (red cross = error, orange "!" =
  warning, green tick = ok, grey "?" = not checked) with an "errors: N" badge, the same badge in the
  campaign tree, and a click on a line focuses its field.
- Client checks run instantly on edit and never touch the network: country, link (https, well formed),
  tracking parameters (warning), media chosen, primary text, headline, headline over 40 and primary text
  over 125 characters (warnings), CTA allowed for the objective, daily budget, age 18-65 with min <= max,
  unique ad names, Instant Form chosen.
- Account checks come from the read-only `/publish-plan` (the creator's own functions, no POST): account
  ACTIVE, Page on the account, pixel (website) or ACTIVE form (Instant Form), country / language /
  interests resolved with exact matches, media readable, file type and size, video length (over 60 s is a
  warning), vertical 9:16 file (warning), daily budget against Meta's minimum, existing campaign with
  other settings. They are cached per campaign draft revision and refreshed only by the "Check" button
  and right before Publish - never on a keystroke and never on a timer. After an edit they show
  "Edited since the last check".
- Minimum daily budget: Meta does not publish a per-currency table. Only USD 1.00 (impressions billing)
  is listed; any other account currency is "unknown" (it does not block). Extend `MIN_DAILY_BUDGET`
  from Ads Manager when a currency is confirmed.
- Gate: Publish and Publish all stay disabled while any selected campaign has an error, and the reason
  is shown under the button. Warnings never block and are listed in the confirm dialog. Under
  `ACL_FB_BACKEND=rpa` only client checks run (the card says "Account checks need the API backend")
  and the RPA publish itself is unchanged; the gate looks at client errors only.
- The gate fails closed: if the audit state or rule table is missing, Publish is blocked with
  "Pre-flight audit unavailable — reload the page". Retry of an unanswered submission goes through the
  same gate. Client ad names follow the server's naming (creative number from the file name plus the
  text), and the vertical-crop check honours the video's `tkhd` rotation.

## Builder: Instant Forms - use an existing form of the Page (API backend) - ACL-1775

- The ad set has a real "Conversion location": Website (the default, unchanged) or Instant Form.
  With Instant Form every ad gets a form picker filled from the Page's forms (archived, deleted and
  draft forms are hidden) and a "Refresh forms" button. The forms are read only when a person
  presses that button (one read per press, no polling). With `ACL_FB_BACKEND=rpa` the control is
  disabled with the reason "API backend only"; a stored Instant Form choice is never dropped
  silently, the server refuses it out loud. Website values stay in the draft while Instant Form is
  chosen (and the other way round), but only the chosen destination's values are sent.
- Reading: `GET /{page_id}/leadgen_forms` (id, name, status, locale, created_time), read-only,
  through the same client and session. A pure capability probe (`fb_api/forms.py`) turns the answer
  into a clear text: "This Page's forms can't be read with the current session", or "This Page has
  not accepted the Lead Ads terms" (the robot never accepts terms and never creates forms - that is
  ACL-1776). Whether the token captured in the profile can read the forms is NOT confirmed yet: it
  is checked on the 9095 test accounts.
- Creating: ad set `destination_type=ON_AD`, `optimization_goal=LEAD_GENERATION`,
  `promoted_object={page_id}` (no pixel); the creative's `call_to_action.value` carries
  `lead_gen_form_id`. Everything stays PAUSED. Before any write the form of every ad must be a
  usable form of the plan's Page; another Page's form, an archived form or unreadable forms stop
  the campaign with 0 writes.
- Write policy, narrow change in both layers (Python `write_policy` and the page helper in
  `token_capture`): `lead_gen_form_id` is allowed ONLY in `adcreatives` ->
  `object_story_spec.{link_data|video_data}.call_to_action.value`, as the only key of that value,
  a numeric id, and only when the caller says the ad set of the same plan is ON_AD (`on_ad`). It
  stays forbidden everywhere else; creating forms (`/{page}/leadgen_forms`) and terms remain
  outside the allowlist.
- Readback adds the creative's form id, "the form is listed under the Page", and for the ad set
  the destination, goal and promoted Page. "Check plan" shows the form name and id.

## Campaign commands: human-confirmed on/off, budget and bid with readback - ACL-1800

Campaigns are created published and PAUSED through the API; a person switches them on or off and
adjusts budget or bid from the dashboard. Server side and a confirm-dialog helper only; the Home
table that calls them is ACL-1798. Only with `ACL_FB_BACKEND=api`; under `rpa` every endpoint answers
a clear refusal.

- `POST /campaign-commands/preview` returns an immutable diff with a revision id: affected objects,
  before -> after, currency, skipped objects with the reason (for example "Automatic · no manual
  bid", "Budget is set on the campaign") and parent constraints ("On · Campaign paused").
- `POST /campaign-commands/execute` takes the revision id and an idempotency key, re-reads every
  object first and writes nothing if any value changed since the preview. One write per object,
  never retried, then a readback. `GET /campaign-commands/{op_id}`: Preview, Running, Verifying,
  Succeeded, Failed or Outcome unknown. A timeout is reconciled by readback only.
- Enabling a child never enables its parents. The robot adds no rules and activates nothing.
- Separate narrow write policy (`write_policy.check_object_update`) and a matching page-helper
  policy: POST to the id of an existing object, exactly one of `status` (ACTIVE or PAUSED),
  `daily_budget`, `bid_amount` (positive whole minor units). No edges, no creation, no DELETE.
- History of operations (actor label, time, object, before, requested, saved, result) is kept in
  `campaign_command_history.jsonl` in the local config dir. The page helper is `acm_commands.js`
  (`acmCommands.preview/execute/poll/confirm`).
- Home campaign table (ACL-1798) is wired to the commands: the on/off switch, budget editor (only on
  objects that own a budget), bid -/+ editor (only on bid cap and cost cap; automatic bidding shows
  "Automatic · no manual bid") and a batch bar for the selected rows (one account, capped by the
  call limit). Each goes preview, confirm dialog, execute, poll; the row changes only from the
  confirmed readback, and a failed or unknown outcome keeps the previous state. Duplicate and Copy
  stay disabled (ACL-1773). With the rpa backend or a non-loopback bind the controls stay disabled
  with the reason (`GET /campaign-commands/availability`).
- Under `ACL_FB_BACKEND=api` accounts and campaigns are one tree inside each country block. The account row of
  the country's accounts list is the parent: clicking the row (anywhere except its own buttons, inputs and the
  note), the chevron, or Enter/Space on the focused row expands that account's campaigns, then ad sets and ads,
  in place (`aria-expanded`). Expanding only shows what is saved and never reads Meta. There is no separate
  campaign table and no account bands any more: the account row carries "Read campaigns", the snapshot age, one
  status/error line and, when the warm-sessions API is present, the profile chip with "Open profile". Search,
  delivery filter, column-group jumps, Expand/Collapse all, columns and the batch bar sit in one compact toolbar
  above the accounts list; "Read campaigns in <Country>" reads the accounts one at a time. Horizontal scroll and
  the pinned name width are shared by all open accounts. Columns follow the design prototype (Delivery,
  Duplicate, Bid control, Budget, Optimization hint, Alerts, Goal CPA, Benchmark CPA, BI, Meta, Tracking); Goal
  CPA comes from My Goals and Benchmark CPA from `config/benchmarks`, hints and alerts are advisory text computed
  from the numbers on screen, and a missing input is a dash with the reason. Results of commands and read
  failures are one compact line with Details; common causes (Multilogin not running, profile opened by hand,
  closing, cooldown, logged out, checkpoint, permission, stale preview) have short friendly messages in one
  place, `acmCommands.friendly`, and a row failure with the same cause as its account shows only "Profile
  problem - see account above". `GET /campaign-commands/history?account=` backs "What was changed here".
- Backend switch: the country table and "Read campaigns in <Country>" render only with `ACL_FB_BACKEND=api`. Under `rpa` (the default) the previous per-account list from Read spend, with its Off/On chips, "Turn off?" flow, log and coverage note, is unchanged; the two are never shown for the same country.
- The first live check runs on the 9095 test dashboard with test accounts, after the owner agrees.

## Explicit official-token application inspection — ACL-1879

- A narrow verifier and standalone CLI inspect an explicitly supplied subject token
  against an expected App ID, using a separate App ID|App Secret inspector credential
  and an explicit Graph version. Inputs use hidden prompts or explicitly named
  environment sources; rejected arguments and fallback input do not expose values.
- One fixed HTTPS GET disables ambient proxies, cookies, redirects and retries.
  Bounded body reads and socket timeouts return sanitized typed outcomes, never raw
  upstream bodies, URLs, free-text errors or credentials. DNS/header timing retains
  the standard-library limitation documented in the runtime procedure.
- Validity, exact application identity, known token type, expiry and scope evidence
  remain separate from account/read/publication readiness, which is always unchecked.
  Offline tests execute the public verifier, real urllib handler chain and real CLI
  entry point with fake HTTPS; no live account or deployment is verified.

## Account-label ID suffix keeps existing alias precedence — ACL-1824

- A long numeric account-ID suffix is removed only after the existing tail lookup
  finds no candidate. Exact names and configured name rules retain their priority;
  ambiguous tail matches remain unmatched instead of selecting the suffix alias.
- Explicit account links continue to select the country before workbook resolution,
  and account rows and country totals use the same resolved alias without duplicates.
- When that country has no rows in the selected period, the elsewhere diagnostic
  also uses the already-resolved alias. Unresolved or ambiguous labels keep their
  original identity; another country cannot supply a guessed suffix match.
- Required CI exposed an inherited logging-filter leak when the added regressions
  changed shard assignment. The pilot tests now restore each handler's pre-test
  filters, so later tests see their own logging behavior. Production redaction and
  the routing-log assertions remain unchanged.

## Countries: a vertical activity line replaces the dot — ACL-1838

- Active country rows show a static 2 px line in the existing accent color at the
  left, following the owner's selected design option 3. Inactive rows have no marker.
- The marker occupies no label space and has no separate pointer target. The existing
  activity predicate, expanded-country highlight, country actions and FTD counts
  retain their behavior.

## Media wizard: Crop -> Media loop no longer ends in a false "stuck" stop - ACL-1736

Run 445fa5460ce6 (Facebook_5265, ad 2, library pick): Next on Crop led back to Media, then
Creative setup -> Media -> Creative setup -> Crop. The captures show the library pick was NOT lost
(the tile is still "selected", "1 selected" on Media), and the second Crop was a fresh arrival where
Next had not been pressed. The ACL-1551 guard ("Next on Crop was already pressed") took it for the
Crop where Next hung and closed the wizard with Close, leaving the ad without media.

- When the wizard leaves Crop and later comes back to it through another step, the Crop step is
  re-checked (Original, no expansion) and Next is pressed once more, for a single-file plan.
- A second return to Crop, a post/story pair (Replace) or a Crop where Next already hung still
  ends in the honest `crop_wizard_stuck`, with the exit reason `looped_back`.
- The wizard telemetry row gets `looped_back_to` (first earlier step the wizard went back to, e.g.
  `Media`), also inside `exit`. No new clicks: only the existing Next on a Crop that is on screen.

## Safe operation context for Graph read failures — ACL-1886

- Two Plan check permission errors showed the same Graph10/OAuthException/HTTP400
  diagnostics without identifying the failed read. An offline replay reproduced
  that loss across search, campaign, promoted-page, pixel and form requests.
- GraphClient now adds only the fixed GET method, a closed operation category and
  an optional allowlisted search subtype to its existing error details/text.
  Unknown paths/types cannot echo URLs, queries, names, IDs or request parameters.
- Existing caller error handling, token/rate/policy stops and request counts stay
  unchanged. The anonymized error fixture and public-client tests cover safe
  context and pagination. This diagnostic fix does not explain or resolve the
  live permission denial, grant access or establish deployment to a dashboard.

## Window recovery enlarges a window restored below the editor minimum — ACL-1727

- Run 4db2039f760d (Facebook_9403A): a minimised window was restored to its normal size
  (inner 1117 px, minimum 1168) and the run stopped at `window_too_small`.
- Now, when the window is un-minimised but still below the minimum, recovery enlarges it through
  CDP `Browser.setWindowBounds` and measures again; `window_too_small` is recorded only if it is
  still too small. The branch is chosen from the real window bounds: a window on screen is
  maximised in place; a window parked off-screen grows proportionally and is re-parked so its right
  edge stays at or left of 0; an already maximised or fullscreen window is not touched. A Mimic
  scale drop (dpr below 0.85 of before) is undone and not retried.
- The `window_bounds` diag records `enlarged: true` and `enlarged_to` (the new size). No new
  windows are opened and the window is never moved to another monitor.
## Campaign open: the AI-guided / Manual chooser counts as Create taken - ACL-1726

- Run 4db2039f760d (Facebook_9403A, 08.10): Create now opens Meta's "Create new campaign" chooser
  ("Meta AI-guided setup" / "Manual campaign setup"). It was not recognised, so Create was pressed
  again and the open budget ran out (`objective_leads` after 103 s, about 2 minutes lost per campaign).
- The chooser is now `create_took` with note `ai_manual_chooser` (ok), and `_wait_objective_dialog`
  returns at once while it is on screen. The existing `manual` step then picks Manual setup. The
  AI-guided option is never chosen.

## Account map: notes only per account, Enter saves — ACL-1721

- Country rows on the account map no longer show or edit a note. Stored country notes are kept in
  `account_notes.json` untouched (the backend and the `countries` map are unchanged).
- Account notes work as before, except in the editor: Enter saves and closes, Shift+Enter inserts a
  newline. Esc, outside click and Ctrl+Enter behave as before.

## Notes: a country note, and nothing on screen when a note is empty — ACL-1633

Owner review of ACL-1620 (06.10).

- Country notes: each country header row on the account map takes a note in the same style. They
  are stored in the same local `account_notes.json` under a separate `countries` map. An old file
  (account notes only) is read as it is and gains the `countries` key on the first save; nothing is
  lost and no migration step is needed.
- No noise: an empty note shows nothing. A faint pencil appears only while the row (or the note)
  is hovered or focused. A filled note shows its first line with an ellipsis; the full text is in
  the tooltip.
- Simpler editor: only the textarea, a small "Delete" and a one-word state ("Saving", "Saved",
  "Save failed"). The cursor opens at the end. It saves on outside click, Esc or Ctrl+Enter; there
  is no Save or Close button. Delete asks nothing and shows "Deleted - Undo" for 5 seconds.
- Click or Enter opens the editor, including from a country header (the country does not fold).
- Kept from ACL-1620: escaping, the strict read on save with the `.corrupt` backup, the in-flight
  guard, columns Account 28% / Note 9%. Notes are never sent anywhere: the only call is the local
  `POST /api/account-notes` ({account, text} or {country, text}).
- The note is drawn as an input box (field border, radius, light background, one line with an
  ellipsis). An empty note shows the same quiet box with no text, so it is always clear that it can
  be clicked. The country box stays compact beside the name.

## Honest dashboard loading stages and ACM identity — ACL-1865

The report-loading screen uses the existing centered ACM logo above the product
name, followed by workbook reading, statistics processing and dashboard preparation.
`/report/status` adds a `stage` and `waiting` flag. Progress comes from real pipeline
boundaries and is bound to its background job, requested period and captured manager;
another request's progress is never shown as this page's completed work. A cached
workbook skips reading/processing, and period-only loading shows preparation.
The existing ready/error polling and automatic dashboard transition remain in place,
with responsive light/dark styling, reduced motion and connection retry messages.

## One metric set in every attribution table, Totals and Campaign managers on Home — ACL-1652, ACL-1654, ACL-1656

Every attribution table now shows **Spend, Leads, FTDs, CPL, CPA, CR** in this order, with the same
names, formulas and number format. Decisions: owner, 2026-10-06 (issue #652).

- **One source.** `src/analysis_agent/metric_columns.py` holds the header lists, the three formulas and the
  number format; templates take headers and cells from `_metrics.html`; the JS twin `acl6Metrics` in
  `report.html` is pinned to the Python helper by `tests/test_metric_columns.py`.
- **Formulas.** CPL = Spend / Leads, CPA = Spend / FTDs, CR = FTDs / Leads, "—" when the divisor is 0.
  Money is whole dollars rounded up everywhere (the asset-landing drill used to round to nearest).
- **Fixed.** A zero CPA showed "$0" in Targeting, Creatives and CM Comparison; CR 0.0% showed "—" in the
  account row and tree rows (it is a real number when there are leads).
- **Tables.** Home country rows (+CPL), Home and Manage account table ("FTD" is now "FTDs", Account spend stays),
  tree rows, CM Comparison, Assets, the asset-landing drill, Landings, Trends, Combos, Targeting, Creatives,
  Optimization ad sets and the three drills. Net, ROI and Player Value stay after the six metrics.
- **Trends**: two-line cells (last days bold, whole period grey), and "Trending down" is shown.
  **Combos**: one identity cell (offer, device, age, category chip; interest and creative below).
- **Drills** scroll horizontally inside the table when the builder is open.
- **Home headers** are in normal case (they were upper case, which turned "FTDs" into "FTDS").
- **Totals row** (ACL-1654) under the country rows, before Available accounts: Spend, Leads and FTDs are summed,
  CPL/CPA/CR are computed from the sums. "Account read" is summed once per account and only when every
  read account is in one currency; otherwise "—".
- **Campaign managers** (ACL-1656) at the bottom of Home, collapsed by default (state in localStorage):
  country rows are the sum of all managers, the current manager is highlighted. Same rows as CM Comparison.
- **Ad drills**: the Date column and the dead "+ 🛒" button are gone.
- **Copy for group** (button and hint under a red account status) is hidden for now; `SHOW_COPY_FOR_GROUP = True` in `app.py` brings it back. Screenshot and status code are unchanged.
- Python edits (`morning_report.py` trend builder, `app.py`) need a `serve.py` restart.
## next_to_ad confirms the ad level and names the reason on that step — ACL-1693

Manager laptop LAPTOP-UA006, run 81c1bfbb5456 (07.10, window 1536x730 at dpr 1.25): `next_to_ad`
was recorded ok, but the editor stayed on "Ad sets - Edit" (`levels: ["ad_set"]`). Five `ad_name`
tries ended in `not_on_ad_level`, then every creative upload ended in `wizard_not_opened` - about
four minutes lost, and the failure was named on the wrong step.

- After the Next press the robot reads the editor level. Still on the ad set: it closes the
  notices that may cover Next (the "WhatsApp Status included" notice was open over the page) and
  presses Next again, up to three presses in all.
- Still on the ad set after all presses: the campaign stops at `next_to_ad_stuck_on_adset` with a page
  capture and a reason (`next_covered`, `next_outside_viewport`, `dialog_open`, `next_not_found` or
  `next_clicked_no_change`). The stop is blocking and never replayed: a rebuild would leave another
  partial draft in a live account. Plain `next_to_ad` (retryable) stays for a page that cannot be read.
- The level is re-read after every press and before failing, so a slow transition is not a failure.
  Page markers (`/editor:<level>`) decide; the wizard sidebar guess is used only without markers.
- A page whose level cannot be read is not pressed blindly (the old behaviour is kept).
- The browser zoom is not touched. Evidence is not enough to pin the cause (see the PR for the
  captures to request from the laptop).

## Classic editor: ads 2-4 are created again, the ad set row's Action menu is opened by hover — ACL-1691

On 07.10 (Facebook_5265 run f2c513f0a22d, KW_TRL on 9403A) `create_additional_ad` failed with
`create_menu_item_not_found` (`menuSurfaces: []`, click point on an ad's text) and ads 2-4 were not created.
Two causes on the captures:

- The classic tree draws the row buttons only under the cursor (as the single-screen editor did, ACL-1630):
  there is no "Action menu" in the DOM until the pointer is over the row. The step waited 30 s for it
  to appear and then fell back to a blind coordinate click.
- That fallback took the first text equal to the ad set name, sorted by height. The breadcrumb header above the
  tree carries the same name (y = 22), so the click landed on the breadcrumb's ad name, not on the row.

Fix: the tree counts as ready once the ad set row is there; the robot hovers that row (mouse move only, no
press, no focus, at most 3 tries, stopping as soon as the button appears), then the existing Action menu ->
"Create ad" path runs. If the row still shows no button the step blocks with `adset_action_menu_not_shown`
("The ad set row in the left tree shows no Action menu button, even with the cursor over it; nothing was
clicked.") instead of clicking blindly. The legacy coordinate fallback now ignores the breadcrumb.

After that block the caller does not adopt an existing "New Leads Ad" row (ACL-1641's `_adopt_shell_or_recreate` is
not called): nothing was clicked, so there is no new shell, and adopting another ad would report a false "created" and
overwrite it. It makes one clean re-create instead (only when the tree shows no new shell), and if that blocks too the
ad fails as `adN_create:adset_action_menu_not_shown`. The reason is kept per thread (`last_create_block()`), because two
accounts publish at once in threads of one process; the caller reads it once per attempt.

Where the blind coordinate fallback is still reachable: when the tree readiness check times out (30 s, no ad set
row) or when the hover finds no ad set row (`hidden`, or no point after a timeout). With the breadcrumb and
left-third filters the only thing it can click there is the ad set row itself; it cannot reach a breadcrumb or an ad row.

## Placements: a complete Stories list that flickers is still read as "not offered" — ACL-1684

On FacebookDoc120 (run 4e4969867d28) "Messenger Stories" was judged missing and a good run became a
false do-not-publish: the list was complete (end proven, nothing hidden) but never read as stable.

- Meta folded the Stories list twice while it was read; each re-opening spent the wait counted from
  the first read, so the 1.5 s quiet window never fitted. The wait is now counted from the last
  re-opening, with a hard limit of 15 s from the first read.
- The row count no longer takes part in "stable" (it flickers while Meta remounts the list; the
  end proof already covers hidden rows).
- Unchanged: an incomplete list, or an offered but hidden placement, is never "not offered".

## B97: when Meta shows no media counter the robot refuses honestly; it waits for the Crop cards — ACL-1669

Two live B97 runs of the same build (07.10) failed in the media step. In both the robot read a step body once, immediately. Only the Crop case is established as a late draw.

- Library pick (run 3edaf71b0613): the "N selected" counter was read 0.1 s after the Media step opened, found nothing and refused (`selection_state_unavailable`), so no ad got media and `url_field_missing` followed on each. The robot now waits up to 4 s for the counter. If it is still missing, the robot refuses honestly instead of guessing: it neither clicks a tile nor uploads, and the ad ends with the named blocking reason `library_selection_unreadable` (the media must be attached by hand). A safe automatic fallback needs a live capture of the missing-counter state; that is follow-up work. Two review rounds found that an upload "when no tile is marked" cannot be proven safe from the markup we have (hidden or unrendered selections), so it was removed.
- What is NOT established: that the counter was merely "late" in run 3edaf71b0613. The real 07.10 picker capture of the other run (bc4302862ee7, wizard open on Media at 0.1 s) shows the counter readable ("1 selected" / "0 selected") and the selected tile wrapped in `data-test-decoration="selected"`. Why the counter was not found in 3edaf71b0613 is unknown: no picker markup of that run exists. The 4 s wait is a bounded response, not a proven fix.
- When the counter is missing the robot does not search the library for a known copy. A reuse-only ad that reaches that point is named `library_not_searched_counter_unreadable`, not `library_has_no_copy`, and it does NOT trigger the ACL-1637 re-upload (that stays for a searched library that answered "no copy"). The `counter_missing` flag is per call, so per ad: it is reset at the start of every `upload_ad_creative`.
- Crop (run bc4302862ee7): the pick worked, but Crop was read while Meta still showed loading placeholders (no Square/Vertical cards) and ended `crop_replace_button_missing`. The step now waits up to 20 s for the cards; if they never appear it names the missing card. The 20 s figure is a cap, not a measured load time.
- `url_field_missing` is reported as `<ad>_destination:url_field_missing_no_media` (still blocking, with a sentence for the dashboard) only when the creative step failed AND the empty Media state is positively seen on the page (Meta's "Please specify the media" text, or the single-screen editor's `empty` state on a mounted block). A Media block that cannot be read or is unmounted keeps the plain `url_field_missing`.
- ACL-1637 did not cause this: the counter check dates from 17.09 and ad 1 never goes through the ACL-1637 path.
- Bench: `wizard_media_picker_selected_2026_10_07.html` is cut from the real 07.10 capture (counters emptied; expected result is a REFUSAL). `scripts/capture_to_fixture.py` now keeps `data-test-decoration`, only when its value is `selected` (the scrubber used to drop Meta's selected mark, which is why the old 04.10 picker fixture looked unmarked). The Crop-loading fixture is hand-reduced from the real captures and keeps their three `role=progressbar` placeholders.

## Conversion location: the menu is opened by click or script, and a failure names its reason — ACL-1572

`conversion_website_pick: not_selected` failed campaigns on Doc21, Elf403, KLD_BFL_B91 and
Facebook_5265 (01-06.10). Telemetry showed `menu_closed: 8, reopened: 0`: the menu never opened,
so none of the eight pick methods ever ran against an open menu.

- Opening the menu now escalates: the existing click, then a single script press; the next opener runs only when the previous one left the menu closed.
- "Menu is open" also reads the trigger's `aria-expanded`, not only the Single/Multiple headings
  (a menu without those headings was taken for closed and then clicked shut).
- Focus is released from the ad set name field before the trigger is pressed (its suggestion list
  swallowed the first press on the failing captures; no Escape, it closes the wizard).
- After three failed openings the step stops instead of spending 60-190 s on the remaining methods.
- A failed pick says why, in English, in the `conversion_website_pick` note: the menu would not
  stay open; Website is not offered in the open menu; Conversion location is not on this screen
  (the ad editor was showing, as on Facebook_5265).
- Review fixes: the script press is one click (two would close a toggle trigger). The keyboard (focus + Enter) opener was dropped entirely: Enter could accept a suggestion in the ad set name field and rename the ad set, so the only openers are the click and the script press, and the name field is blurred first (in the frame that holds it). As a single safety check, the ad set name is read once at the start of the Conversion location step and compared at its end, across all retries; a change stops the step (the recorded flow returns the blocking, never replayed `conversion_website_name_changed`) and says only that the name changed, never the names. "Not on this screen" is returned only when the field is truly absent (a page script failing in every frame is its own read-error reason); "would not stay open" only after both openers pressed and failed; the reason is added to the step's error text, not only telemetry; the step state is per thread.
## Advantage+ audience on WhatsApp campaigns: a collapsed Age row with a note is opened again — ACL-1638

The classic ad set editor failed the `advantage_plus_audience` step (`still_on`, campaign not published)
on 06.10 on FacebookDoc120 and Facebook_9403A. These were two different failures.

- Doc120 (and 4285247f763a on 05.10): on WhatsApp campaigns Meta writes the collapsed Age row as
  "35 - 65+ · Unknown age on WhatsApp: Excluded" with a "Your suggestion" label. The robot only
  recognised a summary that ended right after the bounds, so it never opened the row
  (`age_row_opened: false`, `age: []`) and never unchecked "Use as a suggestion". The summary now
  accepts a note after the bounds, so the row is opened, the suggestion is unchecked and the badge is
  re-read as before.
- 9403A (d4f9d5f016c1, 327c0b934cb3): the age was already a hard 35 - 65+ and the checkbox was off, but
  the badge read "Advantage+ on" again after reading "off" before the age step. Nothing is left for the
  robot to click, and the cause of the flip is not known from the captures, so the step still blocks the
  draft. A failure now carries `age_suggestion_checked` and `mode` in its telemetry, and a read-only
  `audience_badge_probe` row after the age, location, languages and targeting steps shows which step
  flips the badge on the next occurrence.

## AI rescue core module: ask Claude for one safe action when the robot is stuck (not wired in yet) — ACL-1613

The last rung of the fallback ladder: when a step fails on a screen the robot does not know (a
collapsed card, a stray dialog, a moved button), `src/fb_ads_rpa/ai_rescue.py` can ask Claude what
to do. This first PR is the standalone module only; nothing in the flow calls it, and
`ACL_AI_RESCUE` defaults to `off`.

- The model gets text only, never a screenshot: open dialogs, headings and up to 150 visible
  controls (12k characters at most) with role, label, state and section, each with a stable index.
- Everything sent is scrubbed first: ids, `act=` and URLs, e-mails, tokens, account labels,
  every word that contains a digit, the text after a `|` in a name, field values (Page, Pixel,
  account comboboxes), links and campaign-list rows (never shown to the model). Free names
  without digits are replaced only when the caller passes them in `names=`.
- The model answers with exactly one action: click, expand, close dialog, press Escape, scroll to,
  or give up. Safety is in code, not in the prompt, and when in doubt it refuses:
  - a positive allowlist is the primary gate (`allow` in `config/rpa_forbidden_zones.yaml`, EN/ES/PT):
    expand only a collapsed section card whose name is on a short list (Audience, Placements, Budget,
    Locations, ... and the ES/PT names; never Create new, Share, Advantage+ toggles); links are never targets;
    field labels show only the placeholder; close a real dialog only with Close/Cancel/Not now/Skip/
    Dismiss/Got it/Later/No thanks (never when the dialog mentions discard, unsaved or leaving); click
    only "Show more"/"See more" buttons and a few named tabs; Escape only over a real clean dialog;
    scroll always. Anything else is `not_allowlisted:<label>`, logged for the owner to widen later;
  - the denylist is the second layer, matched on word stems (deleted, eliminara, unpublished) after
    stripping soft hyphens and zero-width characters (publish, delete, remove, discard, terms,
    instant forms, log out, payment, "leave", duplicate, edit, on/off);
  - the check covers every label source of the target and its descendants (text, aria-label,
    title, alt, value, aria-labelledby), the text next to it and the FULL text of the dialog around it;
  - only buttons and tabs are clicked; switches, checkboxes, radios, fields and links never; nothing
    inside a list row; a list page gives up without calling the model;
  - Close works only as "close dialog" inside a visible dialog with no edited fields; Escape needs a
    visible dialog without edited fields;
  - a refused pick never scrolls the page; an allowed one is scrolled instantly, must stand still for
    two frames, is vetted again, and is clicked with `locator.click(position, timeout=1s)` at a point
    checked with `elementFromPoint`;
  - a dialog is always a real dialog (a nested one too); the editor counts as the editor only when it
    holds the name field and covers half the screen; a list page (a wide table or grid) gives up
    before the model is called; shadow DOM targets are refused.
- `ACL_AI_RESCUE=suggest` logs the answer and leaves the page untouched; `act` performs the one
  action and returns, the caller re-runs its own check. Model: `ACL_AI_RESCUE_MODEL`
  (default `claude-sonnet-5-5`), 20 second limit, no retries. No key or SDK means the rung is skipped.
- At most 2 calls per step and 4 per campaign, counted by an object the caller passes in.
- Telemetry: new step `ai_rescue` (mapped to "hold" in the build progress model).
- Tests: `tests/test_ai_rescue.py` with a fake model; fixture `ai_guided_setup_dialog_2026_10_05.html`
  (live capture fb358fda8aab).

## Placements on Meta's layouts of 2026-10-05/06 in the classic ad set editor — ACL-1629

Since 05.10 the placements step failed on several accounts (B90, B91, 9403A, Doc120), and every
failed campaign ended as do-not-publish. Two new layouts, both in the classic editor:

- **Category expanders as plain buttons** (B90, B91): each category row has a
  `<button aria-label="Expand|Collapse">` without `aria-expanded`. The robot set the checkboxes,
  but its "Meta does not offer this placement" check only knew the old expanders, answered
  "collapsed" for ever, and "Messenger Stories" stayed a missing placement. The check now reads
  both expander kinds. A category Meta folds again after a save is reopened; the settle budget
  counts from the first page answer, not from entry (B91: one slow read used the whole budget).
- **A second cause of the same B90/B91 failures: a category box disabled while Meta saves.**
  After a category ("Search results", "Apps and sites") is clicked off, Meta keeps its box
  disabled and still `aria-checked=true` for a few seconds. The step read it once and failed,
  although the box ended in the wanted state (11 of 29 failed runs; every run that also failed
  on "Ads on Facebook Reels" had it). The finish pass now re-reads such a category and clicks it
  again once it is enabled, within the shared reopen cap and time limit; a box that stays disabled
  and checked still fails and is named (`categories_failed`).
- **Final read-back**: after all clicks the step reads every planned sub-item row and the fully-off
  categories (Search results, Apps and sites) from the page once more and passes only if all match
  the plan; a late revert fails the step (`final_readback.mismatch`). A category the plan wants on is
  judged only by its rows: Meta shows its box as unchecked while only some of its placements are on,
  so the finish pass never clicks it (a click would turn all its placements on).
  The ACL-1336 reason is used only when the opened card has no manual-placement entry and carries
  Meta's notice (B90 shows the notice and still offers manual placements).
- **A row disabled while Meta saves** ("Ads on Facebook Reels", 13 runs on 05.10): before a seen
  placement is called missing, the step reads it again, reopens its category and sets it, for up
  to 6 s.
- **Collapsed Placements card in the standalone editor** (9403A): a summary button
  (`aria-pressed=false`) over a hidden body. It was only opened on the single-screen editor path;
  the step now opens it in any editor, and a card that does not open fails as
  `placements_card_not_opened` with an English reason. This is not a fix for 9403A: the opened
  card has no categories at all, only Meta's notice that excluding placements "will no longer be
  available for your ad sets". It is most likely the same cause as ACL-1336 and stays
  do-not-publish; the blocking reason now says "Meta no longer offers manual placement exclusions
  on this ad set (ACL-1336); placements left as Meta set them." The owner decides the policy in
  ACL-1336.
- **Account placement exclusions**: when the card summary still reads "None" after Confirm, the
  step reopens "Placement controls for this ad account" and reads the switch and the four boxes
  back (`excluded_verified_in_dialog`); a lost save stays a failure. When the card has no
  "Account controls" row or "Edit placement controls" button, the report says Meta no longer
  offers them (`account_controls_not_offered`) and the blocking reason names it. If the page call
  itself fails while the row is looked for, the report says it was a read error
  (`account_controls_row_read_error`), not that Meta does not offer the exclusions.
- Tests: `tests/test_bench_placements_1629.py` on two scrubbed captures; bench catalogue rows
  added.
## The same video on several ads gets media on every ad — ACL-1637

06.10, Doc120 (45b9778e65df) and B97 (5f05cf961d37, 152f7df4ef6a): the first ad got the video,
ads 2-4 got none (`same_file_already_uploaded_this_run` / `library_has_no_copy`) and the campaign
ended do-not-publish.

- Cause: a heavy video is compressed first, and the copy that goes to Meta is named
  `<name>.<key>.mp4`. Meta's media library captions the tile with that name, but the "file already
  uploaded this run" path searched only for the original name, so it never found the tile. The
  "do not upload twice" rule then left the ad empty.
- The library lookup of ads 2+ now also searches by the compressed copy's name (found in the
  compression cache, no ffmpeg needed) and looks twice, with a pause, because a fresh upload
  appears in the grid with a delay.
- If the library genuinely has no copy, the file is uploaded again for that ad: once per ad, one
  attempt, and only when the wizard reached the Media step. A wizard that did not open is not
  followed by an upload through the same wizard.
- The per-run failed-upload memo now keeps the failure reason. A file that failed earlier is
  uploaded again only if it never reached Meta (`file_not_landed`, wizard/navigation reasons). A
  file Meta refused (`media_refused_on_ad`), a crop failure, or any failure where Meta saw the
  file is not uploaded again; the ad ends with a named reason.
- An ad that still ends without media now says why in plain English (`library_has_no_copy`,
  `same_file_already_*`, `file_not_landed`, `wizard_not_opened`), is a blocking problem and the
  campaign stays do-not-publish.
- Not changed here: in run 573ab2cf3646 the ad 2 creative step finished at 14:00:17,
  `create_additional_ad` failed at 14:01:38, and nothing was recorded until `step_budget_exceeded`
  at 14:20:38. That 19-minute hang is outside the creative-upload path; it belongs to the
  step-stuck work (ACL-1614) and is handed to its owner.
- Tests: `tests/test_same_video_on_several_ads_gets_media.py`.

## Single-screen editor: default country removal and ads 2-4 on 06.10 layout — ACL-1630

Facebook_5265, three runs on 06.10 ended do-not-publish: `audience_location` failed with
`default_location_left` (left: United States, Open Dropdown) and `ad2_create` with `no_create_control`.

- Locations: the card has only "United States" in every capture - the target country was never
  in it. Meta's new "Open Dropdown" button label was read as a second location (the name of the
  "Remove" row); button labels are no longer part of a location name.
- A country that Enter (no visible suggestions) did not add to the card is no longer a success:
  the robot reads the card after Enter, and a missing country is a failed attempt
  (`audience_location_attempt`, note `not_in_card`), so the retry ladder retypes, instead of a
  "success" followed by `default_location_left`. When every attempt ends `not_in_card`, the closing
  `audience_location` row says `not_in_card` (not `no_location_suggestions`).
- Why Enter added nothing is not known. The search box in the captures carries
  `aria-activedescendant="SA"`, but the attribute is stale: there is no suggestion list and no
  element with id "SA" in the DOM. As a defensive extra, the robot presses the suggestion the box
  points at, only when that suggestion is the country itself ("<country> (Country)", the bare
  country name, or id = the ISO code); a city or region is never pressed (ACL-1390). Whether this
  press adds the country live is unverified.
- The card check counts a country only from its own location row: in the grouped layout a city
  row under the country's heading (e.g. "Riyadh" under "Saudi Arabia") is not the country.
- Ads 2-4: in the captures the ad list rows have empty button slots (no Action menu). When neither
  Create ad nor the ad set Action menu is in the tree, the robot moves the mouse over the ad set
  row (mouse movement only: no click, no keyboard focus) and reads the tree again, up to 3 times,
  stopping as soon as the buttons appear; telemetry `tree.hover` = {tries, woke}. That the buttons
  are drawn on hover is inferred from the empty button slots, not from a live capture. A tab that
  stops answering during the hover is reported as `tab_frozen`.
- The onboarding modal "A streamlined way to create campaigns" was closed by `own_close` before
  the location step in all runs; it is not the cause.
- Bench fixtures `locations_open_dropdown_card_2026_10_06.html`,
  `editor_tree_no_action_buttons_2026_10_06.html`; live check pending.

## Stop ends a job whose robot is stuck inside a step — ACL-1614

05.10, job 1ad447f9: Stop was pressed while the robot sat inside a page call. Stop closed the
Playwright connection from the web thread; the job thread then spun forever inside Playwright
holding the GIL, the whole dashboard slowed to 10-30 s per request, and the job stayed
"cancelling" with its profile slot until the dashboard was restarted.

- Stop only signals now. The connection and the browser are never closed from another thread;
  the job thread closes its own connection when it unwinds. The Multilogin window stays open and
  the profile is never stopped.
- The flow checks the signal in its waits (the shared pause helpers, `before_step`, the
  liveness probe, the sleeps in the Ads Manager flow, simple create and crop step) and raises
  `JobCancelled`, which unwinds through the normal path: a Stop ends within a few seconds.
- If the job thread has not ended within `ACL_CANCEL_DEADLINE_S` (default 60 s), e.g. blocked in
  one call on a frozen tab, the job becomes "Stopped by the user - the robot was stuck in <step>;
  the Multilogin window was left open", its slot and profile lock are released so the queue
  moves on, and the thread is abandoned. If it wakes later it writes no results, errors,
  telemetry or notices and does not touch the slot again.
- The profile lock is not released on abandon (review of PR #622): the hung thread may still
  hold the browser, and two robots must never drive one browser. A job for the same profile
  waits ("Waiting for the stopped robot on this profile to let go") until the old thread exits;
  jobs on other profiles start because the slot is free.
- After a Stop the robot no longer minimises the window or reads the page in cleanup blocks,
  and the ffmpeg compression wait is cancellable (our own ffmpeg child is terminated, never
  Multilogin).
- Known quiet waits (human takeover, teach wait, compression) send a heartbeat, so they never
  raise `step_stuck`.
- A same-profile job waits for the stopped robot BEFORE it takes a queue slot, so a hung profile
  never blocks other accounts; Stop ends that wait.
- Limit: a thread hung forever inside one CDP call (a frozen tab with no timeout) keeps the
  profile lock until the dashboard is restarted; Close profile answers "busy" meanwhile. The
  ffmpeg heartbeat also hides a wedged ffmpeg from `step_stuck` until its compression timeout.
- The page shows "Stopping..." for a cancelling job (never "waiting"/"opening") and the stuck
  reason on a stopped one.
- New signal `step_stuck`: a running job with no telemetry step for `ACL_STEP_STUCK_S` (default
  300 s) records one `step_stuck` row (last step, idle seconds) and sends one Sentry message,
  once per job. The row does not reset the "No new step for N min" clock on the page.
- Tests: `tests/test_acl1614_cancel_hung_job.py`.

## Account map: a free-text Note per account replaces the Setup column — ACL-1620

Owner request 06.10: the Setup column ("ready / needs setup") is not needed; managers want to
write their own note about an account.

- The Setup column is gone. In its place is **Note**: the start of the note on one line with an
  ellipsis, the full text in the tooltip, a faint "add note" when empty.
- Click (or Enter on the focused cell) opens an editor with a resizable textarea and a Close
  button. Close, Esc and a click outside all save; an empty text deletes the note; a failed save
  keeps the editor open with the text and says "save failed".
- Stored per account label on this machine only: `%LOCALAPPDATA%\ACLccount_notes.json`, written
  atomically under the machine lock. It is never in the repo. Up to 10,000 characters per note.
- `GET /api/account-notes` and `POST /api/account-notes` ({account, text}). The same account shows
  the same note in every country; notes survive a report refresh and a dashboard restart.
- Text is escaped on render and written to the page only as text.
- The `ready` / `to_do` fields stay in the row data; only their display is removed.
## Builder creative replacement after a recent refresh — ACL-1651 / PR665

The owner's 2026-10-13 replacement-photo report exposed a missed-search refresh
consumed by the two-second throttle: the search latch stayed set although no
request ran. Misses now share a pending background refresh that waits out that
gap, then searches the current visible query. The ten-second focus limit and one
refresh per miss streak remain; late results do not reopen a closed picker or
change the selected creative or campaign fields. Both Image and Video searches
use the same refreshed list; switching type merely cleared the field/picker and
therefore caused a new focus/search path, rather than performing a separate scan.
Offline browser regressions cover immediate replacement, typing during the wait,
closed pickers and retained campaign settings. No live advertising action or
installed-package delivery is established by these synthetic checks.

## Campaign Builder creative previews no longer freeze the dashboard — ACL-1615

05.10 py-spy: while the Builder loaded video previews, every other request (job status, slots,
the report) waited 10-30 s. `/creative-file` ran on the event loop and walked the whole creatives
root (`rglob("*")`) for every single preview.

- The lookup runs in its own small thread pool, not on the event loop (and not in the report
  pool, so a preview burst cannot starve the report).
- Creatives index: lowercase basename -> relative paths, built with one tree walk per root and
  rebuilt when a directory mtime changes (checked at most every 5 s, immediately on a miss) or
  when an indexed file has disappeared. A path that no longer exists is never returned (publish
  enrichment uses the same finder).
- Behaviour unchanged: path-suffix disambiguation, 404 not found, 409 for duplicates, the
  ACL-1342 realpath / within-root check (done per lookup, so a symlink swapped later is caught).
- Previews are cached by the browser (`Cache-Control: private, max-age=3600`, ETag,
  Last-Modified, 304 on revalidation). Everything else stays `no-store`.
- Video Range requests: the installed Starlette cannot serve them and answered 200 with the whole
  file; `/creative-file` now answers 206/416 for a single range.
- `/api/creatives` and the creative brief already run off the loop; no other route walks the
  disk per creative.
- Tests: `tests/test_acl_1615_creative_index.py`.

## A collapsed Audience card is opened by clicking the card in every editor layout — ACL-1611

05.10, Facebook_9403A (KW_TRL_All_Video_Mix_35_05.10): the ad set's Audience section showed as a
read-only summary card (Locations / Age / Gender / Languages, "Advantage+ on", no Edit button).
The robot looked for the "Further limit the reach of your ads" row inside it, found it 0x0 in the
hidden body five times and stopped. The card was only opened when the single-screen editor was
recognised by its URL; this window (`adsets/edit/standalone`) was not.

- The card is opened in every layout: no summary card means nothing is clicked, an open card is
  left alone.
- The click goes to the card's own title, never to a link or a button inside it ("About
  audiences" is never pressed).
- After the click the robot checks that the card body is shown and holds controls; a card that
  "opened" with an empty body is reported as such instead of passing.
- The step is generic (`simple_create.open_card(title)`), so other collapsed section cards use it
  unchanged; Audience is the first one wired in the non-single-screen layout.
- Telemetry: the existing `simple_card` step now carries `target` and `controls` in its diag
  (`how` was already there). No new step.
- Bench: `audience_card_collapsed_drawer_2026_10_05.html` (real captures of 6ebd77ccaf6a and
  e89bda52e7a5), `tests/test_bench_audience_card_collapsed_drawer.py`.

## A hand-opened window is reopened even when Multilogin is slow to release the profile — ACL-1606

Regression from ACL-1562 (05.10, FacebookElf403): after the robot closed the window through
the Multilogin API, Multilogin still held the profile for a moment, the start answered
"locked", and the robot read that as "opened by hand" again and gave up with the window closed.

- After its own graceful stop the robot marks the profile as its own, so a lock is no longer
  read as a hand-opened window.
- The start is retried for up to ~30 s (1, 1, 2, 2, 3, 3, 4, 4, 5, 5 s) while Multilogin still
  says "locked" / "already running". Any other start error fails at once, without retries.
- Still graceful only: no kill, no other profile touched, no plain browser.
- If the profile is still held after the retries: "Multilogin did not release the profile after
  closing its window — open it again in Multilogin".
- Telemetry: the existing `profile_hand_window` step now carries `start_retries` and
  `start_waited_s` in its diag (no new step).

## At most 2 profiles, a real memory reserve, no duplicate jobs — ACL-1603

Stage 0 of the stable-build plan. On 05.10 "Publish all" for ~20 accounts let 3 profiles
run with 2.4 GB free of 32 GB, Meta tabs froze, and a second "Publish all" queued 10
duplicate jobs.

- Hard cap of **2 profiles at once**, whatever the memory estimate says. Set per machine
  with `ACL_MAX_PROFILES` in the machine `.env` (default 2). The old
  `ACL_MAX_PARALLEL_PROFILES` / `ACL_MAX_PARALLEL_CEILING` are read as fallback names for
  the same cap; a manual number no longer skips the memory check.
- A profile starts only when free memory >= the per-profile use + a **3 GB reserve**
  (`ACL_MEMORY_RESERVE_GB`). Per-profile use is the heaviest recent measurement (not the
  average), floor 3.5 GB (`ACL_PROFILE_MEMORY_FLOOR_GB`), 3.5 GB estimate until a
  profile has warmed up. The check is repeated while a profile warms up (it is counted
  in full). If free memory drops below the reserve during a run, no new profile starts
  (`below_reserve`) until it recovers. Reads (ACL-1580) still share a Publish's slot on
  the same profile and never wait behind the cap for it.
- A job for an account that already has a pending/queued/running/cancelling job is
  refused with "{account} is already in the queue" (HTTP 409, `duplicate: true`). "Publish
  all" skips such accounts and lists them: "Skipped as duplicate (already in the queue)".
- The dashboard shows per account: running, waiting for memory, waiting for a slot, or
  skipped as a duplicate (`/publish-jobs/slots` now also returns `accounts` with a
  `state`). The slot decision rows in telemetry (`job_phase` notes `slot_decision` /
  `slot_queue`) carry `cap`, `reserve_mb`, free memory, measured use and the reason.
- Review round 2: a window left open after a failed run keeps holding its slot until the
  profile is closed (Close profile, a graceful stop, or by hand in Multilogin); the queue
  then says "waiting: N review windows are still open — close them to continue". The first
  profile now also needs profile + reserve free (2810 MB or 400 MB free: it waits, "waiting
  for memory"). The refusal message uses the trimmed account name.
- Review round 3: the waiting line names the kept accounts ("waiting: review windows still
  open for KLD_BFL_B94, Doc21 — close them to continue") with a "Release" link per account
  (`POST /publish-jobs/kept/release`) that stops counting that window without closing it;
  the memory wait says "Waiting for memory: 5.4 GB free, needs 6.5 GB (profile ~3.5 GB + 3 GB
  reserve)". Tests get a fake host memory and a fresh slot queue (`tests/conftest.py`), so no
  test waits on the CI runner's real free memory.
- Tests: `tests/test_acl1603_stable_slots.py`; the ACL-1321/1424 tests now pin the old
  numbers explicitly.

## An account connected here is never hidden by the stats CM — ACL-1588

Owner's decision (05.10): any manager may connect any account for themselves.

- `/api/accounts-overview` no longer skips an account that is in this machine's account
  map because the stats workbook names another CM (FacebookDoc30 / "Alex Alpha" under
  buyer "Blake Bravo"). The row carries `owner_hint` ("owner in stats: Alex Alpha"),
  shown under the account name in Accounts. Home and the Builder already take their
  accounts from the map and the country links, so they keep showing it.
- Suggestions for connecting now list every account (stats aliases of all managers and
  sheet accounts of other managers that are not connected here). The selected buyer
  still filters the stats numbers (spend, leads, goals) and nothing else.
- Connect with the optional Country left empty saves the row and sends no
  `/account-links` request (no 400 "A country or asset name is required").
- Connect on a found profile waits for `/mlx-profile-open` at most 75 s (the ad-account
  probe 60 s). On a timeout it says "The profile opened but did not answer — check its
  window in Multilogin (login, checkpoint), then press Connect again." and still saves
  the row with the profile_id, folder_id and instance. The manual form pre-selects the
  last found profile.
- `/mlx-profile-open` runs at most one open per profile_id (a second call answers at once
  with "already being opened") and answers after 70 s with the same message instead of
  hanging; the open itself is never cancelled, killed or restarted. The Connect button of
  that profile stays disabled until the original request settles.
- Tests: `tests/test_acl_1588_any_account.py`, `tests/acl_1588_connect_harness.cjs`.

## Creatives show the concrete variant — ACL-1593

The Creatives breakdown no longer stops at the group number. The variant is the leading
number of the file name: `1_es_2403_post.mp4` is creative 2403, variant 1.

- The robot names ads `"<creative> <variant> - <text>"` (`2403 1 - Pro Bancolombia`,
  `AdDraft.ad_name`). A file name without a leading number gives the name as before.
- `split_ad_title_variant` returns creative, variant and text; `split_ad_title` keeps its
  (creative, text) contract, so every group caller is unchanged. `enrich_structure` adds a
  `VariantId` column.
- Creative breakdown: the group row keeps its totals and expands on click into `1962 · 1`,
  `1962 · 2`, ..., `1962 · no variant` rows with the same metrics; variants add up to the
  group.
- Backfill for ads built before this change: `src/creative_variant.py` reads the robot's
  own `ad_creative_pair` records (campaign + creative number -> variant of the Square
  file). Only an unambiguous pair counts - if one campaign used two variants of the same
  creative, the ad names are not in the journal and the rows stay "no variant". A variant
  typed in the ad title always wins. Only this machine's journal is read.
- Backfill is skipped for a campaign name that appears under more than one account or country in the
  stats (the robot record has no account, so it could belong to either). The journal is pre-filtered
  on `ad_creative_pair` and its map cached by (path, mtime, size); the fill is vectorised. Variants
  are numeric-normalised ("01" = "1").
- No new telemetry step.

## Reads open a closed profile themselves and close what they opened — ACL-1580

"Read spend", "Read all" and the country read no longer refuse a closed Multilogin
profile with "the profile is not open". Owner's decision (05.10): reads open what they
need themselves.

- A closed profile is started through the same safe path as "open profile":
  `multilogin_attach.open(allow_restart=False, allow_kill=False)` — start only, an open
  window is never restarted, no plain browser. A profile that is already open with
  automation is attached to and left open. A hand-opened window is reopened as in
  ACL-1562 and stays open.
- The start takes a place in the same memory-aware profile queue as Publish
  (ACL-1321/1424, `publish_jobs._slots`). While it waits, the account row says
  "Waiting for a free profile slot"; while it starts, "Opening the {account} profile with
  automation". A read whose profile already holds a Publish place shares it
  (`ProfileSlots.acquire(share_profile=True)`) instead of queueing behind a Publish that
  waits for the read's profile lock.
- After the read, a profile the read itself started is closed with the graceful MLX stop
  of that one profile (`stop_profile_on_request`, `allow_kill=False`) and its place is
  released — also when the read failed. A successful "Read spend" waits
  `CLOSE_GRACE_S` (30 s) first, so the country read that follows it (ACL-1282) takes
  the profile over and closes it at its own end instead of opening it a second time.
- A logged-out profile ends the read with "The {account} profile is logged out of
  Facebook — log in inside Multilogin, then Read again" (`error_code`
  `profile_logged_out`), shown as plain text on the row, no retry and no "open profile"
  button.
- Telemetry: `spend_profile_started` and `spend_profile_closed_after_read`, with
  durations. `spend_profile_` steps are in the `cb-build-model` hold rule, and
  `tests/test_build_progress_model.py` now also scans `src/analysis_agent`.
- Review of PR #583:
  - A profile the read started on a slot shared with a Publish of the same profile
    belongs to that Publish: the read never closes it, neither at once nor by timer.
  - Before any close (at once or after the grace), the read checks the queue. If
    another job holds or waits for the profile's slot, or got one since the read
    started it (`ProfileSlots.grants`), the read only releases its own slot and leaves
    the window to that job (`skipped: another_job`).
  - After the slot is granted, the read checks again whether the profile is already
    open. `/mlx-profile-open` does not take the profile lock, so the profile may have
    been opened during the wait. If it is open, the read attaches and does not treat
    the profile as its own.
- Tests: `tests/test_reads_open_a_closed_profile.py` (fakes only, no live Multilogin).

## Platform-neutral tests run on Linux; only marked tests stay on Windows — ACL-1582

Every test ran on Windows runners (6 jobs per run), whose minutes bill at 2x Linux,
although most tests are pure logic, fixtures and Chromium bench pages.

- `windows_only` pytest marker, module-level with a required reason, registered in
  `tests/conftest.py`. 14 of 363 test files carry it (msvcrt locks, 8.3 short paths,
  `install_acl.bat`/cmd, the PowerShell bootstrap and launcher contract, the Windows
  runtime layout, Windows session/screen APIs, `taskkill`, drive-letter paths, backslash
  path traversal of the status screenshot, cross-process lock races); the other 349 run
  on Linux. `python scripts/acl_test_platform.py report` lists the reasons.
- Guard `tests/test_acl_test_platform.py` (AST, also in the fast scope job): an unmarked
  file may not
  - import a Windows module (`msvcrt`, `winreg`, `_winapi`, `winsound`, `win32*`,
    `pywintypes`, `wmi`), also via `pytest.importorskip`, `importlib.import_module`
    or `__import__`;
  - branch on the platform (`os.name`, `sys.platform`, `platform.system()`; `==`, `in`,
    `startswith`; `from sys import platform`, `import os as _o`; a string `skipif`), or
    use an imported `IS_WINDOWS`/`is_windows` helper in a condition or `skipif`;
  - use `windll`, `ProactorEventLoop`, `os.startfile`, `CREATE_NO_WINDOW`, `getattr(ctypes, "windll")`;
  - call `powershell`/`pwsh`, a Windows command as a list or as a `shell=True` string,
    or reference `.ps1`, `LOCALAPPDATA`, `APPDATA`, `USERPROFILE`, `PROGRAMDATA`;
  - hold a Windows path literal (drive letter with a backslash, a UNC share, `%X%` plus a backslash)
    or a bare one-backslash string constant, anywhere; a multi-segment `a\b` string only in an `assert`.
  Round 2 added: a relative backslash path (`..\escape`) anywhere, `platform.system().lower()`,
  Windows env names in any case inside `os.environ`/`os.getenv`. `absolute-forward-slashes` moved to the
  Windows screenshot file (84 + 24 = 108 cases) and `test_config_locations` checks the checkout with `Path.is_relative_to`.
  Data-only lines take `# linux-ok: <why>`.
- Review fixes: the first Linux run failed 18 backslash-traversal cases in
  `test_status_screenshot.py`; they moved to `test_status_screenshot_backslash_windows.py`
  (108 cases before, 90 + 18 after). The two cross-process lock tests
  (`test_processes_preserve_each_update`, `test_multiple_processes_do_not_lose_writes`)
  moved to `test_cross_process_locks_windows.py` (msvcrt locking + os.replace sharing
  violations, ACL-1419). The shard cost model weighs a Chromium-launching file above one
  that starts another process, so Linux shards get an even share of browser files.
- `scripts/acl_test_shard.py --platform linux|windows`; an empty shard now fails.
- `ci.yml`: `linux tests (3.11|3.13, 1..3)` on ubuntu-latest (Chromium with
  `--with-deps`; the Python list comes from the scope job per ACL-1581, so most PRs
  run 3.13 only) and `windows tests (3.13)` on windows-latest (marked files, the smoke
  set, secret scan and `acl_smoke.py`). `ACL verification` requires both.
- `scripts/acl_ci_reuse.py` `REQUIRED_JOBS` and the release gate `verify_promotion`
  need every Linux shard, the Windows job and `ACL verification`. Runs of the old
  layout (`test (py, shard)`) are refused, with a clear message on the tag path.
- Not proven locally: this laptop has neither WSL nor Docker, so the Linux selection
  first runs in CI. A file that fails there only because of Windows paths or CRLF gets
  the marker (the screenshot and lock cases above were exactly that).

## CI: one Python on PRs, superseded PR runs cancelled, installer job stops at 20 min — ACL-1581

The Actions budget ran out for the fourth time on 2026-10-05 (about 4300 Windows minutes
in one day). This is the cheapest slice of ACL-1541.

- `scripts/acl_ci_scope.py` now also decides the Python versions of the `ci.yml` test
  matrix and writes them as the `python` output (a JSON list). A `pull_request` run tests
  Python 3.13 only (3 jobs instead of 6). A PR that touches dependency or bootstrap inputs
  tests 3.11 and 3.13: `requirements*.txt`/`.in`, `constraints*.txt`, `.python-version`, `pyproject.toml`, `setup.py`/`setup.cfg`,
  `pytest.ini`, both `conftest.py`, root `*.bat` installers/launchers,
  `tests/bootstrap_windows_harness.ps1`, `packaging/**`, `.github/workflows/**`,
  `scripts/acl_test_shard.py` and the CI scope/reuse scripts. Push runs
  (stage/main/master), manual runs, an empty diff and any classification error test both.
- `ci.yml` reads the list with `fromJSON(needs.scope.outputs.python || '["3.11", "3.13"]')`;
  job names stay `test (<py>, <shard>)` and `ACL verification` still aggregates
  `needs.test.result`. `REQUIRED_JOBS` is unchanged and now built from
  `acl_ci_reuse.FULL_PYTHON_VERSIONS`, so a one-Python run is never a reuse proof or a
  release proof (`verify_promotion` is unchanged).
- Concurrency in `ci.yml` and `windows-installer.yml`: the group is `pr-<number>` for a
  PR and `<ref>-<run_id>` for anything else, and `cancel-in-progress` is true only for
  `pull_request`. Before, two quick squash merges to stage shared the group
  `refs/heads/stage` and the second cancelled the first task's stage verification.
  `tracker-link.yml` runs only on PRs and already cancelled correctly; unchanged.
- `windows-installer.yml` build/install job: `timeout-minutes` 30 -> 20. Step limits:
  install 3 (new), previous package 12 -> 7, onedir 8 -> 3, bundle test 5 -> 2, installer
  build 10 -> 5, install test 8 -> 3, update cycle 8 -> 7. The numbers come from the last
  91 green runs (2026-10-03..05): job p95 774 s, max 810 s, sum of step p95 884 s. Each step
  limit is at least 1.5x its p95 and 1.25x its max, the job limit at least 1.3x the sum of step p95 and 1.5x
  the job p95, so a hang fails on its own step. The update step
  (420 s) must hold the earlier work (max 137 s), stop-server (30 s), the helper wait and
  the cleanup (30 s), so `test_update_cycle.py` now waits `HELPER_WAIT_SECONDS = 150`
  (was 360 s) and its `finally` cleanup can run; a test reads every `.wait(...)` timeout
  from the script with `ast`.
- Tests: `tests/test_acl_ci_scope.py` (version decision), `tests/test_acl_ci_reuse.py`
  and `tests/test_publish_release.py` (a one-Python run is never a proof; the tag path is
  unchanged), new `tests/test_acl_ci_workflows.py` (concurrency evaluated from the YAML,
  matrix wiring, installer limits). The scope job also runs the new file.
- Not verified on GitHub: the Actions budget was exhausted. After it is restored, a real
  PR should show 3 test jobs and its stage push 6.

## Screen-values probe: reads only by default, every capture is opt-in — ACL-1532

`scripts/probe_screen_values.py` measures whether our captures change a running
Multilogin profile's screen values. Without flags it now only reads (`page.evaluate`,
`Browser.getWindowForTarget`) and takes no capture, so a default run changes nothing.
After review:

- (a) `page.screenshot` and (b) `screenshots.capture` run only with
  `--allow-viewport-reset`. The live run on 9943 (03.10) showed they reset the
  profile's viewport (1919x1079 to 3837x2157 device px).
- (c) CDP `Page.captureScreenshot` with clip and (d) without clip run only with
  `--allow-cdp-capture`. The ACL-1529 review found in headless Chromium that (c) from
  a new session resets another session's device-metrics override; (d) is unmeasured.
  Both are skipped when the window is minimised. The docstring and `--help` say all this.
- (c) and (d) run on their own async connection. Connecting, opening the session, the
  target lookup and the capture each have a 20 s ceiling; a hang aborts the capture and
  detaches the CDP session.
- `--out` warns that the PNGs carry account data. A folder inside the repository is
  refused unless it is under `output/`. The folder is created only after the account
  lookup succeeds. The docstring example uses `output/acl1532_probe`.
- Open tabs are printed as hosts only (Meta paths can carry ids and names). No open tabs
  stops cleanly instead of raising IndexError.
- `tests/test_probe_screen_values.py`: offline, with a fake page and context. It covers
  the default run taking no capture, each flag enabling only its captures, `main`
  passing the flags to `probe`, a timeout that fails if `asyncio.wait_for` is removed,
  and `--out` handling.

## Foreign Meta windows: detect, close safely, name the blocker — ACL-1573 (slice A), ACL-1572

During runs Meta shows windows the robot did not open. Each step knew a few of them on its
own, and an unknown window silently failed the step. ACL-1572 (Doc21, 01.10 308c4f7c8a5a and
04.10 254ee3b3e0c7 / 87d43d6202af / 18d15b75d1eb): `conversion_website_pick` saw
`menu_closed` x8 with `reopened: 0`. The failure screenshots show the "Ad set name -
Template" naming dialog (Add component / Choose existing template / Cancel / Save) over
Conversion location, opened after the one-time `_cancel_naming_template_dialog` check. The
Notifications panel named in ACL-1572 is Meta's pre-rendered, hidden flyout
(`toggleTargetClosed`): it is in all 284 local captures, successful steps included.

- New `src/fb_ads_rpa/foreign_windows.py`: one registry (`KNOWN`) of Meta windows and their
  closers - Notifications panel (Escape, then its own toggle), "Turn off ad blocker",
  onboarding tour, naming template dialog, draft review, surveys - plus the
  network toast. The existing handlers (`_close_ad_blocker_modal`, `_close_onboarding_tour`,
  `_cancel_naming_template_dialog`, `dismiss_publish_draft_dialog`) are called from the
  registry unchanged. Windows a step opens
  (media wizard, objective window, loading) are `owned` and never touched. The media wizard
  and its Replace picker are recognised by structure, not by the title of their current
  screen: the step row (Media / Trim / Crop / Text / Creative generation / Enhancements /
  Translation, `aria-current="step"`) or the ad's `ad_image_video_selector_section` /
  `creative-tool-asset` surface. That structural check runs first, then the registry kinds,
  then the text-only owned kinds (`objective`, `loading`), which match only the window's own
  heading. A "Loading..." line inside the naming or Notifications dialog no longer makes it
  owned. An owned window is never closed by the fallback. The "Creative setup → Site links"
  screen is part of the wizard, so it is no longer a registry entry; the ad-text step still
  cancels it with `_cancel_site_links_modal`. A replay over the captures under C:\acl-live-* gives
  419 wizard and picker windows, all owned, none unknown. Hidden windows
  (`toggleTargetClosed`, `display:none`, `hidden`, zero size) are not windows.
- Before every `_click` / `_fill` of the recorded flow, before the Conversion location menu is
  opened and between the eight Website pick strategies, registry windows are closed. A
  `foreign_window` telemetry row gives kind / title / role / surface (no ids, URLs or the
  campaign name).
- After a failed step (at most once per step per campaign): unknown windows are captured
  (`page_capture`, step `foreign_window`, own quota 3), sent to Sentry with their title
  (`foreign_window: unknown-window`, grouped per title), and closed only with their own
  Close / Not now / Dismiss / Cancel / x or Escape (focused into the window). The step is
  then retried once. Publish, Confirm, Accept, Submit, Create, Continue, Save, Discard,
  anything in a footer / publish surface or outside the window is never pressed. If the
  window stays, the flow's failure becomes `<step>:Unknown Meta window blocked the step:
  <title> (unknown_window)`. The step name before ":" is unchanged, so retry and failure
  policy verdicts are the same as before.
- `conversion_website_pick` diag: `windows_closed` and `reopen_failed`. When the menu does not
  reopen, the guard's fallback runs once and the menu is opened again.
- `_clear_blocking_overlays` also closes the Notifications panel, surveys and the real
  network toast (its "x" has no `aria-label`, which `_close_banners` never recognised).
- Dashboard: `failure_policy` explains `(unknown_window)` failures. The title becomes "Unknown
  Meta window blocked the step: <title>", with an impact and an action line. The build
  progress model holds on `foreign_window`.
- Sentry triage map: `foreign_window` and reason `unknown-window` -> ACL-1573.
- Bench: `foreign_windows_doc21_2026_10_04.html` and `network_toast_2026_10_01.html`;
  `tests/test_foreign_windows_are_closed_or_named.py`.
- Next: slice B (refresh and restore the editor to the same object) and slice C (per-campaign
  checkpoints and resume) attach to `after_failure` returning False.

## CI reuses a full green run of the same tree on promotion — ACL-1565

Every task ran the full Windows suite (6 shards) and the installer build three times
on the same content: on the PR, on the stage push and PR stage→main, and on the main
push. The stage→main promotion alone took about an hour of a task's delivery time.

- `scripts/acl_ci_reuse.py`: the scope job of `ci.yml` and the classify job of
  `windows-installer.yml` look for an earlier run of the same workflow whose commit has
  the same git tree as `HEAD^{tree}`. Candidate commits come from `git log --all`; each
  tree is computed by git, never taken from the API payload. Only a `push` or
  `workflow_dispatch` run of this repository counts (a `pull_request` run tested a
  temporary merge commit whose tree cannot be proven later). It must be `completed` /
  `success`, and every required job of its latest attempt must have run and succeeded:
  `test (3.11|3.13, 1..3)` + `ACL verification`, or `Verify build inputs` +
  `Build, install, repair, and uninstall` + `Installer verification`. A run that itself
  reused (tests skipped), or was partial, cancelled or failed, never counts.
- Then the scope job outputs `windows=false` and `reused_from=<run url>`, the Windows jobs
  are skipped, the required checks `ACL verification` / `Installer verification` still
  conclude success, and the run summary says "Reused full results of run <url> (same
  tree <sha>)".
- Always in full: `workflow_dispatch`, release tags, a missing token, any API or git
  error, no matching run. In practice the PR and the stage push (a squash makes a new
  tree) run in full; the stage→main PR and the main push reuse the stage push run.
- Only the scope/classify job gets `actions: read` (the job's own `GITHUB_TOKEN`, no new
  secrets); the Windows jobs that run PR code keep `contents: read`. The reused run URL
  must be exactly `https://github.com/<repo>/actions/runs/<id>` of that run before it is
  written to `GITHUB_OUTPUT` or the summary.
- Release gate: `verify_promotion` in `scripts/acl_publish_release.py` now checks the
  jobs of the main run named in the tag. If its test matrix did not run, it accepts the
  release only with a provable full run of the release tree (same rules as above),
  otherwise it refuses (an API error while proving counts as no proof). It prints which
  run really tested the tree, so the release log links it. Tracker `check-merge` reads only the aggregate required checks
  and `verify-stage` reads no checks, so the pinned Tracker needed no change.
## A hand-opened profile window is reopened at once, with no conditions — ACL-1562

On 2026-10-04 the "open profile" button for Facebook_9943 answered "The profile is open
by hand — close its window in Multilogin" right after the owner had restored the window:
the ACL-1388/1427 conditions (window at least 15 minutes old, not in the foreground, a
minute with no input, wait up to 2 minutes for that silence) did not pass. Owner's
decision: drop them.

- `hand_window.assess` has no conditions any more: it says "reopen" unless the machine
  switch `FB_RPA_REOPEN_HAND_WINDOW=0` is set (old always-stop behaviour, kept for tests
  and as an emergency opt-out). Removed: `MIN_AGE_S`, `MIN_IDLE_S`, `IDLE_WAIT_S`,
  `wait_until_safe`, `watch_cancel`, the Win32/psutil reads, and the env variables
  `FB_RPA_HAND_WINDOW_MIN_AGE_S`, `FB_RPA_HAND_WINDOW_MIN_IDLE_S`,
  `FB_RPA_HAND_WINDOW_IDLE_WAIT_S`.
- `browser.MultiloginAttachOnlyProvider._reopen_hand_opened` closes the window at once
  on Publish, Read spend, Read all (spend and countries) and the row's "open profile"
  button. Unchanged and mandatory: closing is only the graceful MLX API stop of that one
  profile (`allow_kill=False`); no process is killed, no other profile is touched, no
  plain browser is opened. The login check after the reopen is as before
  (`profile_logged_out`, no retries).
- Visible: before the stop, the job panel and the account-map row say "The <account>
  window was opened by hand — reopening it with automation"
  (`browser.HAND_WINDOW_NOTICE`, `account_spend.hand_note`; the status poll still uses
  the `waiting` key). The "Waiting for the computer to be idle…" texts are gone. The
  Publish hint no longer asks to close a hand-opened window first.
- Telemetry `profile_hand_window` (same step name): `note` `reopened`, `disabled`,
  `mlx_stop_failed`, `still_running` or `restart_failed`; `diag.stop_s` = how long the
  graceful stop took (API call plus waiting for the window's processes to exit).
  `age_s`, `idle_s`, `waited_s`, `wait_outcome` are no longer written.
- If the graceful stop fails or the window outlives it, the action stops with
  `profile_open_by_hand` and the reason in its detail ("Multilogin did not close the
  hand-opened window: …"); nothing is killed. Reads and "open profile" answer
  "Multilogin did not close the hand-opened profile window — close it in Multilogin,
  then Read again" (`code: "open_by_hand"`, still not 409). With reopening switched off on
  the machine they say so instead ("…reopening it with automation is switched off on this
  computer…", `account_spend.HAND_OFF_MESSAGE`); the Publish failure texts name both causes.
- Stop pressed while the profile is being (re)opened no longer lets the first campaign
  start: `publish_draft` checks the job's Stop right after attaching and returns "Stopped
  by the user before the campaign started" (window left open).
- `/mlx-profile-open` (connecting a new profile from search) still leaves a hand-opened
  window alone: it is not an action on a connected account.

## Media step: wait for Meta's media picker to load, name the stall — ACL-1559

Live 2026-10-04 (Facebook_1443, run 2f140fa687fa): Meta's media wizard opened on its
Media step while the media picker still showed only "Loading..." placeholders. The
robot clicked the already-current Media step twice, probed the disabled Next four
times and gave up after ~20 s with the generic `upload_button_missing`.

- `meta_dom.upload_ad_creative`: when the current wizard step is already Media, the
  robot no longer clicks the step and does not press Next. It polls a read-only picker
  check (`_WIZARD_MEDIA_PICKER_JS`, inside the wizard dialog: placeholder count, Upload
  by text or data-surface, "Search media", grid tiles) every 0.25 s for up to
  `MEDIA_PICKER_LOAD_S` = 45 s (capped by the creative step budget). Once Upload is
  there, the existing library search / tile / Upload flow runs unchanged.
- Still loading at the timeout: new reason `media_picker_loading` (diag: `picker`,
  `skeletons`, `waited_s`). It is a navigation reason (`_NAVIGATION_WHYS`): the file is
  not marked as failed for the run. The existing single fresh reopen of the wizard is
  kept. The ad's step reads
  `adN_creative_upload:media_picker_loading - <ad>: <sentence>`, BLOCKING, with its own
  readable problem ("Ad media - Meta's media picker kept loading") and why-text.
- Telemetry: an `ad_creative_upload` row `media_picker:ready|loading|empty` with the
  picker state, `waited_s`, `skeletons_at_start` and `since_open_s`; a `media_picker`
  phase; the picker in the upload trail. No new step names.
- Regression kept: with Creative setup or Text as the current step, Media is still
  clicked (ACL-1348).
- Sentry triage map: `ad_creative_upload` / `media-picker-loading` → ACL-1559.
- Bench: `wizard_media_picker_2026_10_04.html` (fragments `loading` from 2f140fa687fa,
  `loaded` from 232d398471bd), `tests/test_bench_wizard_media_picker_1004.py`.
- Not changed: ACL-1551's busy check still reads the loaded Media step right after a
  pick (Next and Cancel disabled) as busy. The 1551 bench pins that on purpose
  (`media_busy`: "the walk waits while the wizard is busy"), and the walk does not run
  on Media before the pick.

## Run summary carries the run's telemetry as a scrubbed Sentry attachment — ACL-1554

To read a manager's run we had to ask them for `output\rpa_telemetry.jsonl` by hand.
The "Run summary" event (ACL-1447) now carries that run's own step log.

- `run_summary._deliver` (the background send thread, never the run itself) reads the
  journal and attaches `run_telemetry_<run_id>.jsonl` with only the rows of that
  `run_id`. Lines without the run id are not parsed; an unparsable line is skipped.
- Each row goes through `run_telemetry.scrub_diag` and then the summary's own scrub
  (`_EXTRA_SCRUB`: Ads Manager URLs, emails, `act_` ids) on every string at any depth.
  New in `_EXTRA_SCRUB`: the user name in a path (`C:\Users\<name>`, UNC
  `\\srv\Users\<name>`, `/Users/<name>`, `/home/<name>`) becomes `<user>`, up to the next
  path separator, so a name with a space ("Ivan Petrov") goes too; the summary text is
  scrubbed of it as well. In the attachment only, dict keys are scrubbed too (account
  ids, `act_` ids, emails as keys); colliding keys get a `#2` suffix. `run_id` stays as
  is; `job` loses its dashes, like in `acl_sentry.report_step_failure`.
- With no Sentry DSN the journal is not read at all.
- Cap `run_summary.TELEMETRY_MAX_BYTES` = 256 KB. Over it the oldest rows are dropped
  and a final row `{"step": "telemetry_truncated", "dropped_rows": N, ...}` says how many.
  `acl_sentry._attach_telemetry` checks the cap again (before_send does not see
  attachments) and accepts only a `.jsonl` file: screenshots are never attached.
- Context `run_summary.telemetry_attachment`: `ok`, `truncated`, `missing` (no run id,
  no journal, no rows of this run) or `error` (journal unreadable, a row did not scrub,
  or `add_attachment` failed). On `missing`/`error` the summary is sent without the
  attachment.
- Sentry attachment quota for `adopy-7t` was not readable: the stored
  `SENTRY_AUTH_TOKEN` gets 403 on `stats_v2` and on the organization endpoint. Sentry
  rate-limits attachments as their own category and drops only the attachment item
  over quota, so the event itself still arrives.
- Tests: `tests/test_run_summary_telemetry_attachment.py` (real `sentry_sdk`, in-memory
  transport, synthetic rows with a fake account id, Ads Manager URL, email, token and
  user path).
- Live check left: a run on the owner's machine shows the attachment on its Run summary.

## Story not in the library: the media wizard is left with its own control, the other ads are still built — ACL-1551

Live run on Facebook_1443 on 2026-10-04 (232d398471bd, build c1f0e507): ad 1 of
CO_bnc_All_Video_GMBL|TradingYB_35_04.10 was a video post/story pair whose story file is
not in Meta's library. The media wizard stayed open on Crop, the ad set's Action menu did
not open under it, and ads 2-3 were never created (`ad2_create action_menu_not_opened`,
`ad3_create not_tried`).

- Root cause, from the captures: (1) after Next Meta keeps the wizard "busy" - Next and
  Cancel `aria-disabled` (00_wizard_media, 04_ad_creative_upload). The walk counted that
  as four misses (~4 s) and gave up, so it left the wizard on Media; (2) on Crop the
  picker's own footer Save (ACL-1533) did bring Crop back, but Next did not move the
  wizard on: busy, then the same Crop with Next enabled again (02_wizard_crop). Each
  later walk (reuse, retry, force-close) pressed Next again and the second one hung for
  over a minute; (3) the fallback close looked for the corner icon next to "Creative
  setup", which this step row (Media · Trim · Crop · …) does not have, so nothing was
  pressed and the dialog stayed. On 03.10 the same pair passed because Next on Crop
  advanced within about 2.5 s. The 04.10 Crop layout has no Save of its own (footer
  Cancel / Next); the only Save is in the in-wizard Replace picker.
- The walk now waits while the wizard is busy (at most 30 s per walk, it is not counted
  as a miss) and looks for its forward button only inside the wizard's own `role=dialog`.
  Before, the editor footer's Done/Save/Next were candidates too.
- Crop: Next is pressed once per ad. Busy, then the same Crop (or still busy after 25 s)
  means Next did not advance. The robot then never presses Next again. It leaves the
  wizard with its own control: a Save/Done in the wizard footer if Meta shows one (the
  wizard is complete, the story warning stays), otherwise the wizard's own Close in its
  header. Close means the ad is blocking with `crop_wizard_stuck` and the line
  `ad_creative_upload:crop_wizard_stuck - <ad>: Meta's media wizard stayed on its Crop
  step ...`. There is no second upload attempt. Publish, Next and anything outside the
  wizard are never pressed.
- The force-close (`_close_creative_setup_modal`) presses the wizard's own Close before
  the old corner-icon fallback.
- `simple_create.create_next_ad` closes a leftover media wizard with its own Close before
  the ad set's Action menu (`wizard_cleared` in `simple_create_more_ads`). If Close does
  not close it, the reason is `creative_wizard_left_open` ("Meta's media wizard of the
  previous ad stayed open ...").
- Telemetry `ad_creative_wizard`: `closed_by` (the control that closed the wizard),
  `dialog_left`, `exit` (`why`, `tried`, `next_presses`), `busy_s`; note
  `<origin>:closed_by_close` when Close closed it. No new step names.
- `failure_policy.PER_AD_DETAIL`: readable problems "Ad media - Meta's media wizard stuck
  on Crop" and "Ad not created - media wizard left open" (both blocking).
- Bench: `wizard_crop_story_missing_2026_10_04.html` (crop_step, crop_busy,
  in_wizard_picker, media_busy), `tests/test_bench_wizard_exit_1004.py`,
  `tests/test_more_ads_after_a_stuck_wizard.py`.
- Review round 2: a Save/Done already pressed as Crop's forward button is filtered out in
  the page before any click (`_WIZARD_EXIT_JS` takes `{want, skip}`), so it is never
  pressed twice before Close. The `crop_refused` branch in `upload_ad_creative` is removed:
  the retry wrapper already names the Crop reason (`media_refused_on_ad`), and
  `_creative_why` keeps the first reason named.
- The Issue's acceptance criterion "closed by its own Save" assumes Crop has its own Save;
  the 04.10 Crop does not (footer Cancel / Next). The live success path is the picker's
  footer Save, then one Next that closes the wizard.
- Live check left: a 1443 campaign with a pair whose story is not in the library builds
  all its ads.

## Advantage+ audience before the age: verified by controls mode, the Campaign toggle never touched — ACL-1544

Live runs on Facebook_1443 on 2026-10-03 (04509d5eed75, 0e86c42023da): every campaign logged
`advantage_plus_off` ok false `still_on` (`flipped_switch: true`, badge "on" before and after).

- Finding: before the age step the Audience card badge reads "Advantage+ on" by design. Meta
  clears it only when the audience gets a hard condition (age without "Use as a suggestion"),
  which the final step `advantage_plus_audience` checks after the age. The pre-age step never
  passed in any live build (about 257 unique rows, all `still_on`; the acl-live-* telemetry
  files are cumulative copies), so its failure was a false alarm. The captured card was already in controls mode: Locations, Age
  (Minimum/Maximum), Gender, Detailed targeting, Languages and "Switch to recommended setup",
  with no "Further limit the reach of your ads" row.
- Finding: `flipped_switch: true` was a click on the editor header's **Campaign toggle**
  ("In draft"). `_turn_off_advantage_plus_leads` started from the first element whose text
  contained "Advantage+ leads", climbed five levels from the Campaign score panel and clicked
  the first checked switch inside. Captures of the same runs show the toggle on before the
  step and off after (b3a333ff43ab, cb854b07857b); with `flipped_switch: false` it stayed on.
  37 unique runs (28.09-03.10) pressed it.
  It now looks for the label itself, stays inside its row (at most 80 characters of text) and
  never presses a switch named something other than Advantage+ (aria-label "Campaign toggle").
- The pre-age step reads the Audience card mode (`_audience_mode`): controls mode -> ok,
  note `controls_mode`, nothing clicked; recommended setup ("Further limit" row, no controls,
  no "Switch to recommended setup") after the fallbacks -> ok false `still_on`, and the
  recorded flow adds the blocking failure `advantage_plus_off` ("Advantage+ audience - still on
  recommended setup"); neither readable -> ok null, note `unconfirmed`, not blocking (the final
  check after the age still decides). The flow calls the switch-off itself and runs
  `fill_audience_age(..., ensure_manual=False)`.
- Review round 2: the card boundary counts only aria-level 3 card headings (on 1443 the
  rows Locations … Languages are level-4 headings inside the card), and the mode markers
  ("Further limit", "Switch to recommended setup") are read in the collapsed `hidden` body too.
  On the live captures: 57 of 57 `advantage_plus_still_on` read controls, 8 of 8
  recommended-state captures read recommended (before: all 8 unconfirmed). Controls still
  require "Switch to recommended setup": the recommended summary carries the same five labels.
- Bench: `audience_controls_badge_on_2026_10_03.html` (scrubbed cards of both runs, the
  Campaign toggle, the leads row and the collapsed recommended card of b3a333ff43ab/00),
  `tests/test_bench_audience_controls_badge_on.py`.

## Single-screen editor: "Instant form (suggested)" goes back to Website — ACL-1543

Live runs on Facebook_1443 on 2026-10-03 (04509d5eed75 ad 1, 0e86c42023da ad 2): one ad
per campaign stopped on `ad_destination` with `url_field_not_focused` (Website selected,
Browser add-ons on "Instant form (suggested)", Lead Ads Terms card, Lead Gen error #100,
`section_shown: false`), and the campaign ended "do not publish" without saying why.

- Root cause: Meta virtualises off-screen sections of the single-screen editor
  (`display: none !important` inside a `data-virtualized` wrapper). The robot removed
  the `display: none` once at the start of the step, but while the section was off
  screen Meta hid it again, so the Website URL field had no box and never took focus;
  the hidden Browser add-ons could not be read either (`browser_addon_repair`:
  `none_checked: null`).
- The destination step now scrolls the section's wrapper on screen first, then turns
  Instant form off - the "Instant form" opt-in switch when it is on, then Browser
  add-ons "None" - and only then fills and verifies the Website URL (None is set again
  after the URL, as before). Telemetry `destination_instant_form_off` records the
  controls used and the before/after destination state (type, add-on, opt-in; no URL).
- The robot never accepts Lead Ads Terms and never creates an instant form: the press
  guard refuses any press inside the Instant form add-on card and on "View terms",
  "Accept", "Create form" (`click_refused`, note `lead_terms`).
- If Instant form stays on, the reason is `instant_form_not_switched` (the field-level
  reason stays in diag as `field_why`), the ad row reads
  `<tag>_destination:instant_form_not_switched - <ad>: <sentence>` and stays blocking;
  the dashboard problem is titled "Ad destination - Instant form".
- Review round 2: an "Instant form" opt-in switch that stays on is not success - the
  final check, its retry and the classic sweep's read-back refuse it
  (`instant_form_not_switched`, `field_why: instant_form_switch_on`). The press guard
  checks the Instant form card with `closest()` (live "View terms" sits 16 levels below
  it) and tests both the text and the aria-label of a button. The switch is looked up
  inside the destination section only. The new step `destination_instant_form_off` has
  its build-progress rule (ad stage).
- Bench: `ad_destination_instant_form_2026_10_03.html` (scrubbed 04509d5eed75 capture),
  `tests/test_bench_destination_instant_form.py`.

## Crop step: no false "Square changed", the in-wizard Replace picker left through its Save — ACL-1533

Live runs on Facebook_1443 on 2026-10-03 (d54d68303e57, f35a2b31f7d8, 2e98a75f252d,
a39407b72507): every post/story pair ended "do not publish".

- `crop_square_changed` was a false positive. The Crop cards' video media is a `blob:`
  URL that Meta re-mints whenever the step is drawn again; after Replace both cards had a
  new one, so the src comparison said "Square changed" although Square was still on
  Original with the post (1:1 still disabled, no thumbnail ids). `crop_step.square_changed`
  now blocks only on positive evidence: the picked tile's thumbnail id appears on Square,
  Square's ids are replaced by others, its stable media identity (`media_key`: a CDN path
  without its signed query; `blob:`/`data:` have none) changed, or its ratio radios
  changed (another shape).
- `crop_replace_picker_not_closed`: in Meta's in-wizard "Replace media for Stories,
  Status, Reels" the step row's "Crop" is the current step (`aria-current=step`) and
  pressing it does nothing. The way back to Crop is the picker's own Save: the footer's
  primary button after the "Search media" box (where Crop has Next), which already
  brought Crop back after a pick live. It is now the only control pressed there, after a
  pick and, for a story not in the library, with nothing picked; never the header Save,
  Close, Next or Publish (a slot that reads anything but "Save" is not pressed). If Crop
  does not come back, Close and `crop_replace_picker_not_closed` as before. If Save
  without a pick changed the Vertical card (media gone or other ratio radios), the step
  blocks with `crop_vertical_changed_without_story`.
- Review round 2: the Vertical side of Replace needs positive evidence too
  (`crop_step.vertical_replaced`, same rules as Square via `card_changed`: picked thumbnail
  id, Vertical ids replaced, stable `media_key` changed, ratio radios changed - live the
  story made "9:16 (recommended)" disabled). The raw-src check alone passed every video
  Replace (`blob:` re-minted), so a Replace that left the post on Vertical read as "as
  planned"; without evidence the step now blocks with `crop_vertical_replace_unconfirmed`
  (English line in `simple_create.creative_why_text`; the creative step fails, blocking).
  `crop_vertical_changed_without_story` uses the same evidence (thumbnail ids included).
- Bench: `crop_step_pair_video_2026_10_03.html`, `crop_replace_in_wizard_picker_2026_10_03.html`
  (scrubbed, `tests/bench/catalogue.json`), `tests/test_bench_crop_live_1003.py`; the
  in-wizard tests of `tests/test_story_not_placed_is_a_warning.py` follow the live way back.

## Status screenshot is off by default: it resets the profile's viewport — ACL-1535

ACL-1532 measured live (2026-10-03): the status screenshot taken on every account read
(`page.screenshot` in `account_spend._status_shot`, ACL-1430) cleared the viewport
override held by Multilogin; the page went from ~1919×1079 to ~3837×2157 device px and
stayed there. Window size is part of the browser fingerprint.

- `src/analysis_agent/account_spend.py`: `_shoot_status` calls `_status_shot` only when
  `ACL_STATUS_SHOT=1` is set (machine `.env`, loaded by `serve.py` through
  `paths.load_env`; for controlled tests only). Otherwise the read makes no
  `page.screenshot` and no CDP call, and the reading carries the account's last stored
  shot (if it is still on disk), so the row and Copy for group keep working after a Read.
  `_status_shot` itself is untouched (ACL-1529 rewrites it).
- The PNG on a failed read (`_shoot`: grid timeout, wrong period, no totals row; also
  used by `country_split`) is behind the same flag and returns "" without it. The
  HTML/JSON diagnostics (`page_capture`, which never takes an image) are unchanged.
  A grep of the dashboard read paths (spend, country split, status read, open-profile in
  `fb_ads_rpa/browser.py`, turn-off) found no other `page.screenshot` or
  `Page.captureScreenshot` call.
- Map row and live Read: with no stored shot, Copy for group stays disabled; its tooltip
  now reads "Screenshots are switched off for safety".
- Tests: `tests/test_status_screenshot.py` checks with a page spy that a default read
  calls neither `screenshot` nor `new_cdp_session` (successful and failed reads, and
  the `country_split` failure shot), that `ACL_STATUS_SHOT=1` brings the
  old behaviour back, and that the last stored shot is kept.

## Journal, ad-text and team-library file locks use the shared safe lock — ACL-1512

ACL-1495 moved hidden accounts and the targeting registry to
`config.paths.machine_file_lock`. Three more places still had the old pattern
(`msvcrt.locking(LK_LOCK)`, which gives up after 10 x 1 s with EDEADLK, and a `.lock`
file that got `b"0"` written into it on first use):

- `src/acl_log.py` (`append_line`, all run journals): the OS lock is now
  `machine_file_lock(<journal>.lock)`; the per-path thread lock stays. A lock timeout
  surfaces as `JournalWriteError`, like any other write failure.
- `src/analysis_agent/ad_text_registry.py` `_transaction()`: same shape as
  `targeting_registry` (module RLock + shared lock on `ad_text_registry.lock`).
  Its `_save_raw` now replaces the file through `paths._replace_when_free`, like
  targeting (ACL-1419): the multi-process tests below failed in 3 of 58 loaded
  runs before this; the captured failure was `PermissionError [WinError 5]` from a
  plain `os.replace` in an ad-text writer.
- `src/analysis_agent/team_library.py` `_sync_transaction()`: shared lock on
  `team_library_<kind>.lock`.
- `tests/test_shared_file_locks.py`: an AST check that nothing under `src/` calls
  `msvcrt.locking`, `fcntl.flock`/`lockf` or uses `LK_*`/`LOCK_EX` directly; EDEADLK
  and first-use PermissionError reproductions for each store (they fail on the old code
  with the original errors); and one multi-process no-lost-update test per store with
  every core kept busy by burner processes.
- `tests/test_journal_keeps_every_line.py`: the parent-holds-the-lock control test
  now holds the shared lock.

## Spend and country reads reopen a hand-opened profile like Publish does — ACL-1518

On 2026-10-03 07:45 "Read spend" for Facebook_1443 and Facebook_6540 stopped at once
with `profile_open_by_hand (no_automation_port)`, and the row's "open profile"
returned 409, while a Publish on 1443 two minutes later waited for idle and reopened
the window (ACL-1388/1427). The read paths now use the same path.

- `MultiloginAttachOnlyProvider.open` takes `reopen_hand_window=True`: a hand-opened
  window is closed and reopened with an automation port through
  `_reopen_hand_opened`, even with `allow_kill=False`. Same gates (window age, not in
  front, idle), same idle wait (`hand_window.wait_until_safe`, up to 2 minutes), graceful
  MLX API stop only, never kill. `on_hand_wait` is called once when the wait starts.
  Without the flag nothing changes (`allow_kill` decides, as before).
- `account_spend.reopening_by_hand()` turns this on for `_attach_only`; it wraps the
  spend read (`/account-spend/read`, Read all) and the country read
  (`/account-spend/read-countries`). Turn-off and the account probe are unchanged.
- `/account-spend/open-profile` reopens a hand-opened window the same way instead of
  answering 409. If the window stays open by hand, it answers 200 with
  `ok: false, code: "open_by_hand"`. `/mlx-profile-open` (connecting a new profile)
  is unchanged.
- While waiting, `/account-spend/status?account=…` returns `waiting` and the
  account-map row says "Waiting for the computer to be idle to reopen the profile…".
  If the wait ends without idle, or the window is in front, the reading or country
  split fails with `error_code: "open_by_hand"` and the row says "The profile is open
  by hand — close its window in Multilogin, then Read again" (not "failed · retry" or
  "countries failed"). The ACL-1504 "Campaigns not read" block is untouched.
- Read all reads accounts one after another as before; a waiting account holds only
  its own profile lock, so other reads are not blocked.
- Tests: `tests/test_reads_reopen_a_hand_opened_profile.py` (stubbed clock, Win32,
  processes and MLX; no real Multilogin).
## One Copy for group button: account and status on the screenshot — ACL-1520

Owner decision 2026-10-03: the provider's group gets one paste, not a line and a
picture separately.

- Under a problem status (disabled, restricted, blocked, review) the account map has one
  button **Copy for group** instead of **Copy text** (acl-132) and **Copy screenshot**
  (ACL-1430), with the hint "Copy for group — paste it into the provider's group". The
  same markup is drawn by the template and after a live Read (`amapStatusTail`).
- The button puts one PNG on the clipboard: a red header band with large white text
  `<short name> — Account <Status> · <read time>` and the status screenshot below it. The
  image is composed in the browser on a canvas from the stored PNG
  (`/account-spend/status-shot/<id>`); nothing else is requested, sent or stored.
- No screenshot on the last read: the button is disabled with "No screenshot on the last
  read — read the account again". If the clipboard refuses an image, the composed image
  opens in a new tab with "Right-click → Copy image"; if the tab or the image itself
  fails, the old `/view` page of the raw screenshot opens.
- "unreadable" with a screenshot keeps the old Copy screenshot button (there is no
  "Account <Status>" line for it).
- Capture area (point 5): the status screenshot is the whole visible window
  (`full_page=False`, no clip), taken right after the status read and before scrolling to
  the totals. Checked against real captures inside the Multilogin profile: 6540
  (restricted) — Meta's red "We restricted your ad account" banner is above the table and
  is in the shot; Doc20 (disabled) shows no banner, "Account disabled" is in the Delivery
  column. No capture change was needed; a fixture test with a banner page and an order
  test (shot before scroll) now hold it.
- Tests: `test_copy_for_group.py` (composed PNG pixels and header text, narrow shot,
  disabled, fallback tab, /view fallback, nothing sent or stored, banner capture, shot
  before scroll); `test_copy_status_text.py` and `test_status_screenshot.py` updated.

## The country is retried in place and once more at the end of the campaign — ACL-1390

2026-09-30 07:36 UTC (FacebookDoc19, SA_arc_All_Image_PF_35_30.09, run 64cc3d5510b2):
Meta's location search showed no suggestions for "Saudi Arabia" twice, the campaign
ended "the country was not set", although the same account had set Saudi Arabia 25
minutes earlier. Owner decision 2026-09-30: retry in place and once more at the end.

- In place: up to 4 attempts. The first is the text already typed with the old 6 s
  wait (no slowdown when suggestions appear at once); then click back into the field,
  clear it and type slower (8 s); the first word / a shorter prefix (10 s); the full
  name typed slowest with the longest wait (15 s). Only the "<country> (Country)"
  option or the bare country name is picked — a region or city of the same name never
  is (the old "first option" fallback is gone; with no `role=option` rows but an open
  list, Enter stays as before and the rows check decides). Every attempt after a failed
  first one is a telemetry row `audience_location_attempt` (attempt, typed, options,
  outcome). On give-up the search field is left empty.
- Second pass: if `audience_location` still failed, after the rest of the campaign
  (ads and the destination sweep) the robot returns to the same ad set — the ad-set row
  of the left tree in the classic editor, the ad-set section and Audience card in the
  single-screen editor — reads Locations, and runs the location step once more (same
  default-country removal), then reads Locations back. Fixed → the blocking
  `audience_location` is replaced by the warning `audience_location_second_pass`
  shown on the job card; not fixed → the same `audience_location` stop as before.
  Telemetry `audience_location_second_pass` (listed_before / listed_after). No campaign
  replay, no second draft, no Publish.
- Review of PR #393: in the single-screen editor after ads 2+ the second pass runs under
  ACL-1353's `hold_open_ad("simple_create_open_ad_n")` (no reload, no tree open); an
  empty search field is retyped on attempt 1 and the attempt row records what was
  really in the field; keys are sent only when the location search has focus; the
  read-back requires row names equal to the country ("Riyadh, Saudi Arabia" is not).
- Review round 2: the job panel titles the warning "Country set on the second pass"
  (`failure_policy.GUIDE`); a miss opening the ad-set row is recorded on the
  `audience_location_second_pass` row as `open:<why>`, so Robot health does not count
  it as a failed step.

## Screenshot endpoint tests prove a path outside the folder is refused — ACL-1486

The ACL-1430 review found that the tests for `/account-spend/status-shot/<id>`
still passed with the path guards removed: no real `.png` existed outside
`spend_shots`, so a naive lookup would have returned 404 too. Tests only; product
code is unchanged (no escape was found).

- `tests/test_status_screenshot.py` now puts real PNGs next to the screenshots
  folder (parent, a sibling folder named like it, a folder elsewhere) and asks for
  each through `..` segments, backslashes, an absolute path (both slash styles),
  a subfolder walked back out, and URL-encoded / double-encoded forms, on both the
  image and the `/view` page. Each case first asserts the file *would* be found
  without guards.
- The folder check is also tested on its own, with the name check loosened, and a
  non-`status_*` PNG in the folder (a failed-read shot) and a folder named like a
  shot are refused.
- Mutation check: removing the name check, the folder check, the is-file check,
  or both path checks each makes tests fail; with both path checks gone every
  escape route fails at least one test.

## Hidden accounts and targeting file locks never lose an update under load — ACL-1495

`tests/test_hidden_accounts_review.py::test_processes_preserve_each_update` failed at
random on CI with "OSError [Errno 36] Resource deadlock avoided". The ACL-1491
investigation found two product bugs in the machine file lock used by
`src/web/hidden_accounts.py` and `src/analysis_agent/targeting_registry.py`:

1. `msvcrt.locking(LK_LOCK)` tries 10 times, once a second, and then raises EDEADLK.
   A queue longer than 10 s under load is not a deadlock, but the update was lost.
2. On first use every process that saw an empty `.lock` file wrote `b"0"` into it; when
   another process already held byte 0, `flush()` raised PermissionError (Errno 13).

Fix: one shared helper, `config.paths.machine_file_lock(path, timeout=None)`.

- Waits with non-blocking attempts and a growing, jittered pause (5 ms to 100 ms).
  EDEADLK, EACCES and EAGAIN mean "busy, try again". The wait is bounded by
  `paths._LOCK_TIMEOUT` (120 s), after which it raises `TimeoutError` instead of
  hanging the dashboard request.
- The lock file is created by a single atomic `os.open(O_CREAT)` and is never
  written. Windows allows locking a byte past the end of the file, and `flock` has
  no byte ranges, so the file needs no content.
- Both `_transaction()` functions now use it. Writes still go through
  `paths._replace_when_free` (`_atomic_write` for hidden accounts, `_save_raw`
  for targeting).
- `tests/test_file_lock_races.py` reproduces both bugs deterministically (a fake
  EDEADLK from the lock call, and an empty lock file whose byte 0 is held by another
  handle). Both tests failed on the old code with the original errors. The file also
  covers the bounded wait and checks that the lock file is never written.
- `ad_text_registry.py`, `team_library.py` and `acl_log.py` still use the old
  pattern. They are not changed here.

## The dashboard stays responsive while the report is built — ACL-1399

2026-09-30 after a restart the first page built the report inside the request
handler: about a minute in which `/health` and the publish queue did not answer,
and the owner's Publish on Facebook_1443 failed with "Failed to fetch".

- Cold build faster: `config/analysis_rules.py` parsed its JSON file on every
  workbook row (60 256 reads, 69 s of a 106 s profiled build); it is now read once
  and re-checked by mtime at most every 2 s. The unknown-interest log no longer
  rescans the workbook and re-reads its journal per code. Numbers are unchanged.
- The report is never built on the event loop: GET / answers at once with a
  "Loading the numbers…" page, builds in a background thread (report + the page's
  period) and reloads itself when `/report/status` says ready. Every handler that
  reads the report runs in its own thread pool; builds are single-flight. `/health`
  no longer waits for git, `/acl/update/check` runs `git fetch` off the loop, and
  preview / publish start build their drafts in a thread.
- Stop no longer runs the RPA teardown on the server thread: `cancel_job` hands
  `publisher.cancel()` to its own thread. On 2026-09-29 12:54:59 (local) that
  teardown reset the event loop's running-loop mark and the dashboard died.
- Publish that gets no answer (busy server, lost response) no longer freezes the
  tab: the account shows "the server is busy — Retry", and Retry resends with the
  same `request_id`, for which the server returns the job it already created.
  Dismiss frees the account instead; its next Publish reuses that same
  `request_id`, so a submission that did reach the server is not doubled.
  Other accounts may keep publishing while one waits for Retry.
## A failed read says "Campaigns not read", not "0 campaigns" — ACL-1504

2026-10-02, Facebook_1443: Ads Manager did not open within 90 s, and the account
map's expanded row said "IN THE ACCOUNT · 0 CAMPAIGNS · 0 ADS" above the raw
`Page.goto` error, including the Ads Manager address with `act=`. It read as "this
account has no campaigns".

- `src/analysis_agent/account_spend.py`: a reading records whether the campaign list
  itself was reached (`objects_read`; `_read_tree(..., reached=)`). An unparsed table
  counts as not reached. Older records without the field are judged by themselves:
  no rows plus an error means not read.
- When the list was not reached, the reading sent to the screen carries
  `objects_problem`: one short reason (for example "Ads Manager did not open in
  90 s.") and what to do. As in ACL-1437, the reason comes from a local table of raw
  errors. The campaign-card guides are unchanged. The tree error text is scrubbed
  on output (`scrub_tree_error`: URLs, `act=`/`act_` ids, `run_telemetry.scrub`),
  including in records saved before this change.
- The last good tree for the account (any period, `objects_prev`) is kept with a
  reading that did not reach the list. A second failure in a row does not erase it.
- `report.html` (account tree): "campaigns not read · tried …", the reason, what to
  do, and a **Read again** button that presses the row's existing Read spend.
  There is no new reading path. The raw error is under a collapsed "Technical
  details". The last good rows are shown under "last good read · … · read <date> ·
  Meta numbers for …", without turn-off buttons, because their switches may have
  changed. "0 campaigns · 0 ads" appears only when the list was read and was empty.
- Review of PR #505:
  - Read again follows the row's Read spend button whenever its state changes:
    after Read all (`amapReadAllControls`) and after each reading
    (`amapRereadSync`). Before, it stayed grey after Read all until a reload.
  - Bare Meta tokens (`EAA…`) are scrubbed from the technical text too.
  - A not-read attempt for other dates says "not the dates on screen".
## Parallel profiles start at 3.5 GB each and adapt to measured use — ACL-1424

2026-10-01 four Multilogin profiles used 13.6 GB (about 3.4 GB each) and the laptop
was at 87 % memory, while the "Publish all" queue (ACL-1321) assumed 1.5 GB per
profile. Owner decision: start from 3.5 GB and adapt to the free memory.

- `src/web/profile_slots.py`: the per-profile estimate is 3.5 GB
  (`ACL_PROFILE_MEMORY_GB`). Once a running profile has warmed up
  (`ACL_PROFILE_WARMUP_S`, 90 s), the queue measures its Mimic process tree (root
  `chrome.exe` under the Mimic folder with `--client-session-id=<profile id>`, plus
  all its children; the person's own Chrome is never counted) and uses the average
  of the measured profiles instead of the estimate, never below
  `ACL_PROFILE_MEMORY_FLOOR_GB` (1.5). Free memory is read fresh at every decision,
  so opening something heavy holds the next profile and closing it lets it start.
  Ceiling (4) and floor (1) are unchanged; `ACL_MAX_PARALLEL_PROFILES` still skips
  all of this.
- The measurement runs in its own thread (`ProfileUsage`, read-only psutil); a
  decision never waits for it. A probe that fails, hangs past 5 s, or does not find
  the profile falls back to the 3.5 GB estimate.
- Visible: the waiting campaign dot says e.g. "Waiting: 2.1 GB free, a profile uses
  ~3.4 GB". Telemetry: every hold is a `job_phase` row with note `slot_decision`
  (free memory, estimate or measured average, per-profile readings, decision); the
  start keeps the existing `slot_queue` row. `GET /publish-jobs/slots` shows the same
  fields under `next`.
- Review of PR #425 (never overcommit): each running profile keeps its peak
  reading, so a closing or shrinking profile does not pull the average down; a
  profile younger than `ACL_PROFILE_SETTLE_S` (300 s) counts at least the estimate,
  however small it measures; and the growth still ahead of measured profiles
  (`growth_mb`, up to the per-profile figure) is added to what the next start needs.
  Telemetry carries only a list of MB readings (`per_profile_mb`), never profile ids,
  and nested dicts are dropped from the recorded decision. A probe hung for 4x its
  timeout is abandoned and a new one starts, so adaptation does not stop.

## On-screen messages are English — ACL-1462

2026-10-01 the owner saw Russian text in the confirmation shown before Publish. Translated
everything the dashboard shows that was still Russian: the Publish confirmation (locked-
screen warning, tracking-link and targeting warnings, the "Build anyway" button), the
locked-screen notice after a run, the ad-text library's Body hint, the read-failure
tooltip's "screenshot:" label, "Stopped by the user", the targeting-library read error
and the reasons in the "countries failed" tooltip. Code comments, Obsidian note
generators and page-matching keywords stay Russian. A new test fails on any Cyrillic in
the templates outside comments, except the two checks that recognise older stored
errors.

Review of PR #463: the "countries failed" reasons from setting the report period,
the account-map miss, the period mismatch, the refused table and the pivot / section
checks were still Russian; now English. `tests/test_country_split_reasons_are_english.py`
tokenizes `country_split.py` and fails on Cyrillic in any string literal other than
docstrings and `//` comments inside JS blocks.

## One Connect button opens the found profile and connects it — ACL-1457

Each profile found in Multilogin had two buttons, Open and Connect, and they had to be
pressed in that order: only a profile opened by automation can tell the dashboard its
ad account number. The owner asked for one button (2026-10-01). Connect now opens the
profile through the same `/mlx-profile-open` path (attaching if it already runs with
automation; a window opened by hand is still never restarted), reads the number, and
connects. If opening fails, connecting continues and the prompt says to close a
hand-opened window and press Connect again, or to type the number, or to leave it for
later. The "open profile" button on already connected accounts is unchanged.
The button stays disabled until the whole open-and-connect finishes, so a second
click while the profile is still being read does not start a second open
(review fix, `tests/test_one_connect_button.py`).

## A new campaign manager no longer sees the owner's goals — ACL-1452

2026-09-30 a test installation opened as Alex showed another person's name in "— Goals Progress" with
the owner's seven countries and targets. The panel title had the owner's name written
into the page, and a person without saved goals was given the owner's old template
numbers as a start.

- The title names the campaign manager whose goals are on screen.
- A person without saved goals starts with **their own countries** — where they have
  spend, leads or deposits in the workbook, plus countries they linked accounts to on
  this machine's map — each with a target of 10 FTD and no other targets. With no
  countries known, the strip is empty apart from "+ country".
- The starting goals are shown, not written; the first edit saves them together with
  the change, so editing one country does not drop the others. Saved goals are
  untouched (the owner's own seven countries are saved on his machine).
- The starting countries do not depend on the date picker: the panel and the first
  save both take them from the whole workbook, so what is saved is what was shown.
  Saving reads the workbook only while the person has no saved goals, and off the
  request loop. When a team lead edits another manager's goals, that manager's own
  numbers are used, and this machine's account map is not added to them.

## A covered profile window is recorded and woken without the foreground — ACL-1402

2026-09-30, Facebook_1443 (fba2c3f5): `website_selected` → `conversion_event` took
5 minutes, and the build continued the moment the owner opened the account window,
which was covered by other windows (not minimised). Telemetry had no visibility data
after attach.

- `src/fb_ads_rpa/window_visibility.py`: `visibility_diag` — `document.visibilityState`
  and `document.hasFocus()` (bounded probe), the profile window as Windows sees it
  (read-only Win32: `IsIconic`, `IsWindowVisible`, foreground, share on screen and not
  covered by windows above it in z-order; the browser process is found by its CDP
  port), and whether `_disable_background_throttling` succeeded on the tab
  (`browser.THROTTLE_STATUS`). Recorded in every `window_bounds` row (attach and each
  section) and in `stall_unstuck`.
- "Hidden" means what Windows saw: the window is minimised (`minimized`) or its
  on-screen part is covered by other windows (`covered`). A window parked off-screen
  is the robot's normal home for a minimised profile (`offscreen`/`parked`) and is
  not hidden; it only gets a silent keep-alive screencast if the tab has none. The
  page's own `visibilityState == "hidden"` decides only when Windows cannot be read:
  with the window on screen it is just a background tab (review of PR #420, F1/F2).
- `wake_if_hidden`: when a wait runs long and the window is hidden, the CDP helper is
  re-applied, a keep-alive screencast is started if the tab has none, and a minimised
  window goes back to normal off-screen — never `bring_to_front` or any foreground
  call. A tab that does not answer gets no CDP session on itself (ACL-1320); only
  browser-level commands. At most once per 30 s per tab. "Woke" is claimed only when
  an animation frame (`requestAnimationFrame`) arrives within 2 s after the wake (F4).
  Telemetry `window_hidden_woken` (with `reason` and `frames`); job panel, by reason:
  "The profile window was covered by other windows — the robot woke it", "… was
  minimised — the robot restored it off-screen", "The profile tab was hidden — …";
  no frames: "The profile window stayed hidden and did not wake — bring it to the
  front".
- Hooked before every "tab is frozen" decision: `meta_dom._tab_frozen`,
  `browser.page_answers`, the unresponsive branch of `_unstick`, and
  `simple_create._wait_new_ad` (after 20 s; the 120 s Meta-busy limit is unchanged).
  While Meta's "Creating..." dialog is on screen and the page answers, the wait does
  not wake (Meta is busy, F3); in that poll the page is not probed, Windows decides.
- Per-tab state (`THROTTLE_STATUS`, keep-alive tabs, last wake, notices, "woken in
  this run") holds a weak reference next to `id(page)`, so a recycled id in the
  long-lived serve.py never matches a dead tab (F5). A failed browser-pid lookup is
  retried after 15 s instead of disabling Win32 for the process (F6). `_unstick`
  still reloads an unanswering list tab when it cannot be asked after the wake (F7).
- Not done yet: the live experiment with real covered windows (which mechanism
  actually unfreezes an occluded Chrome window) — planned in PR ACL-1402.

## Robot health: success rate of every step per account and build — ACL-1434

A new read-only page, `/robot-health`, linked as "Robot health" in the dashboard
header, and a script, `scripts/robot_health.py`, show how healthy the robot is.
They read only the local run log (`output/rpa_telemetry.jsonl`) and the dashboard
logs: `output/serve*.log` on a hand-run checkout, and the launcher's
`server.stdout.log` / `server.stderr.log` in `%LOCALAPPDATA%/ACL/logs` on an
installed build. No account is opened. The page reads in the server's thread
pool, so it does not hold up progress polling of running jobs.

- Rows are robot steps and columns are accounts plus "all". Accounts are shown
  by a short label only, never the full account name, also in `--json`. A cell is ok/total
  over that column's last N runs (default 10), with the change in points against
  the N runs before. Only wizard outcomes count. Rows with `ok = null`,
  `job_phase`, window/tab/profile/browser state, retries and attempts, and
  always-false diagnostics such as `click_target_covered` and
  `advantage_plus_off` are left out. A retried step counts by its last record.
  A run that stopped earlier does not count for steps it never reached. Steps
  that are only written on failure (`objective_leads`) are marked with `*`.
- A second table shows each step by build. A run's build is the
  "RPA flow version" the dashboard log was under when it first named the run's
  job (the log has times without dates). When stdout and stderr go to separate
  files (`serveN.log` + `serveN.err.log`, or the launcher's pair), the file
  with the job ids is matched to its pair launch by launch, counting from the
  newest. A `build` field in telemetry takes precedence. Runs the log never named, started after the dashboard process
  started, take that process's own build.
- Highlights: a drop of 30 or more points (at least 2 attempts in both windows),
  2 or more failures in a row inside the current window, and a 30-point drop
  from one build to the next. Each links to the failing runs. A run page shows
  the run's steps, its failures marked new / known / known elsewhere, and its
  screenshots from `output/rpa_screenshots/<run>`.
- `python scripts/robot_health.py --top 15` prints the same table as Markdown.
  `--run <id>` prints one run's summary with its capture folders.

## A hand-opened window waits for the computer to go idle — ACL-1427

The Publish click itself resets the "60 s without input" timer of ACL-1388, so the
gate checked a few seconds later almost never passed. Owner decision 2026-10-01:
wait instead of stopping at once.

- `hand_window.wait_until_safe`: when the ONLY failing gate is recent input, wait up
  to 2 minutes (`IDLE_WAIT_S`, per-machine `FB_RPA_HAND_WINDOW_IDLE_WAIT_S`; `0` =
  old immediate stop), re-checking all gates every 3 s. Idle for 60 s with the other
  gates still passing: close and reopen as in ACL-1388. Input for the whole 2 minutes:
  the old `profile_open_by_hand` stop. Any other gate failing (before or during the
  wait) stops at once. The job keeps its profile slot while waiting.
- Stop of the job interrupts the wait within half a second: `RpaPublisher` wraps the
  browser open in `hand_window.watch_cancel`.
- Visible: job panel line "Waiting for the computer to be idle to reopen <account>'s
  hand-opened window — don't use the mouse or keyboard for a minute"; telemetry
  `profile_hand_window` diag gains `waited_s` and `wait_outcome`
  (`no_wait`/`idle`/`timeout`/`gate_failed`/`cancelled`; note `cancelled` on Stop).
- Stop during the wait: the slot result adds "the job was stopped while waiting for the
  computer to be idle", and no Sentry campaign-stop event is sent (it is not a failure).
- With ACL-1444: a reopened window is the robot's profile now, so at the end of a clean
  job it closes itself like any robot profile; while the wait runs, the job keeps the
  profile's slot and "Close profile" answers 409 — Stop is the way out.

## A new Sentry failure starts the triage routine in the cloud — ACL-1330

2026-09-30 owner decision: no polling and no empty runs; the triage agent starts only
when Sentry reports a new failure kind, runs in the cloud with the laptop closed, and
asks the owner on the phone before any release.

- `deploy/sentry-relay/worker.js`: a Cloudflare Worker (free plan) between Sentry and the
  routine's API trigger, because Sentry's webhooks cannot send the `Authorization`
  header `/fire` needs. It checks Sentry's HMAC signature and the event time inside
  the signed body (older than an hour or undated = refused; the unsigned timestamp
  header is only an extra check), passes only the rule "ACL - new failure kind" for
  project `python` and blocking / campaign_stop / job_exception failures, fires once
  per Sentry issue per 24 h, at most 20 times an hour and 30 a day, and sends only a
  short scrubbed text (issue id, title, culprit, step, reason, release, machine, link). Tests: `worker.test.js` (Node, no packages), run from
  `tests/test_sentry_relay.py`.
- `docs/system/ROUTINE_SENTRY_PROMPT.md`: the routine's instructions — payload as data,
  Sentry read-only, tracker from a clean `main` checkout via REST-only `gh`, fix branch
  from `stage`, affected Linux tests, independent reviewer, PR into `stage`, never a
  merge or release, final question "Выпустить для <buyer>?".
- `docs/system/SENTRY_ROUTINE_SETUP.md`: the owner's ~10-minute setup, token rotation and
  switch-off. `scripts/sentry_selftest_event.py` sends one synthetic failure to test the
  chain (`relay_selftest`, listed as known in `config/sentry_triage_map.json`).
- The laptop scheduled task `acl-sentry-triage` is paused (manual "Run now" only).
  Nothing is live until the owner does the setup.

## Copy text for the account provider's group — acl-132

Owner's decision (2026-09-30): when the account map shows a problem status (disabled,
restricted, blocked, under review), a "Copy text" button copies one line for the
provider's WhatsApp group — the account's short name and its status, e.g.
`FacebookDoc20 - Account Disabled` — with the hint "Copy screenshot and account number to
send in the group". The screenshot itself is copied by ACL-1430's button. Nothing is
sent by ACL. Healthy and unread statuses show neither.

- Review fixes (2026-10-02): a problem status without a screenshot now shows "Copy
  screenshot" disabled, with the tooltip "No screenshot on the last read — read the
  account again", so the hint never points at a missing button (the map template and
  the live Read path alike). After a live Read the status cell keeps "Copy text" and
  the hint. A second click within 1.5 s no longer leaves the button stuck on "Copied".
  Tests check that copying makes no request and stores nothing — only the clipboard.
  After a Read the status cell is rebuilt as one markup string, the same markup as the
  map template (fixes a CI regression in the spend-poll test).
## Every campaign sends a run summary to Sentry, labelled with the manager — ACL-1447

2026-10-01. Until now only blocking failures reached Sentry; how a run went on a
buyer's machine (warnings, slow steps, what passed) stayed in the local
`rpa_telemetry.jsonl`, and most events named only the computer (`LAPTOP-UA006`).

- When a campaign finishes — clean, with warnings, do-not-publish, or stopped
  (including a stop while connecting the profile) — `src/fb_ads_rpa/run_summary.py`
  sends one event "Run summary: <result>" at info level (clean, warnings) or warning
  level (do-not-publish, stopped), never error. Fingerprint
  `acl-run-summary` + result: four issues for the whole fleet, not one per campaign.
  Context `run_summary`: result, account, campaign, editor (classic / single-screen),
  steps (step, ok, duration, reason), blocking failures, warnings, total duration,
  number of ads, attempts, run id. Release and machine come from the existing tags.
- Owner decision 2026-10-01: the account display name (short label, e.g.
  FacebookDoc19) and the campaign name are sent, in the summary and as tags `account`
  and `campaign`. Ad account ids, profile ids, Ads Manager URLs, tokens and e-mails
  are still scrubbed (`run_telemetry.scrub` plus URL / e-mail / `act_` rules in the
  summary). The page section attached to failures keeps its placeholders (ACL-1325).
- Every Sentry event carries the tag `manager`: `ACL_MACHINE_LABEL`, else
  `MY_CM_NAME`, else `unset`; read when the event is sent, so a change applies
  without a restart. The setup wizard writes `ACL_MACHINE_LABEL` from the name it
  already asks for; Accounts → This computer → "Your name" changes it.
- Sending runs in a background thread and swallows every error; a run never waits
  for the network. `ACL_SENTRY_RUN_SUMMARY=0` turns summaries off.
- `python scripts/run_summaries.py --from-sentry [--period 7d] [--format json]` lists
  machines with their manager, campaign count per result, last run and release
  (Sentry Discover API, `SENTRY_AUTH_TOKEN` with event:read). `scripts/robot_health.py`
  (ACL-1434) was not on main yet, so the reader is its own script with
  `machines_from_sentry()` for the health table to call.
- Review of PR #450: the `machine` and `machine_id` tags are now set on the global
  scope and again in `before_send`. Before, they lived only in the scope of the
  thread that called `init`, so every summary after the first (sent from a new
  thread) had no machine and was listed as "unknown". `run_summaries` groups by
  `machine_id` and shows the latest label, so two computers of one manager stay two
  rows. The campaign name in the summary goes through the summary scrubber
  (URL / e-mail / `act_`).

## Campaign problems are shown as a short readable list — ACL-1437

2026-10-01 the builder card of CO_bnc_All_Video_FX_Y_35_01.10 showed its most
important message as one long paragraph ("DO NOT PUBLISH AS IS — these steps
failed: conversion_event — optimising for the wrong event … Do not publish:
conversion_event, ad_copy:…"), with the failed steps listed twice.

- `failure_policy.py` now gives every step a short English title, one sentence of
  impact and one "what to do" line (`GUIDE`, `PER_AD_GUIDE`); a test fails if a
  step of `POLICY` / `PER_AD_POLICY` has none. Text only: severities and the robot's
  behaviour are unchanged.
- The job result carries `problems` (step, ad number and name for per-ad steps,
  severity, title, impact, action, technical note, raw code; blocking first) and
  the campaign's `run_id`. The old plain text in `error` stays for older readers
  and Sentry.
- The job panel renders one block: the verdict headline (do not publish as is /
  ready to publish with warnings / not built), the count with "draft saved,
  browser left open", numbered items with a "→" action line, red for blocking and
  amber for warnings, and step codes, notes, run id, campaign id, capture paths
  and the step trail collapsed under "Technical details". Job records without
  `problems` render as before.
- Review fixes: the ACL-1476 `story_not_placed` warning has its own text and
  shows the ad name; a per-ad step without text falls back to the policy reason
  instead of raising (a `KeyError` used to turn a publishable draft into a job
  error). Any part of `error` the list does not repeat (profile stop detail,
  "Recorded flow failed at: …") is shown under "Technical details"; the
  teach-mode marker ("waiting for a Website click") stays visible.

## A problem status on the account map comes with a screenshot and a Copy screenshot button — ACL-1430

2026-10-01 the owner asked for proof to send to support when the map shows a problem
status (FacebookDoc20 disabled, Facebook_6540 restricted). Until now a page screenshot
was kept only when a spend read failed, as a file path in a tooltip.

- When a read finds any status other than `clear`, it saves a viewport screenshot of
  the same Ads Manager page it just read the status from — the tab inside the
  account's Multilogin profile; there is no capture outside Multilogin. Files go to
  `%LOCALAPPDATA%\ACL\spend_shots\status_<account>__<time>.png`, the last 5 per
  account are kept. The shot id and time are stored in the account's status entry.
  A clear read takes no screenshot and removes the button; a failed screenshot never
  fails the read.
- `GET /account-spend/status-shot/<id>` serves a screenshot only by its id (strict
  name, only from that folder, local dashboard only); anything else is 404.
  `/account-spend/status-shot/<id>/view` is the fallback page with the image and
  "Right-click → Copy image".
- On the account map a small "Copy screenshot" button sits next to a problem status;
  its tooltip says when the screenshot was taken. It copies an `image/png` to the
  clipboard; when the browser refuses, it opens the fallback page in a new tab. No
  screenshot, no button.

## Saving a target waits out a briefly held registry file — ACL-1419

`test_multiple_processes_do_not_lose_writes` failed intermittently on Windows CI.
Two causes. Product: `targeting_registry._save_raw` replaced `targeting_registry.json`
with a bare `os.replace`, which Windows refuses (`PermissionError [WinError 5]`)
while the file is open for a moment elsewhere (Defender, the indexer, the previous
writer's handle); the add/edit/remove then failed with that error. Reproduced locally
3 of 18 runs under parallel load. It now uses `config.paths._replace_when_free`, the
same short wait the other machine files already have. Test: each `spawn` worker
imported the test module and with it `src.web.app` (~3 s quiet, much more on a
loaded runner), and the test read `exitcode` right after `terminate()` without
joining, so a slow worker showed up as `assert None == 0`. The worker now lives in
`tests/targeting_worker.py` (registry import only), all workers share one 120 s
deadline and are joined before exit codes are checked; the assertion is unchanged
(three clean exits, 24 targets). `test_save_waits_out_a_briefly_held_registry` pins the wait.
## A brief file hold on Windows no longer loses a spend reading — ACL-1466

The spend and status store (`account_spend.json`) was replaced with a bare `os.replace`.
Windows briefly holds a file after the previous replace or while Defender or the indexer
looks at it, and answered `WinError 5`; the Read result was lost. The concurrent-writes
test caught it ten times since 2026-09-15. The store now replaces through
`config.paths._replace_when_free`, as the account-links file does since ACL-1216; a hold
that does not end still raises.
## Builder: visible Duplicate on ads and campaigns, no repeated buttons — ACL-1459

2026-10-01 the owner sent a screenshot of the builder drawer: duplicating an ad was a
faint icon in the card's corner, duplicating a campaign was a separate button at the
bottom of the drawer, and "+ Add Campaign" stood next to "+ Campaign" for the same
account. Now each ad card has a visible "Duplicate"; "+ Add ad" reads "+ Ad"; "⧉
Duplicate campaign" sits inside the campaign card under its ads and, in the drawer,
opens the copy for editing, as the old bottom button did. Removed: the slot-header
icon, the bottom-of-drawer button and, inside the drawer only, the form's "+ Add
Campaign" (the country page keeps it). Duplication logic is unchanged.
## Buttons no longer look like input fields — ACL-1455

2026-10-01 the owner noted that small buttons and input fields look the same. The
secondary buttons (`.amap-btn`, `.amap-x`, `.acc-btn`) were drawn with the fields'
frame, nearly the same background and the placeholder's grey text. Owner's choice
among three mockups: link-style buttons. They now have blue text and no frame, with
a soft blue background on hover and a focus ring for the keyboard; delete and error
states are red, disabled ones grey. Fields keep their frame — the frame now means
"type here". Primary and other filled buttons are unchanged. One CSS block, both
themes; no markup changes.
## Video pairs keep the post file with a warning when the story cannot be placed — ACL-1476

Owner decision 2026-10-01 (Issue #476) after ACL-1426 went live: two post/story pair
cases no longer hold the campaign as "do not publish".

- `crop_step` — a pair whose wizard showed no Crop step (the single-screen editor walks
  Media → Text → Creative generation → Enhancements; runs e4fd79d26e63, bd7b2f…) and a
  pair whose `_story` file is not in Meta's library (runs a88e3789f7ab, 362762a797c3)
  are warnings `story_not_placed:no_crop_step` / `story_not_placed:not_in_library`
  (`crop_step.warning()`, telemetry `ad_creative_crop` ok=None). The ad keeps the post
  file. In the not-in-library case Original on both cards and Meta AI expansion off are
  still applied and read back; only Replace is skipped.
- Meta's "Replace media for Stories, Status, Reels" opens inside the wizard dialog (step
  row, Close, Save; no Cancel). The way back to Crop is the step row's "Crop", not the
  wizard's Close (which closed the wizard in a88e3789f7ab). If Crop does not come back,
  the step blocks with `crop_replace_picker_not_closed`.
- `meta_dom` — a successful creative step with such a warning adds the ad's warning row
  `<ad>_story_not_placed:<reason> - <ad>: <English line>` (`simple_create.creative_why_text`:
  "Story placement uses the post file: …"); `failure_policy` classifies
  `story_not_placed` as WARNING, so the campaign stays publishable.
- Still blocking: Meta AI expansion left on, `crop_unknown_toggle_on`,
  `crop_vertical_not_story`, `crop_square_changed`, `crop_replace_picker_unscoped`,
  Original not set, `crop_replace_off`.

## Post and Story get the right file in the Crop step — ACL-1426

Owner rules 2026-10-01 (Issue #426): the creative number pairs `_post`/`_square` with
`_story`; the Square card gets the post, the Vertical card the story (Replace) or, without
a pair, the same file; Original on both cards; "Crop and expand (Meta AI)" off.

- `src/fb_ads_rpa/creative_pairing.py` — the table (pair by number regardless of the
  prefix, same media kind, same folder; same prefix wins). A `_story` chosen in the
  Builder with a `_post` sibling puts the post on Square (the ad's media).
- `src/fb_ads_rpa/crop_step.py` — on the Crop step, before the walk's Next: Original on
  each card, expansion unchecked, Replace on Vertical for a pair (library search, tile,
  the picker's own confirm), read-back. Mismatch → named reason (`crop_*`, e.g.
  `crop_vertical_not_original`, `crop_story_not_in_library`, `crop_step_not_shown`), the
  creative step fails with it, no retry, the ad is held for review. Telemetry
  `ad_creative_pair`, `ad_creative_crop`. Switches: `FB_RPA_CROP_STEP=0` (old
  behaviour), `FB_RPA_CROP_REPLACE=0` (pairs blocked with `crop_replace_off`).
- Ads 2–3 in the single-screen editor: the new ad's form gone after the wizard (empty
  Ad section, "Verifying your changes" with the `#100 lead_gen_form_id` preflight
  error) is named `ad_form_gone_after_media` after 30 s instead of 150 polls, and the
  retry loop neither checks again nor opens a second wizard (was ~3 + 3 + 2 min per ad).
- Builder: `/api/creatives` carries `story_label` ("Story: <file>" / "Story: same file,
  Original"), printed under "Ad N" on the preview card. `serve.py` restart needed.
- Review of PR #440 (round 2):
  - H1: every success return of the creative step (`upload` True, the retry loop's
    media check, the three known-file "media already on ad" returns, the known-file
    reuse) first asks `crop_step.outcome()` through `meta_dom._crop_gate`. A Crop
    failure stored by the retry or give-up close-walk, or a pair whose wizard never
    showed Crop (`crop_step_not_shown`), fails the step with that reason (telemetry
    `ad_creative_upload` with `where`) instead of being erased by `set_plan(None)`.
  - M1: the walk recognises the Crop step by its heading "Select media crop for
    placements" as well as by the step row; a single file whose Crop step was never
    handled gets one warning row `ad_creative_crop` / `crop_step_not_shown`.
  - M2: Meta AI expansion fails closed — "AI expansion"/"generative" labels count as
    expansion, a box outside the cards is switched off (`shared:expand_off`), and any
    other checked box or switch on the step blocks with `crop_unknown_toggle_on`.
  - M3: Replace is proven by the picked tile's thumbnail ids on the Vertical card
    (mismatch → `crop_vertical_not_story`; no ids on either side → warning row
    `as_planned_thumb_unconfirmed`, as on the library-pick path).
  - L1: the picker's Done/Select/... is pressed only inside the picker's own dialog;
    without one (or inside the wizard's) → `crop_replace_picker_unscoped`.
  - L4: `ad_form_gone_after_media` and `crop_*` reasons carry an English sentence
    (`simple_create.creative_why_text`) in the step diag `text`.

## Every step of the creative wizard is captured, read-only — ACL-1426 (phase A)

Live runs 04c8c214d2ba and 0bd520418dbe (Facebook_1443, 2026-10-01): after a
library pick the robot walks the Trim → Crop → Text → Image generation →
Enhancements → Translation wizard with its forward button, so the Crop step keeps
Meta's defaults (Vertical 9:16 with "Crop and expand (Meta AI)"), and no capture of
any step after Media existed (the editor page is cut at 4 MB before the wizard).

- While `_walk_creative_wizard` sees the wizard after a library pick or an upload
  (both editors, all ads), each new step is captured before the forward press:
  the scrubbed wizard block in `output/rpa_pages/<run>/NN_wizard_<step>`
  (`wizard_trim`, `wizard_crop`, `wizard_text`, `wizard_image_generation`, …), the
  read step state (step row, current step, headings, buttons, checkbox/radio
  states) in `context.json`. At most 18 per run, on their own quota — the
  failure-capture limit is untouched; no Sentry section is remembered for them.
- One telemetry row per walk, `ad_creative_wizard` (note `<origin>:closed|left_open`,
  diag `sequence`, per-step `at_s`/`s`/`pressed`).
- Read-only: no presses, scrolls or waits added; the press sequence is the same with
  capture on and off, and capture failures never reach the walk
  (`src/fb_ads_rpa/wizard_capture.py`). Machine switch `FB_RPA_WIZARD_CAPTURE=0`
  turns the captures off (the telemetry row stays).

## Ads 2-3 in the single-screen editor: media found, Creating... waited out — ACL-1412

Live run d1755a59e139 (Facebook_1443, 2026-09-30) left ad 2 without media, link
and text and stopped ad 3 at `dialog_open`.

- Before opening the creative, checking the media or setting the destination of
  ads 2+, the robot scrolls the new ad's Media block back on screen (the editor had
  unmounted the ad form, so "Set up creative", the attached media and Destination
  were not in the page). Only scrolling: no presses, no reloads, still inside
  `hold_open_ad`. The media entry used is logged: `ad_creative_upload` note
  `media_entry:<set_up_creative|picker_open|media_on_ad|media_block_*>`.
- Meta's "Creating..." dialog after Create ad is waited out for up to 120 s
  (`META_BUSY_WAIT_S`) whether or not the page answers; any other dialog stops the
  ad at once (`adN_create:dialog_open`). Meta's media picker left over the new ad
  is closed with its own Cancel. `simple_create_more_ads` telemetry gains
  `progress_s`, `dialog.open_s`, `dialog_kind` and `media_picker`.
## Placements pass when Meta no longer offers a placement, and in the single-screen editor — ACL-1445

2026-10-01 campaigns ended "do not publish: placements" on Doc19 and on the tester's
machine although the placements were right. Three causes, each now a bench test
(`tests/test_bench_placements.py`).

- Meta stopped offering "Messenger Stories" on some accounts during the day. The robot
  has to switch it off, and it treated the placement's absence as a failure. Rule
  (`fill_placements`, `_settle_category`, `_CATEGORY_END_JS`): a placement to switch OFF
  that is absent counts as "not offered" only when all of these hold:
  - all five categories are present;
  - its own category (`_SUBITEMS_BY_CATEGORY`) is open;
  - the category's list is scrolled to a proven end: the last row is shown, no row of
    the category is hidden, the inner scroll is at the bottom, nothing is loading, and
    the next category is shown;
  - the list and that proof have not changed for 1.5 s (polled for up to 6 s while
    the end is unproven; rows that appear meanwhile are set at once);
  - every placement to switch ON in that category was rendered;
  - the placement never appeared anywhere in the step (`subitems_seen`).

  Otherwise the absence stays a failure, as before. A tail that never mounted is never
  judged; 8e9acb2 / ACL-1220 recorded "Threads feed" and "Facebook Notifications"
  mounting only after scrolling. A placement to switch ON is never "not offered". The
  step's telemetry line names the not-offered placements (`subitems_not_offered`, note
  "not offered: …"). Read-back still checks every offered placement.
- Single-screen editor (cb854b07857b, 30.09): the open Placements card showed only a
  "Loading..." progressbar, with no "Account controls" to anchor on, and the step
  reported `placements_card_not_found`. The card is now found by its own anchor
  (`data-surface` ending in `adset_placement_static_pgd_section`). Its body is waited
  for (20 s), the card is tagged again once it has loaded, and placements are then set
  and read back there as in the classic editor. A body that never loads is reported as
  `placements_card_loading`.
- Single-screen editor (SA_ARC_All_Video_IPO_35_01.10, tester): the placements list was
  collapsed to "Placements · Included: 7 · Allowed with limited spend: 0 · Excluded:
  13". The counts are not proof of which placements are included, so the summary is not
  accepted. The step opens it and reads the rows back; if it cannot open it, the step
  fails and reports the counts (`placements_summary`). The fixture was rebuilt from the
  screenshot text, as there is no capture.
## The robot finds Meta's "Add text option" next to the text generation section — ACL-1344

28.09–01.10 the second primary text was not added on most video ads
(`ad_copy_second_text: add_control_not_found`, Doc21 four runs in a row, the
tester's machine 01.10 twice). Every live capture of the block has the control:
`#add-bodies-option-button` > `div[role=button]` with `data-surface`
`.../message_field/lib:dco-add-asset-button`, text "Add text option" — the
same in the classic and the single-screen editor (bench captures
cc8fcfa17ae9 01.10 and 3100d06ad51e 30.09). The old finder looked for it by
text only and dropped anything inside a "text generation zone"; when Meta
draws "Advantage+ creative text generation" in the same `message_field`, the
zone grew from that heading up to the parent it shares with the button and
swallowed it. Every failure on 01.10 had `zones 3–7` and the generation
section on the page; every success had no section.

- The button is taken by its `data-surface` (in Meta's slot), and a
  generation zone stops below anything that holds our field's controls.
  Nothing inside Meta's generation section is pressed or counted as ours.
- If Meta redraws the new option box right after the robot marks it, the box
  is taken again instead of failing with `option_box_not_focused` (29.09–30.09
  live, up to two retries; `reclaims` in telemetry).
- Not found still means a warning, not a blocked ad (owner decision); the ad
  creative block is captured once per ad for the next diagnosis.
- Tests: `tests/test_bench_add_text_option.py` on both real pages, as captured
  and with the real 29.09 generation section in place — find, press, type
  text 2, read both texts back. Meta's new box itself is still emulated.

## Finished clean profiles close themselves; a Close profile button for the rest — ACL-1444

2026-10-01. With "Publish all", every finished account left its Multilogin
window open ("Browser left open for manual review"), 0.6–1.5 GB each; on a
tester's laptop 4 of 6 windows were idle, memory 92 %, and waiting accounts
could not start.

- End of a job (`publish_jobs._let_go_of_profile` → `RpaPublisher.finish_job`):
  when every campaign is publishable, the job has no errors, it was not
  stopped, no other job is waiting for the same profile, and the draft is
  saved (fail closed: anywhere but the campaign list — classic `/edit`,
  single-screen `simple_create`, any other page — Meta's autosave settles and
  "All edits saved" must show), the robot stops
  the profile gracefully through the MLX API — `allow_kill=False`, this
  profile only. Only a profile the robot started or attached to over its
  automation port and that still runs the same process (ACL-1320/1388
  markers); a hand-opened window is never closed. Any problem keeps the window
  open as before. The job panel says "Closed the profile — all campaigns are
  ready"; telemetry `profile_closed_after_job` (ok True = closed, False = the
  MLX stop failed, None = kept on purpose; note = why: `kept_problem`,
  `kept_switch`, `kept_unsaved`, `hand_opened`, …).
- Per-machine switch `FB_RPA_KEEP_PROFILES_OPEN=1` keeps every window open
  (old behaviour).
- Dashboard: "Close profile" on a finished job's panel →
  `POST /publish-jobs/{job_id}/close-profile`, the same graceful MLX stop.
  Refused (409) while any job of that profile is pending/queued/running or a
  read holds the profile lock; the lock is held during the stop.
- Profile queue: slots count jobs, released when the job ends (unchanged); the
  memory decision now sees the freed memory once the job releases its slot.
- Tests: `tests/test_a_finished_clean_profile_closes_itself.py` (46);
  `tests/conftest.py` sets `FB_RPA_KEEP_PROFILES_OPEN=1` for all other tests.

## Connect Multilogin issues the token in the right workspace — ACL-1441

2026-10-01. "Connect Multilogin" (Accounts → Connect) asked for the automation
token in the login's default workspace. For a team member whose default is
their own Free workspace, Multilogin answered "403 Request is not allowed",
although the same login may issue tokens in the team workspace that holds the
profiles (seen live: ndays6443 → own Free workspace; KLD profiles in
1ejadmedia, role `user`).

- `src/web/multilogin_auth.py` `sign_in()` now: `POST /user/signin` →
  `GET /user/workspaces` (`workspace_id`, `name`, `role`) → switch with
  `POST /user/refresh_token {email, refresh_token, workspace_id}` →
  `GET /workspace/automation_token?expiration_period=1mo` in that workspace.
  Field names checked against the Multilogin X API documentation (Postman
  collection 28533318/2s946h9Cv9).
- Which workspace: the one the person picked → the slot's remembered one →
  the only one → the only one whose plan has automation
  (`GET /workspace/restrictions` → `automation_available`). Otherwise the
  form shows a picker (name, role, "no automation") and Continue re-sends the
  sign-in with the choice. No token is issued before the choice.
- The slot remembers the workspace in machine settings
  (`MULTILOGIN_WORKSPACE_<slot>`, `MULTILOGIN_WORKSPACE_ID_<slot>`); the
  connection line shows it. The password is still never stored.
- Named errors: "This workspace's plan has no automation — choose the
  workspace with your profiles"; "Your role in this workspace cannot issue
  tokens — ask the workspace owner"; a failed switch names the workspace.
- Every Multilogin call from the sign-in carries a normal browser
  User-Agent (Cloudflare answers 1010 to the python-requests one).
- If the workspace list is unavailable, the old behaviour stays: token in the
  default workspace.

## Ads in the account tree get their workbook numbers — ACL-1395

2026-09-30 on Facebook_6540 (CO_bnc_All_Video_FX_Y_35_28.09) the campaign row had
its workbook numbers and both ads under it showed only dashes. Two causes.

- The account read took the name cell's whole text, so Meta's label came with the
  name: "1741 - Pro Bancolombia Unpublished edits Unpublished edits". Nothing in the
  workbook matched it. The read now takes the name from the cell's own tooltip
  (`data-tooltip-content`, present on every row in the captured Ads Manager pages)
  and strips trailing labels by one list, `META_NAME_LABELS` in
  `src/analysis_agent/account_spend.py`: "Unpublished edits", "In draft", "In
  review", "Draft" — only at the end of a name, whole and exact, never leaving it
  empty. The turn-off lookup compares names the same way. The tree applies the same
  list to readings saved before the fix (`amapTreeName`, a copy kept equal by test).
- Several ads with one name in one campaign used to get a dash. Owner decision
  2026-09-30: each shows the workbook totals for that name once (not multiplied),
  with a quiet "shared by N ads" mark and the tooltip "The workbook cannot tell ads
  with the same name apart; these are the totals for all of them". Campaign rows are
  unchanged; two campaigns with one name keep the dash.

## Every Meta layout the robot has met is an offline test — ACL-1433

2026-10-01 Doc19 placements failed on code that passed the same morning: a Meta
variation, learned only on the next live run. The bench now holds every layout
the robot has met, so a robot change is checked against all of them before merge.

- `tests/bench/CATALOGUE.md` (from `tests/bench/catalogue.json`,
  `scripts/bench_catalogue.py --write`): per robot step every layout seen live,
  with its fixture, test, expected result and status; captures seen but not cut
  are listed with the reason. `tests/test_bench_catalogue.py` fails when a
  fixture is not catalogued, a named fixture/fragment/test is missing or the
  Markdown is stale.
- `scripts/capture_to_fixture.py`: a live capture folder (`page.html`, possibly
  truncated at 4 MB, or `block_*.html`, plus `context.json`) becomes a scrubbed,
  trimmed fixture (named blocks only; ids, `act=`, URLs, e-mails, phones,
  tokens, media file names, campaign and profile names replaced; render ids to
  `syn_N`) checked with the secret scanner's rules, plus an optional test stub.
  Documented in `tests/fixtures/ads_manager/README.md`.
- Harvest of 29.09–01.10 captures: 10 new fixtures (wizard steps of five step
  rows incl. Trim/Crop, Doc19 and single-screen placements, five destination
  layouts and the ad error block, editor gone under the robot, languages chips,
  ad copy without Headline with the first real "Add text option", conversion
  card with a heading button group, default-only Locations, single-screen
  Audience Advantage+ on). Each test runs the robot's own step or reader.
- Live bugs found, kept as strict xfail for the RPA track: Doc19 fails
  placements because Meta no longer offers "Messenger Stories"; the
  single-screen Placements card is not found (anchored on "Account controls").
- Review checklist (`.github/pull_request_template.md`,
  `docs/system/AGENT_CONTEXT.md`): every robot fix adds its live capture to the bench.

No robot code changed.

## The test suite runs in parallel — ACL-1397

2026-09-30. The full suite (3800+ tests) ran one test at a time: 82 min on the
owner's laptop while other sessions shared it, 22–23 min for the test step in CI
per Python version. It now runs with pytest-xdist:
`python -m pytest tests/ -q -n auto --dist loadfile` (CI and
docs/repository/WORKFLOW.md). Locally on the same laptop: 20 min with 8 workers.

- `--dist loadfile`: each test file stays on one worker, so the 80+ files that
  start their own Chromium start it once, not once per worker.
- CI: the hosted Windows runner (private repository) has 2 CPUs, and xdist
  alone left CI at 23–31 min. The suite is now also split into 3 jobs per
  Python version by `scripts/acl_test_shard.py` (every test file in exactly one
  shard, checked by `tests/test_acl_test_shard.py`).
- `test_a_stopped_profile_never_spins_the_robot` reserved a "free" port and
  released it before Chromium took it; under parallel runs another worker got
  it first (ECONNREFUSED, CI 3.13). Chromium now picks the port itself
  (`--remote-debugging-port=0`) and the test reads it from `DevToolsActivePort`.
- `tests/conftest.py` sets `ACL_LIBRARY_REPO/TOKEN/BRANCH` to empty strings in
  every worker, so a machine `.env` with the live team library can never be
  picked up by a test run.
- Fixed waits replaced with waits for the event itself: the build-percent
  layout check (`test_campaign_build_percent_browser`, a known flake) reads both
  boxes in one settled frame; the drawer tests wait for the intercepted preview
  request instead of sleeping 100–500 ms; a publish log in
  `test_meta_campaign_agent` goes to `tmp_path`, not the repository `output/`.
- No product code changed; no test is serial-only.
## A disabled ad account no longer shows as "no warning" — ACL-1391

2026-09-30 the account map showed "no warning" for FacebookDoc20 while Ads Manager
wrote "Account disabled" in the Delivery column of its campaign. Two causes:

- The status read looked only for banner sentences. A disabled account can have no
  banner at all, only the Delivery cell. The robot already recognised that shape
  before publishing (ACL-1313) with its own list of signs, and the two lists had
  drifted apart. The status read now also asks the robot's detector: "Account
  disabled" as a whole Delivery cell reads as `disabled`, "Verification required
  to advertise" as `restricted`. A test fails if the robot learns a kind of block
  the status column has no word for. The help link "Why is my ad account
  disabled?" still reads as nothing. Every sign in every frame is weighed, not
  the first one on the page: a verification banner above an "Account disabled"
  cell reads as `disabled`. Meta's lines come out space-joined, and a broken
  link to the robot's detector is logged once instead of passing silently.
- The last successful status stayed on screen after later reads failed: Doc20's
  "no warning" was from 22.09, and every read after it had failed. The map now
  prints the read date (dd.mm.yy) under the status, and a status followed by a failed read
  is greyed out and marked "not refreshed", with the failed attempt in its tooltip.

No new visits to accounts: the fix applies on the next Read a person asks for.

## The robot closes and reopens a hand-opened profile window when it is safe — ACL-1388

2026-09-30 06:49 UTC a "Publish all" run stopped Facebook_6540 at the start with
`profile_open_by_hand`: its Multilogin window had been opened by hand, and since
ACL-1320 the robot never stops such a window (stopping one once lost a Facebook
session Multilogin had not saved yet). Owner decision: close it automatically, but
only when it is safe.

- `src/fb_ads_rpa/hand_window.py` decides. All must hold: the profile's browser has
  been running at least 15 minutes (`MIN_AGE_S`, the youngest main process decides),
  the profile window is not the foreground window, and there was no keyboard/mouse
  input on the machine for 60 seconds (`MIN_IDLE_S`, `GetLastInputInfo`). Any failed
  read, no process, or not Windows means "not safe". Per-machine overrides:
  `FB_RPA_HAND_WINDOW_MIN_AGE_S`, `FB_RPA_HAND_WINDOW_MIN_IDLE_S`;
  `FB_RPA_REOPEN_HAND_WINDOW=0` restores the old always-stop behaviour.
- `browser.py` applies it at all three hand-opened places (`no_automation_port`,
  `unowned_port`, `mlx_lock`), only when publishing (spend reading keeps the stop).
  Safe: graceful MLX API stop of only this profile (no kill — a failed API stop keeps
  the old stop and closes nothing), wait for its processes to exit, start with
  automation. A start that fails after the close is `profile_restart_failed`. The
  existing login check on the way to the campaigns list stops a logged-out profile
  with `profile_logged_out`, without retries. Not safe: the same
  `profile_open_by_hand` stop and message as before.
- Visible: job panel line "Closed the hand-opened window of <account> and reopened
  it for the robot", telemetry `profile_hand_window` (note = outcome or refusal
  reason, diag = where, age_s, idle_s) and a Sentry breadcrumb with the same data.

## Ads 2-3 in the single-screen editor: media found, Creating... waited out — ACL-1412

Live run d1755a59e139 (Facebook_1443, 2026-09-30) left ad 2 without media, link
and text and stopped ad 3 at `dialog_open`.

- Before opening the creative, checking the media or setting the destination of
  ads 2+, the robot scrolls the new ad's Media block back on screen (the editor had
  unmounted the ad form, so "Set up creative", the attached media and Destination
  were not in the page). Only scrolling: no presses, no reloads, still inside
  `hold_open_ad`. The media entry used is logged: `ad_creative_upload` note
  `media_entry:<set_up_creative|picker_open|media_on_ad|media_block_*>`.
- Meta's "Creating..." dialog after Create ad is waited out for up to 120 s
  (`META_BUSY_WAIT_S`) whether or not the page answers; any other dialog stops the
  ad at once (`adN_create:dialog_open`). Meta's media picker left over the new ad
  is closed with its own Cancel. `simple_create_more_ads` telemetry gains
  `progress_s`, `dialog.open_s`, `dialog_kind` and `media_picker`.

## Updates install only what CI and the publisher vouch for — ACL-1357

Audit S06: the git update gate (`scripts/acl_update_gate.py`, and its PowerShell
copy in `Install ACL.bat`) accepted a release tag that merely contained "success"
and any `/actions/runs/` link, and the packaged ACL.exe trusted `release.json`
(with the installer SHA-256) from the same GitHub Release it downloaded.

- Git gate: the run link must be in this repository and the GitHub API must
  confirm `ci.yml`, `head_sha` = the tag commit, branch `main`, event
  push/workflow_dispatch, completed/success. A fabricated or foreign run is
  refused. A run that cannot be checked (no token, no network) is reported (log +
  Sentry) and, in warn mode, falls back to the old tag check;
  `ACL_UPDATE_GATE=enforce` refuses it.
- Packaged client: `release.json.sig` (Ed25519 over the exact bytes) is checked
  against keys pinned in `src/web/release_signing.py` before the hash is
  believed; an unknown key, a bad or malformed signature, or a signed manifest of
  another tag (or with no tag) is refused and not cached. The owner's public key
  `428a74e4f8e6e616` is pinned (Issue #357); a missing signature is still only
  reported (log + Sentry `kind=update_trust`) until enforcement: `ENFORCE`,
  build var `ACL_ENFORCE_RELEASE_SIGNATURES=true` or `ACL_RELEASE_SIGNATURES=enforce`.
  With a key pinned, CI refuses to publish an unsigned release.
- Installer gate stage `$AclGateEnforce` in `Install ACL.bat` mirrors
  `GATE_ENFORCE`; a test keeps them equal.
- CI signs with `scripts/acl_sign_release.py` and secret `ACL_RELEASE_SIGNING_KEY`
  (environment `release`). Owner steps and the GitHub protection checklist:
  `docs/RELEASE_TRUST.md`.

## The robot builds campaigns in Meta's single-screen editor — ACL-1327

2026-09-26 Meta started opening a new editor on some accounts
(`/adsmanager/manage/simple_create`: campaign, ad set and ad on one screen). The
robot knew only the step-by-step editor, so those accounts stopped. Owner decision:
support the new editor rather than look for a way back to the old one.

- `src/fb_ads_rpa/simple_create.py` recognises the editor by URL or markup at any
  step, scrolls to the Ad set / Ad sections instead of pressing Next, opens the
  collapsed cards and sets the Leads objective inline. The existing card handlers
  (name, budget, conversion, audience, age, locations, languages, interests,
  placements, identity, creative, destination, copy) run inside the one page; the
  draft is kept by Meta's autosave (telemetry `simple_create_draft`). Publish is
  never pressed.
- Named stops: `lead_terms_not_accepted` (a person accepts the Lead Ads Terms),
  `simple_create_layout` (unknown variation, or `FB_RPA_SIMPLE_CREATE=0`),
  `objective_inline` (the Leads objective could not be set on the page), and
  `simple_create_more_ads` — only the first ad is built; ads 2–3 are ACL-1353.
- Shipped in `acl-release-2026-09-29b` (the content of PR #340 through PR #376 and
  PR #378).
- Live check, Facebook_1443, 2026-09-29/30: four campaigns built end to end
  (campaign, ad set, ad 1, draft saved) in 5–21 minutes; the owner confirmed the
  campaign and ad set setup in Ads Manager on 2026-09-30. Because ads 2–3 are
  missing, the robot itself marks each of these drafts "do not publish as is"
  (`simple_create_more_ads` is blocking); the owner accepted closing this task
  on the one-ad result, with ads 2–3 in ACL-1353. On Facebook_9943 no 29.09 run
  got past the campaign name (an SSL error on reload, network trouble before the
  objective, a profile that failed to start); one affected account is what this
  task asked for.

## Sentry events carry the failing page section; a read-only triage digest — ACL-1325

2026-09-26 a new "Suggest an audience" Audience layout on one account broke "Further
limit the reach" and was found only because the run was on the owner's machine: the
Sentry event had step and reason, not the page. Owner decisions 2026-09-26: attach a
scrubbed copy of the failing section — yes; screenshots — no; react immediately; the
digest goes to the owner's Claude chat.

- Blocking-failure and campaign-stop events get `section_<step>.html` (≤ 200 KB): the
  card the failing step works on (plus an open dialog), taken in the page at the
  failure and rebuilt from a whitelist when sent — campaign/account/ad set/ad names,
  URLs, `act=`/`*_id=`, e-mails, phones, 6+ digit runs, tokens replaced; `js_*` ids →
  `syn_N`; text cut at 300 chars. Tag `page_snapshot=section`, context
  `page_snapshot`. Off per machine: `ACL_SENTRY_PAGE_SNAPSHOT=0`. Nothing new on disk.
  Review of PR #328: a failure on the campaigns list no longer sends the whole page —
  the open dialog, otherwise the list region, capped in the page (inside the
  Multilogin browser only; ids/URLs/contacts/tokens removed). A section never goes
  with an event of another run or campaign; profile stops carry none. The page is asked
  with a 5 s bound; a hung tab gives no section.
- `scripts/sentry_triage.py`: new/regressed issues since a cursor, latest event and
  section per issue, grouped by `step:reason`, matched to tasks in
  `config/sentry_triage_map.json`, printed as JSON + markdown. Never writes to Sentry
  or GitHub; `--apply` only records the cursor; section files are saved only into an
  explicit `--attachments-dir` (latest 50 issue folders kept), otherwise the outline is
  built in memory and nothing is written; no token → "skipped", exit 0.
- `docs/system/SENTRY_TRIAGE.md`: the routine (Sentry alert + desktop scheduled task
  every 10 minutes) and the owner's one-time setup. No alert rule or schedule is
  created by the code.

## "Publish all" runs only as many profiles at once as the machine's memory allows — ACL-1321

On the owner's laptop three Multilogin profiles with Ads Manager already used 85–89 %
of the memory and made every step 1.2–2.7× slower (2026-09-25/26); "Publish all" with
six accounts started all six. Owner decision 2026-09-26: the dashboard decides from
free memory, with a floor of one, a ceiling, and a per-machine override.

- Publish jobs now take a place from a profile queue (`src/web/profile_slots.py`)
  before the profile lock. Before each start: nothing running — start (floor);
  `ACL_MAX_PARALLEL_PROFILES=N` in the machine `.env` — exactly N at once, memory not
  asked; otherwise at most `ACL_MAX_PARALLEL_CEILING` (4) and only while free physical
  memory ≥ `ACL_PROFILE_MEMORY_GB` (1.5) + `ACL_MEMORY_RESERVE_GB` (1.5). A profile
  started less than 90 s ago is counted as not yet using its memory; an unreadable
  memory probe allows two. Settings are read at every decision (no restart).
- Waiting jobs are `queued`, start in submission order, and re-check when a job ends,
  when a job is cancelled, and every 2 s (memory can free up without a job ending). A
  job whose profile is busy waits for its profile without holding a place, and takes
  it first when it frees. Cancelling a queued job ends it at once.
- Telemetry: one `job_phase` row `slot_queue` per job — wait time, the memory reading
  and the decision that let it start, and why it had to wait. `GET /publish-jobs/slots`
  shows the current mode, what runs, what waits and the next decision.
- Dashboard: a queued campaign shows a still grey ring with a dot ("Waiting for a free
  slot (N ahead)" / "Waiting for the Multilogin profile"), the Publish-all list shows
  each unfinished account ("queued — waiting for a free slot (N ahead)" / "building
  the draft"), and the account panel shows "queued" with a Stop button.

## A campaign opens within two minutes, even when its tab freezes — ACL-1320

Run `cf563b4ba594` (2026-09-26, FacebookDoc19): the first campaign opened in 19.2,
16.3 and 1.3 minutes in three runs on the same profile process. For about 14 of the
19 minutes the campaigns-list tab did not answer at all, and the robot sat in calls
that have no effective timeout — `locator.count()`, `is_visible(timeout)` (Playwright
ignores that timeout), `page.evaluate`, CDP `send` — while the stall guard, checked
only at the start of an attempt, fired at 108 s and 224 s instead of 60 s. The
workspace hypothesis (a profile running from the inactive Multilogin workspace) was
ruled out by the log: the cause is a frozen renderer of a long-lived tab.

- Opening a campaign has a hard budget (`meta_dom._open_campaign`): about 45 s per
  round while nothing is visibly loading, 120 s in total. A round without the
  objective dialog goes back to the list and presses Create again (no more 75/180-s
  rounds and no reload on this path); while "Loading creation" is visibly spinning on
  a tab that answers, the round may use the rest of the budget. On the third round,
  or after the second "tab did not answer", Create is pressed in a fresh tab of the
  same profile (the frozen tab is closed); if the fresh tab does not answer either, the
  campaign stops with `profile_unresponsive`, and the publisher restarts the profile
  once through the MLX API with the token of its own workspace (A = Inhouse, B = KLD)
  and retries the campaign. Attaching to an already-open profile checks its tab first
  and does the same. Never a plain browser. Telemetry: `campaign_open_budget`,
  `fresh_tab`, `profile_restarted_unresponsive`.
- Every wait on the list asks first, with a driver-enforced 3-s timeout, whether the
  tab answers (`_tab_frozen`); page reads go through `_eval_bounded`. A frozen tab
  hands over to the stall guard at once, and the guard itself, the step log, the
  screenshot and the window put-back never open a CDP session on a frozen tab
  (measured on real Chromium: `new_cdp_session` on a hung renderer blocked 197 s).
- The objective wait gives a woken tab 18 s of fresh time, counts a slow poll as a
  busy page rather than an empty one, and hands a tab that twice did not answer back
  to the budget.
- The campaigns list must show a visible Create and no route spinner within 30 s of
  the goto, else it is reloaded once (`campaigns_list_ready`); the tab is woken before
  the first Create without bringing the window forward — it stays parked off screen
  (decision of 2026-09-19); the guard's reload re-applies the throttling fix.
- A stall leaves evidence: a PNG (bounded Playwright path only), a page capture and
  the tab's `JSHeapUsedSize` / `Nodes`, at most four per run (`stall_evidence`).

Carried from the final review of PR #314: a parked window that was later widened is
still recognised as our parking (the spot is remembered), so its off-screen place is
never taken for its home; the second wrong-ad check after re-reveal and the
"name field unreadable → still type" path are pinned by tests; a failed ad-name step
no longer also fails that ad's copy with `wrong_ad_open` (the copy is checked against
the name actually in the field); an exception from building a job's drafts reaches
Sentry like one from publishing, and the `job_exception` tags are tested; the test
telemetry guard proves the journal is temporary before the first write; Home computes
the workbook's activity once per workbook revision, and "A, B is placed in a country"
reads "A, B are placed in countries".

After the live run of the candidate on 2026-09-26 15:21–15:57 UTC (new accounts
Facebook_1443, _6540, _9943; the build was pulled back to the released one):

- A stopped profile no longer spins the publish thread. On a gone tab every
  Playwright call fails in milliseconds; the liveness probe answered "could not ask"
  and the wait loops went round again with the GIL held until the dashboard stopped
  answering. `page_liveness` now says "the tab is gone" (closed page, disconnected
  browser, or a closed-connection error seen once), the objective wait and the campaign
  opener end with `browser_closed` at once, and no poll round is shorter than its step.
- A Facebook login page (`profile_logged_out`) and a broken proxy (`profile_network`:
  `ERR_SOCKS_*`, `ERR_PROXY_*`, `ERR_TUNNEL_*`, `ERR_CONNECTION_*`,
  `ERR_SSL_PROTOCOL_ERROR`, a Chrome error page, three failed navigations or a recent
  network error of the same profile) are diagnosed before any fresh tab or restart and
  stop the account's job with a message for the operator; a failed MLX restart is
  `profile_restart_failed`. Only a genuinely unresponsive tab gets a fresh tab / restart.
- A profile opened by hand (no automation port, not the robot's own Mimic process) is
  never stopped: the job fails at once with `profile_open_by_hand` — "Close its window
  (so Multilogin saves the session), then press Publish again."
- Meta's onboarding tour ("A streamlined way to create campaigns", pager "1 of 3") is
  closed by its own X only, never Next; Meta's new single-screen editor
  (`/adsmanager/manage/simple_create`) stops the campaign with `simple_create_layout`
  instead of failing later.

Independent review of PR #323 (request-changes) addressed: a round no longer cuts a
slow "Loading creation" (once loading was seen, only idle time after it or the budget
ends the wait) and the last Create of a round gets at least 25 s; 120 s is a hard
ceiling (steps inside the open read its deadline); `profile_network` is decided from
facts of the current tab, and from history only with two unresolved errors after the
last successful navigation off a normal Meta page; a busy tab is kept (5-s probe,
consecutive failures, a 10-s confirmation before a fresh tab); a slow goto in a fresh
tab keeps the tab; the tour is recognised by its own text and never inside the editor;
after a failed name step only our name or "New Leads Ad" is accepted; the robot-profile
mark needs a port owned by the profile's process; an attach-time restart failure is
`profile_restart_failed`, attach-time stops reach Sentry; no profile-id prefix in
telemetry.

## Sentry receives only real campaign failures — ACL-1318 (phase 1)

Every telemetry row with `ok=False` used to become a Sentry event, so the list of
issues was dominated by diagnostics that are not failures of a campaign
(`advantage_plus_off: still-on`, `click_target_covered: silent`, `create_took`,
`conversion_website_pick`, `locations_open`, per-attempt rows, `ad_level_summary:
silent`) and real ones such as `ad2_copy: copy-fields-not-revealed` were buried. Now
`src/fb_ads_rpa/sentry_signal.py` sends an event only for (a) a hard failure that ends
a campaign attempt (one per attempt, `failure_kind=campaign_stop`) and (b) each
blocking failure of a campaign's final result (`failure_policy.split`, one per failure,
once per campaign, `failure_kind=blocking`). An exception that ends a publish job's
work (caught in `publish_jobs._run_rpa`) is sent with its stack through the same
scrubber (`failure_kind=job_exception`); before this it reached no one. Each
event is titled `step: reason`; the reason is the machine token inside the result text
(`(copy_fields_not_revealed)`, `…:row_not_found`), else a known kind, else the reason
the step's telemetry rows gave, or that of an explicitly listed helper step
(`conversion_website` ← `conversion_website_pick`, `adN_create` ←
`create_additional_ad`). The fingerprint is step without the ad number + reason, so
campaign names and numbers never split an issue. The event carries campaign, account
label, run id, job id, attempt and the scrubbed diag of the step's last telemetry row.
Everything else stays in local telemetry. Replaying the 25.09 telemetry: 77 events
become 18.

## Each campaign in the builder shows where its build is — ACL-1315

While campaigns were being built, the only report was the job list at the bottom of
the builder drawer, and after a dashboard restart it kept saying "running". Now every
campaign sent to a publish job shows a dot in place of its readiness sign: grey and
pulsing while it is built or waits for its turn, orange and pulsing when the build has
been silent too long or has hit something only a person can fix (account restricted
by Meta, Lead Generation terms not accepted, all retries used up), solid orange when
the campaign was built with blocking errors or not built at all, green when the draft is
ready ("Publish was not clicked"). A job the server no longer knows (404 after a restart) becomes an empty
ring without a pulse — unknown, not running. Jobs are remembered in localStorage, so
the dots come back after F5.

The facts come from `GET /publish-jobs/{id}/progress` (`src/web/publish_progress.py`):
the campaign's result, the robot's last step from the tail of `rpa_telemetry.jsonl`
(512 KB read per poll) and how long the job has been silent; the page decides the
colour. Rows count only for their own job: every telemetry row written by a job's
thread carries the job id, rows of another job are skipped even when the campaign
name is the same, and rows older than the job never colour a campaign. "Silent too
long" is 3 minutes up to the audience step and 7 minutes from placements on, where a
creative upload legitimately takes up to about six (25.09: 370, 356, 329 s). The dot
key on the page is account + name, so same-named campaigns of two accounts do not mix.

## The live robot ships: port of the live branch and ACL-1313 — ACL-1284

The robot that has been building the test campaigns since 2026-09-17 ran from a
separate branch (`local/live-2026-09-19`) on the owner's laptop, not from `main`.
This port merges that branch, together with the ACL-1313 hardening
(`codex/acl-1313-six-campaigns`), into a branch cut from `main`, so that buyers get the
same robot the owner has been watching.

What ships. The live robot's waiting and recovery: a stuck Meta load, a Chrome error
page or an editor block that never rendered is reloaded and retried instead of
failing the step; the objective dialog, the device section and the ad text field are
waited for as long as Meta is visibly loading. The audience: collapsed Locations and
Languages rows are opened by hover, their arrow, Enter on the row button or a click on
the value, with the target scrolled into view first and never clicked through a panel
that covers it; a country row far below the window is scrolled to before its Close is
pressed; interest groups are re-read until Meta has drawn them. The ad level: the text
is pasted whole, healed when the editor is blocked or loses its tail, and the
destination is set before it; the ad-set row is found in the editor tree and Create no
longer lands in the left menu. Pacing between actions is roughly halved
(`FB_RPA_SLOW_PACING=1` restores it) and the profile window can live off screen or on a
chosen monitor. ACL-1313 adds the fixes from the six test campaigns of 2026-09-24/25: a
blocked ad account stops its campaign, banners are closed by their own X, a minimised
profile window never hangs the run, a language Meta preselected counts, media Meta
carried into the next ad is not "no media", and success-path screenshots are opt-in.
The dashboard's period picker closes on Esc and on an outside click (`9c211c5`).

The second merge of `codex/acl-1313-six-campaigns` (up to `c8d9d42`) added: a busy
tab says why Publish does nothing (`c8d9d42`); a "Turn off ad blocker" modal or a
"connection lost" toast is closed and the page reloaded (in the editor only with "All
edits saved"); an editor block reading "component failed to load" is healed by a
reload and the "Extensions / Site links" window is closed by its Cancel, never Save;
Meta's route spinner (`AdsPERouteLoadPlaceholder`, no "Loading" text) counts as
loading; a placements category that Meta collapses again is reopened; and media Meta
already shows is confirmed on the ad itself whatever step the wizard is on
(`c27ee46`). A blocked ad account (`account_blocked`) is never retried. Two
environment variables: `FB_RPA_SHOT_ALL=1` brings back the success-path screenshots
and page captures, and `FB_RPA_WINDOW_LEFT` / `FB_RPA_WINDOW_TOP` park the profile
window at a chosen place (default: off the left edge of the screen). The live
`read_back_by_label` bypass of the age read-back is removed (it confirmed the age by a
number from a neighbouring field, ACL-1250); the Age reader treats "Use as a
suggestion" as part of the Age field (`dbaa58d`). `enrich_draft` does not force a
second library pull within 60 s of the previous one (`LIBRARY_FRESH_S`). Account spend
reads a campaign's ads once the tree list has settled and captures the page when the
links are ambiguous (`c0fd8e4`).

Review of PR #314 fixed in the same port: a profile window parked off screen on
attach is never maximised onto the owner's screen and is minimised again at the end,
each step on its own; screenshots ask the window (not the document, which focus
emulation keeps "visible") whether it is minimised and never call the unbounded CDP
screenshot on one; a reload on the second or third ad reopens that ad before it is
named; "Start authentication" stops the campaign only next to "Review N error" or the
code #3858385; tests no longer write into the live telemetry journal. From the live
runs of the candidate: a collapsed Age row is opened by its own row and an open Age
field is never collapsed by the old header-click fallback (run `5e29e66da497`); the
last country's disabled X still counts as its row; an already selected "Further
limit" radio is not a failure; the last Create of the objective retry gets a full
wait; the ad-set naming-template dialog is cancelled; `objective_wait` says what was
loading; and a wait longer than 60 s wakes the tab and reloads it only when it is
stuck (`stall_unstuck`, once per step, never on the second or third ad). Re-review:
a window minimised mid-run keeps its real home, and a home that is exactly our
parking spot is replaced by a visible point (0, 0); any other off-screen position is
taken for a monitor to the left or above and kept.

What does not ship. ACL-1311 (Multilogin Team access, PR #312) is reverted in the port
until the two-machine token check.

Owner decisions of 2026-09-25 this follows: one PR instead of four slices (PR #299 is
absorbed); in `meta_dom.py` the live fallbacks are kept and the ACL-1250 / ACL-1225 /
ACL-1226 guards from `main` are applied on top of them — every fallback looks for its
target only inside the field its label belongs to, the country summary must match
exactly, and the age is read inside the Age field; the media library is variant A
(videos with the yellow triangle are accepted, decision of 2026-09-24) with two
guarantees kept as tests: a different file is never "our creative", and processing
that never ends is a failure; tag and release once `main` is green.

Two things had to be adjusted to keep those decisions true on the live pages. The Age
reader from ACL-1250 returned nothing on the live layout (two "Age" labels, and
"Minimum age" / "Maximum age" labels between the label and the values); the live
robot had never read it either — all 162 ages of 2026-09-19..25 were confirmed only by
a bypass that the guard removes. It now tries each label on its own and treats labels
that name a part of the same field as part of it (fixture cut from the 2026-09-24
run). And three gaps in the live media path broke the first guarantee: a similar name
("2012_story.mp4" for "2012.mp4") counted as ours, a tile selected before the robot
arrived was never compared by thumbnail, and the outer upload retry turned a refusal
about the ad's own media into success. The media tests written for the strict #238
variant were rewritten for variant A; where the live code differs by design, the test
says so.

Approved by the owner on 2026-09-25 and fixed in the port as well: the library's
Account tab (`aria-selected=true` whenever it is open) no longer counts as a selected
tile — it made every undo after a pick that did not take look dirty, the likely cause
of the live `library_pick_left_selection` refusals; a library grid that is not on
screen reads as "unknown", so an undo after a click without a visible grid never
allows an upload on top; and "Video rejected" on the ad's media is a failure
(`media_rejected`). An unreadable Media state stays non-failing, since media presence
is checked separately.

## Multilogin is connected in the dashboard, not in the installer — ACL-1303

The wizard no longer mentions Multilogin at all. Setup is six steps instead of seven,
finishes without a token, and never writes one; the person connects in the dashboard,
on the Accounts screen, when they sit down to work. The Readiness and Finish screens
say so, because without that connection the robot cannot open a profile and the first
Publish dies on "TOKEN_A is not set".

What sent the step back out of the installer was its own verification. On the owner's
machine, with a token the robot had been using all week, it answered "Multilogin
returned HTTP 403". That turned out not to be Multilogin: the wizard checked through
`urllib` with no `User-Agent`, and Cloudflare refused the request before it arrived
(error 1010). With an ordinary header the same call returns 401 — meaning both stored
tokens are dead, although the token itself says it is good for another two weeks.

So Multilogin appears to invalidate an automation token when the same workspace signs
in again, and the team shares one login. Ten installs in a row would have left exactly
one person — the last — with a working robot, and the other nine would have found out
days later, on their first campaign. A dashboard that connects on demand survives that:
whoever was knocked out signs in again, sees the result on the spot, and knocks out
whoever connected before them, which is no worse than the account allows.

The rest of this section is how the step got here before it was removed; the machinery
it describes is gone from the wizard, and the sign-in itself lives on in
`src/web/multilogin_auth.py`, where the dashboard uses it.

### Before that: the installer asked for a Multilogin sign-in, not a token nobody has


Walking a clean install from a published release on 2026-09-24 stopped at step 5 of 7:
the wizard asked for a "Multilogin access code". Those are not handed out — whoever
signs in obtains one — so a new campaign manager has nothing to type there and no way
to get it. Meanwhile the dashboard, one screen later, already knew how: sign in with a
Multilogin email and password, receive an automation token, store only the token.

The owner never hit this because his token was already in the machine settings from
earlier work; it took walking the install as a new person to see it.

The step now asks for the email and password, signs in, and keeps the token. Pasting a
token is still there, clearly as the second option, for anyone who was handed one. The
password is used for one request and is cleared from the field as soon as the token
arrives; nothing writes it to the machine settings, and `machine_config.py` has no
notion of a password at all.

Pasting did not work in the wizard's fields. Tkinter binds paste to the Latin letter
"v", so with a Russian keyboard layout the event carries "м" and the binding never
matches — and there was no right-click menu either, leaving nothing but typing the
address by hand. The whole team types in Russian. The shortcuts now key off the
physical key (Windows keycodes for A, C, V, X) rather than the letter, and a right-click
menu offers Cut, Copy and Paste.

Three things the owner found while walking the built installer, all on the same screen.
The two accounts are named the way the dashboard names them — Inhouse and KLD, from
`mlx_instance_labels()` and overridable through `ACL_MLX_LABEL_A`/`_B` — rather than
carrying a second set of names ("Main", "Second") for the same two things. The
paste-a-token fields are hidden behind "I was given an access code instead": minting a
token requires being the workspace owner, so pasting one is the rare case, and showing
the fields to everyone made the step taller than the window. And the window's Next and
Back buttons were packed after the page body, so on a laptop they were squeezed off the
bottom and the person was stuck with no way forward; the footer is now reserved first
and the default window is taller.

Signing in lives in one place now (`src/web/multilogin_auth.py`) instead of two: the
wizard runs before the dashboard exists, so it cannot call the route, and a second copy
of the same logic is a thing that gets fixed once and forgotten once. The MD5 the
Multilogin API requires, and the address of that API, are stated once.

Review found one real defect in the first version of this fix, on the very machine being
set up: signing in to one account marked **both** slots verified. A typo sitting in the
second account's box would then have been written to the machine settings as a working
token, under a green "verified". Only the slot that just signed in counts now; the other
still has to be tested. Two more branches — a refused sign-in, and a sign-in that yields
no automation token — had no test behind them, and deleting either left the whole suite
green while the wizard finished "ready" with no token at all and the first Publish died
on "TOKEN_A is not set". Both are pinned now, in the wizard and in the dashboard route.

Two more things the same screen was getting wrong. Slot A and slot B are two different
Multilogin accounts — here Inhouse and Agency — and both fields read "Multilogin access
code", the second distinguished only by "(optional)"; they are now named. And signing in
is not the same permission as being allowed to mint an automation token: only the
workspace owner has the second. A team member's correct password gets through the first
step and no further, so the wizard now says exactly that and points at the owner,
instead of reporting a success that leaves the robot unable to open a single profile.

## A browser test that passed while the code it covered threw — ACL-1296

The Playwright fixture in tests/test_country_refresh_review.py built its page from a
slice of report.html that ended at `amapMoney`, so `amapSplitNote` and
`amapApplyReading` were never in it. When a test drove a successful country split,
`amapRefreshSplitNote` threw `ReferenceError: amapSplitNote is not defined`, its own
`.catch` swallowed it, and the test stayed green — the path it existed to cover never
ran once. On the real page the function is defined, so nothing was broken for anyone
using the dashboard; what was broken was our evidence that it works.

The slice now ends at `amapPaintTree` and the fixture stubs the two functions beyond it
(`amapPaintTree`, `amapSpendFailed`), which this file does not test. Ten checks that
used to search the source text for phrases — "does the function body contain
`theirs === ours`" — now execute the code instead: the note after a resumed read
("countries read for $10.00, not the $41.50 above"), equal amounts producing no
accusation, half a cent counting as no difference the way the re-read rule counts it, a
never-read / running / failed split saying nothing, a split that does not remember its
spend saying exactly that, the refresh rewriting the note exactly once, a reading that
is still running leaving it alone, and both rows of a two-country account carrying the
same note. Breaking the repaint on purpose turns five of them red; the source greps it
replaced stayed green through the same break.

Review then mutation-tested the result and found four properties that no check could
fail on: that a finished split refreshes the note at all (breaking the call left the
tooltip explaining the old money forever — the ACL-1288 symptom, silently restored),
that the two pollers hand on the split they received, that the server half compares the
amounts as written rather than as numbers (with numbers, an account at 41.502 against
41.50 is accused of a lag the rule deliberately ignores), and that the refresh walks
every row of its account and no other. Each is now pinned, and each mutation turns
exactly one test red.

Fixing that surfaced a real drift: the server writes a single-day reading as one date,
while the rebuilt title always wrote `from…to`. The old implementation preserved it by
accident, because it kept the existing text and only replaced the tail. Building from
data made the tooltip change under the reader on a reading of the same dates, so
`amapReadTitle` now writes one day as one day.

`amapRefreshSplitNote` also stopped rebuilding the cell's title by splitting the live
one on `' · countries '` and now builds it from the reading it already holds, through a
shared `amapReadTitle`. Splitting on a separator the template writes couples the two
across a change either one can make alone.

## The country split no longer lags one press behind the money — ACL-1288

ACL-1282 decided whether to read the country split at the moment the spend read
started, which meant comparing against the *previous* amount. The press on which the
money actually changed read the new spend and left the split alone; only the next press
noticed. On finished dates nobody sees it — the first read takes both — but on today's
dates the screen showed a fresh spend beside a breakdown explaining the old one, and
looked perfectly consistent doing it.

The decision now travels with the finished reading: `/account-spend/status` returns
`plan` when the reading is `ok`, and both the row and the "Read all spend" queue use
that instead of an answer from the POST that started the read. `/account-spend/read`
no longer answers about the split at all — there is nothing to compare at that moment,
because the record it writes says "reading" and carries no amount. While a read is in
flight no decision is made, which is the same rule stated once instead of twice.

Moving the decision to the status route made a reload capable of building a report on
its own: `amapResumeReadings` resumes a read that was in flight, through the same poll,
and would have acted on the plan it now receives. Reports inside a live ad account are
something a person asks for, so the poll carries a `pressed` flag and only a press
starts the split; a resumed poll shows what was read and stops there.

The decision is also computed from the reading and split the route already has in hand
instead of reading both stores a second time. That removes a doubled read on a poll
that runs every three seconds, and a real race: between the two reads a new press could
land, and the plan would then be computed against a "reading" record with no amount —
the same "decided against a different reading than the one on screen" fault this change
exists to remove.

The account row's reading tooltip now says which spend its country split explains, and
says so plainly when that is not the amount above it — from the server on page load and
from the same poll afterwards, because the live repaint rebuilds that cell and would
otherwise wipe the only notice on screen. Both halves compare the amounts as they are
written, which is the rule that decides whether to re-read them (to half a cent), so the
screen cannot accuse itself of a lag the rule ignores.

Measured over five presses on a single-country account with the money changing on the
fourth: the split is read on press 0 (there is none yet) and on press 3 (the amount
differs), and on no other press. Before this change it was read on press 0 and press 4
— one press after the money moved.

## The tree name gets its own line where eleven columns do not fit — ACL-1277

The remaining half of ACL-1277: on a laptop with the Builder drawer docked open the
campaign name in the tree had about 91px at 1280 and 115px at 1366. Measured with the
real fragment: the ten columns other than the name need 660px by their content alone,
while the table gets 582px at 1280 and 668px at 1366. There is no width to
redistribute — the table does not fit its own contents, and the account row is
squeezed whatever the tree does.

Owner's decision (2026-09-23), choosing between hiding the derived columns and moving
the name: hide nothing. Where the name column is narrower than 210px — which leaves the
name under about 134px once the caret, the level mark and the on/off switch have taken
their share — the tree row puts the name on its own full-width line and the numbers on
the line below.

The numbers on that line do not keep the columns. The first attempt did, and review
caught what that means with honest cell padding: every numeric cell had about 2px of
text room and rendered as "$…", "1..", "6..". Which header such a number stands under
does not matter, because at that width the header row itself reads "S… A… L… F…". So
the second line lists the numbers in order, each with its own label — SPEND, META
SPEND, LEADS, FTD, CPL, CPA, CR, DELIVERY, META — and a cell with no value is not
shown at all, because "CPL" alone promises a number that does not exist. The workbook's
"—" counts as no value here: an ad usually has no workbook row of its own, and the line
would otherwise read "SPEND — LEADS — FTD — CPL — CPA — CR —". In the single-line
layout the "—" stays, because there it sits in its own column and costs nothing while
saying "we looked and found nothing". The indent belongs to the whole row, so an ad's
numbers sit to the right of its campaign's: it is the only thing that says which row a
numbers line belongs to. The labels
come from `data-label` through CSS and never exist in the single-line layout, where the
word is already in the table head.

A workbook that could not be read now says so in words, once per tree, instead of six
dashes per row: with the dashes hidden, a broken pipe looked exactly like "this row has
no workbook numbers", and the reason lived only in the tooltip of a cell that is no
longer there. The stacked row is variable-height by design — about 28px with nothing to
show, 40px with Meta's numbers and about 55px once the workbook numbers arrive, against
34px in the single-line layout — so an open tree reflows a beat after a reading lands.

The switch is made from the measured column, not from the window width: the width is
eaten by the sidebar, the docked drawer and the country block's own padding, none of
which the window knows about. The Builder drawer is now listened to as well
(`acl:builder-drawer`): it widens the page with its own padding and fires no `resize`,
so the tree kept the widths measured before it opened and its numbers ran past the
right edge of the table — the exact case this ticket is about. The class goes on the
whole tree, so ads drawn later — when a campaign is expanded — get the same layout.
Above that width the row stays a single line, columns and all: the extra height is not
free.

The test fixture was measuring a table that was not the product's: it put widths on the
cells and left them the browser's 1px padding, while the page gives every cell
0.42rem/0.85rem and the tree copies that padding to both sides of its own cells. Every
width in this 93-test file was therefore 26px per cell too generous — which is how the
"numbers keep their columns" version looked acceptable. The fixture now builds the
template's `<colgroup>` and applies the page's own cell padding.

Measured after the change at 582px (honest padding): the campaign name box goes from
91px to 506px and the ad's from 75px to about 490px, and every number is readable in
full. At 982px the layout is untouched, columns aligned as before. Six tests in
tests/test_the_account_tree_on_screen.py cover the switch, that every number says what
it is and that empty ones vanish, that the labels are the table head's own words, that
they stay invisible in the wide layout, the untouched wide layout itself, and ads
expanded after the layout was chosen.

## One button reads the account: spend always, countries when needed — ACL-1282

The account row had "Read spend" and "Countries". Both asked the same account about
the same period and each one opened it separately. They are now one button. It reads
the spend, and then, in the same profile session, the country split only when the
split would answer something the spend does not: the account is linked to more than
one country, there is no split for these dates, or the stored split is older than the
spend reading. Otherwise nothing else is touched — the split builds a report inside
Ads Manager, and that price must not be paid for every single spend number.

The decision is made on the server (`country_split.why_split_is_needed`, called from
`_split_plan`) and travels back with the reading, because the page has neither the
account links nor the two stores. It is taken *before* the spend read starts:
`start_read` replaces the stored reading with a "running" record that carries no
amount, so a decision taken after it has nothing to compare and would skip the split
exactly when the money moved.

Staleness is about the numbers, not the clock. Each split records which spend reading
it explains (`spend_at`, `spend`, `spend_currency`), and it is re-read only when that
amount or currency has changed. The first version of this change compared timestamps
— "the split is older than the spend reading" — and never settled: a press that read
only the spend still stamped a new time on the reading, so the next press called the
split stale and built a report. Measured by review: three Ads Reporting reports per
six presses on a single-country account with nothing changing. Re-reading the same
amount now changes nothing; a changed amount brings the split back, including an
"empty" split once money appears. Splits stored before this change do not say which
spend they explain and count as stale — read once, then settled.

The account's country count no longer decides on its own. It decides where there is
nothing to compare: with no successful spend reading for these dates, an account under
more than one country takes the split straight away, because its total says nothing
about where the money went. With a matching spend reading it is left alone — the same
report would give the same answer. (The issue's wording said "more than one country"
always needs a split; kept literally, one "Read all spend" run would build a report
for every multi-country account, every run, forever — five of fourteen accounts sit
under two countries.) Countries are counted the way the map displays them, so "KW" and
"Kuwait" are one country and not a permanent multi-country verdict.

"Read all spend" follows the same rule per account, inside the same queue: the
account is open now, and a second pass would be a second touch of a live account.

A failed split no longer discards a good spend reading: the shared button returns to
"Read spend" and the failure appears in the reading cell as "countries failed" with
the reason in its tooltip. It is rendered from the server too, so it survives a page
reload, and the country totals are refreshed even after a failure — a stale total
next to a failure message would be a number that no longer exists.

With two buttons instead of three the actions column drops from 19% to 13% and the
name column gains those 6%: 28%. In tree rows at 1280 with the Builder drawer docked
open the campaign name box goes from about 65px to 91px (the ad's from 49px to 75px);
at 1366 it is 115px. At that narrowest width the two buttons still wrap onto a second
line, exactly as the three did before. That is better, not solved — ACL-1277 keeps the
rest, and the next step there is a tree grid that drops the trailing button column,
which tree rows never use, in favour of the name.

A failed split shows the reader whatever the reading wrote, and several of those
sentences are still Russian (they pre-date this change, which is what first puts them
in the account row). Only the orphaned-reading text is translated here; the rest is
ACL-1287.

## Account tree reads cleanly: name, Meta result, column widths — ACL-1275 / ACL-1277

Three display problems in the tree the owner reported on 2026-09-22. Long campaign
and ad names wrapped onto a second line; they now stay on one line and end with an
ellipsis, with the full name in the tooltip. The "Setup" column means "is this
account ready" on the account row but carries Meta's own result on tree rows; the
tree value is now labelled "Meta" and its tooltip says whose number it is, so the
two are not read as the same thing. The trailing button column, which tree rows
never use, was the widest column (23%) while the name had 19%; widths are now name
22%, Setup 9%, buttons 19%, and "Remove" is the "×" control; no numeric column was
narrowed. Measured at 1280, 1366 and 1920 with the real fragment and the Builder
drawer closed: rows and the three buttons stay on one line, and the name column
gains 29px at 1280 and 49px at 1920.

With the Builder drawer docked open (400px) the table is 582px at 1280 and 668px at
1366; the name then shows about 7-10 characters, and the account row's buttons wrap
to a second line exactly as they did before this change. Eleven columns do not fit
that width; the case is not solved here. ACL-1282 (Read spend and Countries merged
into one button) frees the next chunk, and a tree grid of its own is the fallback if
that is not enough. With the drawer open the "Meta" source label hides itself so the
number it labels stays visible; the source remains in the tooltip.

Two ads under one campaign showing the same name is real account data, not a read
bug: Meta's own embedded structure for FacebookDoc19 lists distinct ad ids with
identical names (2 in GMBL, 3 in Day). The existing "—" with "several ads share
this name" stays as designed.

## Latest read shown, marked, when the dates on screen have none — ACL-1271

The account map showed a Read result only for exactly the period on screen: open
1–22 September after reading 1–21 and the row said "—", "0/1 spend read", with no
tree. Now, when an account has no reading at all for the dates on screen, the row
shows its latest successful reading for other dates: muted and italic, with those
dates under the amount and in the tooltip ("not the dates on screen"), and the
campaign/ad tree is painted from it with the same note in its heading. Such amounts
are not added to the country total and not counted in "N/M spend read". A failed
reading for the dates on screen keeps its "failed · retry" and shows the marked
fallback under it (owner's decision: one failed attempt must not hide the numbers and
the tree); a running reading is shown as before. Read spend / Read all spend read these accounts for the dates on screen as usual.

## STAGE badge and "not on stage" count in the header — ACL-1267

Owner's decision (2026-09-22): the process stays as it is — working branch -> stage
-> main, and campaign managers get updates only from a release tag on main. The
dashboard run from source is the version the owner works on, so its header shows a
STAGE badge with how many changes in it are not on the project's `stage` branch yet
("+119 not on stage"), and the browser tab title starts with "STAGE ·". Commits are
counted without merges and without copies already on stage by the same patch; the
project remote is found by its URL, and the count is refreshed by a background
fetch every 10 minutes, so rendering never waits for the network. If the count
cannot be determined the badge says "stage unknown" with the reason in its tooltip.
Packaged builds (what campaign managers run) show no badge.

## Read buttons say what they read — ACL-1266

Account managers read the map's "Read" buttons as "connect the account". On the
owner's decision the buttons now name the action: "Read spend", "Read all spend",
"Read all spend in <country>"; Read all while busy says "Reading spend N of M…"
(the per-account busy label stays the short "reading…" so three buttons still fit
the actions cell at 1280–1366px), and the country counter reads "N/M spend read" both from the
server and after a read in the page. "Connect" was rejected on purpose: the
button reads spend for the dates on screen, and "connected" already means the
account/profile link. Labels only; behaviour unchanged.

## Workbook numbers per campaign and ad in the account tree — ACL-1256

The account row shows spend, leads, FTD, CPL, CPA and CR from the stats workbook;
the tree under it (campaigns and ads read from Ads Manager) showed only Meta's own
spend and results, pushed to the right edge. Now every tree row stands under the
account columns: Spend (workbook), Account spend (Meta), Leads, FTD, CPL, CPA, CR
(workbook), Status (Meta delivery), Setup (Meta result). Column widths are taken
from the account row itself and follow window resizes.

Numbers come from `/account-attribution`: the same selection as the account row
(country, workbook alias, period) and the same formula, so campaigns add up to the
account row (verified on Doc20, Doc19 and Doc21). A campaign is the workbook's
`Adset Name`, an ad its `Ad Title`; names are matched with whitespace collapsed.
Rows the workbook does not know, or that share a name with another row (e.g.
several ads with one name in a Doc19 campaign), show a dash with the reason in
the tooltip, never guessed numbers.

## Country-attributed read part without noise labels — ACL-1264

The same cell's `in <country>: …` part (spend the accounts attribute to the
country, acl-357) now follows ACL-1258: amounts via `fmt_summary_amount`, no
`currency unknown`, no account names. Sign-only amounts from different accounts
are still not added up; the reason stays in the value's tooltip.

## Country read summary without noise labels — ACL-1258

The collapsed country row showed read totals without a currency code as
`currency unknown 1,044.82 (FacebookDoc20 - Mios Darwiti)`. On the owner's request
the country summary now shows only the amount: a 3-letter code or Meta's own sign
stays (`KWD 7.00`, `$1,044.82`), otherwise a bare number. Such amounts are still
never added together and stay separate values. The per-account cell keeps its
`currency unknown` label. Server (`fmt_summary_amount`) and page script
(`amapSummaryMoney`) format the same way.

## Ads under campaigns of an id-less account table — ACL-1255

Some ad accounts (FacebookDoc19, Saudi Arabia, since 2026-09-18) show the new Ads
Manager table without object ids. The account tree read their campaigns by name but
no ads, because ads are requested per campaign id. The campaign list page embeds
Meta's own `campaign_structure_tree` data with each campaign's id and ad names; the
tree now takes the id from there (only for names that map to exactly one id), reads
that campaign's ads through the usual filtered list, and keeps them only when every
ad name belongs to that campaign's structure. The recovered id is stored as
`data_id`, never as `id`, so turn-off stays unavailable for such rows. Accounts with
ids are unchanged. Read only: no clicks, no editor.

Live check on 2026-09-22 found the ads list of such an account still unread: the
campaign ids were recovered, but ad names in that table are plain text (not links)
and the page carries no `level=` hints. The id-less parser now takes a row's name
from the tooltip inside a row with a switch when no name links exist, and, without
`level=` hints, takes the level from the name column heading (`Campaign`, `Ad set`,
`Ad`). An unknown heading still refuses the list.

## Audience field confirmation — ACL-1250 / PR #247

Merged into master on 2026-09-21 after independent review, full Windows tests and
installer verification. A nearby budget number or saved-audience summary can no
longer falsely confirm age/country settings, and opening a collapsed field cannot
select an adjacent field's remove control. Nested text/pencil layouts stay supported.
The real Windows/Multilogin pilot remains explicitly deferred in ACL-1215. This
record describes source behavior, not a released package or completed adoption.

## Adoption checkpoint — 2026-09-21

ACL-1248 changes repository organization and delivery governance; it adds no product
feature. Current product code includes the reviewed installer (#245), update helper
(#246) and shared library (#244). Their remaining setup/pilot requirements are listed
in PROJECT.md and the original Issues. Code integration is not a released installer.

Existing detailed release history remains in [RELEASES.md](../RELEASES.md); original
specifications remain at their established locations. Preserve their dates and scope.
Add future implemented changes and reasons here, linking the actual ticket and PR.
