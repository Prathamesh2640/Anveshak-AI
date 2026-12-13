import re
import time

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from anveshak.core.guard.scrub import scrub, scrub_cut


@pytest.mark.parametrize(
    "secret, label",
    [
        ("a.b@c.in", "[email]"),
        ("+91 98765 43210", "[phone]"),
        ("9876543210", "[phone]"),
        ("098765-43210", "[phone]"),
        ("९८७६५४३२१०", "[phone]"),
        ("1234 5678 9012", "[number]"),
        ("4111111111111111", "[number]"),
        ("ABCDE1234F", "[id]"),
    ],
)
def test_personal_identifiers_are_replaced(secret, label):
    assert scrub(f"my detail is {secret} ok") == f"my detail is {label} ok"


@pytest.mark.parametrize(
    "text",
    [
        "SQL 2025",
        "top 10",
        "30 min",
        "python3.12",
        "DSA in 90 days",
        "नौकरी के लिए एक्सेल",
        "error 404 500",
    ],
)
def test_ordinary_numbers_and_words_are_left_alone(text):
    assert scrub(text) == text


PIECES = st.sampled_from(["9876543210", "+91", " ", "-", "a@b.co", "word", "12", "@", "."])


@given(st.lists(PIECES).map("".join))
@example("@9876543210word@word")  # a handle that shows only once the number beside it is gone
def test_no_address_or_mobile_number_is_left_and_scrubbing_twice_changes_nothing(text):
    cleaned = scrub(text)

    assert not re.search(r"[\w.+-]+@[\w-]+\.\w+", cleaned)
    assert not re.search(r"(?<!\d)[6-9]\d{9}(?!\d)", cleaned)
    assert scrub(cleaned) == cleaned


@pytest.mark.parametrize(
    "text",
    [
        "call 9876543210 1 week",
        "option 2 9876543210",
        "98765.43210",
        "987.654.3210",
        "98765  43210",
        "98765 43210",
        "98765–43210",
        "(+91) (98765) 43210",
        "98765\u200b43210",
        "name＠example.com",
        "ravi.kumar@okhdfcbank",
        "1234.5678.9012",
        "9876543000 - 10000",
        "234567890000-234567890000",
        "2023 2024 2025",  # shaped like an id number, so it goes even though it may be years
    ],
)
def test_identifiers_written_another_way_are_still_removed(text):
    cleaned = scrub(text)

    assert not re.search(r"\d{4}[\s.–-]*\d{4}", cleaned) and "@" not in cleaned and "＠" not in cleaned


@pytest.mark.parametrize(
    "text",
    ["jobs paying 500000 - 800000", "fees 100000-250000 a year", "salary 60000 \u2013 80000 rupees"],
)
def test_a_salary_range_is_left_alone(text):
    assert scrub(text) == text


@pytest.mark.parametrize("text", ["98765/43210", "98765_43210"])
def test_a_mobile_number_split_by_a_slash_or_underscore_is_removed(text):
    assert scrub(f"ring {text} now") == "ring [phone] now"


@pytest.mark.parametrize(
    "place",
    [
        "12.9716, 77.5946",
        "12.9716,77.5946",
        "12.9716 77.5946",
        "-33.8688, 151.2093",
        "12.9716° N, 77.5946° E",
        "१२.९७१६, ७७.५९४६",
    ],
)
def test_coordinates_are_replaced(place):
    assert scrub(f"cafes near {place} please") == "cafes near [location] please"


@pytest.mark.parametrize("text", ["python 3.12 vs 3.13", "gpa 8.75, 9.1", "version 1.2.345 and 2.0"])
def test_ordinary_decimals_are_not_places(text):
    assert scrub(text) == text


@pytest.mark.parametrize("link", ["_ab@cd", "ab@cdABCDE1234F", "ABCDE1234F_ab@cd"])
def test_identifiers_glued_in_a_long_chain_are_dropped_whole_and_quickly(link):
    # each link shows only once the one before it is gone, so a long chain would cost a pass per link
    text = (link * 1000)[:6000]
    started = time.perf_counter()

    cleaned = scrub(text)

    assert time.perf_counter() - started < 0.4
    assert "@" not in cleaned and "ABCDE1234F" not in cleaned


def test_a_few_glued_identifiers_still_leave_the_rest_of_the_request():
    assert scrub("sql ab@cd_ab@cd joins") == "sql [id][id] joins"


def test_an_address_longer_than_any_real_one_leaves_no_piece_behind():
    assert scrub("x" * 70 + "@y.com") == "[email]"


def test_three_payment_addresses_glued_together_leave_no_name_behind():
    assert scrub("ram@okaxis_sita@oksbi_gita@paytm") == "[id][id][id]"


@pytest.mark.parametrize("piece", [".", "-", "a.", "a-", "a@", "x"])
def test_a_long_run_costs_time_in_proportion_to_its_length(piece):
    text = (piece * 60_000)[:60_000]
    started = time.perf_counter()

    scrub(text)

    assert time.perf_counter() - started < 0.5


def test_cutting_a_scrubbed_text_uncovers_no_identifier():
    # the letters after the tax id are what hid it: the cut takes them away
    assert scrub_cut("pan ABCDE1234FXYZ", 14) == "pan [id]"
