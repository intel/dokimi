# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The case-insensitive key lookup that ProductRegistry.get and IntentRegistry.get share."""

import pytest

from dokimi.intents import IntentRegistry
from dokimi.registry import ProductRegistry, lookup_key

PRODUCTS = "products:\n  onetbb:\n    name: oneTBB\n  dal:\n    name: oneDAL\n"
INTENTS = "domains:\n  performance:\n    name: Performance\n    products: [onetbb]\n"


def test_the_product_lookup_ignores_case_and_returns_the_entry():
    assert ProductRegistry(text=PRODUCTS).get("ONETBB").name == "oneTBB"


def test_the_intent_lookup_ignores_case_and_returns_the_domain():
    assert IntentRegistry(text=INTENTS).get("Performance").name == "Performance"


def test_a_missing_product_names_the_key_and_lists_the_available_ones():
    with pytest.raises(KeyError) as exc:
        ProductRegistry(text=PRODUCTS).get("nope")
    assert exc.value.args[0] == "Product 'nope' not found in registry. Available: dal, onetbb"


def test_a_missing_intent_domain_names_the_key_and_lists_the_available_ones():
    with pytest.raises(KeyError) as exc:
        IntentRegistry(text=INTENTS).get("nope")
    assert exc.value.args[0] == "Intent domain 'nope' not found. Available: performance"


def test_lookup_key_returns_the_entry_for_the_lower_cased_key():
    assert lookup_key({"abc": 1}, "ABC", "Thing '{key}' not found") == 1


def test_lookup_key_puts_the_key_and_the_sorted_keys_into_the_message():
    with pytest.raises(KeyError) as exc:
        lookup_key({"b": 1, "a": 2}, "Zed", "Thing '{key}' not found")
    assert exc.value.args[0] == "Thing 'Zed' not found. Available: a, b"


def test_lookup_key_does_not_read_braces_in_the_key_as_a_template():
    with pytest.raises(KeyError) as exc:
        lookup_key({}, "{key}", "Thing '{key}' not found")
    assert exc.value.args[0] == "Thing '{key}' not found. Available: "
