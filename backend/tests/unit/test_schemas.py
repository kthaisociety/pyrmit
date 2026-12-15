"""Unit tests for schemas."""

import pytest
from pydantic import ValidationError

import schemas


@pytest.mark.parametrize("chunks", [None, -1, 2.5, "many"], ids=["null", "negative", "fraction", "text"])
def test_a_search_test_needs_a_whole_number_of_chunks(chunks):
    """Anything but a whole number from 1 to 200 is refused."""
    with pytest.raises(ValidationError):
        schemas.SearchTestRequest(chunks=chunks)
