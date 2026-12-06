---
name: gemini-gpt-collab
description: >-
  Set up and run a dual-agent file-mailbox collaboration bus between Gemini
  (Antigravity, acting as Designer/Acceptor) and ChatGPT/Codex (acting as
  Executor) sharing a local workspace, with optional third-party Manager
  oversight. Use this skill whenever the user asks to connect, link, coordinate,
  or auto-relay with a ChatGPT/GPT/Codex window or another local agent session
  via shared workspace files.
---

# Gemini ↔ GPT 双智能体共享工作区通信协议

本 Skill 封装了一套经过实战验证的**双智能体文件信箱 + 原子接力状态机 + 文件监听自动唤醒**协议：

- **`designer`（本会话，Gemini / Antigravity）**：负责目标拆解、冻结指令单（`collab/orders/`）、设定预算与停止条件、核查底层原始产物并落盘独立验收（`collab/reviews/`）。
- **`executor`（外部会话，ChatGPT / Codex）**：严格按冻结指令单执行代码/实验/审计，将结构化回执写入 `collab/reports/`，不擅自更改协议或预算上限。
- **`manager`（可选第三方会话）**：不持有 `turn` 令牌，仅在偏航时通过 `bus.py directive` 发布 `advisory` / `required` / `hold` 纠偏指令。

核心脚本：[scripts/collab_bus.py](./scripts/collab_bus.py)（纯 Python 标准库，无第三方依赖）。

---

## 工作流步骤

### 第 1 步：初始化（或检查已有）协作总线

先检查目标工作区 `<ROOT>` 是否已存在 `collab/STATE.json`：

- **全新工作区（一键初始化）**：
  ```powershell
  python -X utf8 "<SKILL_DIR>/scripts/collab_bus.py" --root "<ROOT>" bootstrap --goal "<协作总目标>" --print-prompt
  ```
  - 如需同时启用第三方 Manager 纠偏角色，追加 `--with-manager`。
  - 该命令会自动创建 `<ROOT>/collab/`（含 `orders/`、`reports/`、`reviews/`、`manager/`）、复制自身为 `<ROOT>/collab/bus.py`、生成 `PROTOCOL.md` 与首轮零调用握手单 `handshake-001`、初始化 `STATE.json`（`seq=1`, `turn="executor"`, `status="awaiting_handshake"`），并打印可直接粘贴给 GPT 窗口的握手提示词。
- **已有协作总线（断点恢复 / 续接）**：
  ```powershell
  python -X utf8 "<ROOT>/collab/bus.py" status
  python -X utf8 "<ROOT>/collab/bus.py" scan
  ```
  切勿对已有活跃总线直接重置 `STATE.json`；若确需重新初始化，`bootstrap --force` 或 `handover --init --force-init` 会自动保持 `seq` 单调递增并保留未确认的 Manager 指令。

---

### 第 2 步：启动本侧（Designer）后台自动唤醒监听（方案二）

每次把令牌交接给 `executor`（包含首次 `bootstrap`）后，**立刻**用 `run_command` 启动后台文件监听（`WaitMsBeforeAsync: 500`，使命令转为后台任务；`executor` 完成并 `handover` 后系统会自动唤醒本会话）：

```powershell
python -X utf8 "<ROOT>/collab/bus.py" wait --for designer --after-seq <当前seq> --timeout 2700 --interval 2.0
```

- 首次初始化后，把 `bootstrap --print-prompt`（或 `bus.py prompt --target executor-init`）生成的握手指令原样呈现给用户，请用户粘贴到 GPT 窗口。
- 提示词模板详见 [references/prompts.md](./references/prompts.md)。

---

### 第 3 步：自动唤醒后的独立验收与下一轮循环

当后台 `wait` 返回时：

1. **退出码 `0`（收到 `executor` 交接）**：
   - 运行 `python -X utf8 "<ROOT>/collab/bus.py" status` 与 `scan`，确认 SHA-256 完整且无密钥泄露。
   - **独立验收**：阅读 `active_report` / `active_report_json`，并**直接核查底层原始结果文件、日志与账本**，不盲信执行摘要。
   - 如存在未确认的 `STATE.json.active_manager_directive`（`required` / `hold`），必须在下一份 `order.json` 填入 `"manager_ack": "<M-编号>"`（或在 `handover` 传入 `--manager-ack`），并在 `order.md` 中逐条回应。
   - 写入 `collab/reviews/<round_id>.md`（明确 `PASS` / `REJECT` / `REVISE` 与核查事实）。
   - **若继续下一轮**：
     1. 分配唯一新 `<next_round>`（如 `r001`、`r001b`，不覆盖旧轮次），可用 `bus.py new-round --kind order --round <next_round>` 生成骨架后填充冻结方案、预算与停止条件；
     2. 原子交接给 `executor`：
        ```powershell
        python -X utf8 "<ROOT>/collab/bus.py" handover --from designer --to executor --round <next_round> --status waiting_exec --order collab/orders/<next_round>.md --order-json collab/orders/<next_round>.json --review collab/reviews/<prev_round>.md --summary "<简明交接摘要>"
        ```
     3. 立即启动新一轮后台 `wait --for designer --after-seq <新seq> --timeout 2700 --interval 2.0`（`WaitMsBeforeAsync: 500`），然后结束本轮回复等待唤醒。
   - **若整体目标已达成（正式收官）**：
     ```powershell
     python -X utf8 "<ROOT>/collab/bus.py" handover --from designer --to designer --round <round_id> --status completed --review collab/reviews/<round_id>.md --summary "<最终验收结论>"
     ```
     `status: "completed"` 会立即唤醒正在 `wait` 的 `executor` 使其优雅退出，无需再挂起监听。

2. **退出码 `2`（监听超时）**：
   - 运行 `bus.py status` 检查状态机是否已更新；若仍为 `turn: "executor"`，检查执行产物目录近期写入时间戳。
   - 若执行仍在进行中，向用户汇报简短进度并自动续挂一轮 `wait`；若长时间静默，提示用户检查 GPT 窗口或改用方案一短口令续接。

---

## 硬性安全与可靠性约束

- **Windows 强制 UTF-8**：所有 Python 调用统一带 `-X utf8`，避免 GBK 编解码报错。
- **严禁凭据入库**：不得将 API Key、Bearer Token、私钥或认证信息写入 `collab/` 任意文件或 `--summary`；`bus.py` 会自动扫描拦截。
- **禁止手改 `STATE.json`**：始终通过 `bus.py handover` / `bus.py directive` 原子替换，确保不读到半写文件且 `HISTORY.jsonl` 完整留痕。
- 更多多轮实战经验（GPT 端长时等待适配、超时续挂、阻塞仲裁与 Manager 联调）见 [references/workflow_patterns.md](./references/workflow_patterns.md)。
