"""解释有限的因果公式。输入是数据，绝不交给 Python 编译或执行。"""
import ast
import operator

import numpy as np
import pandas as pd

from .data import Panel

BINARY = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
          ast.Div: operator.truediv, ast.Gt: operator.gt, ast.Lt: operator.lt,
          ast.GtE: operator.ge, ast.LtE: operator.le, ast.Eq: operator.eq,
          ast.BitAnd: np.logical_and, ast.BitOr: np.logical_or}
WINDOWS = {'mean', 'min', 'max', 'std', 'lag'}


def calculate(panel: Panel, expression: str) -> pd.DataFrame:
    """算子只沿时间向后看。比较保留缺失标志，未知条件不等同于卖出。"""
    if len(expression) > 1200:
        raise ValueError('公式过长')
    try:
        tree = ast.parse(expression.strip(), mode='eval')
    except (SyntaxError, RecursionError) as exc:
        raise ValueError('公式语法错误') from exc
    if sum(1 for _ in ast.walk(tree)) > 180:
        raise ValueError('公式超出计算预算')
    mask = panel.close.notna() & (panel.volume > 0)

    def frame(value):
        if isinstance(value, pd.DataFrame):
            return value
        return pd.DataFrame(value, index=mask.index, columns=mask.columns)

    def evaluate(node):
        if isinstance(node, ast.Constant) and type(node.value) in (int, float) and abs(node.value) <= 1e6:
            return float(node.value)
        if isinstance(node, ast.Name):
            if node.id in ('open', 'high', 'low', 'close', 'volume'):
                return getattr(panel, node.id).where(mask)
            if node.id in ('spy', 'qqq', 'vix'):
                return frame(np.broadcast_to(getattr(panel, node.id).to_numpy()[:, None], mask.shape))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return -evaluate(node.operand)
        if isinstance(node, ast.BinOp):
            op, left, right = type(node.op), node.left, node.right
        elif isinstance(node, ast.Compare) and len(node.ops) == 1:
            op, left, right = type(node.ops[0]), node.left, node.comparators[0]
        else:
            op = None
        if op in BINARY:
            a, b = evaluate(left), evaluate(right)
            result = BINARY[op](a, b)
            if np.isscalar(result):
                return float(result)
            return frame(result).astype(float).where(np.isfinite(a) & np.isfinite(b))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
            name, args = node.func.id, node.args
            if name in WINDOWS and len(args) == 2 and isinstance(args[1], ast.Constant):
                n = args[1].value
                if type(n) is not int or not 1 <= n <= 504:
                    raise ValueError('窗口必须在 1 至 504 日之间')
                x = frame(evaluate(args[0])).where(mask)
                if name == 'lag':
                    return x.shift(n).where(mask.rolling(n + 1).sum() == n + 1)
                return getattr(x.rolling(n, min_periods=n), name)()
            if name == 'abs' and len(args) == 1:
                return abs(evaluate(args[0]))
            if name == 'where' and len(args) == 3:
                cond, yes, no = map(evaluate, args)
                return frame(np.where(cond, yes, no)).where(frame(cond).notna())
        raise ValueError('只允许白名单字段、算术、比较及历史窗口')

    try:
        with np.errstate(all='ignore'):
            value = frame(evaluate(tree.body)).astype(float).where(mask)
    except ArithmeticError as exc:
        raise ValueError('无效算术运算') from exc
    if np.isinf(value.to_numpy()).any() or not value.notna().any().any():
        raise ValueError('公式没有有限结果或包含无穷值')
    return value
