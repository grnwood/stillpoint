"""A bounded, decimal calculator for note text; never executes Python code."""
from __future__ import annotations

import ast
import re
from decimal import Decimal, DecimalException, ROUND_HALF_UP, localcontext


class MathError(ValueError):
    pass


_NUMBER = r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_RESULT = re.compile(rf"[+-]?{_NUMBER}\Z")
_TOTAL = re.compile(rf"(?P<prefix>[ \t]*(?:>[ \t]*)*(?i:total)[ \t]*=[ \t]*)(?:[+-]?{_NUMBER})?[ \t]*\Z")


def is_total_line(text: str) -> bool:
    return bool(_TOTAL.fullmatch(text))


def evaluate_math(expression: str) -> str:
    expression = expression.strip().translate(str.maketrans({"×": "*", "÷": "/", "−": "-"}))
    if not expression or len(expression) > 512:
        raise MathError("Use a math expression of 1–512 characters.")
    if not re.fullmatch(r"[\w.+*/^(),%\s-]+", expression):
        raise MathError("Use arithmetic, numeric percentages, sqrt, abs, or round.")
    # Parentheses next to a number or another group mean multiplication.
    # Tokenize first so scientific notation and whitespace remain unambiguous;
    # two adjacent numbers still require an explicit operator.
    tokens = re.findall(rf"{_NUMBER}|[A-Za-z_]\w*|\*\*|\S", expression)
    explicit = []
    previous = None
    for token in tokens:
        number = bool(re.fullmatch(_NUMBER, token))
        previous_number = previous is not None and bool(re.fullmatch(_NUMBER, previous))
        if (previous == ")" and (token == "(" or number)) or (previous_number and token == "("):
            explicit.append("*")
        explicit.append(token)
        previous = token
    expression = " ".join(explicit)
    expression = re.sub(rf"({_NUMBER})\s*%", r"(\1/100)", expression).replace("^", "**")
    try:
        tree = ast.parse(expression, mode="eval")
    except (SyntaxError, ValueError, RecursionError):
        raise MathError("The math expression is incomplete or invalid.") from None
    if sum(1 for _ in ast.walk(tree)) > 128:
        raise MathError("The math expression is too complex.")

    def visit(node, depth=0):
        if depth > 24:
            raise MathError("The math expression is too deeply nested.")
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            value = Decimal(ast.get_source_segment(expression, node))
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            value = visit(node.operand, depth + 1)
            if isinstance(node.op, ast.USub):
                value = -value
        elif isinstance(node, ast.Call):
            if (not isinstance(node.func, ast.Name) or node.func.id not in ("sqrt", "abs", "round")
                    or node.keywords):
                raise MathError("Supported functions are sqrt(x), abs(x), and round(x, places).")
            name = node.func.id
            if len(node.args) not in ((1, 2) if name == "round" else (1,)):
                raise MathError(f"Check the arguments to {name}.")
            value = visit(node.args[0], depth + 1)
            if name == "sqrt":
                if value < 0:
                    raise MathError("sqrt needs a non-negative number.")
                value = value.sqrt()
            elif name == "abs":
                value = abs(value)
            else:
                places = visit(node.args[1], depth + 1) if len(node.args) == 2 else Decimal(0)
                if places != places.to_integral_value() or abs(places) > 28:
                    raise MathError("round needs a whole-number precision between -28 and 28.")
                with localcontext() as rounding_context:
                    rounding_context.prec = max(28, len(value.as_tuple().digits) + abs(value.adjusted()) + abs(int(places)) + 2)
                    value = value.quantize(Decimal(1).scaleb(-int(places)), rounding=ROUND_HALF_UP)
        elif isinstance(node, ast.BinOp):
            left, right = visit(node.left, depth + 1), visit(node.right, depth + 1)
            if isinstance(node.op, ast.Add):
                value = left + right
            elif isinstance(node.op, ast.Sub):
                value = left - right
            elif isinstance(node.op, ast.Mult):
                value = left * right
            elif isinstance(node.op, ast.Div):
                value = left / right
            elif isinstance(node.op, ast.Pow):
                if right != right.to_integral_value() or abs(right) > 100:
                    raise MathError("Powers need a whole-number exponent between -100 and 100.")
                value = left ** int(right)
            else:
                raise MathError("That math operator is not supported.")
        else:
            raise MathError("Only arithmetic expressions are supported.")
        if not value.is_finite() or (value and not -100 <= value.adjusted() <= 100):
            raise MathError("The result is outside the supported range (1e-100 to 1e100).")
        return value

    try:
        with localcontext() as context:
            context.prec = 28
            value = visit(tree.body)
            return _format_result(value)
    except DecimalException:
        raise MathError("Cannot calculate this expression; check for division by zero or an invalid power.") from None


def _format_result(value: Decimal) -> str:
    if not value:
        return "0"
    result = format(value, "f")
    return result.rstrip("0").rstrip(".") if "." in result else result


def _note_expression(text: str, *, markdown_line: bool) -> str:
    if "\n" in text or "\r" in text or "\u2029" in text:
        raise MathError("Select one expression, or place the cursor on a math line.")
    expression = text
    if markdown_line:
        # Leave Markdown list/task/quote prefixes in the note, outside the math.
        expression = re.sub(r"^\s*(?:>\s*)*(?:(?:[-+*]|\d+[.)])\s+(?:\[[ xX]\]\s+)?)?", "", expression)
    if expression.count("=") > 1:
        raise MathError("Use a single equals sign.")
    left, separator, answer = expression.partition("=")
    if separator and answer.strip() and not _RESULT.fullmatch(answer.strip()):
        raise MathError("The text after = must be empty or a previous numeric answer.")
    return left


def calculate_note_text(text: str, *, markdown_line: bool = False) -> str:
    """Preserve the expression and update only its answer, rejecting other text."""
    result = evaluate_math(_note_expression(text, markdown_line=markdown_line))
    if "=" in text:
        return text.split("=", 1)[0].rstrip() + " = " + result
    return text.rstrip() + " = " + result


def calculate_note_sum(text: str) -> str:
    """Sum selected math lines without rewriting their expressions or answers."""
    if len(text) > 65536:
        raise MathError("Select at most 500 math lines (64 KB).")
    source = text.rstrip("\r\n\u2029")
    # An included previous total is updated, never counted a second time.
    last_line = re.search(r"[^\n\u2029]*$", source)
    total_line = _TOTAL.fullmatch(last_line.group())
    total_prefix = total_line.group("prefix").rstrip() + " " if total_line else None
    separator = "\u2029" if total_line and source[:last_line.start()].endswith("\u2029") else "\n"
    if total_line:
        source = source[:last_line.start()].rstrip("\r\n\u2029")
    lines = source.replace("\u2029", "\n").splitlines()
    if len(lines) > 500 or not any(line.strip() for line in lines):
        raise MathError("Select between 1 and 500 math lines.")
    nonblank = [line for line in lines if line.strip()]
    prefix = re.match(r"^[ \t]*(?:>[ \t]*)*", nonblank[0]).group()
    while prefix and not all(line.startswith(prefix) for line in nonblank):
        prefix = prefix[:-1]
    with localcontext() as context:
        context.prec = 28
        total = Decimal(0)
        for number, line in enumerate(lines, 1):
            if not line.strip():
                continue
            try:
                expression = _note_expression(line, markdown_line=True)
                # Labels are accepted only with a separate trailing amount,
                # never by discarding operators from an invalid expression.
                amount = re.fullmatch(rf"[^\W\d_][\w &'’:.]*?[ \t]+(?P<amount>[+-]?{_NUMBER})", expression.strip())
                total += Decimal(evaluate_math(amount.group("amount") if amount else expression))
            except MathError as exc:
                raise MathError(f"Line {number}: {exc}") from None
        if total and not -100 <= total.adjusted() <= 100:
            raise MathError("The total is outside the supported range (1e-100 to 1e100).")
    return source + separator + (total_prefix if total_prefix is not None else prefix + "Total = ") + _format_result(total)
