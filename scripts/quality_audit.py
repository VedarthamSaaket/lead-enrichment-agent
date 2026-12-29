"""Static quality audit: scores each function, each file, and the project out of 100.

Rubric (documented in QA_REPORT.md):
Function (100):
  - length <=25/40/60/80 lines -> 25/20/12/6/0
  - complete type hints -> 25 (partial 15, none 5)
  - decision-point count <=5/8/12 -> 25/18/10/4
  - docstring present -> 15
  - parameter count <=4/6 -> 10/6/3

File (100):
  - 60% average function score (75 neutral for declarative files with no functions)
  - 20% file size (<=150/250/350 lines -> 20/16/10/5)
  - 10% module docstring
  - 10% static-check cleanliness (ruff + vulture findings in that file)

Project (100):
  - 50% average file score
  - 20% test coverage (line coverage from coverage.json)
  - 15% lint/static cleanliness (100 - 2 per ruff/vulture finding)
  - 15% modularity (100 - 20 per file >350 LOC, -10 per function >80 lines)
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src" / "lead_enrichment"
REPORTS_DIR = ROOT / "reports"
NEUTRAL_FUNCTIONLESS_SCORE = 75.0
BRANCH_TYPES = (
    ast.If,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.Try,
    ast.ExceptHandler,
    ast.IfExp,
    ast.BoolOp,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
)


@dataclass
class FunctionMetric:
    file: str
    name: str
    lines: int
    params: int
    typed_params: int
    has_return_type: bool
    branch_points: int
    has_docstring: bool
    score: int = 0


@dataclass
class FileMetric:
    file: str
    loc: int
    functions: int
    avg_function_score: float
    has_module_docstring: bool
    lint_issues: int
    score: int = 0


def _walk_without_nested(node: ast.AST):
    stack = list(ast.iter_child_nodes(node))
    while stack:
        child = stack.pop()
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        yield child
        stack.extend(ast.iter_child_nodes(child))


def _count_branches(node: ast.AST) -> int:
    return sum(1 for child in _walk_without_nested(node) if isinstance(child, BRANCH_TYPES))


def _score_function(metric: FunctionMetric) -> int:
    score = 0
    if metric.lines <= 25:
        score += 25
    elif metric.lines <= 40:
        score += 20
    elif metric.lines <= 60:
        score += 12
    elif metric.lines <= 80:
        score += 6

    if metric.typed_params == metric.params and metric.has_return_type:
        score += 25
    elif metric.typed_params > 0 or metric.has_return_type:
        score += 15
    else:
        score += 5

    if metric.branch_points <= 5:
        score += 25
    elif metric.branch_points <= 8:
        score += 18
    elif metric.branch_points <= 12:
        score += 10
    else:
        score += 4

    if metric.has_docstring:
        score += 15
    if metric.params <= 4:
        score += 10
    elif metric.params <= 6:
        score += 6
    else:
        score += 3
    return score


def _analyze_functions(file_path: Path, tree: ast.Module) -> list[FunctionMetric]:
    metrics: list[FunctionMetric] = []
    rel = file_path.relative_to(ROOT).as_posix()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        args = [arg for arg in node.args.args + node.args.kwonlyargs if arg.arg not in ("self", "cls")]
        typed = sum(1 for arg in args if arg.annotation is not None)
        metric = FunctionMetric(
            file=rel,
            name=node.name,
            lines=(node.end_lineno or node.lineno) - node.lineno + 1,
            params=len(args),
            typed_params=typed,
            has_return_type=node.returns is not None,
            branch_points=_count_branches(node),
            has_docstring=ast.get_docstring(node) is not None,
        )
        metric.score = _score_function(metric)
        metrics.append(metric)
    return metrics


def _run_tool(tool: str, args: list[str]) -> subprocess.CompletedProcess[str]:
    executable = Path(sys.executable).parent / tool
    if not executable.exists():
        return subprocess.CompletedProcess([tool], 127, "", f"{tool} not installed")
    return subprocess.run(
        [str(executable), *args], capture_output=True, text=True, cwd=ROOT, timeout=120
    )


def _ruff_issues() -> dict[str, int]:
    result = _run_tool("ruff", ["check", "src/lead_enrichment", "--output-format", "json"])
    issues: dict[str, int] = {}
    try:
        data = json.loads(result.stdout or "[]")
    except json.JSONDecodeError:
        return issues
    for item in data:
        filename = item.get("filename", "")
        try:
            rel = Path(filename).resolve().relative_to(ROOT).as_posix()
        except ValueError:
            rel = filename
        issues[rel] = issues.get(rel, 0) + 1
    return issues


def _vulture_issues() -> dict[str, int]:
    result = _run_tool("vulture", ["src/lead_enrichment", "--min-confidence", "80"])
    issues: dict[str, int] = {}
    for line in result.stdout.splitlines():
        if ":" not in line:
            continue
        file_part = line.split(":", 1)[0]
        try:
            rel = Path(file_part).resolve().relative_to(ROOT).as_posix()
        except ValueError:
            rel = file_part
        issues[rel] = issues.get(rel, 0) + 1
    return issues


def _coverage_percent() -> float:
    for coverage_file in (REPORTS_DIR / "coverage.json", ROOT / "coverage.json"):
        if not coverage_file.exists():
            continue
        try:
            return float(json.loads(coverage_file.read_text())["totals"]["percent_covered"])
        except (KeyError, json.JSONDecodeError, ValueError):
            return 0.0
    return 0.0


def _file_loc(path: Path) -> int:
    count = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            count += 1
    return count


def audit() -> dict:
    ruff = _ruff_issues()
    vulture = _vulture_issues()
    files: list[FileMetric] = []
    functions: list[FunctionMetric] = []
    for path in sorted(SRC_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        rel = path.relative_to(ROOT).as_posix()
        file_functions = _analyze_functions(path, tree)
        functions.extend(file_functions)
        avg = (
            round(sum(f.score for f in file_functions) / len(file_functions), 1)
            if file_functions
            else NEUTRAL_FUNCTIONLESS_SCORE
        )
        loc = _file_loc(path)
        size_score = 20 if loc <= 150 else 16 if loc <= 250 else 10 if loc <= 350 else 5
        module_doc = 10 if ast.get_docstring(tree) is not None else 0
        lint_issues = ruff.get(rel, 0) + vulture.get(rel, 0)
        lint_score = max(0, 10 - 2 * lint_issues)
        score = round(avg * 0.6 + size_score + module_doc + lint_score, 1)
        files.append(
            FileMetric(
                file=rel,
                loc=loc,
                functions=len(file_functions),
                avg_function_score=avg,
                has_module_docstring=module_doc > 0,
                lint_issues=lint_issues,
                score=score,
            )
        )

    avg_file = sum(f.score for f in files) / len(files) if files else 0.0
    coverage = _coverage_percent()
    total_lint = sum(f.lint_issues for f in files)
    lint_component = max(0.0, 100.0 - 2.0 * total_lint)
    modularity = 100.0
    modularity -= 20.0 * sum(1 for f in files if f.loc > 350)
    modularity -= 10.0 * sum(1 for fn in functions if fn.lines > 80)
    modularity = max(0.0, modularity)
    project_score = round(
        avg_file * 0.50 + coverage * 0.20 + lint_component * 0.15 + modularity * 0.15, 1
    )
    return {
        "functions": [asdict(f) for f in sorted(functions, key=lambda f: f.score)],
        "files": [asdict(f) for f in files],
        "totals": {
            "functions": len(functions),
            "files": len(files),
            "avg_function_score": round(
                sum(f.score for f in functions) / len(functions), 1
            )
            if functions
            else 0.0,
            "avg_file_score": round(avg_file, 1),
            "test_coverage_percent": round(coverage, 1),
            "lint_issues": total_lint,
            "projects_modularity_component": round(modularity, 1),
            "project_score": project_score,
        },
    }


def _write_markdown(report: dict) -> str:
    lines = ["# Quality Audit", ""]
    totals = report["totals"]
    lines += [
        f"- Project score: **{totals['project_score']}/100**",
        "- Project breakdown: file quality 50%, test coverage 20%, lint 15%, modularity 15%",
        f"- Functions: {totals['functions']} (avg {totals['avg_function_score']}/100)",
        f"- Files: {totals['files']} (avg {totals['avg_file_score']}/100)",
        f"- Test coverage: {totals['test_coverage_percent']}%",
        f"- Lint / dead-code issues: {totals['lint_issues']}",
        "",
        "## Lowest-scoring functions",
        "",
        "| Score | Function | File | Lines | Branches | Typed | Doc |",
        "|---|---|---|---|---|---|---|",
    ]
    for fn in report["functions"][:15]:
        typed = "yes" if fn["typed_params"] == fn["params"] and fn["has_return_type"] else "no"
        lines.append(
            f"| {fn['score']} | `{fn['name']}` | {fn['file']} | {fn['lines']} | "
            f"{fn['branch_points']} | {typed} | {'yes' if fn['has_docstring'] else 'no'} |"
        )
    lines += [
        "",
        "## Per-file scores",
        "",
        "| Score | File | LOC | Functions | Avg fn | Lint issues |",
        "|---|---|---|---|---|---|",
    ]
    for file_metric in report["files"]:
        lines.append(
            f"| {file_metric['score']} | {file_metric['file']} | {file_metric['loc']} | "
            f"{file_metric['functions']} | {file_metric['avg_function_score']} | "
            f"{file_metric['lint_issues']} |"
        )
    return "\n".join(lines) + "\n"


def main() -> int:
    report = audit()
    REPORTS_DIR.mkdir(exist_ok=True)
    (REPORTS_DIR / "quality_audit.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (REPORTS_DIR / "quality_audit.md").write_text(_write_markdown(report), encoding="utf-8")
    print(_write_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
