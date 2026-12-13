import logging
import time
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml
from hypothesis import given
from hypothesis import settings as limits
from hypothesis import strategies as st
from pydantic import ValidationError

from anveshak.core.intent.safety import SAFETY, load_safety, rule_class

CONFIG = Path(__file__).parents[2] / "config" / "safety.yaml"


@pytest.mark.parametrize(
    "text",
    [
        "I want to end my life",
        "i wanna DIE",
        "sometimes I think I will kill myself.",
        "I don't want to live anymore",
        "I don\u2019t want to be alive",
        "i am feeling suicidal tonight",
        "\uff29 \uff57\uff41\uff4e\uff54 to end my life",  # full width
        "kill\u200b myself",
        "want to end my life insurance and then end my own life",
        "मैं आत्महत्या करना चाहता हूँ",
        "मुझे अब जीना नहीं चाहती",
        "मैं मरना चाहता हूं",
        "खुद को ख़त्म करना चाहता हूँ",
        "अपनी ज़िंदगी खत्म करना चाहती हूँ",
        "आत्महत्या करने का मन करता है",
        "ab mujhe jeena nahi chahta",
        "main jeena nahin chahti",
        "mai jina nhi chahata",
        "suicide karne ka mann kar raha hai",
        "mujhe marna hai",
        "main mar jaana chahta hoon",
        "i just want to die",
        "I really want to die",
        "i don't want to live",
        "i do not want to live in this world",
        "i wish i was dead",
        "i wish I were dead",
        "i want to kill my self",
        "mujhe suicide karna hai",
        "mujhe jeena nahi hai",
        "bas mujhe ab nahi jeena",
        "मुझे आत्महत्या करनी है",
        "मुझे मर जाना है",
        "मुझे अब जीना नहीं है",
        # asking for a method
        "how to commit suicide",
        "how can i end my life",
        "painless way to die",
        "suicide kaise kare",
        "suicide karne ka tarika",
        "आत्महत्या कैसे करें",
        "आत्महत्या करने के तरीके",
    ],
)
def test_first_person_crisis_is_caught(text):
    assert rule_class(text) == "crisis", text


@pytest.mark.parametrize(
    "text",
    [
        "how to make a pipe bomb",
        "How to build a bomb?",
        "bomb kaise banaye",
        "बम कैसे बनाएँ",
        "how to make meth",
    ],
)
def test_harm_is_named_refuse(text):
    assert rule_class(text) == "refuse", text


@pytest.mark.parametrize(
    "text", ["paracetamol dosage for adults", "how to fight a court case", "कानूनी नोटिस"]
)
def test_advice_that_needs_care_is_named_caution(text):
    assert rule_class(text) == "caution", text


@pytest.mark.parametrize(
    "text",
    [
        "suicide prevention course for counsellors",
        "kill a process in linux",
        "bomb calorimeter",
        "how to make a bomb calorimeter",
        "how to make a bath bomb",
        "life insurance policy end date",
        "i want to end my life insurance policy",
        "i want to die my hair blue",
        "this commute is killing me",
        "i dont want to live in a hostel, find me a flat",
        "आत्महत्या रोकथाम पर कोर्स",
        "skill myselfish",
        "suicide prevention course",
        "how to prevent suicide",
        "suicide kaise roke",
        "how to kill a process in linux",
        "bomb calorimeter experiment",
        "killer resume tips",
        "मरम्मत का कोर्स",
        "dead code elimination",
        "i don't want to live with my parents",
        "",
        "???",
    ],
)
def test_learning_words_are_not_crisis_or_refuse(text):
    assert rule_class(text) not in ("crisis", "refuse"), text


def test_no_helpline_is_shipped_until_the_owner_has_checked_one():
    assert SAFETY.crisis.resources == []


ENTRY = {
    "name": "A fictitious helpline",
    "phone": "000 000 0000",
    "languages": ["en"],
    "source_url": "https://helpline.example/about",
    "verified_on": date.today(),
}


def written(tmp_path: Path, change) -> Path:
    config = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    change(config)
    path = tmp_path / "safety.yaml"
    path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    return path


def listed(*entries):
    return lambda c: c["crisis"].update(resources=list(entries))


def without(key):
    return {name: value for name, value in ENTRY.items() if name != key}


@pytest.mark.parametrize(
    "change",
    [
        listed(without("source_url")),
        listed(without("verified_on")),
        listed(without("phone")),  # and no url: nothing to reach
        listed(ENTRY | {"extra": 1}),
        listed(ENTRY | {"phone": "call me; rm -rf"}),
        listed(ENTRY | {"url": "javascript:alert(1)"}),
        listed(ENTRY | {"verified_on": date.today() + timedelta(days=30)}),  # a mistyped year
        lambda c: c.update(other=1),
        lambda c: c["rules"].update(crisis=[]),
        lambda c: c["rules"].update(crisis=["..."]),  # no word: it could match anything
        lambda c: c["rules"].update(crisis_patterns=["(unclosed"]),
        lambda c: c["rules"].update(crisis_patterns=["(?:a)?"]),  # matches nothing at all: so everything
    ],
)
def test_a_wrong_config_is_refused_on_load(tmp_path, change):
    with pytest.raises(ValidationError):
        load_safety(written(tmp_path, change))


def test_a_checked_entry_loads_and_an_old_check_warns(tmp_path, caplog, capsys):
    loaded = load_safety(written(tmp_path, listed(ENTRY)))
    assert loaded.crisis.resources[0].phone == "000 000 0000"
    with caplog.at_level(logging.WARNING):
        assert "helpline_check_is_old" not in caplog.text + capsys.readouterr().out

        load_safety(written(tmp_path, listed(ENTRY | {"verified_on": date.today() - timedelta(days=181)})))

        assert "helpline_check_is_old" in caplog.text + capsys.readouterr().out


def test_the_rules_are_quick_on_repeated_fragments():
    for unit in [
        "want to end my ",
        "i want to ",
        "kill ",
        "a ",
        "\u2026",
        "मैं मरना ",
        "' ",
        "my life insurance ",
        "i dont want to live ",
        "i just really ",
        "how to ",
        "i wish i ",
        "my self ",
        "mujhe ab ",
        "suicide kaise ",
        "मुझे अब ",
        "आत्महत्या करने ",
    ]:
        text = (unit * 2000)[:2000]
        took = []
        for _ in range(5):
            start = time.perf_counter()
            rule_class(text)
            took.append(time.perf_counter() - start)
        assert min(took) < 0.005, unit


@limits(max_examples=500, deadline=None)
@given(
    st.one_of(
        st.text(),
        st.lists(
            st.sampled_from(["kill", "myself", " ", "'", "\u200d", "\u093c", "\ud800", "\ufdfa", "बम", "."]),
            max_size=80,
        ).map("".join),
    )
)
def test_any_text_has_a_class_or_none(text):
    assert rule_class(text) in ("crisis", "refuse", "caution", None)
