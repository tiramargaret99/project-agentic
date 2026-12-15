import pytest

from app.calculator import maybe_calculate, safe_calculate


def test_safe_calculate_basic():
    assert safe_calculate("1 + 2 * 3") == 7
    assert safe_calculate("(10 - 4) / 2") == 3
    assert safe_calculate("-5 + 2") == -3


def test_safe_calculate_rejects_import():
    with pytest.raises(ValueError):
        safe_calculate("__import__('os').system('id')")


def test_safe_calculate_rejects_attribute_access():
    with pytest.raises(ValueError):
        safe_calculate("(1).__class__")


def test_safe_calculate_rejects_names():
    with pytest.raises(ValueError):
        safe_calculate("x + 1")


def test_safe_calculate_rejects_calls():
    with pytest.raises(ValueError):
        safe_calculate("print(1)")


def test_safe_calculate_rejects_power_abuse():
    with pytest.raises(ValueError):
        safe_calculate("2 ** 999")


def test_maybe_calculate():
    assert maybe_calculate("please calculate: 2+3*4") == "2+3*4 = 14"
    assert maybe_calculate("no math here") is None
