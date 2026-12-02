import pytest

from sp.app.math_evaluator import MathError, calculate_note_sum, calculate_note_text, evaluate_math


@pytest.mark.parametrize("expression,expected", [
    ("8 + 16 + 16", "40"), ("(8 + 16) * 2", "48"),
    ("0.1 + 0.2", "0.3"), ("200 * 15%", "30"),
    ("100 + 10%", "100.1"), ("-8 / 2", "-4"),
    ("2^3^2", "512"), ("-2^2", "-4"), ("2**-3", "0.125"),
    ("8 × 2 ÷ 4 − 1", "3"), ("1e3 + .5", "1000.5"),
    ("1/3", "0.3333333333333333333333333333"), ("-0", "0"),
    ("(55)(5*5)", "1375"), ("2(3+4)", "14"), ("(3+4)2", "14"),
    ("(2) (3) (4)", "24"), ("1e2(.5)", "50"),
    ("-2(3+4)", "-14"), ("2(3)^2", "18"), ("(2+3).5", "2.5"),
    ("sqrt(144)", "12"), ("abs(-8)", "8"), ("round(10/3, 2)", "3.33"),
    ("round(2.675, 2)", "2.68"), ("round(-2.5)", "-3"),
    ("round(1250, -2)", "1300"), ("sqrt(abs(-144)) + round(2.2)", "14"),
    ("2*sqrt(16)", "8"), ("sqrt(16)(2+3)", "20"), ("abs(-8)^2", "64"),
    ("round(1e100, 2)", "1" + "0" * 100),
])
def test_arithmetic(expression, expected):
    assert evaluate_math(expression) == expected


@pytest.mark.parametrize("expression", [
    "", "8 +", "1 / 0", "0**-1", "2**1000000000", "2**.5", "1e999999",
    "__import__('os').system('echo unsafe')", "[1, 2]", "True",
    "sqrt(-1)", "sqrt()", "abs(1,2)", "round(1,2,3)", "round(1,.5)",
    "round(1,100000)", "round(1, places=2)", "pow(2,3)", "abs.__call__(-1)",
    "8 // 2", "8 % 3", "2 3", "1 e3", "(1).__class__", "2" * 513,
    "+" * 100 + "1", "1+" * 100 + "1", "(" * 300 + "1" + ")" * 300,
])
def test_invalid_or_unbounded_expressions(expression):
    with pytest.raises(MathError):
        evaluate_math(expression)


@pytest.mark.parametrize("text,expected", [
    ("8 + 16 + 16 =   ", "8 + 16 + 16 = 40"),
    ("8 + 16 + 16", "8 + 16 + 16 = 40"),
    ("8 + 16 + 16 = 39", "8 + 16 + 16 = 40"),
    ("8 + 16 + 16 = 40", "8 + 16 + 16 = 40"),
    ("(55)(5*5) =   ", "(55)(5*5) = 1375"),
    ("\t- [ ] 8 + 16 =", "\t- [ ] 8 + 16 = 24"),
    ("> 1. 8 + 16 =", "> 1. 8 + 16 = 24"),
])
def test_note_math_preserves_expression(text, expected):
    assert calculate_note_text(text, markdown_line=True) == expected


@pytest.mark.parametrize("text", ["8 + 16 = keep this note", "8=16=24", "8+16\n+4", "Cost: 8+16"])
def test_prose_and_multiple_lines_are_not_overwritten(text):
    with pytest.raises(MathError):
        calculate_note_text(text, markdown_line=True)


@pytest.mark.parametrize("source,total", [
    ("8\n16\n16", "40"), ("0.1\n0.2", "0.3"),
    ("-5\n10", "5"), ("8 + 16 = 999\n2(3)", "30"),
    ("- 8\n- 16\n- 16", "40"), ("sqrt(144)\n\nround(10/3, 2)", "15.33"),
    ("8\u202916\u202916", "40"),
])
def test_sum_note_lines(source, total):
    calculated = calculate_note_sum(source)
    assert calculated == source + "\nTotal = " + total
    assert calculate_note_sum(calculated) == calculated


def test_sum_recalculates_included_previous_total():
    assert calculate_note_sum("8\n16\n32\nTotal = 40") == "8\n16\n32\nTotal = 56"


@pytest.mark.parametrize("total_line", ["total =", "TOTAL = 0", "total = 999", "Total =   "])
def test_sum_labeled_amounts_and_total_marker(total_line):
    source = "one 25\n two 25\n three 75"
    result = calculate_note_sum(source + "\n" + total_line)
    assert result == source + "\n" + total_line.split("=", 1)[0] + "= 125"
    assert calculate_note_sum(result) == result


def test_sum_signed_labeled_amounts():
    assert calculate_note_sum("Travel: 25.5\nRefund -5.5") == "Travel: 25.5\nRefund -5.5\nTotal = 20"


@pytest.mark.parametrize("line", ["one 25 + 5", "one 25 - 5", "one 25 * 5", "one = 25", "Total ="])
def test_invalid_labeled_amount_is_not_partially_totaled(line):
    with pytest.raises(MathError):
        calculate_note_sum(line)


@pytest.mark.parametrize("prefix", ["\t", "    ", "> ", "\t> "])
def test_sum_preserves_task_note_or_quote_indentation(prefix):
    source = f"{prefix}8\n{prefix}16"
    calculated = calculate_note_sum(source)
    assert calculated == source + f"\n{prefix}Total = 24"
    assert calculate_note_sum(calculated) == calculated


@pytest.mark.parametrize("source", ["8\nnot math", "8\n1/0", "", "1\n" * 501, "1" * 65537])
def test_invalid_sum(source):
    with pytest.raises(MathError):
        calculate_note_sum(source)
