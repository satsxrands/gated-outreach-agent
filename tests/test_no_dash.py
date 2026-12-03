import pytest

from gated_outreach.no_dash import has_dash, no_dash

EM, EN = "\u2014", "\u2013"


@pytest.mark.parametrize("raw,expected", [
    (f"Hello {EM} how are you", "Hello, how are you"),
    (f"Hello{EM}there", "Hello, there"),
    (f"Open Mon{EN}Fri", "Open Mon to Fri"),
    (f"Between 9{EN}5", "Between 9 to 5"),
    ("Hello - how are you", "Hello, how are you"),
    (f"Done.{EM} Next", "Done. Next"),
    (f"{EM} a stray lead-in", "a stray lead-in"),
    ("Hi Sam,\nplain text", "Hi Sam,\nplain text"),
    ("a well-known, state-of-the-art shop", "a well-known, state-of-the-art shop"),
    ("write to team@my-shop.example.org or visit https://my-shop.example.org/a-b", "write to team@my-shop.example.org or visit https://my-shop.example.org/a-b"),
])
def test_rewrites(raw, expected):
    assert no_dash(raw) == expected


def test_none_and_empty_pass_through():
    assert no_dash(None) is None and no_dash("") == ""


def test_output_never_has_a_dash():
    nasty = f"a {EM} b {EN} c - d {EM}{EM} e\n- f\n{EN} g"
    assert not has_dash(no_dash(nasty))


def test_an_invoice_reference_keeps_its_hyphen():
    assert no_dash("INV-0042 - R1 200.00") == "INV-0042, R1 200.00"


def test_linear_on_a_long_run_with_no_at_sign():
    assert len(no_dash("a" * 20000 + " - " + "b" * 20000)) > 0
