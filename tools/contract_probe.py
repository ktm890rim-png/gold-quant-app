#!/usr/bin/env python3
"""只读后端契约探针：python3 tools/contract_probe.py [--timeout 15].

不启动服务器或交易循环。只调用精确白名单内的 GET，并传入空 payload；
POST/PUT/动态路径及未知 GET 一律不调用。正常拒绝（ok:false + 原因）
也是有效响应；导入、调用异常、超时及无效响应使退出码为 1。
"""

from __future__ import annotations

import argparse
import ast
import asyncio
from collections.abc import Mapping
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import importlib
import inspect
import io
import os
from pathlib import Path
import re
import signal
import sys
from time import perf_counter


ROOT = Path(__file__).resolve().parents[1]
# Exact, anchored alternatives: a new endpoint requires an explicit review.
GET_ALLOWLIST = re.compile(
    r"^/(?:health|agents(?:/last)?|ai/(?:providers|latest|gate)|"
    r"auto/(?:status|decisions)|gateway/status|indicators(?:/list|/combos)?|"
    r"combos|manual/(?:pending|mode)|paper/(?:account|positions)|"
    r"strategies|risk/config|account|positions|auto-trader/status|signals|"
    r"strategy-manager/status)$"
)
POST_SIDE_EFFECT_DENYLIST = re.compile(
    r"(?:^|[/_-])(?:login|logout|reconnect|order|close|modify|start|stop|"
    r"pause|reset|approve|reject|panic|price|mode|config|gate|analyze|test|"
    r"discuss|bar|review|set|fetch|extract|queue|record|recommend|candidates)"
    r"(?:$|[/_-])", re.IGNORECASE
)
UNSAFE_GETS = {
    "/agents/support": "会调用外部 AI",
    "/strategy-manager/recommendations": "首次读取触发评审，可能暂停策略",
    "/strategy-hunter/candidates": "列表读取会创建目录及锁文件",
}
SKIP = "跳过（有副作用）"


def skip_reason(method: str, path: str) -> str | None:
    if method == "GET" and path in UNSAFE_GETS:
        return f"{SKIP}：{UNSAFE_GETS[path]}"
    if method == "POST" and POST_SIDE_EFFECT_DENYLIST.search(path):
        return f"{SKIP}：POST 副作用黑名单"
    if method != "GET":
        return f"{SKIP}：仅允许已审核 GET"
    if not GET_ALLOWLIST.fullmatch(path):
        return f"{SKIP}：未在 GET 白名单（含不确定动态路径）"
    return None


def read_only_guard(event: str, args: tuple) -> None:
    """Defense in depth for Python operations, not a native-code sandbox."""
    if event == "open":
        _, mode, flags = args
        if (isinstance(mode, str) and any(c in mode for c in "wax+")) or (
            isinstance(flags, int)
            and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
        ):
            raise PermissionError("探针禁止文件写入")
    if event in {
        "os.mkdir", "os.remove", "os.rmdir", "os.rename", "os.link", "os.symlink",
        "os.chmod", "os.chown", "os.truncate", "os.utime", "os.system",
        "os.fork", "os.forkpty", "os.posix_spawn", "subprocess.Popen",
        "socket.connect", "socket.connect_ex", "socket.bind", "socket.sendto",
        "sqlite3.connect",
    } or event.startswith("os.exec"):
        raise PermissionError(f"探针禁止副作用：{event}")


@contextmanager
def deadline(seconds: float):
    def expired(_signum, _frame):
        raise TimeoutError(f"超过 {seconds:g} 秒")

    previous = signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def declared_routes(source: Path) -> set[tuple[str, str]]:
    """Also enumerate decorator routes omitted from HANDLERS (e.g. approve)."""
    tree = ast.parse(source.read_text(encoding="utf-8"))
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for key in node.keys:
                if isinstance(key, ast.Tuple) and len(key.elts) == 2:
                    try:
                        method, path = ast.literal_eval(key)
                    except (ValueError, TypeError):
                        continue
                    if isinstance(method, str) and isinstance(path, str) and path.startswith("/"):
                        found.add((method.upper(), path))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                if (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)
                        and dec.func.attr in {"get", "post", "put", "patch", "delete"}
                        and dec.args and isinstance(dec.args[0], ast.Constant)
                        and isinstance(dec.args[0].value, str)):
                    found.add((dec.func.attr.upper(), dec.args[0].value))
    return found


def response_note(response: object) -> tuple[str, str]:
    if not isinstance(response, Mapping):
        raise ValueError("响应必须是对象")
    reason = response.get("reason") or response.get("error") or response.get("message")
    if response.get("ok") is True:
        return "是（ok:true）", str(reason or response.get("source") or "正常响应")
    if response.get("ok") is False and reason:
        return "是（ok:false）", str(reason)
    # /health deliberately uses {status: 'ok'} rather than {ok: true}.
    if "ok" not in response and response.get("status") == "ok":
        return "是（status:ok）", "健康检查正常"
    raise ValueError("无效契约：缺少 ok:true 或 ok:false 的原因")


def probe(timeout: float) -> tuple[list[tuple], dict]:
    rows = []
    counts = dict(modules=0, probed=0, refused=0, skipped=0, crashes=0)
    sources = sorted((ROOT / "backend/app/api").rglob("*.py"))
    # main defines /health outside the framework-free dispatch tables.
    sources.append(ROOT / "backend/app/main.py")
    for source in sources:
        if source.name == "__init__.py":
            continue
        name = ".".join(source.relative_to(ROOT / "backend").with_suffix("").parts)
        counts["modules"] += 1
        started = perf_counter()
        try:
            with deadline(timeout), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                declared = declared_routes(source)
                module = importlib.import_module(name)
                handlers = getattr(module, "HANDLERS", {})
                if not isinstance(handlers, Mapping):
                    raise ValueError("HANDLERS 不是映射")
                endpoints = declared | set(handlers)
                health = next((r.endpoint for r in getattr(getattr(module, "app", None), "routes", [])
                               if getattr(r, "path", None) == "/health"
                               and "GET" in getattr(r, "methods", set())), None)
        except (Exception, SystemExit) as exc:
            counts["crashes"] += 1
            rows.append(("导入", name, "否", (perf_counter() - started) * 1000,
                         f"{type(exc).__name__}: {exc}"))
            continue
        for method, path in sorted(endpoints):
            endpoint = f"{method} {path}"
            reason = skip_reason(method, path)
            # A decorated route without a payload-compatible dispatch is uncertain.
            dispatch = getattr(module, "dispatch", None)
            if reason is None and (method, path) not in handlers and path != "/health":
                reason = f"{SKIP}：仅声明路由，无法确认空 payload 调用契约"
            if reason is None and path == "/health" and health is None:
                reason = "跳过：FastAPI 不可用，未注册健康检查"
            if reason:
                rows.append((endpoint, name, "—", None, reason))
                counts["skipped"] += 1
                continue
            started = perf_counter()
            counts["probed"] += 1
            try:
                with deadline(timeout), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    if path == "/health":
                        response = health()
                    elif callable(dispatch):
                        response = dispatch(method, path, {})
                    else:
                        response = handlers[(method, path)]({})
                    if inspect.isawaitable(response):
                        response = asyncio.run(response)
                    status, note = response_note(response)
                if status == "是（ok:false）":
                    counts["refused"] += 1
            except (Exception, SystemExit) as exc:
                counts["crashes"] += 1
                status, note = "否", f"{type(exc).__name__}: {exc}"
            rows.append((endpoint, name, status, (perf_counter() - started) * 1000, note))
    return rows, counts


def cell(value: object) -> str:
    return " ".join(str(value).split()).replace("|", "\\|")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=float, default=15, help="每次导入/调用超时秒数（默认 15）")
    args = parser.parse_args()
    if not 0 < args.timeout < float("inf"):
        parser.error("--timeout 必须为有限正数")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT / "backend"))
    sys.path.insert(1, str(ROOT))
    sys.addaudithook(read_only_guard)
    rows, counts = probe(args.timeout)
    print("| 端点 | 模块 | 已响应？ | 耗时 ms | 备注 |")
    print("|---|---|---|---:|---|")
    for endpoint, module, status, latency, note in rows:
        print("| " + " | ".join(map(cell, (endpoint, module, status,
              "—" if latency is None else f"{latency:.2f}", note))) + " |")
    print(f"\n汇总：模块 {counts['modules']}；探测 GET {counts['probed']}；"
          f"正常拒绝 {counts['refused']}；跳过 {counts['skipped']}；异常 {counts['crashes']}。")
    return int(counts["crashes"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
