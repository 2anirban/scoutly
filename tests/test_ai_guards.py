"""
Deterministic AI-Guardrail Tests (Run with: python -m pytest -v tests/test_ai_guards.py)
Catches the top mistakes AI coding agents silently introduce.
"""
import ast
from pathlib import Path

APP_DIR = Path("app")

BLOCKING_ATTR_CALLS = {
    "time.sleep",
    "requests.get",
    "requests.post",
    "requests.put",
    "requests.delete",
    "requests.patch",
    "requests.head",
    "requests.request",
    "requests.Session",
    "httpx.get",
    "httpx.post",
    "httpx.put",
    "httpx.delete",
    "httpx.patch",
    "httpx.request",
    "httpx.Client",
}

BLOCKING_DIRECT_IMPORTS = {
    ("time", "sleep"),
    ("requests", "get"),
    ("requests", "post"),
    ("requests", "put"),
    ("requests", "delete"),
    ("requests", "patch"),
    ("requests", "request"),
    ("urllib.request", "urlopen"),
}

HTTPX_TIMEOUT_TARGETS = {"get", "post", "put", "delete", "patch", "request", "Client", "AsyncClient"}


def _python_files() -> list[Path]:
    if not APP_DIR.exists():
        return []
    return [p for p in APP_DIR.rglob("*.py") if "__pycache__" not in p.parts]


def _imported_blocking_names(tree: ast.AST) -> dict[str, str]:
    """Maps local names imported via `from time import sleep` -> `'time.sleep'`."""
    names: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                if (node.module, alias.name) in BLOCKING_DIRECT_IMPORTS:
                    names[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return names


def test_no_blocking_calls_inside_async_def():
    """FAILS RED if blocking I/O or `sleep()` is hidden inside an `async def`."""
    violations = []
    for path in _python_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        direct_blocking = _imported_blocking_names(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef):
                for child in ast.walk(node):
                    if not isinstance(child, ast.Call):
                        continue
                    if isinstance(child.func, ast.Attribute) and isinstance(child.func.value, ast.Name):
                        call_name = f"{child.func.value.id}.{child.func.attr}"
                        if call_name in BLOCKING_ATTR_CALLS:
                            violations.append(
                                f"{path}:{child.lineno} -> blocking `{call_name}()` inside `async def {node.name}`"
                            )
                    elif isinstance(child.func, ast.Name) and child.func.id in direct_blocking:
                        origin = direct_blocking[child.func.id]
                        violations.append(
                            f"{path}:{child.lineno} -> blocking `{origin}()` inside `async def {node.name}`"
                        )
    assert not violations, "Found blocking calls inside async functions:\n" + "\n".join(violations)


def test_every_httpx_call_and_client_has_explicit_timeout():
    """FAILS RED if `httpx.get(...)` or `httpx.AsyncClient()` omits explicit `timeout=`."""
    violations = []
    for path in _python_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if isinstance(node.func.value, ast.Name) and node.func.value.id == "httpx":
                    if node.func.attr in HTTPX_TIMEOUT_TARGETS:
                        kw_names = {kw.arg for kw in node.keywords}
                        if "timeout" not in kw_names:
                            violations.append(
                                f"{path}:{node.lineno} -> `httpx.{node.func.attr}()` missing explicit `timeout=`"
                            )
    assert not violations, "Found httpx calls/clients without explicit timeout:\n" + "\n".join(violations)


def test_no_wildcard_cors_with_credentials():
    """FAILS RED if `CORSMiddleware` combines `allow_origins=['*']` with `allow_credentials=True`."""
    violations = []
    for path in _python_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            is_add_middleware = isinstance(node.func, ast.Attribute) and node.func.attr == "add_middleware"
            if not is_add_middleware:
                continue
            uses_cors = any(
                (isinstance(arg, ast.Name) and arg.id == "CORSMiddleware")
                or (isinstance(arg, ast.Attribute) and arg.attr == "CORSMiddleware")
                for arg in node.args
            )
            if not uses_cors:
                continue

            kw_map = {kw.arg: kw.value for kw in node.keywords}
            creds_node = kw_map.get("allow_credentials")
            origins_node = kw_map.get("allow_origins")
            creds_enabled = isinstance(creds_node, ast.Constant) and creds_node.value is True
            has_wildcard = False
            if isinstance(origins_node, (ast.List, ast.Tuple, ast.Set)):
                has_wildcard = any(
                    isinstance(el, ast.Constant) and el.value == "*" for el in origins_node.elts
                )
            if creds_enabled and has_wildcard:
                violations.append(
                    f"{path}:{node.lineno} -> wildcard `allow_origins=['*']` with `allow_credentials=True`!"
                )
    assert not violations, "\n".join(violations)


def test_no_hardcoded_jwt_secret_fallback_in_auth():
    """Kaizen guard: FAILS RED if app/auth.py supplies a non-empty default secret to JWT_SECRET_KEY."""
    auth_path = APP_DIR / "auth.py"
    if not auth_path.exists():
        return
    tree = ast.parse(auth_path.read_text(encoding="utf-8"), filename=str(auth_path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if isinstance(node.func.value, ast.Name) and node.func.value.id == "os" and node.func.attr == "getenv":
                if node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "JWT_SECRET_KEY":
                    if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) and node.args[1].value != "":
                        raise AssertionError(
                            f"{auth_path}:{node.lineno} -> hardcoded fallback secret for JWT_SECRET_KEY!"
                        )


def test_db_engine_and_llm_configure_explicit_timeouts():
    """Kaizen guard: FAILS RED if create_engine omits connect_args or ChatGoogleGenerativeAI omits timeout/max_retries."""
    db_path = APP_DIR / "db.py"
    if db_path.exists():
        tree = ast.parse(db_path.read_text(encoding="utf-8"), filename=str(db_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "create_engine":
                kw_names = {kw.arg for kw in node.keywords}
                assert "connect_args" in kw_names, f"{db_path}:{node.lineno} -> create_engine() missing connect_args timeout"

    graph_path = APP_DIR / "graph.py"
    if graph_path.exists():
        tree = ast.parse(graph_path.read_text(encoding="utf-8"), filename=str(graph_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "ChatGoogleGenerativeAI":
                kw_names = {kw.arg for kw in node.keywords}
                assert "timeout" in kw_names, f"{graph_path}:{node.lineno} -> ChatGoogleGenerativeAI missing timeout="
                assert "max_retries" in kw_names, f"{graph_path}:{node.lineno} -> ChatGoogleGenerativeAI missing max_retries="
