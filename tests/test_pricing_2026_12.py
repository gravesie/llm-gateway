"""Rates added or changed by the 2026-12-19 sweep, each read from the vendors' raw pages.

Where litellm's catalogue has an entry it is the independent second source and is compared
here; where it has none (Gemini Helium, gpt-6.3-astra) the row says so in its own note and
a test below pins that wording, so the single-source status cannot be dropped silently.
"""

from __future__ import annotations

import pytest

from llm_gateway import pricing

# (input, output, cache read) per MTok, from Google's pricing page.
GEMINI_4 = {
    "gemini-4-carbon": (4.0, 20.0, 0.20),
    "gemini-4-argon": (4.0, 20.0, 0.20),
    "gemini-4-neon": (3.0, 15.0, 0.15),
    "gemini-helium": (1.50, 7.50, 0.075),
    "gemini-4-hydrogen": (1.50, 7.50, 0.075),
}


class TestGemini4:
    @pytest.mark.parametrize(("model", "rates"), list(GEMINI_4.items()))
    def test_rates_come_from_the_table_at_the_sweep_date(self, model, rates):
        lookup = pricing.look_up_price(model)
        assert lookup.source == "gateway_table"
        price = lookup.price
        assert (
            price.input_usd_per_mtok,
            price.output_usd_per_mtok,
            price.cache_read_usd_per_mtok,
        ) == rates
        assert price.checked == pricing._CHECKED

    @pytest.mark.parametrize("model", list(GEMINI_4))
    def test_no_prompt_length_tier_is_recorded(self, model):
        """The page shows one set of rates and a unified 1M-token context for each."""
        assert pricing.PRICES[model].max_priced_prompt_tokens is None

    @pytest.mark.parametrize("model", list(GEMINI_4))
    def test_cache_write_stays_unpriced_and_the_2027_change_is_noted(self, model):
        price = pricing.PRICES[model]
        assert price.cache_write_usd_per_mtok is None
        assert "2027-01-12" in price.note
        assert "1.25x" in price.note

    def test_a_cache_write_on_gemini_4_refuses_to_price(self):
        cost = pricing.cost_usd(
            pricing.PRICES["gemini-4-carbon"],
            input_tokens=1000,
            output_tokens=1000,
            cache_read_tokens=0,
            cache_write_tokens=500,
        )
        assert cost is None

    def test_helium_is_keyed_without_the_4(self):
        """Google's id is ``gemini-helium``; ``gemini-4-helium`` does not exist."""
        assert "gemini-helium" in pricing.PRICES
        assert "gemini-4-helium" not in pricing.PRICES

    def test_helium_note_says_it_rests_on_one_source(self):
        assert "single source" in pricing.PRICES["gemini-helium"].note

    def test_argon_is_priced_at_carbons_rates_and_says_it_is_deprecated(self):
        argon = pricing.PRICES["gemini-4-argon"]
        carbon = pricing.PRICES["gemini-4-carbon"]
        assert (argon.input_usd_per_mtok, argon.output_usd_per_mtok) == (
            carbon.input_usd_per_mtok,
            carbon.output_usd_per_mtok,
        )
        assert "deprecated" in argon.note
        assert "2026-12-15" in argon.note
        assert "unverified" in argon.note  # which model name the response reports

    @pytest.mark.parametrize(
        "model", ["gemini-4-carbon", "gemini-4-argon", "gemini-4-neon", "gemini-4-hydrogen"]
    )
    def test_agrees_with_litellms_catalogue(self, model):
        """The existing cross-check looks up bare ids; litellm keys Gemini as ``gemini/<id>``."""
        litellm = pytest.importorskip("litellm")
        entry = litellm.model_cost.get(f"gemini/{model}")
        assert entry, f"litellm has no gemini/{model}"
        price = pricing.PRICES[model]
        assert price.input_usd_per_mtok == pytest.approx(entry["input_cost_per_token"] * 1e6)
        assert price.output_usd_per_mtok == pytest.approx(entry["output_cost_per_token"] * 1e6)
        assert price.cache_read_usd_per_mtok == pytest.approx(
            entry["cache_read_input_token_cost"] * 1e6
        )


class TestDeprecatedRowsKeepTheirDates:
    def test_gemini_2_5_pro_notes_the_reroute_and_that_it_likely_overstates(self):
        price = pricing.PRICES["gemini-2.5-pro"]
        assert "gemini-3.8-flash" in price.note
        assert "overstates" in price.note
        assert price.checked == pricing._PREVIOUS_SWEEP_CHECKED

    def test_gemini_3_5_flash_notes_the_reroute(self):
        assert "gemini-3.6-flash" in pricing.PRICES["gemini-3.5-flash"].note

    def test_gemini_2_5_flash_rate_equals_its_routing_targets_rate(self):
        old = pricing.PRICES["gemini-2.5-flash"]
        new = pricing.PRICES["gemini-3.5-flash-lite"]
        assert (old.input_usd_per_mtok, old.output_usd_per_mtok, old.cache_read_usd_per_mtok) == (
            new.input_usd_per_mtok,
            new.output_usd_per_mtok,
            new.cache_read_usd_per_mtok,
        )


class TestAnthropic5_2:
    @pytest.mark.parametrize("model", ["claude-fable-5-2", "claude-mythos-5-2"])
    def test_rates(self, model):
        lookup = pricing.look_up_price(model)
        assert lookup.source == "gateway_table"
        price = lookup.price
        # input, output, 5m cache write, cache read
        assert (
            price.input_usd_per_mtok,
            price.output_usd_per_mtok,
            price.cache_write_usd_per_mtok,
            price.cache_read_usd_per_mtok,
        ) == (8.0, 40.0, 10.0, 0.20)
        assert price.checked == pricing._CHECKED

    def test_cache_read_is_the_0_025x_multiplier(self):
        price = pricing.PRICES["claude-fable-5-2"]
        assert price.cache_read_usd_per_mtok == pytest.approx(price.input_usd_per_mtok * 0.025)


# (input, cached input, output, 30m cache write) per MTok, from OpenAI's Standard table.
GPT_NEW = {
    "gpt-6.3-astra": (8.0, 0.40, 40.0, 10.0),
    "gpt-6.2-astra": (8.0, 0.40, 40.0, 10.0),
    "gpt-6.2-sol": (2.0, 0.10, 10.0, 2.5),
    "gpt-6.1-terra": (1.0, 0.05, 5.0, 1.25),
}


class TestOpenAI2026_12:
    @pytest.mark.parametrize(("model", "rates"), list(GPT_NEW.items()))
    def test_gpt_6_rates_and_the_272k_tier(self, model, rates):
        price = pricing.look_up_price(model).price
        assert (
            price.input_usd_per_mtok,
            price.cache_read_usd_per_mtok,
            price.output_usd_per_mtok,
            price.cache_write_usd_per_mtok,
        ) == rates
        assert price.max_priced_prompt_tokens == 272_000
        assert price.checked == pricing._CHECKED

    @pytest.mark.parametrize("model", ["gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.1-terra"])
    def test_agrees_with_litellms_catalogue(self, model):
        litellm = pytest.importorskip("litellm")
        entry = litellm.model_cost[model]
        price = pricing.PRICES[model]
        assert price.input_usd_per_mtok == pytest.approx(entry["input_cost_per_token"] * 1e6)
        assert price.output_usd_per_mtok == pytest.approx(entry["output_cost_per_token"] * 1e6)

    def test_gpt_6_3_astra_note_says_it_rests_on_one_source(self):
        assert "single source" in pricing.PRICES["gpt-6.3-astra"].note

    def test_the_12h_cache_write_is_flagged_as_unpriced_in_the_note(self):
        assert "12-hour" in pricing.PRICES["gpt-6.2-sol"].note

    @pytest.mark.parametrize("model", ["gpt-5.5-pro", "gpt-5.4-pro"])
    def test_pro_models_have_the_tier_and_no_cache_read_rate(self, model):
        price = pricing.PRICES[model]
        assert (price.input_usd_per_mtok, price.output_usd_per_mtok) == (30.0, 180.0)
        assert price.cache_read_usd_per_mtok is None
        assert price.max_priced_prompt_tokens == 272_000
        assert (
            pricing.cost_usd(
                price, input_tokens=0, output_tokens=0, cache_read_tokens=10, cache_write_tokens=0
            )
            is None
        )

    @pytest.mark.parametrize(
        ("model", "rates"),
        [("gpt-5.4-mini", (0.75, 0.075, 4.50)), ("gpt-5.4-nano", (0.20, 0.02, 1.25))],
    )
    def test_mini_and_nano_have_no_tier_and_no_cache_write_surcharge(self, model, rates):
        price = pricing.PRICES[model]
        assert (
            price.input_usd_per_mtok,
            price.cache_read_usd_per_mtok,
            price.output_usd_per_mtok,
        ) == rates
        assert price.max_priced_prompt_tokens is None
        assert price.cache_write_usd_per_mtok == price.input_usd_per_mtok


class TestRelax2026_12:
    def test_deepseek_v4_pro_moved(self):
        price = pricing.RELAX_PRICES["deepseek-v4-pro"]
        assert (price.input_usd_per_mtok, price.output_usd_per_mtok) == (1.25, 2.60)

    @pytest.mark.parametrize(
        ("model", "rates"),
        [
            ("deepseek-v41-flash", (0.18, 0.72)),
            ("nemotron-3-super", (0.22, 0.67)),
            ("muse-glimmer-30b", (0.18, 0.66)),
        ],
    )
    def test_the_other_rows_did_not_move(self, model, rates):
        price = pricing.RELAX_PRICES[model]
        assert (price.input_usd_per_mtok, price.output_usd_per_mtok) == rates

    def test_note_says_prices_are_before_vat(self):
        for price in pricing.RELAX_PRICES.values():
            assert "before VAT" in price.note
