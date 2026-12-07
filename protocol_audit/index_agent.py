"""Build a module/file/function index without executing the source."""

import ast
from dataclasses import dataclass
from pathlib import PurePosixPath

from .rules import LeaseTimers


@dataclass(frozen=True)
class TimerLocation:
    values: LeaseTimers
    line: int
    start_byte: int
    end_byte: int

    def replace_values(self, source: str, values: LeaseTimers) -> str:
        data = source.encode("utf-8")
        replacement = f"({values.t1}, {values.t2}, {values.duration})".encode("ascii")
        return (data[:self.start_byte] + replacement + data[self.end_byte:]).decode("utf-8")


class SourceIndex:
    def __init__(self, sources: dict[str, str]):
        self.sources = sources
        self.trees = {name: ast.parse(source, filename=name) for name, source in sources.items()}

    def summary(self) -> dict:
        modules = {}
        for name, tree in self.trees.items():
            path = PurePosixPath(name)
            module_name = ".".join(path.parent.parts)
            functions = []
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    functions.append({
                        "name": node.name,
                        "start_line": node.lineno,
                        "end_line": node.end_lineno,
                        "summary": ast.get_docstring(node) or "",
                        "calls": sorted({
                            ast.unparse(call.func) for call in ast.walk(node)
                            if isinstance(call, ast.Call)
                        }),
                    })
            modules.setdefault(module_name, []).append({
                "file": name,
                "summary": ast.get_docstring(tree) or "",
                "functions": functions,
            })
        return {"modules": modules}

    def timer_location(self, file: str) -> TimerLocation:
        """Bind the rule to the literal return of the teaching schedule."""
        matches = [
            node for node in self.trees[file].body
            if isinstance(node, ast.FunctionDef) and node.name == "lease_timers"
        ]
        if len(matches) != 1 or matches[0].decorator_list:
            raise ValueError("Expected one undecorated lease_timers() function.")
        function = matches[0]
        if function.args.posonlyargs or function.args.args or function.args.kwonlyargs:
            raise ValueError("The teaching schedule must be parameterless.")
        if function.args.vararg or function.args.kwarg:
            raise ValueError("The teaching schedule must be parameterless.")
        body = function.body[1:] if ast.get_docstring(function, clean=False) is not None else function.body
        if len(body) != 1 or not isinstance(body[0], ast.Return):
            raise ValueError("Expected a single return statement in lease_timers().")
        expression = body[0].value
        if not isinstance(expression, ast.Tuple) or len(expression.elts) != 3:
            raise ValueError("Expected three integer literals: T1, T2 and lease duration.")
        if any(not isinstance(item, ast.Constant) or type(item.value) is not int
               for item in expression.elts):
            raise ValueError("Expected three integer literals: T1, T2 and lease duration.")
        values = LeaseTimers(*(item.value for item in expression.elts))
        if min(values.t1, values.t2, values.duration) < 1:
            raise ValueError("The teaching schedule requires positive integer times.")
        lines = self.sources[file].encode("utf-8").splitlines(keepends=True)
        start = sum(map(len, lines[:expression.lineno - 1])) + expression.col_offset
        end = sum(map(len, lines[:expression.end_lineno - 1])) + expression.end_col_offset
        return TimerLocation(values, expression.lineno, start, end)
