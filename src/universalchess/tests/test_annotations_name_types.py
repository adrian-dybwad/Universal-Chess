# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""No annotation names a builtin function where a type is meant.

``callable`` and ``any`` are functions; ``Callable`` and ``Any`` are the types.
``Optional[callable]`` is accepted at runtime, so the mistake went unnoticed until
the annotations moved to ``callable | None``: ``|`` on a function raises
``TypeError``, and on Python 3.13 and earlier the module fails to import
because they evaluate annotations when a function is defined. Development runs
on 3.14, which defers that evaluation, so only a board or the CI job would see
it.
This scans the source instead, which fails on every interpreter.
"""

import ast
from pathlib import Path

import universalchess

PACKAGE_ROOT = Path(universalchess.__file__).resolve().parent
EXCLUDED_DIRS = frozenset({"web-app", "node_modules", "__pycache__"})
BUILTIN_FUNCTIONS_MISTAKEN_FOR_TYPES = frozenset({"callable", "any"})


def _source_files() -> list:
    return [
        path
        for path in sorted(PACKAGE_ROOT.rglob("*.py"))
        if not EXCLUDED_DIRS.intersection(path.relative_to(PACKAGE_ROOT).parts)
    ]


def _annotations(tree: ast.AST) -> list:
    """Every annotation expression: arguments, returns, and annotated assignments."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            arguments = node.args
            every_argument = [
                *arguments.posonlyargs,
                *arguments.args,
                *arguments.kwonlyargs,
                *filter(None, (arguments.vararg, arguments.kwarg)),
            ]
            found.extend(argument.annotation for argument in every_argument)
            found.append(node.returns)
        elif isinstance(node, ast.AnnAssign):
            found.append(node.annotation)
    return [annotation for annotation in found if annotation is not None]


def _builtin_function_annotations(source: str) -> list:
    """``(line, name)`` for each builtin function named inside an annotation."""
    return [
        (name.lineno, name.id)
        for annotation in _annotations(ast.parse(source))
        for name in ast.walk(annotation)
        if isinstance(name, ast.Name) and name.id in BUILTIN_FUNCTIONS_MISTAKEN_FOR_TYPES
    ]


def test_the_scan_finds_a_builtin_function_in_each_annotation_position():
    """The scanner reports ``callable``/``any`` in arguments, returns and assignments.

    Why this test exists: the package test below passes vacuously if the scanner
    misses a position, so each position is proven here on a known sample.

    How a regression manifests: a position drops out of ``_annotations`` and its
    line goes missing from the list.
    """
    sample = (
        "def f(a: callable, /, b: callable | None, *c: any, d: list[callable], **e: any)"
        " -> callable:\n"
        "    x: any = 1\n"
        "class C:\n"
        "    y: callable | None = None\n"
        "    def g(self, ok: int) -> int: ...\n"
    )

    assert sorted(_builtin_function_annotations(sample)) == [
        (1, "any"),
        (1, "any"),
        (1, "callable"),
        (1, "callable"),
        (1, "callable"),
        (1, "callable"),
        (2, "any"),
        (4, "callable"),
    ]


def test_no_package_annotation_names_a_builtin_function():
    """Annotations say ``Callable``/``Any``, never ``callable``/``any``.

    Why this test exists: ``callable | None`` raised ``TypeError`` when
    ``chess_clock`` and ``move_list`` were imported on Python 3.11, which took the
    timed clock and the move list down on boards; trixie's 3.13 evaluates
    annotations the same way, and the 3.14 development interpreter never
    evaluates the annotation that raises.

    How a regression manifests: the assertion lists ``path:line name`` for each
    annotation that names the function instead of the type.
    """
    offenders = [
        f"{path.relative_to(PACKAGE_ROOT)}:{line} {name}"
        for path in _source_files()
        for line, name in _builtin_function_annotations(path.read_text())
    ]

    assert offenders == []
