import ast
import operator
from typing import Any

_ALLOWED_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_ALLOWED_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

_MAX_NODES = 64
_MAX_POW_EXPONENT = 10


def safe_calculate(expression: str) -> float | int:
    expr = expression.strip()
    if not expr:
        raise ValueError("empty expression")
    if len(expr) > 200:
        raise ValueError("expression too long")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise ValueError("invalid expression") from exc
    node_count = sum(1 for _ in ast.walk(tree))
    if node_count > _MAX_NODES:
        raise ValueError("expression too complex")
    return _eval_node(tree.body)


def _eval_node(node: ast.AST) -> Any:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _ALLOWED_BIN_OPS:
        left = _eval_node(node.left)
        right = _eval_node(node.right)
        if isinstance(node.op, ast.Pow) and isinstance(right, (int, float)) and abs(right) > _MAX_POW_EXPONENT:
            raise ValueError("exponent too large")
        return _ALLOWED_BIN_OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _ALLOWED_UNARY_OPS:
        return _ALLOWED_UNARY_OPS[type(node.op)](_eval_node(node.operand))
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)
    # reject names, attributes, calls, subscripts, comprehensions, etc.
    raise ValueError(f"unsupported expression element: {type(node).__name__}")


def maybe_calculate(prompt: str) -> str | None:
    """Extract a simple arithmetic expression after 'calculate:' marker."""
    marker = "calculate:"
    lower = prompt.lower()
    if marker not in lower:
        return None
    idx = lower.index(marker) + len(marker)
    expr = prompt[idx:].strip().splitlines()[0].strip()
    # keep only plausible math chars
    allowed = set("0123456789+-*/().% ")
    expr = "".join(ch for ch in expr if ch in allowed).strip()
    if not expr:
        return None
    try:
        value = safe_calculate(expr)
        return f"{expr} = {value}"
    except ValueError as exc:
        return f"calculation error: {exc}"
