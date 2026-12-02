import pytest

from app.services.unit_guardrails import UnitGuardrail


@pytest.mark.parametrize(
    "line",
    [
        "молоко 100 мл",
        "яйцо 2 штуки",
        "масло 1 ложка",
        "rice 1 cup",
        "cheese 2 slices",
    ],
)
def test_rejects_non_gram_units(line):
    result = UnitGuardrail().check_line(line)

    assert result.is_allowed is False
    assert result.action == "ask_for_grams"
    assert result.mass_g is None


@pytest.mark.parametrize(
    "line", ["курица 500", "chicken breast 1213", "olive oil 19 g", "морковь 20 г"]
)
def test_allows_explicit_or_safe_implicit_grams(line):
    result = UnitGuardrail().check_line(line)

    assert result.is_allowed is True
    assert result.mass_g is not None
