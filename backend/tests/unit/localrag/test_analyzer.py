"""localrag.analyzer: which stems of a text keyword search looks for."""

import pytest

from localrag.analyzer import is_keyword_term


@pytest.mark.parametrize("token", ["bygglov", "pbl", "9", "2015"])
def test_a_stem_of_letters_and_digits_is_searched(token):
    assert is_keyword_term(token)


@pytest.mark.parametrize("token", ["9:6", "2015-3", ""])
def test_any_other_stem_is_not_searched(token):
    """A reference written with punctuation is one stem, which the stores do not keep."""
    assert not is_keyword_term(token)
