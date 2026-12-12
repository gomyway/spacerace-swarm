"""Static checker + local runner for the onboard Python-subset VM (docs/flight-vm.md).

check(source, entry) -> list[str]   grammar/budget errors, empty = OK (superset of vm_lint.lint's checks)
run(source, entry, telem, mem, budget=None) -> dict   exec one step with VM builtins + op budget
CLI: python3 -m spacerace.vmcheck programs/ascent_v1.py [step|step_site]   (entry defaults by file name)

Deliberately stricter than the doc's NOT-supported list: tuples, slices, comprehensions, f-strings and
math.<fn> are rejected because they are not in the supported grammar/types (a compile_error costs a launch).
Op counts are an AST-node-per-line estimate, not calibrated against the real VM.
"""
import ast
import math
import sys
from functools import lru_cache

MAX_SOURCE = 24576
MAX_COLLECTION = 256
MAX_DEPTH = 16
FLIGHT_OPS, SITE_OPS = 4000, 2400
FLIGHT_MEM, SITE_MEM = 65536, 16384


class VmError(Exception):
    pass


def _clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


BUILTINS = {
    "abs": abs, "fabs": math.fabs, "sqrt": math.sqrt, "sin": math.sin, "cos": math.cos,
    "tan": math.tan, "asin": math.asin, "acos": math.acos, "atan": math.atan,
    "atan2": math.atan2, "hypot": math.hypot, "exp": math.exp, "log": math.log,
    "log10": math.log10, "pow": math.pow, "floor": math.floor, "ceil": math.ceil,
    "round": round, "radians": math.radians, "degrees": math.degrees, "clamp": _clamp,
    "min": min, "max": max, "sum": sum, "len": len, "int": int, "float": float,
    "bool": bool, "isnan": math.isnan, "isinf": math.isinf, "range": range,
}
MATH_ATTRS = {"pi", "e", "tau"}
METHODS = {"get"}  # doc only lists d.get(k, default)

_BANNED = {
    ast.Lambda: "lambda", ast.ClassDef: "class", ast.Try: "try/except/finally",
    ast.With: "with", ast.AsyncWith: "with", ast.Global: "global", ast.Nonlocal: "nonlocal",
    ast.Delete: "del", ast.Assert: "assert", ast.Yield: "yield", ast.YieldFrom: "yield",
    ast.ImportFrom: "from-import", ast.AsyncFunctionDef: "async", ast.AsyncFor: "async",
    ast.Await: "await", ast.ListComp: "list comprehension", ast.DictComp: "dict comprehension",
    ast.SetComp: "set comprehension", ast.GeneratorExp: "generator expression",
    ast.Set: "set literal", ast.JoinedStr: "f-string", ast.Starred: "starred expression",
    ast.NamedExpr: "walrus :=", ast.Tuple: "tuple", ast.Slice: "slicing",
}
if hasattr(ast, "Match"):
    _BANNED[ast.Match] = "match"
_OK_BINOPS = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow)
_OK_AUGOPS = (ast.Add, ast.Sub, ast.Mult, ast.Div)
_OK_UNARY = (ast.Not, ast.USub, ast.UAdd)


def check(source, entry):
    errs = []
    if len(source.encode()) > MAX_SOURCE:
        errs.append(f"source is {len(source.encode())} bytes > {MAX_SOURCE}")
    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        return errs + [f"line {e.lineno}: syntax error: {e.msg}"]

    def err(node, msg):
        errs.append(f"line {getattr(node, 'lineno', '?')}: {msg}")

    defined = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            defined.add(n.id)
        elif isinstance(n, ast.arg):
            defined.add(n.arg)
        elif isinstance(n, ast.FunctionDef):
            defined.add(n.name)

    for n in ast.walk(tree):
        t = type(n)
        if t in _BANNED:
            err(n, f"{_BANNED[t]} not supported")
        elif t is ast.Import:
            if [(a.name, a.asname) for a in n.names] != [("math", None)]:
                err(n, "only 'import math' is allowed")
        elif t is ast.Compare:
            for op in n.ops:
                if isinstance(op, (ast.Is, ast.IsNot)):
                    err(n, "'is'/'is not' not supported (use == None / != None)")
        elif t is ast.BinOp and not isinstance(n.op, _OK_BINOPS):
            err(n, f"operator {type(n.op).__name__} not supported")
        elif t is ast.AugAssign and not isinstance(n.op, _OK_AUGOPS):
            err(n, f"augmented {type(n.op).__name__}= not supported (only += -= *= /=)")
        elif t is ast.UnaryOp and not isinstance(n.op, _OK_UNARY):
            err(n, f"unary {type(n.op).__name__} not supported")
        elif t in (ast.List, ast.Dict):
            k = len(n.elts if t is ast.List else n.keys)
            if k > MAX_COLLECTION:
                err(n, f"collection literal has {k} elements > {MAX_COLLECTION}")
        elif t is ast.FunctionDef:
            a = n.args
            if n.decorator_list or n.returns:
                err(n, "decorators/annotations not supported")
            if a.defaults or a.kw_defaults or a.kwonlyargs or getattr(a, "posonlyargs", None) or a.vararg or a.kwarg:
                err(n, "only plain positional parameters are supported")
        elif t is ast.AnnAssign:
            err(n, "annotations not supported")
        elif t in (ast.For, ast.While) and n.orelse:
            err(n, f"{t.__name__.lower()}/else not supported")
        elif t is ast.Attribute:
            if isinstance(n.value, ast.Name) and n.value.id == "math":
                if n.attr not in MATH_ATTRS:
                    err(n, f"math.{n.attr} not supported (use bare builtin, only math.pi/e/tau)")
            elif n.attr not in METHODS:
                err(n, f"attribute/method .{n.attr} not supported (only .get)")
        elif t is ast.Name and isinstance(n.ctx, ast.Load):
            if n.id.startswith("__") or (n.id not in BUILTINS and n.id not in defined
                                         and n.id != "math"):
                err(n, f"name '{n.id}' is not a VM builtin or defined variable")
        elif t is ast.While and isinstance(n.test, ast.Constant) and n.test.value \
                and not any(isinstance(b, (ast.Break, ast.Return)) for b in ast.walk(n)):
            err(n, "infinite while loop with no break/return")

    # ponytail: only direct self-recursion is flagged; mutual recursion is caught by run()'s depth guard
    for f in tree.body:
        if isinstance(f, ast.FunctionDef):
            for c in ast.walk(f):
                if isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id == f.name:
                    err(c, f"recursive call to {f.name}() (VM depth limit {MAX_DEPTH})")

    for n in tree.body:
        if not isinstance(n, (ast.FunctionDef, ast.Import, ast.Assign, ast.Expr)):
            err(n, "top level may hold only def, import math and constants")

    ent = [f for f in tree.body if isinstance(f, ast.FunctionDef) and f.name == entry]
    if not ent:
        errs.append(f"missing top-level def {entry}(telem, mem)")
    elif len(ent[0].args.args) != 2 or ent[0].args.vararg or ent[0].args.kwarg:
        err(ent[0], f"{entry} must take exactly (telem, mem)")
    elif not any(isinstance(r, ast.Return) and r.value is not None for r in ast.walk(ent[0])):
        err(ent[0], f"{entry}() must return a command dict")
    return errs


@lru_cache(maxsize=64)
def _prepare(source, entry):
    errs = check(source, entry)
    if errs:
        raise VmError("compile_error: " + "; ".join(errs))
    tree = ast.parse(source)
    weights = {}  # per-line op estimate = AST nodes starting on that line
    for n in ast.walk(tree):
        if isinstance(n, (ast.expr, ast.stmt)) and not isinstance(n, (ast.FunctionDef, ast.Import)):
            weights[n.lineno] = weights.get(n.lineno, 0) + 1
    return compile(tree, "<vm>", "exec"), weights


_MATH = type("math", (), {"pi": math.pi, "e": math.e, "tau": math.tau})
_VM_BUILTINS = dict(BUILTINS, __import__=lambda name, *a, **k: _MATH)

last_ops = 0  # op estimate of the most recent run() call


def run(source, entry, telem, mem, budget=None):
    """Execute one VM step. Raises VmError on compile error, runtime error, op/depth/mem budget."""
    global last_ops
    code, weights = _prepare(source, entry)
    site = entry == "step_site"
    budget = budget or (SITE_OPS if site else FLIGHT_OPS)
    ns = {"__builtins__": _VM_BUILTINS}
    exec(code, ns)
    fn = ns[entry]
    state = [0, 0]  # ops, depth

    def tracer(frame, event, arg):
        if frame.f_code.co_filename != "<vm>":
            return None
        if event == "call":
            state[0] += 1
            state[1] += 1
            if state[1] > MAX_DEPTH:
                raise VmError(f"recursion depth > {MAX_DEPTH}")
        elif event == "return":
            state[1] -= 1
        elif event == "line":
            state[0] += weights.get(frame.f_lineno, 1)
            if state[0] > budget:
                raise VmError(f"op budget exceeded: > {budget} ops/step")
        return tracer

    old = sys.gettrace()
    sys.settrace(tracer)
    try:
        out = fn(telem, mem)
    except VmError:
        raise
    except Exception as e:
        raise VmError(f"runtime error: {type(e).__name__}: {e}") from e
    finally:
        sys.settrace(old)
        last_ops = state[0]
    if len(repr(mem)) > (SITE_MEM if site else FLIGHT_MEM):  # ponytail: repr length ~ VM byte size
        raise VmError("persistent mem exceeds limit")
    return out


def entry_for(path):
    """Site autonomy programs (file name contains 'site') use step_site; everything else step."""
    return "step_site" if "site" in path.rsplit("/", 1)[-1] else "step"


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit("usage: python3 -m spacerace.vmcheck FILE [ENTRY]")
    with open(sys.argv[1]) as fh:
        problems = check(fh.read(), sys.argv[2] if len(sys.argv) == 3 else entry_for(sys.argv[1]))
    for p in problems:
        print(f"{sys.argv[1]}: {p}")
    print("OK" if not problems else f"{len(problems)} error(s)")
    sys.exit(1 if problems else 0)
