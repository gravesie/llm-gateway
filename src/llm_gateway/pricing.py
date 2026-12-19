"""Per-model token prices, and the USD cost of a single call.

Every rate below carries the URL it came from and the date it was read. Provider pricing
changes, and a rate with no provenance eventually produces a confident wrong number, which
is worse than no number at all. When neither this table nor litellm knows a model, the cost
is reported as ``None`` rather than guessed.

Rates are per million tokens (MTok), in the currency the provider publishes them in:
USD for everything in ``PRICES``, GBP for relax.ai. ``ModelPrice.currency`` says which.

A call sent to a custom ``api_base`` is priced by the endpoint's host, never by the model
name alone. relax.ai hosts open-weight models under names that other vendors also sell —
``DeepSeek-V4-Pro`` is in litellm's catalogue at DeepSeek's own dollar rate — so a
name-only lookup would bill a relax.ai call at somebody else's price and label it
``openai``. See :func:`look_up_price`.

What this module deliberately does not price:

- Batch API submissions (50% off), which go through a different litellm entry point.
- 1-hour cache writes (2x the 5-minute rate).
- Anthropic fast mode, and ``inference_geo="us"`` (1.1x).
- Non-standard OpenAI service tiers (flex, priority).
- The higher rates that apply above a prompt-length threshold. Where a model has one, it
  is recorded as ``max_priced_prompt_tokens`` and a longer prompt is reported as unpriced.
- Gemini context-cache *storage*, which is billed per hour and cannot be attributed to a
  single call.

The caller detects those modifiers and reports a null cost with a named caveat, rather than
returning a base-rate figure that would silently understate or overstate the bill.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from . import fx

__all__ = [
    "ModelPrice",
    "PriceLookup",
    "PRICES",
    "RELAX_PRICES",
    "look_up_price",
    "cost_usd",
    "cost_native",
    "costs_usd_and_gbp",
    "long_context_tier_exceeded",
]

# Anthropic publishes a single table for every Claude model, including the prompt-caching
# multipliers. Read on the date in ``_CHECKED``, which is the one place that date lives —
# a second copy here drifts, and did.
_ANTHROPIC_SOURCE = "https://platform.claude.com/docs/en/about-claude/pricing"

# OpenAI publishes input / cached input / output on the pricing page. The cache-write
# charge is documented separately as a multiplier, not a rate: 1.25x the uncached input
# rate on GPT-5.6 and later, and no additional charge on earlier models.
_OPENAI_SOURCE = "https://developers.openai.com/api/docs/pricing"
_OPENAI_CACHING_SOURCE = "https://developers.openai.com/api/docs/guides/prompt-caching"

# Google publishes input / output / cache read, plus a per-hour cache storage charge that
# is not attributable to a single call and is therefore not represented here.
_GEMINI_SOURCE = "https://ai.google.dev/gemini-api/docs/pricing"

# litellm ships its own catalogue, used only as a fallback for models absent from the table
# above. Its provenance is the installed litellm version, recorded per lookup.
_LITELLM_SOURCE = (
    "https://github.com/BerriAI/litellm/blob/main/model_prices_and_context_window.json"
)

_CHECKED = "2026-12-19"

# Rows a sweep could NOT re-audit, because the vendor page no longer carries them. The
# rate stays (litellm's catalogue may still agree, which is a cross-check, not a source) and
# the date stays at the last time the page did carry the row. Moving it would claim an audit
# that did not happen. Two dates, because the rows dropped at different times:
#
# - gemini-3.7-flash and gemini-3.5-flash were already gone from Gemini's pricing page at the
#   2026-10-19 sweep, so they keep the 2026-09-07 date.
_GEMINI_UNLISTED_CHECKED = "2026-09-07"
# - gemini-2.5-pro, gemini-2.5-flash, claude-haiku-3-5, o1 and gpt-3.5-turbo were last
#   audited at the 2026-10-19 sweep and are absent from the vendor pages read on 2026-12-19.
_PREVIOUS_SWEEP_CHECKED = "2026-10-19"

# gpt-5.6-sol was corrected on its own, outside a sweep, on 2026-12-19 (OpenAI's page read
# $5 / $0.50 / $30 where the table had $4 / $0.40 / $20; litellm agreed with the page). The
# 2026-12-19 sweep then re-read the whole OpenAI standard table on the same day, so this
# now equals ``_CHECKED``; the name is kept because tests refer to it.
_GPT_5_6_SOL_CHECKED = "2026-12-19"

# relax.ai publishes one table, in pounds sterling, with input and output rates only: no
# cached-input or cache-write rate, and no prompt-length tier. The raw page was read on
# ``_RELAX_CHECKED`` and the currency confirmed from its bytes (U+00A3), not from a
# rendered summary. The page does not say whether VAT is included. litellm has no relax.ai
# entries, so unlike the table above there is no second catalogue to cross-check against;
# the model ids were confirmed against a live ``GET /v1/models`` on 2026-09-29. The
# 2026-12-19 re-read covered the pricing page only (the page says its prices were published
# on 2026-12-17): DeepSeek-V4-Pro changed, the other three chat rows did not, no new model.
_RELAX_SOURCE = "https://relax.ai/docs/getting-started/pricing"
_RELAX_CHECKED = "2026-12-19"

# Model ids frequently carry a release-date suffix (claude-haiku-4-5-20251001,
# gpt-4o-2024-08-06). Stripping exactly that suffix is safe; anything looser would let a
# future claude-opus-5-1 match claude-opus-5 and bill at the wrong rate.
_DATE_SUFFIX = re.compile(r"-(?:\d{8}|\d{4}-\d{2}-\d{2})$")


@dataclass(frozen=True)
class ModelPrice:
    """Published rates for one model, per million tokens, in ``currency``.

    The ``_usd_`` in the rate field names predates non-dollar rates and is kept so existing
    callers do not break. For a row whose ``currency`` is ``"GBP"`` those fields hold
    pounds. Never multiply them by a token count and call the result dollars: use
    :func:`costs_usd_and_gbp`, which reads ``currency`` and converts the right way round.

    A rate of ``None`` means "this provider does not publish a per-token charge for this
    category, or it is not known". It does not mean zero. Charging a non-zero token count
    against a ``None`` rate is refused rather than treated as free.
    """

    input_usd_per_mtok: float
    output_usd_per_mtok: float
    cache_read_usd_per_mtok: float | None
    cache_write_usd_per_mtok: float | None
    source_url: str
    checked: str | None
    note: str | None = None
    # Some models charge a higher rate once the prompt passes a threshold. Where one
    # exists, the rates above are the below-threshold rates and this is the ceiling they
    # hold to; a longer prompt is reported as unpriced rather than billed at the low tier.
    max_priced_prompt_tokens: int | None = None
    # ISO 4217 code of the rates above. Only "USD" and "GBP" are understood; anything else
    # prices to None rather than being converted at a guessed rate.
    currency: str = "USD"


@dataclass(frozen=True)
class PriceLookup:
    """The outcome of resolving a model id to a price."""

    price: ModelPrice | None
    provider: str | None
    priced_as: str | None
    source: str  # "gateway_table" | "litellm" | "unknown"
    # True when the call went to an ``api_base`` whose host this module does not know. No
    # price is ever guessed for one; the caller records why the cost is null.
    unknown_endpoint: bool = False


def _anthropic(
    input_rate: float,
    output_rate: float,
    cache_write_rate: float,
    cache_read_rate: float,
    *,
    max_priced_prompt_tokens: int | None = None,
    checked: str = _CHECKED,
    note_suffix: str = "",
) -> ModelPrice:
    return ModelPrice(
        input_usd_per_mtok=input_rate,
        output_usd_per_mtok=output_rate,
        cache_read_usd_per_mtok=cache_read_rate,
        cache_write_usd_per_mtok=cache_write_rate,
        source_url=_ANTHROPIC_SOURCE,
        checked=checked,
        note="5-minute cache writes; 1-hour writes are 2x and are not priced here" + note_suffix,
        max_priced_prompt_tokens=max_priced_prompt_tokens,
    )


def _openai(
    input_rate: float,
    cached_rate: float | None,
    output_rate: float,
    *,
    cache_write_multiplier: float,
    max_priced_prompt_tokens: int | None = None,
    checked: str = _CHECKED,
    note_suffix: str = "",
) -> ModelPrice:
    return ModelPrice(
        input_usd_per_mtok=input_rate,
        output_usd_per_mtok=output_rate,
        cache_read_usd_per_mtok=cached_rate,
        cache_write_usd_per_mtok=input_rate * cache_write_multiplier,
        source_url=_OPENAI_SOURCE,
        checked=checked,
        note=(
            "cache write = "
            + (
                "1.25x uncached input (GPT-5.6 and later; the 30-minute write only, the "
                "12-hour write at 2.5x is not priced here)"
                if cache_write_multiplier != 1.0
                else "standard input rate; no additional charge"
            )
            + f", per {_OPENAI_CACHING_SOURCE}"
            + note_suffix
        ),
        max_priced_prompt_tokens=max_priced_prompt_tokens,
    )


def _gemini(
    input_rate: float,
    output_rate: float,
    cache_read_rate: float | None,
    note: str | None = None,
    max_priced_prompt_tokens: int | None = None,
    checked: str = _CHECKED,
) -> ModelPrice:
    return ModelPrice(
        input_usd_per_mtok=input_rate,
        output_usd_per_mtok=output_rate,
        cache_read_usd_per_mtok=cache_read_rate,
        # Gemini bills context caching by storage-hour rather than per written token, and
        # an hourly charge cannot be attributed to one call. None rather than 0.0, so an
        # unexpected cache-creation count refuses to price instead of pricing as free.
        cache_write_usd_per_mtok=None,
        source_url=_GEMINI_SOURCE,
        checked=checked,
        note=note,
        max_priced_prompt_tokens=max_priced_prompt_tokens,
    )


def _relax(input_rate: float, output_rate: float) -> ModelPrice:
    return ModelPrice(
        input_usd_per_mtok=input_rate,
        output_usd_per_mtok=output_rate,
        # Not published. None rather than 0.0, so a cached-token count relax.ai starts
        # reporting one day refuses to price instead of pricing as free.
        cache_read_usd_per_mtok=None,
        cache_write_usd_per_mtok=None,
        source_url=_RELAX_SOURCE,
        checked=_RELAX_CHECKED,
        note=(
            "GBP list rates as published, before VAT. The page also publishes a cached-input "
            "rate (10% of input) that is not priced here, so a cached-token count refuses to "
            "price rather than pricing as free"
        ),
        currency="GBP",
    )


_PROMO = (
    "promotional input, output and cache-read rates, published as running through "
    "2026-12-31; all three double on 2027-01-01"
)

# Argon is no longer on the pricing page. Its rate is read from Google's changelog (the
# 2026-12-01 entry and the introductory-pricing entry) and deprecations page, and agrees
# with the Gemini Carbon section and with litellm.
_ARGON_NOTE = (
    "deprecated: from 2026-12-15 requests to gemini-4-argon from existing projects are routed "
    "to gemini-4-carbon at Carbon rates, and the model is gone from the pricing page. "
    "The introductory $2 / $10 / $0.10 rates ended 2026-11-30; $4 / $20 / $0.20 apply from "
    "2026-12-01, per the changelog and deprecations page. Whether the response model field "
    "names Argon or Carbon after the reroute is unverified. From 2027-01-12 cache writes "
    "cost 1.25x the input rate (not priced here: cache write stays None); implicit caching only"
)

# Every Gemini 4 model: cache writes become a per-token charge on this date. The table holds
# None for a Gemini cache write, so a call that reports cache-creation tokens is refused
# rather than priced; deciding what to do after the date is a follow-up, not a guess now.
_GEMINI_4_CACHE_WRITE_NOTE = (
    "from 2027-01-12 cache writes cost 1.25x the input rate (not priced here: cache write "
    "stays None); implicit caching only"
)

# Prompt-length thresholds above which the published rates change.
_OPENAI_TIER = 272_000
_HAIKU_5_5_TIER = 100_000
_GEMINI_PRO_TIER = 200_000

# Keys are bare model ids, lowercase, with any provider prefix already stripped.
PRICES: dict[str, ModelPrice] = {
    # --- Anthropic: input, output, 5m cache write, cache read ---
    # Fable 5.2 and Mythos 5.2 share rates; Mythos is limited-availability, carried because
    # the table already carries Mythos 5.1 and 5. Cache hits are 0.025x input.
    "claude-fable-5-2": _anthropic(8.0, 40.0, 10.0, 0.20),
    "claude-mythos-5-2": _anthropic(8.0, 40.0, 10.0, 0.20),
    "claude-fable-5-1": _anthropic(10.0, 50.0, 12.50, 0.25),
    "claude-mythos-5-1": _anthropic(10.0, 50.0, 12.50, 0.25),
    "claude-fable-5": _anthropic(10.0, 50.0, 12.50, 1.0),
    "claude-mythos-5": _anthropic(10.0, 50.0, 12.50, 1.0),
    "claude-opus-5-5": _anthropic(4.0, 20.0, 5.0, 0.20),
    "claude-opus-5": _anthropic(5.0, 25.0, 6.25, 0.50),
    "claude-opus-4-8": _anthropic(5.0, 25.0, 6.25, 0.50),
    "claude-opus-4-7": _anthropic(5.0, 25.0, 6.25, 0.50),
    "claude-opus-4-6": _anthropic(5.0, 25.0, 6.25, 0.50),
    "claude-opus-4-5": _anthropic(5.0, 25.0, 6.25, 0.50),
    "claude-opus-4-1": _anthropic(15.0, 75.0, 18.75, 1.50),
    "claude-opus-4": _anthropic(15.0, 75.0, 18.75, 1.50),
    "claude-sonnet-5-5": _anthropic(2.0, 10.0, 2.50, 0.10),
    "claude-sonnet-5": _anthropic(2.0, 10.0, 2.50, 0.20),
    "claude-sonnet-4-6": _anthropic(3.0, 15.0, 3.75, 0.30),
    "claude-sonnet-4-5": _anthropic(3.0, 15.0, 3.75, 0.30),
    "claude-sonnet-4": _anthropic(3.0, 15.0, 3.75, 0.30),
    # Haiku 5.5 is priced in two tiers by prompt length; this is the up-to-100k row, and a
    # longer prompt ($0.50 in / $2.50 out) is reported as unpriced rather than billed low.
    "claude-haiku-5-5": _anthropic(
        0.10, 0.50, 0.125, 0.01, max_priced_prompt_tokens=_HAIKU_5_5_TIER
    ),
    "claude-haiku-4-5": _anthropic(1.0, 5.0, 1.25, 0.10),
    # Not on Anthropic's pricing page on 2026-12-19; see ``_PREVIOUS_SWEEP_CHECKED``.
    "claude-haiku-3-5": _anthropic(
        0.80,
        4.0,
        1.0,
        0.08,
        checked=_PREVIOUS_SWEEP_CHECKED,
        note_suffix="; not on the vendor page at the 2026-12-19 sweep, rate unverified",
    ),
    # --- OpenAI: input, cached input, output ---
    # Two independent things, easy to conflate. Cache writes: GPT-5.6 and later charge
    # 1.25x input, earlier models carry no additional cache-write charge. The 272k
    # long-context tier is separate and applies to every model below, including gpt-5.5
    # and gpt-5.4 — they publish it in the row label rather than as extra columns, which
    # is why it was missed here until the 2026-09-07 sweep.
    # gpt-6.3-astra has no entry in litellm's catalogue: its rate rests on OpenAI's page alone.
    "gpt-6.3-astra": _openai(
        8.0,
        0.40,
        40.0,
        cache_write_multiplier=1.25,
        max_priced_prompt_tokens=_OPENAI_TIER,
        note_suffix=(
            "; single source: litellm has no entry for this model, rate is from the vendor "
            "page only"
        ),
    ),
    "gpt-6.2-astra": _openai(
        8.0,
        0.40,
        40.0,
        cache_write_multiplier=1.25,
        max_priced_prompt_tokens=_OPENAI_TIER,
    ),
    "gpt-6-astra": _openai(
        10.0,
        1.0,
        50.0,
        cache_write_multiplier=1.25,
        max_priced_prompt_tokens=_OPENAI_TIER,
    ),
    "gpt-6.2-sol": _openai(
        2.0,
        0.10,
        10.0,
        cache_write_multiplier=1.25,
        max_priced_prompt_tokens=_OPENAI_TIER,
    ),
    "gpt-6.1-sol": _openai(
        2.0,
        0.10,
        10.0,
        cache_write_multiplier=1.25,
        max_priced_prompt_tokens=_OPENAI_TIER,
    ),
    "gpt-6-sol": _openai(
        2.0,
        0.20,
        10.0,
        cache_write_multiplier=1.25,
        max_priced_prompt_tokens=_OPENAI_TIER,
    ),
    "gpt-6.1-terra": _openai(
        1.0,
        0.05,
        5.0,
        cache_write_multiplier=1.25,
        max_priced_prompt_tokens=_OPENAI_TIER,
    ),
    "gpt-6-luna": _openai(
        0.10,
        0.01,
        0.50,
        cache_write_multiplier=1.25,
        max_priced_prompt_tokens=_OPENAI_TIER,
    ),
    "gpt-5.6-sol": _openai(
        5.0,
        0.50,
        30.0,
        cache_write_multiplier=1.25,
        max_priced_prompt_tokens=_OPENAI_TIER,
        checked=_GPT_5_6_SOL_CHECKED,
    ),
    "gpt-5.6-terra": _openai(
        2.0,
        0.20,
        12.0,
        cache_write_multiplier=1.25,
        max_priced_prompt_tokens=_OPENAI_TIER,
    ),
    "gpt-5.6-luna": _openai(
        0.20,
        0.02,
        1.20,
        cache_write_multiplier=1.25,
        max_priced_prompt_tokens=_OPENAI_TIER,
    ),
    "gpt-5.5": _openai(
        5.0,
        0.50,
        30.0,
        cache_write_multiplier=1.0,
        max_priced_prompt_tokens=_OPENAI_TIER,
    ),
    "gpt-5.4": _openai(
        2.50,
        0.25,
        15.0,
        cache_write_multiplier=1.0,
        max_priced_prompt_tokens=_OPENAI_TIER,
    ),
    # The -pro models list no cached-input rate on the page, so cache reads stay unpriced.
    "gpt-5.5-pro": _openai(
        30.0,
        None,
        180.0,
        cache_write_multiplier=1.0,
        max_priced_prompt_tokens=_OPENAI_TIER,
    ),
    "gpt-5.4-pro": _openai(
        30.0,
        None,
        180.0,
        cache_write_multiplier=1.0,
        max_priced_prompt_tokens=_OPENAI_TIER,
    ),
    # The page shows no long-context columns for these two, so no tier is recorded.
    "gpt-5.4-mini": _openai(0.75, 0.075, 4.50, cache_write_multiplier=1.0),
    "gpt-5.4-nano": _openai(0.20, 0.02, 1.25, cache_write_multiplier=1.0),
    "gpt-4o": _openai(2.50, 1.25, 10.0, cache_write_multiplier=1.0),
    "gpt-4o-mini": _openai(0.15, 0.075, 0.60, cache_write_multiplier=1.0),
    # o1 and gpt-3.5-turbo are not on OpenAI's pricing page on 2026-12-19; see
    # ``_PREVIOUS_SWEEP_CHECKED``.
    "o1": _openai(
        15.0,
        7.50,
        60.0,
        cache_write_multiplier=1.0,
        checked=_PREVIOUS_SWEEP_CHECKED,
        note_suffix="; not on the vendor page at the 2026-12-19 sweep, rate unverified",
    ),
    "gpt-3.5-turbo": _openai(
        0.50,
        None,
        1.50,
        cache_write_multiplier=1.0,
        checked=_PREVIOUS_SWEEP_CHECKED,
        note_suffix="; not on the vendor page at the 2026-12-19 sweep, rate unverified",
    ),
    # --- Google Gemini: input, output, cache read ---
    # --- Gemini 4: no prompt-length tier on any of these (1M-token unified context). ---
    "gemini-4-carbon": _gemini(4.0, 20.0, 0.20, _GEMINI_4_CACHE_WRITE_NOTE),
    "gemini-4-argon": _gemini(4.0, 20.0, 0.20, _ARGON_NOTE),
    "gemini-4-neon": _gemini(3.0, 15.0, 0.15, _GEMINI_4_CACHE_WRITE_NOTE),
    # The id is "gemini-helium", with no "4": that is what the page and the API call it.
    # litellm has no entry for it, so this rate rests on Google's page alone (one source).
    "gemini-helium": _gemini(
        1.50,
        7.50,
        0.075,
        "single source: litellm has no entry for this model, rate is from the vendor page "
        "only; " + _GEMINI_4_CACHE_WRITE_NOTE,
    ),
    "gemini-4-hydrogen": _gemini(1.50, 7.50, 0.075, _GEMINI_4_CACHE_WRITE_NOTE),
    "gemini-3.8-flash": _gemini(0.75, 3.75, 0.075, _PROMO),
    # Not on the pricing page at the 2026-10-19 sweep or since; see
    # ``_GEMINI_UNLISTED_CHECKED``. Google routes requests to gemini-3.8-flash at the same
    # rates, so the rate is unchanged in effect.
    "gemini-3.7-flash": _gemini(
        0.75,
        3.75,
        0.075,
        _PROMO + "; deprecated, requests are routed to gemini-3.8-flash",
        checked=_GEMINI_UNLISTED_CHECKED,
    ),
    "gemini-3.6-flash": _gemini(0.75, 3.75, 0.075, _PROMO),
    # Deprecated and routed to gemini-3.6-flash, whose rate is lower than the one here.
    # Google's text does not say what rate a routed 3.5 request bills at, so this stays.
    "gemini-3.5-flash": _gemini(
        1.50,
        9.0,
        0.15,
        "deprecated, requests are routed to gemini-3.6-flash (promotional $0.75 / $3.75 / "
        "$0.075 until 2026-12-31); the page does not say which rate a routed request bills "
        "at, so this row is unverified and may overstate",
        checked=_GEMINI_UNLISTED_CHECKED,
    ),
    "gemini-3.5-flash-lite": _gemini(0.30, 2.50, 0.03),
    # Deprecated 2026-12-01 and no longer on the pricing page. Google says requests route to
    # gemini-3.5-flash-lite "at Gemini 3.5 Flash-Lite rates", which are identical to these.
    "gemini-2.5-flash": _gemini(
        0.30,
        2.50,
        0.03,
        "deprecated 2026-12-01: requests are routed to gemini-3.5-flash-lite at its rates "
        "($0.30 / $2.50 / $0.03), the same as here; no longer on the pricing page",
        checked=_PREVIOUS_SWEEP_CHECKED,
    ),
    "gemini-2.5-flash-lite": _gemini(0.10, 0.40, 0.01),
    # Deprecated 2026-12-01 and no longer on the pricing page. Google says requests route to
    # gemini-3.8-flash "at Gemini 3.8 Flash rates" ($0.75 / $3.75 / $0.075 through
    # 2026-12-31, doubling after), so the rate below very likely overstates the bill. It is
    # left as it was, with its old date, until a decision is made; see docs/decisions.md.
    "gemini-2.5-pro": _gemini(
        1.25,
        10.0,
        0.125,
        "rates for prompts up to 200k tokens; above that input is $2.50, output $15 "
        "and cache read $0.25. Deprecated 2026-12-01: Google routes requests to "
        "gemini-3.8-flash at its rates, which are lower; no longer on the pricing page, "
        "so this row is unverified and likely overstates",
        max_priced_prompt_tokens=_GEMINI_PRO_TIER,
        checked=_PREVIOUS_SWEEP_CHECKED,
    ),
}

# relax.ai, GBP per MTok: input, output. Keys are the ids relax.ai lists, lowercased. Only
# ever consulted for a call whose ``api_base`` host is relax.ai's, never by name alone —
# these ids are not unique to relax.ai. Mistral-7b-embedding is left out: embeddings do not
# go through ``complete()``.
RELAX_PRICES: dict[str, ModelPrice] = {
    "deepseek-v4-pro": _relax(1.25, 2.60),
    "deepseek-v41-flash": _relax(0.18, 0.72),
    "nemotron-3-super": _relax(0.22, 0.67),
    "muse-glimmer-30b": _relax(0.18, 0.66),
}

# Hosts an ``api_base`` may point at, and how a call sent there is priced.
#
# A host mapped to a table is a provider in its own right: the call is priced from that
# table and nowhere else, and the record names that provider. A host mapped to ``None`` is
# a first-party provider's own API, where passing ``api_base`` changes nothing about the
# bill, so the ordinary lookup applies. Any host not listed is unknown and never priced.
_ENDPOINTS: dict[str, tuple[str, dict[str, ModelPrice]] | None] = {
    "api.relax.ai": ("relax", RELAX_PRICES),
    "api.anthropic.com": None,
    "api.openai.com": None,
    "generativelanguage.googleapis.com": None,
}


def long_context_tier_exceeded(price: ModelPrice | None, total_prompt_tokens: int) -> bool:
    """Whether this call crossed into a pricing tier the table does not carry rates for."""
    if price is None or price.max_priced_prompt_tokens is None:
        return False
    return total_prompt_tokens > price.max_priced_prompt_tokens


def _split_provider(model: str) -> tuple[str, str | None]:
    """Return ``(bare_model, provider)``, asking litellm and falling back to a prefix split.

    litellm accepts both ``claude-opus-5`` and ``anthropic/claude-opus-5``, and raises for
    ids it does not recognise, so the fallback matters.
    """
    try:
        import litellm

        bare, provider, _key, _base = litellm.get_llm_provider(model=model)
        return str(bare).lower(), str(provider) if provider else None
    except Exception:
        # Not a litellm-known model. Strip a leading "provider/" if there is one.
        if "/" in model:
            provider, _, bare = model.partition("/")
            return bare.lower(), provider.lower() or None
        return model.lower(), None


def _per_mtok(entry: dict, key: str) -> float | None:
    """Convert one of litellm's per-token costs to a per-million-token rate."""
    value = entry.get(key)
    return float(value) * 1_000_000 if value is not None else None


def _litellm_version() -> str:
    try:
        import importlib.metadata as metadata

        return metadata.version("litellm")
    except Exception:
        return "unknown"


def _from_litellm(candidates: list[str]) -> tuple[ModelPrice, str] | None:
    """Build a ModelPrice from litellm's own catalogue, or ``None`` if it has no entry."""
    try:
        import litellm

        for candidate in candidates:
            entry = litellm.model_cost.get(candidate)
            if not entry or entry.get("input_cost_per_token") is None:
                continue
            price = ModelPrice(
                input_usd_per_mtok=float(entry["input_cost_per_token"]) * 1_000_000,
                output_usd_per_mtok=float(entry.get("output_cost_per_token") or 0.0) * 1_000_000,
                cache_read_usd_per_mtok=_per_mtok(entry, "cache_read_input_token_cost"),
                cache_write_usd_per_mtok=_per_mtok(entry, "cache_creation_input_token_cost"),
                source_url=_LITELLM_SOURCE,
                checked=None,
                note=f"litellm {_litellm_version()} catalogue, not independently verified",
            )
            return price, candidate
    except Exception:
        return None
    return None


def _endpoint_host(api_base: str) -> str | None:
    """The host of an ``api_base``, or ``None`` if it does not parse to one.

    ``SplitResult.hostname`` is already lowercased and has any port removed.
    """
    try:
        host = urlsplit(api_base.strip()).hostname
    except (AttributeError, ValueError):
        return None
    return host or None


def _look_up_at_endpoint(model: str, api_base: str) -> PriceLookup | None:
    """Price a call sent to ``api_base``, or ``None`` to fall through to the name lookup.

    Falls through only for a first-party provider's own host. Every other outcome is final:
    a known custom endpoint prices from its own table or not at all, and an unknown one is
    never priced, because the model name says nothing reliable about who is billing.
    """
    host = _endpoint_host(api_base)
    if host is not None and host in _ENDPOINTS:
        endpoint = _ENDPOINTS[host]
        if endpoint is None:
            return None
        provider, table = endpoint
        # litellm needs a routing prefix ("openai/DeepSeek-V4-Pro") to reach an
        # OpenAI-compatible endpoint. It says how to talk to the host, not who hosts the
        # model, so it is dropped before the lookup.
        bare = model.partition("/")[2] if "/" in model else model
        bare = bare.strip().lower()
        price = table.get(bare)
        return PriceLookup(
            price=price,
            provider=provider,
            priced_as=bare if price is not None else None,
            source="gateway_table" if price is not None else "unknown",
        )
    return PriceLookup(
        price=None,
        provider=host,
        priced_as=None,
        source="unknown",
        unknown_endpoint=True,
    )


def look_up_price(model: str | None, *, api_base: str | None = None) -> PriceLookup:
    """Resolve a model id to published rates.

    With an ``api_base``, the endpoint's host decides first; see :func:`_look_up_at_endpoint`.
    Otherwise, or for a first-party host, tries in order: this module's table on the bare
    id, the same with a release-date suffix stripped, then litellm's catalogue. Anything
    else resolves to no price, which the caller records as a null cost.
    """
    if not model or not isinstance(model, str):
        return PriceLookup(price=None, provider=None, priced_as=None, source="unknown")

    if isinstance(api_base, str) and api_base.strip():
        at_endpoint = _look_up_at_endpoint(model.strip(), api_base)
        if at_endpoint is not None:
            return at_endpoint

    bare, provider = _split_provider(model.strip())
    undated = _DATE_SUFFIX.sub("", bare)

    for candidate in (bare, undated):
        price = PRICES.get(candidate)
        if price is not None:
            return PriceLookup(
                price=price,
                provider=provider,
                priced_as=candidate,
                source="gateway_table",
            )

    fallback = _from_litellm([model.strip().lower(), bare, undated])
    if fallback is not None:
        price, matched = fallback
        return PriceLookup(price=price, provider=provider, priced_as=matched, source="litellm")

    return PriceLookup(price=None, provider=provider, priced_as=None, source="unknown")


def cost_usd(
    price: ModelPrice | None,
    *,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int,
    cache_write_tokens: int,
) -> float | None:
    """Total USD for one call, or ``None`` when it cannot be computed honestly.

    Returns ``None`` if there is no price at all, if a token category has a non-zero count
    but no published rate, or if the price is not in dollars — this function has no
    exchange rate, and a pound figure returned as dollars is exactly the confident wrong
    number this library exists to prevent. :func:`costs_usd_and_gbp` handles any currency.
    """
    if price is None or price.currency != "USD":
        return None
    return cost_native(
        price,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read_tokens,
        cache_write_tokens=cache_write_tokens,
    )


def costs_usd_and_gbp(
    price: ModelPrice | None,
    *,
    usd_per_gbp: float,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int,
    cache_write_tokens: int,
) -> tuple[float | None, float | None]:
    """``(cost_usd, cost_gbp)`` for one call, each ``None`` when it cannot be computed.

    The figure in the price's own currency is exact; the other is converted once, at
    ``usd_per_gbp``. A GBP rate is never converted to dollars and back again, which would
    only return the published pounds figure if both conversions used the same rate.
    """
    native = cost_native(
        price,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read_tokens,
        cache_write_tokens=cache_write_tokens,
    )
    if native is None or price is None:
        return None, None
    if price.currency == "USD":
        return native, fx.usd_to_gbp(native, usd_per_gbp)
    if price.currency == "GBP":
        return fx.gbp_to_usd(native, usd_per_gbp), native
    return None, None


def cost_native(
    price: ModelPrice | None,
    *,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int,
    cache_write_tokens: int,
) -> float | None:
    """Total for one call in ``price.currency``, or ``None`` when it cannot be computed.

    ``None`` if there is no price at all, or if a token category has a non-zero count but
    no published rate. Treating an unknown rate as zero would understate the bill, and
    understating it silently is the one failure this library cannot afford.
    """
    if price is None:
        return None

    charges = (
        (input_tokens, price.input_usd_per_mtok),
        (output_tokens, price.output_usd_per_mtok),
        (cache_read_tokens, price.cache_read_usd_per_mtok),
        (cache_write_tokens, price.cache_write_usd_per_mtok),
    )

    total = 0.0
    for tokens, rate in charges:
        if not tokens:
            continue
        if rate is None:
            return None
        total += tokens * rate

    return round(total / 1_000_000, 10)
