"""Model resolution and the USD arithmetic."""

from __future__ import annotations

import pytest

from llm_gateway import pricing


class TestModelResolution:
    def test_exact_match_uses_the_gateway_table(self):
        lookup = pricing.look_up_price("claude-haiku-4-5")
        assert lookup.source == "gateway_table"
        assert lookup.priced_as == "claude-haiku-4-5"
        assert lookup.price.input_usd_per_mtok == 1.0

    def test_release_date_suffix_is_stripped(self):
        lookup = pricing.look_up_price("claude-haiku-4-5-20251001")
        assert lookup.source == "gateway_table"
        assert lookup.priced_as == "claude-haiku-4-5"

    def test_iso_date_suffix_is_stripped(self):
        lookup = pricing.look_up_price("gpt-4o-2024-08-06")
        assert lookup.priced_as == "gpt-4o"
        assert lookup.price.input_usd_per_mtok == 2.50

    def test_provider_prefix_is_stripped_and_reported(self):
        lookup = pricing.look_up_price("anthropic/claude-opus-5")
        assert lookup.source == "gateway_table"
        assert lookup.priced_as == "claude-opus-5"
        assert lookup.provider == "anthropic"

    def test_gemini_3_8_flash_is_priced_from_the_table_not_the_litellm_fallback(self):
        """Added by the 2026-09-07 sweep; it launched after the previous one.

        litellm already knew it, so it priced before this entry existed — but through the
        fallback, which carries ``checked=None`` and a "not independently verified" note.
        The assertion that matters is the source, not the rates: a model quietly priced
        from litellm's catalogue is the shape a stale table takes before anyone notices.
        """
        lookup = pricing.look_up_price("gemini-3.8-flash")
        assert lookup.source == "gateway_table"
        assert lookup.price.checked == pricing._CHECKED
        assert lookup.price.input_usd_per_mtok == 0.75
        assert lookup.price.output_usd_per_mtok == 3.75
        assert lookup.price.cache_read_usd_per_mtok == 0.075

    def test_unknown_model_resolves_to_no_price(self):
        lookup = pricing.look_up_price("not-a-real-model-9000")
        assert lookup.source == "unknown"
        assert lookup.price is None
        assert lookup.priced_as is None

    def test_no_price_for_a_missing_model_name(self):
        assert pricing.look_up_price(None).source == "unknown"
        assert pricing.look_up_price("").source == "unknown"

    def test_an_unreleased_version_does_not_inherit_its_predecessors_rates(self):
        """The regression that matters: no fuzzy prefix matching.

        A model we have never priced must not quietly bill at the rates of the nearest
        name, which would produce a wrong figure that looks entirely credible.
        """
        lookup = pricing.look_up_price("claude-opus-5-1")
        assert lookup.priced_as != "claude-opus-5"

    def test_litellm_supplies_a_fallback_for_models_absent_from_the_table(self):
        litellm = pytest.importorskip("litellm")
        candidate = next(
            (
                name
                for name, entry in litellm.model_cost.items()
                if name not in pricing.PRICES
                and "/" not in name
                and entry.get("input_cost_per_token")
            ),
            None,
        )
        assert candidate is not None, "expected litellm to know a model we do not"

        lookup = pricing.look_up_price(candidate)
        assert lookup.source == "litellm"
        assert lookup.price is not None
        # A fallback price has no date we checked it, and says where it came from.
        assert lookup.price.checked is None
        assert "litellm" in lookup.price.note


class TestCostArithmetic:
    def test_worked_example_with_caching(self):
        """Haiku 4.5 at $1 in / $5 out / $1.25 5m-write / $0.10 read per MTok."""
        price = pricing.PRICES["claude-haiku-4-5"]
        usd = pricing.cost_usd(
            price,
            input_tokens=1200,
            output_tokens=340,
            cache_read_tokens=8000,
            cache_write_tokens=2000,
        )
        # 1200(1.00) + 340(5.00) + 8000(0.10) + 2000(1.25) = 6200 per million
        assert usd == pytest.approx(0.0062)

    def test_no_price_means_no_cost(self):
        assert (
            pricing.cost_usd(
                None,
                input_tokens=10,
                output_tokens=10,
                cache_read_tokens=0,
                cache_write_tokens=0,
            )
            is None
        )

    def test_a_missing_rate_with_tokens_charged_refuses_to_price(self):
        """An unpublished rate must not be treated as free."""
        price = pricing.PRICES["gemini-2.5-flash"]
        assert price.cache_write_usd_per_mtok is None
        assert (
            pricing.cost_usd(
                price,
                input_tokens=100,
                output_tokens=100,
                cache_read_tokens=0,
                cache_write_tokens=50,
            )
            is None
        )

    def test_a_missing_rate_with_no_tokens_is_harmless(self):
        price = pricing.PRICES["gemini-2.5-flash"]
        usd = pricing.cost_usd(
            price,
            input_tokens=1_000_000,
            output_tokens=0,
            cache_read_tokens=0,
            cache_write_tokens=0,
        )
        assert usd == pytest.approx(0.30)

    def test_zero_tokens_cost_nothing(self):
        usd = pricing.cost_usd(
            pricing.PRICES["claude-opus-5"],
            input_tokens=0,
            output_tokens=0,
            cache_read_tokens=0,
            cache_write_tokens=0,
        )
        assert usd == 0.0


class TestLongContextTiers:
    def test_a_prompt_within_the_tier_is_priceable(self):
        assert not pricing.long_context_tier_exceeded(pricing.PRICES["gemini-2.5-pro"], 199_999)

    def test_a_prompt_past_the_tier_is_flagged(self):
        assert pricing.long_context_tier_exceeded(pricing.PRICES["gemini-2.5-pro"], 200_001)

    def test_models_without_a_tier_are_never_flagged(self):
        price = pricing.PRICES["claude-opus-5"]
        assert price.max_priced_prompt_tokens is None
        assert not pricing.long_context_tier_exceeded(price, 900_000)

    @pytest.mark.parametrize(
        "model",
        [
            "gpt-6-astra",
            "gpt-6.1-sol",
            "gpt-6-sol",
            "gpt-6-luna",
            "gpt-5.6-sol",
            "gpt-5.6-terra",
            "gpt-5.6-luna",
            "gpt-5.5",
            "gpt-5.4",
        ],
    )
    def test_every_openai_model_with_a_published_long_tier_carries_it(self, model):
        """gpt-5.5 and gpt-5.4 shipped without this and were billed at the low tier.

        OpenAI publishes the 272k threshold two different ways — extra columns on the
        GPT-5.6 rows, a ``(<272K context length)`` suffix in the row label on gpt-5.5 and
        gpt-5.4 — and the second form was read as "no tier". Above the threshold both of
        those models roughly double on input, so the miss understated the bill rather than
        overstating it. Parametrised over the whole family so a newly added sibling has to
        make a deliberate choice rather than inheriting the default.
        """
        price = pricing.PRICES[model]
        assert price.max_priced_prompt_tokens == pricing._OPENAI_TIER
        assert not pricing.long_context_tier_exceeded(price, pricing._OPENAI_TIER)
        assert pricing.long_context_tier_exceeded(price, pricing._OPENAI_TIER + 1)

    @pytest.mark.parametrize("model", ["gpt-5.5", "gpt-5.4"])
    def test_a_long_prompt_on_the_older_gpt5_models_is_unpriced_not_cheap(self, model):
        """The tier must make a long prompt refuse to price, not price at the low rate.

        ``long_context_tier_exceeded`` is only half the guard: it is worth nothing unless
        the low-tier rates are still what the table carries, so the caller has something
        to reject. Asserting both together is what makes this test fail if someone
        "fixes" the miss by writing the *high* rates in instead.
        """
        price = pricing.PRICES[model]
        below = pricing.cost_usd(
            price,
            input_tokens=1_000_000,
            output_tokens=0,
            cache_read_tokens=0,
            cache_write_tokens=0,
        )
        assert below == pytest.approx(price.input_usd_per_mtok)
        assert pricing.long_context_tier_exceeded(price, 272_001)


# Rows the vendor page no longer carries, so the latest sweep could not re-audit them and
# their date must stay at the last audit. Adding a name here is a deliberate statement that
# a rate is unverified; do it only when the page genuinely has no row.
UNLISTED_ON_VENDOR_PAGE = {"gemini-3.7-flash", "gemini-3.5-flash"}

# Rows corrected on their own date, outside a sweep, after the vendor page and litellm both
# disagreed with the table. Each carries its own re-check date; the rest keep the sweep date.
RECHECKED_ON_OWN_DATE = {"gpt-5.6-sol": pricing._GPT_5_6_SOL_CHECKED}

# Rows last audited at the 2026-10-19 sweep and absent from the vendor pages read on
# 2026-12-19, so the December sweep could not re-audit them and their date stays put.
UNLISTED_SINCE_LAST_SWEEP = {
    "gemini-2.5-pro",
    "gemini-2.5-flash",
    "claude-haiku-3-5",
    "o1",
    "gpt-3.5-turbo",
}


class TestNewModels2026_10:
    """Rates added by the 2026-10-19 sweep, each read from the vendor page and agreeing
    with litellm's independent catalogue (the cross-check test below compares them)."""

    @pytest.mark.parametrize(
        ("model", "rates"),
        [
            ("claude-opus-5-5", (4.0, 20.0, 5.0, 0.20)),
            ("claude-sonnet-5-5", (2.0, 10.0, 2.50, 0.10)),
            ("claude-haiku-5-5", (0.10, 0.50, 0.125, 0.01)),
        ],
    )
    def test_anthropic_5_5_rates_come_from_the_table(self, model, rates):
        lookup = pricing.look_up_price(model)
        assert lookup.source == "gateway_table"
        price = lookup.price
        assert (
            price.input_usd_per_mtok,
            price.output_usd_per_mtok,
            price.cache_write_usd_per_mtok,
            price.cache_read_usd_per_mtok,
        ) == rates

    def test_5_5_cache_reads_are_not_the_older_models_multiplier(self):
        """Opus 5.5 / Sonnet 5.5 cache hits are 0.05x input, not the usual 0.1x."""
        assert pricing.PRICES["claude-sonnet-5-5"].cache_read_usd_per_mtok == 0.10
        assert pricing.PRICES["claude-sonnet-5"].cache_read_usd_per_mtok == 0.20

    def test_haiku_5_5_refuses_to_price_past_100k_prompt_tokens(self):
        price = pricing.PRICES["claude-haiku-5-5"]
        assert price.max_priced_prompt_tokens == 100_000
        assert not pricing.long_context_tier_exceeded(price, 100_000)
        assert pricing.long_context_tier_exceeded(price, 100_001)

    @pytest.mark.parametrize(
        ("model", "rates"),
        [
            ("gpt-6-astra", (10.0, 1.0, 50.0, 12.5)),
            ("gpt-6.1-sol", (2.0, 0.10, 10.0, 2.5)),
            ("gpt-6-sol", (2.0, 0.20, 10.0, 2.5)),
            ("gpt-6-luna", (0.10, 0.01, 0.50, 0.125)),
        ],
    )
    def test_gpt_6_rates_come_from_the_table(self, model, rates):
        lookup = pricing.look_up_price(model)
        assert lookup.source == "gateway_table"
        price = lookup.price
        assert (
            price.input_usd_per_mtok,
            price.cache_read_usd_per_mtok,
            price.output_usd_per_mtok,
            price.cache_write_usd_per_mtok,
        ) == rates

    @pytest.mark.parametrize(
        ("model", "rates"),
        [
            ("gemini-4-argon", (4.0, 20.0, 0.20)),
            ("gemini-3.5-flash-lite", (0.30, 2.50, 0.03)),
        ],
    )
    def test_new_gemini_rates_come_from_the_table(self, model, rates):
        lookup = pricing.look_up_price(model)
        assert lookup.source == "gateway_table"
        assert lookup.price.checked == pricing._CHECKED
        price = lookup.price
        assert (
            price.input_usd_per_mtok,
            price.output_usd_per_mtok,
            price.cache_read_usd_per_mtok,
        ) == rates

    def test_gemini_4_argon_note_carries_the_december_doubling(self):
        note = pricing.PRICES["gemini-4-argon"].note
        assert "2026-11-30" in note and "2026-12-01" in note

    def test_the_flash_promo_note_still_says_it_doubles_on_2027_01_01(self):
        for name in ("gemini-3.8-flash", "gemini-3.6-flash"):
            assert "2027-01-01" in pricing.PRICES[name].note, name


class TestProvenance:
    def test_every_rate_carries_a_source_and_a_date(self):
        for name, price in pricing.PRICES.items():
            assert price.source_url.startswith("https://"), name
            if name in RECHECKED_ON_OWN_DATE:
                expected = RECHECKED_ON_OWN_DATE[name]
            elif name in UNLISTED_ON_VENDOR_PAGE:
                expected = pricing._GEMINI_UNLISTED_CHECKED
            elif name in UNLISTED_SINCE_LAST_SWEEP:
                expected = pricing._PREVIOUS_SWEEP_CHECKED
            else:
                expected = pricing._CHECKED
            assert price.checked == expected, name

    def test_gpt_5_6_sol_matches_the_2026_12_19_page(self):
        price = pricing.PRICES["gpt-5.6-sol"]
        assert (
            price.input_usd_per_mtok,
            price.cache_read_usd_per_mtok,
            price.cache_write_usd_per_mtok,
            price.output_usd_per_mtok,
        ) == (5.0, 0.50, 6.25, 30.0)

    def test_the_table_agrees_with_litellms_independent_catalogue(self):
        """Cross-check against a second source to catch transcription errors.

        Only rates that both sources publish are compared. Where litellm has no entry for
        a model, or either side leaves a category unpriced, there is nothing to compare
        and the disagreement is recorded in the table's own notes instead.
        """
        litellm = pytest.importorskip("litellm")
        fields = (
            ("input_usd_per_mtok", "input_cost_per_token"),
            ("output_usd_per_mtok", "output_cost_per_token"),
            ("cache_read_usd_per_mtok", "cache_read_input_token_cost"),
            ("cache_write_usd_per_mtok", "cache_creation_input_token_cost"),
        )

        compared = 0
        for name, price in pricing.PRICES.items():
            entry = litellm.model_cost.get(name)
            if not entry:
                continue
            for ours_field, theirs_key in fields:
                ours = getattr(price, ours_field)
                theirs = entry.get(theirs_key)
                if ours is None or theirs is None:
                    continue
                assert ours == pytest.approx(theirs * 1_000_000), f"{name}.{ours_field}"
                compared += 1

        assert compared > 40, "expected a meaningful number of rates to cross-check"
