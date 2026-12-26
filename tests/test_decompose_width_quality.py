"""Width check quality: real requests that were wrongly split (13 Dec 2026) and the cases that must stay wide.

A list of design constraints or workflow steps inside ONE deliverable is not an enumeration of deliverables.
The model is never called here: the width check is deterministic for these cases.
"""

import pytest

from usine.builtins import decompose as dec

# One deliverable (a series of cards), described with a long list of constraints. Must stay narrow.
PIRATES = """Create a new card series for the game on the PIRATE theme (series name of your choice).
Design constraints, to follow strictly:
- First read the rules and the list of existing cards (23 cards, 4 schools). Reuse EXACTLY their format (same fields, lowercase ids without accents, costs in the same range).
- Each card must be a REAL original design: a distinct effect, feasible with the existing engine concepts, explained precisely in effect_rules. Do not copy or rename any existing card.
- Keep the identity of each school, no school may become dominant. Balance cost and power against the existing cards.
- Implement the cards in the game (definitions + engine effects) with one test per new effect. All existing cards and tests must keep passing.
- Check the balance by simulation (2, 3 and 4 players) and adjust only the NEW cards if a school or strategy exceeds its share.
- Integrate NOTHING into the game without my explicit approval.
"""

# The same request after the faulty split: one sentence holding comma-separated format details.
FORMAT_SENTENCE = (
    "Read the rules first and the list of existing cards (23 cards, 4 schools). "
    "Reuse EXACTLY their format (same fields, lowercase ids without accents, costs in the same range)."
)

STEPS = """Do the following:
1. Read the rules of the game and understand how a turn works
2. Write the card definitions for the new series
3. Implement the engine effects
4. Run the simulations and adjust the balance
"""

TEN = "Create expansions: Elves, Water folk, Dwarves, Spectres, Zombies, Otters, Robots, Super heroes, Blob, Gym addicts."

NUMBERED_SHORT = "Create these series:\n1. Elves\n2. Dwarves\n3. Pirates\n4. Robots\n"

BULLETS_SHORT = "Expansions to build:\n- Elves\n- Dwarves\n- Pirates\n"


@pytest.mark.parametrize("request_text", [PIRATES, FORMAT_SENTENCE, STEPS])
def test_constraints_and_steps_of_one_deliverable_are_narrow(request_text):
    assert dec.extract_items(request_text) == []
    assert dec.width(request_text) == "narrow"


def test_long_bullets_are_not_counted_as_deliverables():
    assert dec.extract_items(PIRATES) == []


def test_sentence_with_comma_separated_details_is_not_an_enumeration():
    assert dec.width(FORMAT_SENTENCE) == "narrow"


@pytest.mark.parametrize(
    "request_text, expected",
    [(TEN, 10), (NUMBERED_SHORT, 4), (BULLETS_SHORT, 3)],
)
def test_real_enumerations_of_short_items_stay_wide(request_text, expected):
    assert len(dec.extract_items(request_text)) == expected
    assert dec.width(request_text) == "wide"


def test_enumeration_of_long_deliverables_is_still_wide_when_each_item_names_a_result():
    request = (
        "Create these series of cards for the game:\n"
        "- Elves: a forest series with nature magic and bows\n"
        "- Dwarves: a mountain series with forges and traps\n"
        "- Pirates: a sea series with raids and treasure\n"
    )
    assert dec.width(request) == "wide"
