# Price sweep, 2026-12-19 — plan (V0-1)

Full sweep of the USD table and the relax.ai GBP table. Unit: none. One work unit, one PR.
Template: `docs/price-sweep-2026-10-plan-V0-1.md`. Prompted by LG1 (PR #38, `gpt-5.6-sol`
corrected after a litellm cross-check failed) and a spot read showing the table is wider-stale.
Scope: `src/llm_gateway/pricing.py`, tests that must follow it, a findings note in
`docs/decisions.md`. No release, no tag (0.6.2 waits on Pete). The FX default is out of scope
unless the build session re-verifies it (say so either way).

## Method (what the plan session already proved works)
The rendered vendor pages are not needed, and Google's forces a sign-in in a browser. Each
vendor serves a raw text copy; pull that, not a natural-language summary:
- Gemini: `https://ai.google.dev/gemini-api/docs/pricing.md.txt` (also `.../changelog.md.txt`,
  `.../deprecations.md.txt`, `.../models/<id>.md.txt`)
- Anthropic: `https://platform.claude.com/docs/en/about-claude/pricing.md`
- OpenAI: `https://developers.openai.com/api/docs/pricing.md`
- relax.ai: `https://relax.ai/docs/getting-started/pricing` (HTML; confirm `£`, U+00A3)

Cross-check every USD rate against `litellm.model_cost` before changing it, from the venv in
this worktree. Note every place the page and litellm disagree; the page wins, the note stays.
OpenAI shows several tiers on one page (standard, then roughly 2x priority, then 0.5x
batch/flex): read the Standard table only, and read every row, not the first.

## Findings from the plan session (page text, 2026-12-19; build session re-reads, not trusts)

**1. Gemini 4 Argon — resolved, table is understating.** Google's changelog says the
introductory period ended 2026-11-30 and standard rates are now $4.00 in / $20.00 out / $0.20
cached, exactly double what the table holds ($2 / $10 / $0.10). Argon is also deprecated: from
2026-12-15 API calls to `gemini-4-argon` from existing projects are routed to
`gemini-4-carbon` "at Gemini Carbon rates", and Argon is no longer on the pricing page. Carbon
standard is $4 / $20 / $0.20. So: set Argon to $4 / $20 / $0.20 with a note that it is
deprecated and routed to Carbon, and add Carbon.
The response `model` field after a reroute is unconfirmed (does it say Argon or Carbon?).
Mark that unverified; do not claim either.

**2. New Gemini 4 models, not in the table:** Carbon ($4 / $20 / $0.20), Neon ($3 / $15 /
$0.15), Helium ($1.50 / $7.50 / $0.075), Hydrogen ($1.50 / $7.50 / $0.075). Add all four.
Check each section for a prompt-length tier before adding; if one exists, record it as
`max_priced_prompt_tokens`, as the table does for Gemini 2.5 Pro.

**3. Gemini 4 cache writes change on 2027-01-12.** The page warns cache writes on all Gemini 4
models become 1.25x the base input rate from that date. The table holds cache write as `None`
for Gemini. Leave it `None`, add the date to each Gemini 4 note, and put it on the follow-up
list: it needs a decision after the date, not a guess now.

**4. Gemini 3.8 / 3.6 Flash promo.** Page confirms the doubling on 2027-01-01 (in $0.75 to
$1.50, out $3.75 to $7.50, cache $0.075 to $0.15). Keep the notes. 3.7 Flash and 3.5 Flash are
still absent from the page; keep them on their own old date. The page has no 2.5 Flash or
2.5 Pro section either (only 2.5 Flash-Lite): confirm, and if truly gone, mark those two
unlisted rather than moving their date.

**5. Anthropic — missing models.** Fable 5.2 and Mythos 5.2: $8 in, $10 5m write, $16 1h write,
$0.20 read, $40 out. Not in the table; add both (Mythos is limited availability, same rates;
Pete's call on whether to carry it, default: carry, the table already carries Mythos 5.1/5).
Re-read all 20 existing Anthropic rows (spot read looked unchanged).

**6. OpenAI — missing models.** The Standard table lists `gpt-6.3-astra` ($8 / $0.40 / $40),
`gpt-6.2-astra` ($8 / $0.40 / $40), `gpt-6.2-sol` ($2 / $0.10 / $10), `gpt-6.1-terra`
($1 / $0.05 / $5); none are in the table. Also listed but not carried: `gpt-5.5-pro`,
`gpt-5.4-pro`, `gpt-5.4-mini/nano`, `gpt-5.2`, `gpt-5.2-pro`, `gpt-5.1`, `gpt-4.1`,
`gpt-4.1-mini` (the last LG notes say gpt-5.4-mini/nano, gpt-5.5-pro, gpt-5.4-pro are
priced through litellm's fallback). Decision rule: add every GPT-6.x model; add any older
model that litellm's fallback is pricing today and a consumer could plausibly call
(default: add `gpt-5.4-mini`, `gpt-5.4-nano`, `gpt-5.5-pro`, `gpt-5.4-pro` with the right
tier and cache-write treatment); list the rest as deliberately skipped, with the reason
(retired-era, no consumer). Confirm the 272k tier and the cache-write multiplier (1.25x for
GPT-5.6 and later; confirm whether it applies to GPT-6.x) for each new row from the page
and the caching guide, not from this plan.

**6b. OpenAI page layout changed.** The Standard table is the first one (heading "Standard
pricing data"). It now carries explicit cache-write columns, "30m write" and "12h write", and
a long-context block (the 272k tier, 2x input). On GPT-6.x and gpt-5.6-sol the 30m write is
1.25x input and the 12h write is 2.5x, which matches the table's 1.25x multiplier for the
30m write only; the 12h write is a duration the library does not price (like Anthropic's
1h write). gpt-5.5 and older show "-" for writes, matching "no additional charge". The next
table, "Fast pricing data", was called Priority until 2026-07-30 and is about 2x Standard;
"Ultrafast" is a third tier. Batch and Flex are at the bottom. None of Fast, Ultrafast,
Batch or Flex is priced: confirm that `complete()` already nulls the cost for those
service tiers, and record that no new modifier is needed. Check whether a 12h cache write
can reach the cost record unflagged; if it can, that is a follow-up, not part of this PR.

**7. relax.ai** — re-read the raw page; five rows last read 2026-10-19.

## litellm cross-check, run in the plan session (installed litellm, `model_cost`)
Agrees with the pages: Argon $4 / $20 / $0.20 (`gemini/` and `vertex_ai/` entries), Carbon,
Neon and Hydrogen, Fable 5.2 and Mythos 5.2 ($8 / $40 / $0.20), `gpt-6.2-sol`,
`gpt-6.2-astra`, `gpt-6.1-terra`. litellm has NO entry for Gemini Helium or `gpt-6.3-astra`:
those two rest on the vendor page alone (one source, say so in the note). Bare `claude-*` and
`gpt-*` keys exist; Gemini keys are `gemini/<id>` only, so the build session must look up
Gemini under that prefix or it will wrongly report "no litellm entry".

## Parts (one session each; the plan names what each reads)
1. **Build, Sonnet** — all of the below, in order, one session (~110k expected):
   a. Gemini first (items 1-4): edit rows, add four models, update tests that pin the
      Argon rate or the row set. Reads: `pricing.py`, `tests/test_pricing.py`.
   b. Anthropic (item 5), then OpenAI (item 6), then relax.ai (item 7).
   c. Dates: `_CHECKED` moves to the sweep date only for what was re-audited in full.
      Rows that are unlisted keep their old date via the existing exception sets. Rows
      re-checked on a different day than the rest get their own constant, as
      `gpt-5.6-sol` did. If the full table is re-audited, `RECHECKED_ON_OWN_DATE` for
      `gpt-5.6-sol` becomes unnecessary: ask before editing that test (existing-test rule).
   d. `docs/decisions.md` note: what moved, what is unverified, the Argon understatement
      window (2026-12-01 to this merge, about 3 weeks of spend priced at half).
   e. `python -m pytest`, `python -m ruff check src tests`, and the context-budget check.
   Open the PR; stop for Pete's merge go.
2. Optional, after merge: a web-auditor look at whether any cost recorded 2026-12-01 onward
   for Argon needs a note. Not part of this PR.

## Rules
- No rate changes without page evidence from the raw text; an unreadable page or removed
  model leaves the rate and its date alone and says so.
- Only move a date for what was actually re-audited.
- Editing or deleting an existing test is stop-and-ask. Adding tests is fine. A test that
  hard-codes the old Argon rate or the exact set of priced models is an existing test: if
  one fails for that reason, ask Pete in the build session before changing it.
- Provider calls in tests stay mocked. No `.env`, no real key.
- No merge, no tag, no version bump. Flag that a rate correction of this size justifies
  0.6.2 and that the Argon fix is the reason it matters.

## Done
Every row re-checked or marked unverified; Argon resolved; new models added or listed as
skipped with a reason; suite and lint green; PR open, not merged.
