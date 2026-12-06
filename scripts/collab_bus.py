#!/usr/bin/env python3
"""Dual-agent collaboration bus for Gemini (Designer/Acceptor) <-> GPT (Executor).

Pure Python standard-library CLI implementing a shared-workspace file-mailbox
protocol with:
  - One-command workspace scaffolding (`bootstrap`)
  - Ready-to-paste handshake & relay prompt generation (`prompt`)
  - Atomic STATE.json handovers with strict turn ownership & append-only HISTORY.jsonl
  - SHA-256 integrity recording and verification (`status`)
  - Secret-leak guard on handovers and full-directory scans (`scan`)
  - Bounded file-polling waiter (`wait`) for Scheme 2 continuous auto-relay
  - Optional third-party Manager oversight (`directive`) with ack gating
  - Quick round file scaffolding (`new-round`)

Recommended invocation on Windows:
    python -X utf8 collab_bus.py <subcommand> ...
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROTOCOL_VERSION = "1.1"
VALID_ROLES = ("designer", "executor")
VALID_STATUSES = (
    "awaiting_handshake",
    "waiting_exec",
    "waiting_review",
    "blocked",
    "completed",
)

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("openai_or_gateway_sk_key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b")),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{16,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b")),
    ("github_pat", re.compile(r"\b(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("bearer_token", re.compile(r"\bBearer\s+[A-Za-z0-9._-]{16,}\b", re.IGNORECASE)),
    (
        "private_key_block",
        re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
    ),
    (
        "secret_env_assignment",
        re.compile(
            r"\b[A-Z0-9_]*(?:API_KEY|SECRET_KEY|ACCESS_TOKEN)\s*[:=]\s*['\"]?"
            r"(?!<|\$\{|\$\(|your_|YOUR_|placeholder|PLACEHOLDER|REDACTED|example|EXAMPLE|dummy|DUMMY|none|NONE|null|NULL)"
            r"[A-Za-z0-9._/-]{12,}"
        ),
    ),
]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def scan_text_for_secrets(text: str) -> list[str]:
    hits: list[str] = []
    for name, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            hits.append(name)
    return hits


def scan_file_for_secrets(path: Path) -> list[str]:
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return [f"read_error:{exc}"]
    return scan_text_for_secrets(content)


def resolve_workspace_file(repo_root: Path, rel_or_abs: str) -> tuple[Path, str]:
    p = Path(rel_or_abs)
    full = p.resolve() if p.is_absolute() else (repo_root / p).resolve()
    try:
        rel = full.relative_to(repo_root.resolve()).as_posix()
    except ValueError as exc:
        raise ValueError(f"Path outside workspace root: {rel_or_abs}") from exc
    if not full.is_file():
        raise FileNotFoundError(f"File does not exist: {rel}")
    return full, rel


def load_state(state_path: Path) -> dict[str, Any]:
    with state_path.open("r", encoding="utf-8-sig") as f:
        return json.load(f)


def atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def atomic_write_json(target: Path, payload: dict[str, Any]) -> None:
    serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    atomic_write_text(target, serialized)


def append_history(history_path: Path, event: dict[str, Any]) -> None:
    history_path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(event, ensure_ascii=False) + "\n"
    with history_path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(line)
        f.flush()
        os.fsync(f.fileno())


def make_file_ref(repo_root: Path, path_str: str | None) -> dict[str, str] | None:
    if not path_str:
        return None
    full, rel = resolve_workspace_file(repo_root, path_str)
    leaks = scan_file_for_secrets(full)
    if leaks:
        raise ValueError(f"Refused: secret pattern(s) {leaks} detected in {rel}")
    return {"path": rel, "sha256": sha256_file(full)}


def validate_json_schema(
    repo_root: Path, path_str: str, kind: str, strict: bool = False
) -> dict[str, Any]:
    full, rel = resolve_workspace_file(repo_root, path_str)
    try:
        data = json.loads(full.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {rel}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {rel}")
    if kind == "order":
        required = ("round_id", "budget_caps") if strict else ("round_id",)
    elif kind == "report":
        required = ("round_id", "status", "usage") if strict else ("round_id", "status")
    else:
        required = ()
    missing = [k for k in required if k not in data]
    if missing:
        raise ValueError(f"{rel} missing required key(s): {missing}")
    return data


def _rel_collab_prefix(repo_root: Path, collab_dir: Path) -> str:
    try:
        return collab_dir.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return collab_dir.as_posix()


def render_protocol_md(
    repo_root: Path,
    collab_prefix: str,
    designer_label: str,
    executor_label: str,
    goal: str,
    executor_timeout: int,
    designer_timeout: int,
    with_manager: bool,
) -> str:
    manager_line = (
        f"- **纠偏者（`manager`）**：不持令牌，拥有 `{collab_prefix}/manager/` 的唯一写入权，"
        f"可在偏航时通过 `bus.py directive` 发布 `advisory` / `required` / `hold` 纠偏指令。\n"
        if with_manager
        else "- **（可选）纠偏者（`manager`）**：如需第三方监督，可通过 `bus.py directive` 写入纠偏指令（不夺取 `turn`）。\n"
    )
    goal_section = f"\n> **当前协作目标**：{goal}\n" if goal else ""
    return f"""# 双智能体联合协作协议（Designer/Acceptor × Executor）

本目录 `{collab_prefix}/` 是工作区 `{repo_root}` 中两个独立智能体会话之间的唯一正式通信总线：

- **设计者与验收者（`designer`，{designer_label}）**：
  - 负责目标拆解、冻结任务/实验指令单、约束与预算上限设定、停止条件制定、独立真实验收与下一轮决策。
  - 拥有 `{collab_prefix}/orders/` 与 `{collab_prefix}/reviews/` 的唯一写入权。
- **执行者（`executor`，{executor_label}）**：
  - 负责严格按冻结指令单编写代码、运行实验/测试/审计、落盘原始产物与用量账本、如实汇报结果与阻塞，不擅自更改协议、预算上限或验收口径。
  - 拥有 `{collab_prefix}/reports/` 的唯一写入权。
{manager_line}{goal_section}
---

## 1. 红线约定

1. **禁止泄露凭据**：任何写入 `{collab_prefix}/` 的文件及 handover summary 均不得包含 API Key、Bearer Token、私钥或认证信息；`bus.py` 会自动拦截并拒绝交接。
2. **禁止直接手改状态机**：禁止手工编辑 `STATE.json`；所有交接必须通过 `python -X utf8 {collab_prefix}/bus.py handover` 原子写入，并同步追加 `HISTORY.jsonl`。
3. **严格回合所有权**：仅当 `STATE.json` 的 `turn` 等于自身角色时，才可推进该轮并执行 `handover`。
4. **轮次唯一与只追加**：每轮 `round_id` 唯一，不覆盖历史 `orders/`、`reports/`、`reviews/`；若驳回重做，由 `designer` 分配新 `round_id`（如 `r001b`）。
5. **如实汇报与零造假**：失败案例、阻塞与真实消耗必须如实记录；触顶或遇硬阻塞时立即停机并以 `status: "blocked"` 交回 `designer` 裁定。

---

## 2. 目录结构

```text
{collab_prefix}/
  PROTOCOL.md          # 本协作协议（仅 designer 经用户同意修订）
  STATE.json           # 当前接力状态机（仅由 bus.py 原子更新）
  HISTORY.jsonl        # 追加式交接审计日志
  bus.py               # 通信总线脚本（status / handover / wait / scan / directive / prompt）
  orders/              # designer 写，executor 只读（<round_id>.md + <round_id>.json）
  reports/             # executor 写，designer 只读（<round_id>.md + <round_id>.json）
  reviews/             # designer 写，executor 只读（<round_id>.md）
  manager/             # 可选：manager 纠偏指令（<M-编号>.md）
```

---

## 3. 状态机字段说明

`{collab_prefix}/STATE.json` 关键字段：

- `seq`：单调递增整数，每次正式交接 `+1`。
- `round_id`：当前轮次 ID（如 `handshake-001`、`r001`）。
- `turn`：当前持权方，只能为 `"designer"` 或 `"executor"`。
- `status`：
  - `awaiting_handshake`：等待执行者完成首次握手确认；
  - `waiting_exec`：指令单已冻结，等待执行者执行；
  - `waiting_review`：执行者已落盘报告，等待设计者独立验收；
  - `blocked`：执行者遇硬阻塞或触顶，交回设计者裁定；
  - `completed`：整体目标达成并由设计者终审关闭。

---

## 4. 两种触发/唤醒方式（可随时混用）

### 方式一：短口令手工接力（零挂起，随时兜底）
- `designer` 下单后，用户对 `executor` 发送：
  > 读取 `{collab_prefix}/STATE.json` 和当前 order，按 `{collab_prefix}/PROTOCOL.md` 执行并回报。
- `executor` 回报后，用户对 `designer` 发送：
  > 验收 `{collab_prefix}/STATE.json` 中的最新 report。

### 方式二：文件监听持续自动接力（`bus.py wait`，推荐默认开启）
- **执行者（`executor`）自动接力闭环**：
  - 每次 `executor` 执行完 `bus.py handover` 把令牌交给 `designer` 后——只要 `status != "completed"`——立即运行监听等待下一单：
    ```powershell
    python -X utf8 {collab_prefix}/bus.py wait --for executor --after-seq <刚才交接后的seq> --timeout {executor_timeout} --interval 2.0
    ```
  - 若 `wait` 返回退出码 `0`：
    - 若输出 JSON 中 `"status": "completed"`，说明整体任务已收官，直接向用户汇报并结束；
    - 否则立即读取新 `active_order` / `active_review` 继续执行下一轮，形成免手工干预的多轮自动接力；
  - 若 `wait` 返回退出码 `2`（超时），安全结束当前回合，等待用户下次短口令续接。
- **设计者（`designer`）自动接力闭环**：
  - 每次 `designer` 下单并 `handover` 给 `executor` 后，立即以后台任务方式启动监听：
    ```powershell
    python -X utf8 {collab_prefix}/bus.py wait --for designer --after-seq <刚才交接后的seq> --timeout {designer_timeout} --interval 2.0
    ```
  - 收到回报自动唤醒后独立核查原始产物与日志、落盘 `reviews/<round_id>.md`，签发下一轮并继续挂起监听；若超时且工作区仍有持续产出，简要汇报进度并续挂监听。
"""


def render_manager_md(collab_prefix: str, goal: str) -> str:
    goal_line = goal or "围绕既定核心目标推进，避免原地打转或无意义内耗。"
    return f"""# Manager 章程（可选第三方纠偏者）

Manager 不持有接力令牌（不修改 `turn`）、不设计具体协议、不执行具体任务，仅在协作偏航时通过 `bus.py directive` 发布纠偏指令。

## 核心北极星

> {goal_line}

## 指令级别与执行机制

- 发布命令：
  ```powershell
  python -X utf8 {collab_prefix}/bus.py directive --id M-001 --level advisory|required|hold --file {collab_prefix}/manager/M-001.md --summary "简明摘要"
  ```
- `advisory`：建议，`designer` 在下一份 order 中简要回应即可。
- `required`：`designer` 下一份 order JSON 必须包含 `"manager_ack": "<M-编号>"`（或在 `handover` 传入 `--manager-ack`），否则 `bus.py` 拒绝交接给 `executor`。
- `hold`：同 `required`，并额外要求在纠偏落实前不得派发高成本/有副作用的执行单。
"""


def render_handshake_md(
    repo_root: Path,
    collab_prefix: str,
    round_id: str,
    goal: str,
    executor_timeout: int,
) -> str:
    goal_block = f"\n## 协作总目标\n\n{goal}\n" if goal else ""
    return f"""# 联合协作握手单（`{round_id}`）

- **轮次 ID**：`{round_id}`
- **发起方**：`designer`（设计者与验收者）
- **接收方**：`executor`（执行者）
- **外部/付费调用预算**：**0 次**（纯本地只读核对与握手确认）
{goal_block}
## 执行清单

1. 阅读 `{collab_prefix}/PROTOCOL.md`，确认接受 `executor` 职责边界（仅按冻结 order 执行、不私自改协议或扩大预算、不泄露凭据）。
2. 检查当前工作区 `{repo_root}` 的基础状态（目录结构、运行环境、是否有正在运行的相关进程或阻塞项）。
3. 编写握手回执：
   - `{collab_prefix}/reports/{round_id}.md`：确认接受协议、简述当前工作区现状，并说明你的终端是否支持 `bus.py wait` 长时阻塞监听（方案二）。
   - `{collab_prefix}/reports/{round_id}.json`：填写结构化回执（至少包含 `round_id`、`status`、`executor`、`timestamp_utc`、`order_sha256`、`wait_supported`、`usage`）。
4. 执行交接，将令牌交回 `designer`：
   ```powershell
   python -X utf8 {collab_prefix}/bus.py handover --from executor --to designer --round {round_id} --status waiting_review --report {collab_prefix}/reports/{round_id}.md --report-json {collab_prefix}/reports/{round_id}.json --summary "Executor handshake confirmed; workspace checked."
   ```
5. （方案二自动接力）交接成功后，若环境支持长时等待，立即运行监听等待下一份正式指令单（将 `<NEW_SEQ>` 替换为上一步输出的 `seq`，首次握手通常为 `2`）：
   ```powershell
   python -X utf8 {collab_prefix}/bus.py wait --for executor --after-seq <NEW_SEQ> --timeout {executor_timeout} --interval 2.0
   ```

## 验收标准

- `{collab_prefix}/reports/{round_id}.md` 与 `{collab_prefix}/reports/{round_id}.json` 均已生成且通过无密钥扫描；
- 未产生任何未授权的外部调用或破坏性改动；
- `STATE.json` 已通过 `{collab_prefix}/bus.py handover` 原子流转至 `turn: "designer"`、`status: "waiting_review"`。
"""


def render_handshake_json(collab_prefix: str, round_id: str, goal: str) -> dict[str, Any]:
    return {
        "round_id": round_id,
        "kind": "handshake",
        "created_at_utc": utc_now_iso(),
        "goal": goal,
        "budget_caps": {
            "external_requests": 0,
            "external_tokens": 0,
            "allow_side_effects": False,
        },
        "required_outputs": [
            f"{collab_prefix}/reports/{round_id}.md",
            f"{collab_prefix}/reports/{round_id}.json",
        ],
        "acceptance_criteria": [
            "executor confirms role boundary and secret-safety rule",
            "workspace baseline state and wait capability are honestly reported",
            "STATE.json atomically handed over to designer via bus.py",
        ],
    }


def build_prompt_text(
    target: str,
    repo_root: Path,
    collab_prefix: str,
    state: dict[str, Any] | None,
    executor_timeout: int,
) -> str:
    round_id = (state or {}).get("round_id", "handshake-001")
    seq = int((state or {}).get("seq", 1))
    next_seq = seq + 1
    order_path = ((state or {}).get("active_order") or {}).get(
        "path", f"{collab_prefix}/orders/{round_id}.md"
    )
    order_json_path = ((state or {}).get("active_order_json") or {}).get(
        "path", f"{collab_prefix}/orders/{round_id}.json"
    )
    report_path = ((state or {}).get("active_report") or {}).get(
        "path", f"{collab_prefix}/reports/{round_id}.md"
    )

    if target == "executor-init":
        return (
            f"我们现在切换为双智能体联合协作模式：由当前工作区 `{repo_root}` 中的另一个会话（Gemini / Antigravity）担任"
            f"「设计者与验收者（designer）」，你担任「执行者（executor）」。\n\n"
            f"请立刻执行首次握手（零外部付费调用）：\n"
            f"1. 阅读 `{collab_prefix}/PROTOCOL.md`、`{collab_prefix}/STATE.json` 以及 `{order_path}`（及 `{order_json_path}`）。\n"
            f"2. 按 `{order_path}` 的清单完成核对，并将握手回执写入 `{collab_prefix}/reports/{round_id}.md` 与 `{collab_prefix}/reports/{round_id}.json`。\n"
            f"3. 执行 `{collab_prefix}/bus.py handover` 把令牌交回 `designer`。\n"
            f"4. 交接完成后，只要 `STATE.json` 的 `status` 不是 `\"completed\"`，请不要直接结束回复，立即在同一回合运行方案二自动接力监听（如果你的工具单次超时较短，可在持久终端运行并短轮询收集）：\n"
            f"   python -X utf8 {collab_prefix}/bus.py wait --for executor --after-seq {next_seq} --timeout {executor_timeout} --interval 2.0\n"
            f"   一旦返回码为 0 且收到新指令单，直接继续读取并执行下一轮，形成持续自动接力；如果返回 `status == \"completed\"` 或超时退出码 2，再把控制权交回给我。"
        )
    if target == "executor-relay":
        return (
            f"读取 `{collab_prefix}/STATE.json` 和当前指令单 `{order_path}`，按 `{collab_prefix}/PROTOCOL.md` 执行并回报；"
            f"完成后用 `python -X utf8 {collab_prefix}/bus.py handover` 交回 `designer`，"
            f"并立即运行 `python -X utf8 {collab_prefix}/bus.py wait --for executor --after-seq {next_seq} --timeout {executor_timeout} --interval 2.0` 等待下一单。"
        )
    if target == "designer-relay":
        return (
            f"请验收 `{collab_prefix}/STATE.json`（当前 `seq={seq}`, `round_id={round_id}`）中的最新回执 `{report_path}`，"
            f"核查底层原始产物后落盘 review；如需继续，签发下一轮 order 并交接给 `executor` 后挂起后台 `wait` 监听。"
        )
    if target == "manager-init":
        return (
            f"你担任当前工作区 `{repo_root}` 协作系统的第三方纠偏者（Manager）。请阅读 `{collab_prefix}/PROTOCOL.md`、"
            f"`{collab_prefix}/MANAGER.md` 和 `{collab_prefix}/STATE.json`。\n"
            f"你不持有接力令牌、不修改 `turn`；仅在发现偏航时写入 `{collab_prefix}/manager/M-001.md` 并执行：\n"
            f"python -X utf8 {collab_prefix}/bus.py directive --id M-001 --level advisory|required|hold --file {collab_prefix}/manager/M-001.md --summary \"...\""
        )
    raise ValueError(f"Unknown prompt target: {target}")


def cmd_bootstrap(args: argparse.Namespace) -> int:
    repo_root = Path(args.root).resolve()
    collab_dir = Path(args.collab_dir).resolve()
    collab_prefix = _rel_collab_prefix(repo_root, collab_dir)
    state_path = collab_dir / "STATE.json"

    if state_path.is_file() and not args.force:
        print(
            f"Error: {state_path} already exists. Pass --force to re-bootstrap (monotonic seq will be preserved).",
            file=sys.stderr,
        )
        return 1

    for sub in ("orders", "reports", "reviews", "manager"):
        (collab_dir / sub).mkdir(parents=True, exist_ok=True)
        gitkeep = collab_dir / sub / ".gitkeep"
        if not gitkeep.exists():
            gitkeep.write_text("", encoding="utf-8")

    # Copy this standalone bus script into <collab_dir>/bus.py if not already the same file.
    self_path = Path(__file__).resolve()
    target_bus = (collab_dir / "bus.py").resolve()
    if self_path != target_bus:
        shutil.copy2(self_path, target_bus)

    protocol_path = collab_dir / "PROTOCOL.md"
    if not protocol_path.exists() or args.force:
        atomic_write_text(
            protocol_path,
            render_protocol_md(
                repo_root=repo_root,
                collab_prefix=collab_prefix,
                designer_label=args.designer_label,
                executor_label=args.executor_label,
                goal=args.goal or "",
                executor_timeout=args.executor_timeout,
                designer_timeout=args.designer_timeout,
                with_manager=args.with_manager,
            ),
        )

    if args.with_manager:
        manager_doc = collab_dir / "MANAGER.md"
        if not manager_doc.exists() or args.force:
            atomic_write_text(manager_doc, render_manager_md(collab_prefix, args.goal or ""))

    round_id = args.round
    order_md = collab_dir / "orders" / f"{round_id}.md"
    order_json = collab_dir / "orders" / f"{round_id}.json"
    if not order_md.exists() or args.force:
        atomic_write_text(
            order_md,
            render_handshake_md(
                repo_root=repo_root,
                collab_prefix=collab_prefix,
                round_id=round_id,
                goal=args.goal or "",
                executor_timeout=args.executor_timeout,
            ),
        )
    if not order_json.exists() or args.force:
        atomic_write_json(
            order_json,
            render_handshake_json(collab_prefix, round_id, args.goal or ""),
        )

    handover_ns = argparse.Namespace(
        root=str(repo_root),
        collab_dir=str(collab_dir),
        from_role="designer",
        to_role="executor",
        round=round_id,
        status="awaiting_handshake",
        order=str(order_md),
        order_json=str(order_json),
        report=None,
        report_json=None,
        review=None,
        summary=f"Bootstrapped dual-agent collaboration bus and issued {round_id}.",
        init=True,
        force_init=bool(args.force),
        strict_schema=False,
        manager_ack=None,
    )
    rc = cmd_handover(handover_ns, quiet=True)
    if rc != 0:
        return rc

    state = load_state(state_path)
    out = {
        "bootstrapped": True,
        "workspace_root": str(repo_root),
        "collab_dir": str(collab_dir),
        "bus_script": str(target_bus),
        "protocol_md": str(protocol_path),
        "state": state,
        "designer_wait_command": (
            f"python -X utf8 {collab_prefix}/bus.py wait --for designer "
            f"--after-seq {state['seq']} --timeout {args.designer_timeout} --interval 2.0"
        ),
    }
    if args.print_prompt:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        print("\n=== COPY-PASTE TO GPT (EXECUTOR) ===\n")
        print(
            build_prompt_text(
                "executor-init", repo_root, collab_prefix, state, args.executor_timeout
            )
        )
    else:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_prompt(args: argparse.Namespace) -> int:
    repo_root = Path(args.root).resolve()
    collab_dir = Path(args.collab_dir).resolve()
    collab_prefix = _rel_collab_prefix(repo_root, collab_dir)
    state_path = collab_dir / "STATE.json"
    state = load_state(state_path) if state_path.is_file() else None
    print(
        build_prompt_text(
            args.target, repo_root, collab_prefix, state, args.executor_timeout
        )
    )
    return 0


def cmd_new_round(args: argparse.Namespace) -> int:
    repo_root = Path(args.root).resolve()
    collab_dir = Path(args.collab_dir).resolve()
    collab_prefix = _rel_collab_prefix(repo_root, collab_dir)
    round_id = args.round
    title = args.title or round_id
    created: list[str] = []

    if args.kind == "order":
        md_path = collab_dir / "orders" / f"{round_id}.md"
        json_path = collab_dir / "orders" / f"{round_id}.json"
        if (md_path.exists() or json_path.exists()) and not args.force:
            print(f"Error: order files for {round_id} already exist (use --force to overwrite).", file=sys.stderr)
            return 1
        atomic_write_text(
            md_path,
            f"# 指令单：{title}（`{round_id}`）\n\n"
            f"- **轮次 ID**：`{round_id}`\n"
            f"- **目标**：<填写本轮目标>\n"
            f"- **预算与边界上限**：<填写请求/token/时间/范围上限>\n\n"
            f"## 执行步骤\n\n1. <步骤一>\n2. <步骤二>\n\n"
            f"## 验收标准与停止条件\n\n- <验收标准>\n- 遇硬阻塞或触顶立即停机并回报 `status: \"blocked\"`。\n",
        )
        atomic_write_json(
            json_path,
            {
                "round_id": round_id,
                "title": title,
                "created_at_utc": utc_now_iso(),
                "budget_caps": {"external_requests": 0, "external_tokens": 0},
                "required_outputs": [
                    f"{collab_prefix}/reports/{round_id}.md",
                    f"{collab_prefix}/reports/{round_id}.json",
                ],
                "acceptance_criteria": [],
            },
        )
        created = [str(md_path), str(json_path)]
    elif args.kind == "report":
        md_path = collab_dir / "reports" / f"{round_id}.md"
        json_path = collab_dir / "reports" / f"{round_id}.json"
        if (md_path.exists() or json_path.exists()) and not args.force:
            print(f"Error: report files for {round_id} already exist (use --force to overwrite).", file=sys.stderr)
            return 1
        order_json_path = collab_dir / "orders" / f"{round_id}.json"
        order_sha = sha256_file(order_json_path) if order_json_path.is_file() else None
        atomic_write_text(
            md_path,
            f"# 执行回执：{title}（`{round_id}`）\n\n"
            f"## 执行摘要\n\n- <摘要>\n\n"
            f"## 核心结果与产物路径\n\n- <结果与路径>\n\n"
            f"## 失败、阻塞与未解项\n\n- 无 / <如实填写>\n",
        )
        atomic_write_json(
            json_path,
            {
                "round_id": round_id,
                "executor": "gpt",
                "timestamp_utc": utc_now_iso(),
                "status": "completed",
                "order_sha256": order_sha,
                "commands_executed": [],
                "artifacts": [],
                "usage": {
                    "external_requests": 0,
                    "external_known_tokens": 0,
                    "external_unknown_attempts": 0,
                },
                "primary_metrics": {},
                "failures_and_blockers": [],
                "protocol_deviations": [],
            },
        )
        created = [str(md_path), str(json_path)]
    elif args.kind == "review":
        md_path = collab_dir / "reviews" / f"{round_id}.md"
        if md_path.exists() and not args.force:
            print(f"Error: review file for {round_id} already exists (use --force to overwrite).", file=sys.stderr)
            return 1
        atomic_write_text(
            md_path,
            f"# 独立验收单：{title}（`{round_id}`）\n\n"
            f"- **结论**：`PASS | REJECT | REVISE`\n"
            f"- **核查的原始产物**：<列出已核验的原始文件与哈希>\n\n"
            f"## 复核要点\n\n1. <核查项>\n\n"
            f"## 差异与下一步裁定\n\n- <结论与下一轮安排>\n",
        )
        created = [str(md_path)]

    print(json.dumps({"kind": args.kind, "round_id": round_id, "created": created}, ensure_ascii=False, indent=2))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    repo_root = Path(args.root).resolve()
    collab_dir = Path(args.collab_dir).resolve()
    state_path = collab_dir / "STATE.json"
    if not state_path.is_file():
        print(
            json.dumps(
                {"initialized": False, "state_path": str(state_path)},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1

    state = load_state(state_path)
    integrity: dict[str, Any] = {}
    for key in (
        "active_order",
        "active_order_json",
        "active_report",
        "active_report_json",
        "active_review",
    ):
        ref = state.get(key)
        if isinstance(ref, dict) and ref.get("path"):
            full = (repo_root / ref["path"]).resolve()
            if not full.is_file():
                integrity[key] = {"ok": False, "error": "missing"}
            else:
                actual = sha256_file(full)
                integrity[key] = {
                    "ok": actual == ref.get("sha256"),
                    "recorded_sha256": ref.get("sha256"),
                    "actual_sha256": actual,
                }

    directive = state.get("active_manager_directive")
    if isinstance(directive, dict) and directive.get("path"):
        full = (repo_root / directive["path"]).resolve()
        if not full.is_file():
            integrity["active_manager_directive"] = {"ok": False, "error": "missing"}
        else:
            actual = sha256_file(full)
            integrity["active_manager_directive"] = {
                "ok": actual == directive.get("sha256"),
                "recorded_sha256": directive.get("sha256"),
                "actual_sha256": actual,
            }

    all_ok = all(item.get("ok", False) for item in integrity.values())
    out = {"state": state, "integrity": integrity, "all_ok": all_ok}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if all_ok else 3


def cmd_handover(args: argparse.Namespace, quiet: bool = False) -> int:
    repo_root = Path(args.root).resolve()
    collab_dir = Path(args.collab_dir).resolve()
    state_path = collab_dir / "STATE.json"
    history_path = collab_dir / "HISTORY.jsonl"

    if args.init:
        if state_path.is_file() and not args.force_init:
            print(
                "Error: STATE.json already exists; omit --init for normal handover.",
                file=sys.stderr,
            )
            return 1
        prev_state: dict[str, Any] = {}
        next_seq = 1
        if state_path.is_file():
            # Force re-init keeps seq monotonic and preserves any manager directive.
            old_state = load_state(state_path)
            next_seq = int(old_state.get("seq", 0)) + 1
            if old_state.get("active_manager_directive"):
                prev_state["active_manager_directive"] = old_state["active_manager_directive"]
    else:
        if not state_path.is_file():
            print("Error: STATE.json does not exist; run bootstrap or --init first.", file=sys.stderr)
            return 1
        prev_state = load_state(state_path)
        current_turn = prev_state.get("turn")
        if current_turn != args.from_role:
            print(
                f"Error: out-of-turn handover rejected (current turn={current_turn!r}, --from={args.from_role!r}).",
                file=sys.stderr,
            )
            return 1
        next_seq = int(prev_state.get("seq", 0)) + 1

    if args.summary:
        leaks = scan_text_for_secrets(args.summary)
        if leaks:
            print(f"Error: secret pattern(s) {leaks} detected in --summary.", file=sys.stderr)
            return 1

    order_json_data: dict[str, Any] | None = None
    try:
        if args.order_json:
            order_json_data = validate_json_schema(
                repo_root, args.order_json, "order", strict=bool(getattr(args, "strict_schema", False))
            )
        if args.report_json:
            validate_json_schema(
                repo_root, args.report_json, "report", strict=bool(getattr(args, "strict_schema", False))
            )

        order_ref = make_file_ref(repo_root, args.order)
        order_json_ref = make_file_ref(repo_root, args.order_json)
        report_ref = make_file_ref(repo_root, args.report)
        report_json_ref = make_file_ref(repo_root, args.report_json)
        review_ref = make_file_ref(repo_root, args.review)
    except (ValueError, FileNotFoundError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    # Manager directive gate: designer->executor orders must acknowledge an
    # outstanding required/hold directive via "manager_ack" in --order-json or --manager-ack.
    manager_directive = prev_state.get("active_manager_directive")
    if (
        isinstance(manager_directive, dict)
        and manager_directive.get("level") in ("required", "hold")
        and not manager_directive.get("acked_by_round")
        and args.from_role == "designer"
        and args.to_role == "executor"
    ):
        ack = getattr(args, "manager_ack", None)
        if ack is None and isinstance(order_json_data, dict):
            ack = order_json_data.get("manager_ack")
        if ack != manager_directive.get("id"):
            print(
                "Error: outstanding manager directive "
                f"{manager_directive.get('id')!r} (level={manager_directive.get('level')}) "
                "must be acknowledged via \"manager_ack\" in --order-json or --manager-ack "
                "before handing over to executor.",
                file=sys.stderr,
            )
            return 1
        manager_directive = dict(manager_directive)
        manager_directive["acked_by_round"] = args.round
        manager_directive["acked_at_utc"] = utc_now_iso()

    same_round = prev_state.get("round_id") == args.round
    new_state: dict[str, Any] = {
        "protocol_version": PROTOCOL_VERSION,
        "seq": next_seq,
        "round_id": args.round,
        "turn": args.to_role,
        "status": args.status,
        "updated_at_utc": utc_now_iso(),
        "last_handover": {
            "from": args.from_role,
            "to": args.to_role,
            "summary": args.summary or "",
        },
        "active_order": order_ref if order_ref is not None else (prev_state.get("active_order") if same_round else None),
        "active_order_json": order_json_ref if order_json_ref is not None else (prev_state.get("active_order_json") if same_round else None),
        "active_report": report_ref if report_ref is not None else (prev_state.get("active_report") if same_round else None),
        "active_report_json": report_json_ref if report_json_ref is not None else (prev_state.get("active_report_json") if same_round else None),
        "active_review": review_ref if review_ref is not None else (prev_state.get("active_review") if same_round else None),
        "active_manager_directive": manager_directive,
    }

    atomic_write_json(state_path, new_state)
    append_history(
        history_path,
        {
            "seq": next_seq,
            "timestamp_utc": new_state["updated_at_utc"],
            "round_id": args.round,
            "from": args.from_role,
            "to": args.to_role,
            "status": args.status,
            "summary": args.summary or "",
            "active_order": new_state["active_order"],
            "active_report": new_state["active_report"],
            "active_review": new_state["active_review"],
        },
    )
    if not quiet:
        print(json.dumps(new_state, ensure_ascii=False, indent=2))
    return 0


def cmd_wait(args: argparse.Namespace) -> int:
    collab_dir = Path(args.collab_dir).resolve()
    state_path = collab_dir / "STATE.json"
    deadline = time.monotonic() + float(args.timeout)
    interval = max(0.2, float(args.interval))
    stop_on_completed = not bool(args.no_stop_on_completed)

    while True:
        if state_path.is_file():
            try:
                state = load_state(state_path)
                turn = state.get("turn")
                status = state.get("status")
                seq = int(state.get("seq", 0))
                after_ok = args.after_seq is None or seq > args.after_seq
                if after_ok and (
                    turn == args.for_role or (stop_on_completed and status == "completed")
                ):
                    print(json.dumps(state, ensure_ascii=False, indent=2))
                    return 0
            except (OSError, json.JSONDecodeError, ValueError):
                # Transient read during atomic replace; retry on next tick.
                pass

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            notice = {
                "event": "timeout",
                "waiting_for": args.for_role,
                "after_seq": args.after_seq,
                "timeout_seconds": args.timeout,
                "timestamp_utc": utc_now_iso(),
            }
            print(json.dumps(notice, ensure_ascii=False), file=sys.stderr)
            return 2
        time.sleep(min(interval, remaining))


def cmd_directive(args: argparse.Namespace) -> int:
    """Manager posts a course-correction directive without taking the turn."""
    repo_root = Path(args.root).resolve()
    collab_dir = Path(args.collab_dir).resolve()
    state_path = collab_dir / "STATE.json"
    history_path = collab_dir / "HISTORY.jsonl"
    if not state_path.is_file():
        print("Error: STATE.json does not exist.", file=sys.stderr)
        return 1
    if args.summary and scan_text_for_secrets(args.summary):
        print("Error: secret pattern detected in --summary.", file=sys.stderr)
        return 1
    try:
        ref = make_file_ref(repo_root, args.file)
    except (ValueError, FileNotFoundError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    state = load_state(state_path)
    directive = {
        "id": args.id,
        "level": args.level,
        "path": ref["path"],
        "sha256": ref["sha256"],
        "issued_at_utc": utc_now_iso(),
        "issued_at_seq": int(state.get("seq", 0)),
        "summary": args.summary or "",
        "acked_by_round": None,
    }
    state["active_manager_directive"] = directive
    atomic_write_json(state_path, state)
    append_history(
        history_path,
        {
            "seq": state.get("seq"),
            "timestamp_utc": directive["issued_at_utc"],
            "round_id": state.get("round_id"),
            "from": "manager",
            "to": "designer",
            "event": "manager_directive",
            "directive": directive,
        },
    )
    print(json.dumps(directive, ensure_ascii=False, indent=2))
    return 0


def cmd_scan(args: argparse.Namespace) -> int:
    collab_dir = Path(args.collab_dir).resolve()
    findings: list[dict[str, Any]] = []
    scanned = 0
    for path in sorted(collab_dir.rglob("*")):
        if (
            not path.is_file()
            or path.name in ("bus.py", "collab_bus.py", ".gitkeep")
            or "__pycache__" in path.parts
        ):
            continue
        scanned += 1
        hits = scan_file_for_secrets(path)
        if hits:
            findings.append(
                {"path": path.relative_to(collab_dir).as_posix(), "patterns": hits}
            )
    out = {
        "scanned_files": scanned,
        "secret_findings": findings,
        "clean": len(findings) == 0,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["clean"] else 4


def _infer_default_root() -> Path:
    here = Path(__file__).resolve()
    # If invoked as <workspace>/collab/bus.py, default root is <workspace>.
    if here.parent.name == "collab":
        return here.parent.parent
    # Otherwise default to current working directory.
    return Path.cwd().resolve()


def build_parser() -> argparse.ArgumentParser:
    default_root = _infer_default_root()
    parser = argparse.ArgumentParser(
        description="Dual-agent collaboration bus CLI (Gemini Designer <-> GPT Executor)."
    )
    parser.add_argument(
        "--root",
        default=str(default_root),
        help="Workspace root directory (defaults to parent of collab/ or current working directory).",
    )
    parser.add_argument(
        "--collab-dir",
        default=None,
        help="Collaboration directory (defaults to <root>/collab).",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    p_boot = sub.add_parser(
        "bootstrap",
        help="Initialize collab/ directory, bus.py, PROTOCOL.md, handshake order, and STATE.json.",
    )
    p_boot.add_argument("--goal", default="", help="High-level shared collaboration goal.")
    p_boot.add_argument("--round", default="handshake-001", help="Initial handshake round ID.")
    p_boot.add_argument("--designer-label", default="Antigravity / Gemini", help="Display label for designer.")
    p_boot.add_argument("--executor-label", default="ChatGPT / Codex", help="Display label for executor.")
    p_boot.add_argument("--executor-timeout", type=int, default=1800, help="Default executor wait timeout (seconds).")
    p_boot.add_argument("--designer-timeout", type=int, default=2700, help="Default designer wait timeout (seconds).")
    p_boot.add_argument("--with-manager", action="store_true", help="Also generate MANAGER.md for optional 3rd-party oversight.")
    p_boot.add_argument("--print-prompt", action="store_true", help="Print copy-pasteable GPT handshake prompt.")
    p_boot.add_argument("--force", action="store_true", help="Re-bootstrap existing collab/ (keeps seq monotonic).")

    p_prompt = sub.add_parser(
        "prompt",
        help="Generate ready-to-paste handshake or relay prompt based on current STATE.json.",
    )
    p_prompt.add_argument(
        "--target",
        choices=("executor-init", "executor-relay", "designer-relay", "manager-init"),
        default="executor-init",
    )
    p_prompt.add_argument("--executor-timeout", type=int, default=1800)

    p_new = sub.add_parser(
        "new-round",
        help="Scaffold template markdown/json files for an order, report, or review.",
    )
    p_new.add_argument("--kind", choices=("order", "report", "review"), required=True)
    p_new.add_argument("--round", required=True, help="Unique round ID (e.g. r001).")
    p_new.add_argument("--title", default="", help="Optional human-readable title.")
    p_new.add_argument("--force", action="store_true", help="Overwrite existing files for this round.")

    sub.add_parser("status", help="Show current STATE.json and verify active file SHA-256.")

    p_hand = sub.add_parser("handover", help="Atomically hand over turn ownership.")
    p_hand.add_argument("--from", dest="from_role", choices=VALID_ROLES, required=True)
    p_hand.add_argument("--to", dest="to_role", choices=VALID_ROLES, required=True)
    p_hand.add_argument("--round", required=True, help="Unique round ID (e.g. handshake-001, r001).")
    p_hand.add_argument("--status", choices=VALID_STATUSES, required=True)
    p_hand.add_argument("--order", default=None, help="Path to order markdown file.")
    p_hand.add_argument("--order-json", default=None, help="Path to order JSON file.")
    p_hand.add_argument("--report", default=None, help="Path to report markdown file.")
    p_hand.add_argument("--report-json", default=None, help="Path to report JSON file.")
    p_hand.add_argument("--review", default=None, help="Path to review markdown file.")
    p_hand.add_argument("--summary", default="", help="Short handover summary.")
    p_hand.add_argument("--manager-ack", default=None, help="Acknowledge outstanding manager directive ID.")
    p_hand.add_argument("--strict-schema", action="store_true", help="Require budget_caps/usage keys in JSON files.")
    p_hand.add_argument("--init", action="store_true", help="Initialize STATE.json if missing.")
    p_hand.add_argument("--force-init", action="store_true", help="Allow overwriting existing STATE.json with --init.")

    p_wait = sub.add_parser("wait", help="Poll STATE.json until target role holds turn (Scheme 2).")
    p_wait.add_argument("--for", dest="for_role", choices=VALID_ROLES, required=True)
    p_wait.add_argument("--after-seq", type=int, default=None, help="Require seq > after-seq.")
    p_wait.add_argument("--timeout", type=float, default=1800.0, help="Max seconds to wait before exit 2.")
    p_wait.add_argument("--interval", type=float, default=2.0, help="Polling interval in seconds.")
    p_wait.add_argument(
        "--no-stop-on-completed",
        action="store_true",
        help="Do not wake early when status becomes 'completed' on another role's turn.",
    )

    sub.add_parser("scan", help="Scan collab/ files for accidental credential leakage.")

    p_dir = sub.add_parser(
        "directive",
        help="Manager posts a course-correction directive (does not change turn).",
    )
    p_dir.add_argument("--id", required=True, help="Directive ID, e.g. M-001.")
    p_dir.add_argument("--level", choices=("advisory", "required", "hold"), required=True)
    p_dir.add_argument("--file", required=True, help="Path to collab/manager/<id>.md.")
    p_dir.add_argument("--summary", default="", help="Short summary.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.collab_dir is None:
        args.collab_dir = str(Path(args.root).resolve() / "collab")

    if args.command == "bootstrap":
        return cmd_bootstrap(args)
    if args.command == "prompt":
        return cmd_prompt(args)
    if args.command == "new-round":
        return cmd_new_round(args)
    if args.command == "status":
        return cmd_status(args)
    if args.command == "handover":
        return cmd_handover(args)
    if args.command == "wait":
        return cmd_wait(args)
    if args.command == "scan":
        return cmd_scan(args)
    if args.command == "directive":
        return cmd_directive(args)
    parser.error(f"Unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
