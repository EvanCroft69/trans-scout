# Trans Scout: 6L80E vehicle finder (bad transmission or AFM/DOD failure)

Status: building phase 1 (started 2026-12-13). **Facebook only for now**: KSL rejects the bot's browser at its Press & Hold check; KSL is parked until there is a sanctioned way in (user uses KSL's own saved-search alerts meanwhile).

## Goal
Business target: **$5-10k profit/month**, i.e. roughly 2-3 flips a month at a realistic ~$3-4k each.

Each day, find 6L80E-equipped vehicles for sale cheaply that have a failed or failing 6L80E
transmission **or** a failed AFM/DOD system (collapsed lifter, wiped cam, AFM misfire)
within about 200 miles of Eagle Mountain, UT, on KSL, Facebook Marketplace and Copart.
Show them in a phone web app. Facebook and KSL sellers of failed vehicles get one automatic lowball offer; the user takes over from there. Copart is view-only (no bidding).

## Decisions so far
| Topic | Decision |
|---|---|
| Where it runs | This PC (always on) as a systemd service, high-frequency runs (see Run cadence) |
| AI | Local LLM through Ollama on the GPU, so no Claude usage per run. Claude Code is only for building and repairs |
| Facebook | Spare account in a dedicated browser profile. Runs slowly, one session a day |
| Copart | User has a dealer/business license, so include every lot |
| Titles | Include clean and rebuilt; show salvage with a warning label |
| Viewer | Phone-first web app (PWA) that installs to the home screen, served from this PC and reached anywhere through Tailscale (private, not public) |
| Alerts | Phone push (ntfy) for hot deals; tapping one opens it in the app |
| Radius | 400 mi from Eagle Mountain (40.31, -112.01): reaches Boise, Las Vegas, Grand Junction, Idaho Falls, SW Wyoming |
| Transmissions | 6L80E, **6L90E** and **4L60E/4L65E** (user rebuilds all) |

## Pricing function (v2)
```
# 1. Read every photo (local vision model) + description
spec        = year, model, trim (LT/LTZ/Denali/Z71...), engine, cab, bed, 2WD/4WD, miles
grade       = A | B | C | D   (overall body/interior/tires/rust from photos)
failures    = trans and/or AFM (from description + AI)

# 2. Value as if repaired
fixed_value = median asking price of local RUNNING comps matching spec (miles-adjusted)
              x grade_pct     (A 100%, B 92%, C 82%, D 70%   - TBD)
              x title_pct     (clean 100%, rebuilt 80%, salvage 70%   - TBD)
              (factory trim/options only affect which comps match; aftermarket parts add nothing)
fast_sale   = 10th percentile of PRIVATE-PARTY running comps (dealer listings excluded)
              x (grade_pct / grade_pct[B]) x title_pct   (comps describe a typical grade-B vehicle, so grade is relative to B)
              # KSL sample 2026-12-13: GMT900 truck ~$6,000, GMT900 SUV ~$5,500, K2XX WT ~$8,000, K2XX LT/LTZ ~$13,000
floors      : no target floor (rough trucks can go well under $1,000); opening >= $500 unless target is lower

# 3. Costs
repair      = per failure (transport NOT included): 6L80E trans $1,500, 6L90E trans $1,500, 4L60E/4L65E trans $600, AFM $1,000. No wear cost.
transport   = round-trip road miles / 8 mpg x fuel price
              road miles = routed driving distance (OSRM) or 1.25 x straight-line distance as a fallback
              fuel price = setting, default $3.50/gal (optionally auto-updated weekly from EIA's Rocky Mountain average)
selling     = $150

# 4. The three numbers
walk_away   = fast_sale - repair - transport - selling - min_profit     min_profit    = max($2,000, 30% of fast_sale)   # $2,000 = what a trans rebuild job earns
target      = max(fast_sale - repair - transport - selling - 2 x min_profit,  50% of walk_away)
opening     = 70% of target
```
- **Marketplace-style round numbers:** under $2k round down to $100 ($1,400, $1,800);
  $2k-5k round down to $250 ($2,250, $2,500); above $5k round down to $500.
- **Skip** when walk_away <= 0 or there are too few comps (flagged in the app).
- Copart: "my max bid" = walk_away minus Copart fees. View-only; the bot never bids.

## Capital controls (app settings, change anytime)
- **Generations:** `GMT900 only (2007-2013/14)` | `K2XX only` | `Both`. Generations turned off are still
  collected and shown in the app (greyed out) but get no offers.
- **Max spend per vehicle:** the bot never opens or counters above this, even if walk_away is higher.
  Listings that are profitable but over budget are tagged "over budget" so you can see what you're missing.
- **Total capital in play** (optional): open offers + accepted-but-not-picked-up deals cannot exceed it,
  so the bot never commits more cash than you have.

## Negotiation (Facebook + KSL)
- The opening offer goes to every confirmed-failure listing, even overpriced ones.
- At most **2 counters**, stepping up toward target (about 70% -> 85% -> 100% of target, rounded).
- The local LLM reads each seller reply: accept / counter $X / no / question / off-topic.
- **Accepted** -> the bot stops and pushes "Seller took $X for the {model}". The user arranges pickup.
- Seller counters **at or under target** -> the bot accepts and hands off.
- Seller counters **above target but under walk_away** -> push with the profit at that price and
  Accept / Counter / Pass buttons. The bot waits for the user.
- Counter above walk_away, a question it can't answer, or anything odd -> hand off to the user.
- Never offers above walk_away. One conversation per listing and per seller.
- Starts in approve mode, then becomes automatic. Messages go out 8am-9pm at human pace.

## Follow-ups (no reply, or a "no" while still listed)
- Only if the listing is still up (checked before sending). If it was sold or removed, the conversation is closed.
- No reply: **follow-up 1 after 3 days**, **follow-up 2 after 7 days**, then stop (mark "cold").
- Seller said no and the listing is still up after 10 days: one "offer still stands" message, then stop.
- If the seller dropped the price since the last message: follow up the next day (at most once) and mention it.
- Follow-ups repeat the current offer. They do not raise it, and they don't count as counters.
- Same rules as all messages: 8am-9pm, human pace, daily caps, never above walk_away. Every follow-up is logged.

## Message templates (short, Marketplace style, rotated)
Opening:
- Hey is this still available? Would you take ${offer} cash? I can grab it tomorrow
- Would you do ${offer} cash as is? I can come get it today or tomorrow
- Hi! ${offer} cash and I'll tow it, can pick up tomorrow. Interested?
- Still available? I'd do ${offer} cash, can come today
Follow-up:
- Hey just checking if you still have this? ${offer} cash still stands
- Still interested if you haven't sold it, ${offer} cash and I can grab it this week
- Saw you dropped the price, would you do ${offer}? Can pick up tomorrow
Counter:
- Could you do ${offer}? I can come today
- Best I can do is ${offer} cash, I'd pick it up tomorrow

## Run cadence (PC always on)
Only new listings are read by the AI, so frequent runs are cheap. The limit is ban risk, not compute.
| Source | How often | Notes |
|---|---|---|
| KSL | every 20 min | newest-first search, stops at the first listing already seen |
| Facebook | every 45-75 min (random), 6am-11pm | newest-first, human-paced scrolling; backs off for hours on any checkpoint or captcha |
| Copart | 4x/day | auctions change slowly |
| Offer messages | sent 8am-9pm only | random gaps between messages, daily cap per site |
| Comps refresh | nightly | |

## Copart (view only)
The bot never bids. Copart gets its own tab showing auction time, current bid, estimated final bid,
**my max bid** (= max_offer minus Copart fees), damage notes, run and drive / starts, photos and
a link. Sorted by auction time and expected profit.

## Pipeline
1. **Collect** (Python + Playwright): search each site by model, year range and price cap.
   Store the raw listing: title, price, mileage, location, description, photos and URL.
2. **Fitment** (code): a year/model/engine/trim table decides whether the vehicle came with
   the 6L80E. This excludes cases such as the 6.2L K2XX with the 8L90 and the 4.3/4.8 trucks
   with the 4L60E. A listing missing its engine is marked "likely" and left for the AI step.
   Also matched: **6L90E** vehicles (2010+ gas 2500HD/3500HD Silverado/Sierra, 2010+ Express/Savana 2500/3500 with the 6.0,
   auto CTS-V, Camaro ZL1, exact list in fitment.yaml) and **4L60E/4L65E** vehicles: 1999-2006 GMT800 Silverado/Sierra/Tahoe/Yukon/Suburban/Avalanche
   and most 2007-2009 5.3/4.8 GMT900 trucks/SUVs.
   The table also records whether each engine has AFM/DOD:
   - Has AFM: 5.3 LY5/LMG/LC9/LH6 (GMT900), 6.0 L76 (G8 GT, some trucks), 6.2 L94 (Escalade/Denali 2009+),
     K2XX 5.3 L83 and 6.2 L86, Camaro SS L99 (automatic), C7 Corvette LT1
   - No AFM: LS3 (C6 Corvette, manual Camaro), LSA (CTS-V), early 6.2 L92 and LM7 Classic.
     For these, only transmission failure counts.
3. **Read** (Ollama, starting with qwen2.5:14b, which is installed; newer models to be compared):
   each new listing is read once and the model returns JSON with
   `trans_failure: yes|maybe|no`, `afm_failure: yes|maybe|no`, confidence, symptoms, other damage,
   title status, engine if mentioned, and a one-line summary.
   - AFM clues: lifter tick or noise, collapsed lifter, misfire or P0300/P030x on one cylinder, "needs lifters",
     bent pushrod, wiped cam, "DOD/AFM failure", oil consumption or fouled plug, "engine ticks".
   - "AFM delete done" or "new lifters" means the problem is already fixed: not a failure, but tagged.
   - A generic "bad engine / knocking / spun bearing" gets `afm_failure: maybe` plus an engine-damage flag.
4. **Score**: run the max-offer function, then weight by AI confidence.
   A listing can match both failures; each failure type gets its own badge.
5. **Store**: a SQLite database, with listings deduplicated across sites and re-posts and price drops tracked.
6. **View**: an installable web app (PWA) served by FastAPI and designed for the phone first:
   - A card feed sorted by deal score, with a photo, price, year/model/engine, miles away, a source badge and the AI one-liner
   - Swipe or tap to set the status: new / contacted / pass / bought. Notes on each card
   - Filters for source, platform, failure type (transmission / AFM / both), price, distance, title and status
   - A detail view with the photo gallery, full description, AI-highlighted symptoms and a map distance
   - A "Message seller" button that opens the listing in the FB, KSL or Copart app
   - Reached through Tailscale, so it is private on any network without opening a port
7. **Alert**: a push through ntfy for listings scored hot.

## Sell side (goal: sold within 1-2 weeks, not a month)
- **List price = the cheapest ~10% of same-spec private-party running listings** ("best deal in the search").
  The buy-side fast_sale uses the same number, so offers are already based on this lower price.
- **Learn sale speed:** the bot records when comp listings disappear (a stand-in for "sold") and how many days
  they were up vs. their price relative to market. After a few weeks this gives local data on how fast each price sells.
- App "Sell" tab: for each vehicle you own, a recommended list price, the comps it competes with, and a suggested
  price drop if it's still unsold after 7 days.
- Selling tips the app reminds you of: "freshly rebuilt transmission, receipt + 90-day warranty", good photos,
  and listing on KSL + Facebook at the same time.

## Market sample (KSL, 2026-12-13, by hand, one-off)
Private-party asking prices for running vehicles (dealer prices marked * on KSL were set aside):
- GMT900 Silverado 2007-13: $5,400 (08 LTZ 168k), $6,400 (12 LT 265k), $6,500 (13 LS 183k), $6,500 (10 WT 138k),
  $8,000 (09 LT 154k), $8,500 (11 LS 141k), $14,300 (13 LT 177k). 80 listings on KSL in total.
- GMT900 Tahoe 2007-14: $4,000 (07 LT 233k), $6,000 (08 LTZ 188k), $7,900 (13 LTZ 167k), $8,500 (13 LTZ 176k),
  $10,000, $11,000. 50 listings in total. Many Suburbans at 200k+ list for $2,500-5,000.
- K2XX Silverado 2014-18: $8,000 (14 WT 188k), $14,500 (14 LT 192k), $15,790 (14 LTZ Z71 161k), $18,500 (18 LTZ 137k),
  $20,000 (14 High Country). 166 listings in total. Trim matters hugely (WT vs LTZ).
- Broken: 55 GM full-size listings under $5k. Of 16 read: 1 bad transmission (07 Suburban, asking $2,500),
  1 bad engine (08 Suburban 340k, $500). Most cheap ones are high-mileage runners, not failures.
- Takeaways: mileage strongly affects value (comps need mileage bands); trim must be matched;
  KSL alone has only a few true failures at a time, so Facebook supply matters most.
- KSL bot check: after one human "press & hold", about 10 page loads went through without another challenge.

## Market sample (Facebook Marketplace, 2026-12-13, by hand, one-off)
- Search URL params work: `/marketplace/saltlakecity/search?query=...&maxPrice=...&radius=644` (km) = "Within 400 mi".
- "needs transmission", under $8k, 400 mi: 107 results, **38 GM full-size vehicles**, mostly 1999-2011 GMT800/GMT900
  Silverado/Sierra/Tahoe/Yukon/Suburban at $500-$4,000 (e.g. 2000 Tahoe $1,000, 2008 Yukon $1,500, 2008 Yukon Denali $2,400,
  2011 Silverado RC $2,000, 2001 Tahoe $1,200). Results cluster on the Wasatch Front (FB ranks by distance).
- FB keyword search is fuzzy: the one listing fully read (2014 Sierra SLT, $6,999, dealer) had bad cats, not a bad trans.
  So the AI reading step is essential; the true failure share is still unmeasured.
- "silverado transmission" mostly returns **transmissions for sale** (used 6L80E ~$1,500, 4L60E $225-$2,000): could serve as a parts source later.
- **FB throttled after ~10 quick page views** (item pages stopped loading). The bot must stay slow: few item views per run, long gaps.
- Takeaway: adding 4L60E + GMT800 was the key to supply. Most leads will be cheap older trucks (lower profit each).

## Full lifecycle tracking (buying first; the rest in later phases)
Every vehicle moves through stages: **lead -> offered -> negotiating -> bought -> repairing -> listed -> sold**
(plus passed / lost / cold). Each stage records its date and money:
- Buy: price paid, pickup date, title status, photos at pickup
- Repair: parts, labor hours, extra findings, total repair cost (vs. the $1,500 assumption)
- Sell: list price, price drops, days listed, final sale price, buyer channel
- Actual profit = sale - buy - repair - selling costs. Estimated vs. actual is compared so the pricing function can be tuned.

**Goals dashboard:** monthly profit goal (default $5-10k), profit so far this month, flips in progress,
cash tied up, average days from purchase to sale, and the pace needed to hit the goal
("need 2 more sales by the 31st"). Funnel stats: listings found -> offers -> replies -> bought.

## More sources (later collectors, each = one file in collectors/; not now: Facebook only, per user 2026-12-13)
- **Copart: NEXT after the Facebook bot is tuned** (user 2026-12-14). View-only tab: lot, auction time, current bid, est. final bid, max bid after fees, damage, run/drive. Never bid.
| Source | Why | Access |
|---|---|---|
| Craigslist (SLC, Provo, Ogden, Logan, Boise, Twin Falls, Las Vegas, St George, Grand Junction) | Lots of "mechanic special" trucks; simple pages | public |
| GovDeals / PublicSurplus | Retired police/fleet Tahoes, Silverados, Express vans, often sold with known trans faults | public bidding (view-only, like Copart) |
| IAA (Insurance Auto Auctions) | Same idea as Copart | dealer license, view-only |
| ACV Auctions / Manheim / ADESA | Dealer wholesale; trade-ins disclosed as "transmission issue" | dealer license, view-only |
| OfferUp | Smaller, but some private sellers | public |
| Own shop: declined repair quotes | Customers who won't pay for a rebuild may sell the truck | manual entry in the app |
| Dealer trade-ins | Small used lots dump bad-trans trade-ins | manual / outreach |

## Code structure (built so Claude can extend it later)
Everything runs locally. Claude Code only builds and repairs; nothing calls Claude at runtime.
```
trans-scout/
  CLAUDE.md                 rules + how-tos for future Claude sessions
  PLAN.md                   this file
  config/
    settings.toml           all tunables: prices, grades, cadence, caps, approve mode
    fitment.yaml            year/model/engine -> 6L80E? AFM? (data, not code)
  trans_scout/
    models.py               shared types: Listing, Analysis, Valuation, Offer (frozen dataclasses)
    collectors/             one file per site, all implement Collector.search() -> list[Listing]
      base.py  ksl.py  facebook.py  copart.py
    analysis/
      fitment.py            reads fitment.yaml
      llm.py                thin Ollama client; model names come from settings
      reader.py             description -> failures, symptoms, title
      vision.py             photos -> grade, trim, cab, drive, visible damage
      prompts/              prompt files, versioned
    pricing/                PURE functions, no I/O, heavily unit-tested
      comps.py  valuation.py  offers.py  rounding.py
    negotiation/
      state.py              conversation state machine (opened -> countered -> accepted/handoff)
      replies.py            LLM classifies seller replies
      messengers/           facebook.py, ksl.py (send/read messages)
    storage/                SQLite + migrations; repository functions only
    notify/ntfy.py
    scheduler.py            job loop with per-site cadence, jitter, backoff
    web/                    FastAPI app + PWA (static/, templates/)
  tests/
    fixtures/               saved pages/JSON from each site, so parsers are tested offline
    test_pricing_*.py  test_fitment.py  test_collectors_*.py  test_negotiation.py
  data/                     gitignored: scout.db, photos/, browser-profiles/, logs/
  .env                      gitignored: secrets (ntfy topic, account emails)
```
Main rules:
- Adding a site = add one collector file + fixtures + tests. Nothing else changes.
- Pricing and negotiation decisions are pure functions over data, so they can be tested.
- Every tunable number lives in settings.toml, never hard-coded.
- Collectors never run against live sites in tests.
- A local git repo is used so every change by Claude can be reviewed and rolled back.

## Accounts
| Account | Who creates it | Notes |
|---|---|---|
| KSL | user | email + phone verification |
| Facebook | user | uses the user's real account (Meta allows one per person) |
| Tailscale | user | sign in with Google/GitHub/Microsoft; install on the PC + phone |
| ntfy | none needed | pick a long random topic name; install the ntfy app on the phone |
| Copart | existing dealer account | view-only scraping may need a login later |

## Build phases
1. KSL collector, fitment table, LLM reader, SQLite, phone web app (gets the whole pipeline working end to end)
2. Copart collector (mechanical damage, run and drive / starts, condition notes)
3. Facebook collector (spare-account browser profile, slow, randomized timing)
4. ntfy alerts and daily timer
5. Negotiation bot on Facebook and KSL (approve mode first, then automatic)
6. Repair + selling stages, goals dashboard, estimated-vs-actual tuning

## Risks
- Facebook bans automation and can lock the spare account. Keep runs low-volume and human-paced.
- Site layout changes will break collectors now and then. Claude Code fixes them as needed.
- The disk is 91% full (84 GB free). That is fine for this project, but keep photo storage pruned.

## Open questions
- Vision model choice: test the installed qwen2.5vl 7B and gemma3 12B on real listings during the build
- Fitment rows marked `verify` in config/fitment.yaml (exact 4L60E -> 6L80E changeover years)

## Logins for the bot
The bot runs its own browser (Playwright, a separate profile in data/browser-profiles/), not the user's everyday
Chrome. During setup the bot opens that browser and the user logs into KSL and Facebook there once; the session is then saved.

## Scan strategy v2 (2026-12-14, after "the bot is clicking on stupid listings")
Every scan:
1. **Whole market:** search all 14 in-scope models up to $25-30k within 400 mi, store every card
   (price, year, miles, city). This feeds the Market tab and the resale estimate.
2. **Realistic resale** (`pricing/market_value.py`): pool twins (Silverado=Sierra, Tahoe=Yukon, Suburban=Yukon XL,
   all HDs, all vans); same year +/-2 (widens to +/-4), same mileage +/-40k when known; drop asks under 40% of
   the group median (broken/parts); take the 25th percentile = undercuts ~75% of similar trucks, sells in weeks.
   Falls back to the platform baseline only when fewer than 4 comps.
3. **Deal filter** (`pricing/deal_filter.py`) decides what gets opened. Skips: placeholder prices (< $400),
   WANTED / we buy / parting out / rentals, over 400 road miles (ABSOLUTE cap; unknown distance is priced as 400),
   and anything asking more than 60% of its realistic fixed value (priced like a runner).
4. **Read the best 10** by profit-at-asking-price (fixed value − $1,500 − fuel − $150 − ask). Each listing is read
   once unless its price changes.
5. AI reads + photo grade, valuation, alerts, then a market snapshot is saved.
Tuning knobs: `[market_value]` and `[deal_filter]` in settings.toml.

## Messaging (built 2026-12-14, approve mode on)
- Code: negotiation/state.py (pure rules), templates.py, replies.py (local LLM + price must appear in the seller's text),
  engine.py (DB bookkeeping, notices), runner.py (messaging pass between scans), messengers/facebook.py (browser I/O).
  Tables: conversations, messages (outbox: draft -> approved -> sent), msg_page_log (counts toward FB page budget/blocks).
- Offers need: Facebook lead, AI confidence >= 0.5, >= 1 photo graded (the grader runs on demand), generation enabled.
  Ladder opener -> mid -> cap, cap = min(target, asking, max_spend). Seller <= cap -> agree + "PRICE AGREED" push.
  cap < seller <= walk_away -> push, user taps Accept/Counter/Pass in /convo/<id>. Above walk_away -> raise (max 2) or polite close.
- Facebook facts (verified live, read-only): opener box = TEXTAREA + button aria-label "Send message to <name>";
  "Message again" = already contacted (skip). Inbox Buying tab = /marketplace/inbox?targetTab=BUYER, rows read
  name / "· title" / last message. Clicking a row opens a chat popup with a "Write to <name>" box.
  Encrypted history is NOT restored in the bot's browser, so seller replies are read from the inbox preview;
  cut-off previews go to the user.
- NOT yet verified live: the actual send (opener and popup reply). First approved sends are the test; any send the
  bot can't confirm is marked failed + pushed to the user, never retried.

## Coverage + valuation update (2026-12-14)
- Facebook model pages are per exact model name ("Silverado 1500 Crew Cab", "1500 Extended Cab", ...), so they miss
  most trucks. Searches now use make pages (chevrolet, gmc, cadillac, pontiac) and filter models locally.
- Every Facebook search returns ~100 true results, then restarts at a low price with unrelated vehicles. Cheapest-
  first deal searches detect the restart and re-search the same band from the highest price reached (up to 8 pages
  per band), so the whole price band is covered. Newest-first market searches see the newest ~100 per make per scan.
- Resale: asking comps x0.90 (asking_to_sale); listings gone within 21 days blend in as sold comps; trim/cab/drive
  factors in [valuation.trim].
- The user's own offers went to 2007-2014 Tahoe/Yukon/Yukon XL/Suburban (top trims). Those are "preferred" and read
  right after titles that name a problem; problem titles are opened at any asking price; 20 reads per scan.

## Other deals (2026-12-14)
User asked for "vehicles with similar criteria and vibe", high yield and quick turnaround in Utah, plus a focus on
transmission rebuilds. Built as families in `config/families.yaml` (16 families: Ram Hemi, Grand Cherokee/Durango,
Wrangler, F-150, Expedition, Explorer, VW 2.0T, Subaru 2.5, Honda V6, GM Lambda, Equinox, minivans, Theta II,
GM 4L60E small trucks/SUVs, older Ram, Ford 6F).
- Price function per user: quick-sale value once fixed (a ceiling; mileage-adjusted; comps only pull it down),
  **parts-only repair cost (no labor)**, then the same min profit / walk-away / target / opening math as GM.
  GM repair costs stay the user's own numbers ($1,500 6L80E/6L90E, $600 4L60E, $1,000 AFM).
- Facebook: model pages that filter (ford-f150, ford-explorer, volkswagen-*, subaru-outback, honda-odyssey,
  jeep-grand-cherokee) and make pages (subaru, ram, dodge, jeep, honda, volkswagen, ford). Pages that DON'T
  filter (fall back to everything): ram-1500, ford-expedition, honda-pilot, chevrolet-traverse, dodge-durango,
  chrysler, buick. Family bands get 3 follow-up pages each. Chevrolet/GMC pages already cover Traverse,
  Equinox, Trailblazer etc. at no extra cost.
- App: Leads tab split into GM trucks / Other makes (one collapsible section per family) / Transmissions (every
  transmission job, GM and other, grouped by unit).
- Daily Facebook page budget raised 330 -> 450 (a full scan is ~100-130 page loads).
- Not yet: Copart for families; KSL still parked.

## Facebook coverage (2026-12-14 audit)
- Facebook's make pages (category/<make>) mix other makes in all the way down (~50-75% the make) and load
  ~85-100 cards per search. The old end-of-results check read the mixing as the end and stopped most cheapest-
  first bands early (e.g. Chevrolet 2007-2014 <= $6,000 stopped near $2,000). Now only a sustained fall back to
  the floor price ends a page, and a full page always gets a follow-up from the median of its last prices.
- First scan of the day = full sweep: every band cheapest first to its top price, keywords, GM + family market
  samples. Later scans = every band newest first (one page) + keywords. Follow-up pages never eat the budget
  kept for the rest of the scan and its reads.
