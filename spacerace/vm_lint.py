"""Static lint for the flight VM Python subset (/docs/flight-vm section 1). Never executes the source."""
import ast

MAX_SOURCE_BYTES = 24576

BUILTINS = frozenset([
    'abs', 'fabs', 'sqrt', 'sin', 'cos', 'tan', 'asin', 'acos', 'atan', 'atan2', 'hypot', 'exp', 'log',
    'log10', 'pow', 'floor', 'ceil', 'round', 'radians', 'degrees', 'clamp', 'min', 'max', 'sum', 'len',
    'int', 'float', 'bool', 'isnan', 'isinf', 'range',
])
MATH_CONSTANTS = frozenset(['pi', 'e', 'tau'])
METHODS = frozenset(['get'])

_ALLOWED = (
    ast.Module, ast.FunctionDef, ast.arguments, ast.arg, ast.Return, ast.If, ast.While, ast.For, ast.Break,
    ast.Continue, ast.Pass, ast.Assign, ast.AugAssign, ast.Expr, ast.Import, ast.alias,
    ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare, ast.IfExp, ast.Call, ast.keyword, ast.Attribute,
    ast.Subscript, ast.Name, ast.Constant, ast.List, ast.Tuple, ast.Dict, ast.Load, ast.Store,
    ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow, ast.USub, ast.UAdd, ast.Not,
    ast.And, ast.Or, ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn,
)
_BAD_AUG = (ast.FloorDiv, ast.Mod, ast.Pow)


def lint(source, entry='step'):
    """Return the problems of `source` against the flight VM grammar and limits; [] means OK.
    entry='step_site' lints a site autonomy program (same grammar, different entry point)."""
    problems = []
    if isinstance(source, bytes):
        source = source.decode('utf-8', 'replace')
    if len(source.encode('utf-8')) > MAX_SOURCE_BYTES:
        problems.append(f'source is {len(source.encode("utf-8"))} bytes > {MAX_SOURCE_BYTES}')
    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        return problems + [f'line {e.lineno}: syntax error: {e.msg}']
    for node in ast.walk(tree):
        line = getattr(node, 'lineno', 0)
        if not isinstance(node, _ALLOWED):
            problems.append(f'line {line}: {type(node).__name__} is not supported by the flight VM')
            continue
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name != 'math' or (a.asname and a.asname != 'math'):
                    problems.append(f'line {line}: import {a.name} is not allowed (only import math)')
        elif isinstance(node, ast.AugAssign) and isinstance(node.op, _BAD_AUG):
            problems.append(f'line {line}: augmented operator {type(node.op).__name__}= is not supported')
        elif isinstance(node, ast.Name) and node.id.startswith('__'):
            problems.append(f'line {line}: name {node.id} is not allowed')
        elif isinstance(node, ast.Attribute):
            base = node.value
            if isinstance(base, ast.Name) and base.id == 'math':
                if node.attr not in MATH_CONSTANTS and node.attr not in BUILTINS:
                    problems.append(f'line {line}: math.{node.attr} is not available')
            elif node.attr not in METHODS:
                problems.append(f'line {line}: attribute .{node.attr} is not supported (only d.get)')
        elif isinstance(node, ast.FunctionDef):
            if node.decorator_list or node.returns:
                problems.append(f'line {line}: decorators and annotations are not supported')
            a = node.args
            if a.vararg or a.kwarg or a.kwonlyargs or a.posonlyargs or a.defaults or a.kw_defaults:
                problems.append(f'line {line}: only plain positional parameters are supported')
        elif isinstance(node, ast.For) and node.orelse:
            problems.append(f'line {line}: for/else is not supported')
        elif isinstance(node, ast.While) and node.orelse:
            problems.append(f'line {line}: while/else is not supported')
        elif isinstance(node, ast.Assign) and any(not isinstance(t, (ast.Name, ast.Subscript)) for t in node.targets):
            problems.append(f'line {line}: only name or subscript assignment targets are supported')
    steps = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == entry]
    if not steps:
        problems.append(f'missing entry point: def {entry}(telem, mem)')
    else:
        step = steps[-1]
        if [a.arg for a in step.args.args] != ['telem', 'mem']:
            problems.append(f'line {step.lineno}: entry point must be def {entry}(telem, mem)')
        if not any(isinstance(n, ast.Return) and n.value is not None for n in ast.walk(step)):
            problems.append(f'line {step.lineno}: {entry}() must return a command dict')
    for n in tree.body:
        if not isinstance(n, (ast.FunctionDef, ast.Import, ast.Assign, ast.Expr)):
            problems.append(f'line {n.lineno}: top level may hold only def, import math and constants')
    return problems
