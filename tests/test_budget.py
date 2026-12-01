import pytest

from vectra.codec import ATOM, INITIAL, RuleError, parse_test_budget


@pytest.mark.parametrize("unformatted, atoms", [
    ("125,50", 12550000000),
    (" 1.25 ", 125000000),
    ("0,00000001", 1),
    ("10000", INITIAL),
    ("001", ATOM),
])
def test_budget_is_parsed_in_atoms(unformatted, atoms):
    assert parse_test_budget(unformatted) == atoms


@pytest.mark.parametrize("unformatted", ["", "0", "-1", "10000.00000001", "0.000000001", "1e2", "10 000"])
def test_invalid_testing_budgets_are_rejected(unformatted):
    with pytest.raises(RuleError):
        parse_test_budget(unformatted)
