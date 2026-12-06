# 实战运行经验与防坑指南

以下经验沉淀自连续 160+ 轮 Gemini ↔ GPT 自动接力协作：

## 1. 双向自动唤醒机制原理

1. **共享磁盘传输数据**：双方不直接操作对方 UI，而是通过同一本地目录 `<ROOT>/collab/` 交换冻结指令单与执行回执。
2. **原子状态机防竞态**：`bus.py handover` 采用同目录临时文件 + `fsync` + `os.replace` 原子更新 `STATE.json`，确保监听端不会读到半写 JSON；若碰巧在替换瞬间发生读取异常，`wait` 会静默跳过该 tick 并在下一个 polling 间隔重试。
3. **Antigravity（Gemini）侧唤醒**：调用 `run_command` 执行 `bus.py wait --for designer --after-seq <seq> --timeout 2700 --interval 2.0` 时，将 `WaitMsBeforeAsync` 设为 `500`，使命令立即转入后台任务。回合结束后会话休眠零耗费，待后台任务因 GPT `handover`（退出码 `0`）或超时（退出码 `2`）结束时，系统自动唤醒 Gemini 继续执行。
4. **ChatGPT / Codex（GPT）侧唤醒**：GPT 每次 `handover` 后立即在终端启动 `bus.py wait --for executor --after-seq <新seq> --timeout 1800 --interval 2.0`。如果 Codex 单次工具调用有 60s 阻塞上限，它可以在持久终端启动 `wait` 并短轮询收集退出结果，收到退出码 `0` 后直接进入下一轮。
5. **收官优雅退出**：当 `designer` 以 `--status completed` 关闭任务时，`wait` 默认开启 `stop_on_completed`，会立刻以退出码 `0` 唤醒等待中的 `executor` 并输出最终 `STATE.json`，避免 `executor` 傻等至超时。

## 2. 常见坑位与规避措施

- **Windows 控制台中文乱码**：一律使用 `python -X utf8 collab/bus.py ...`，读取 JSON 使用 `utf-8-sig`，写入强制 `utf-8`。
- **`--after-seq` 算错导致秒退**：始终填**刚刚交接完成后输出的最新 `seq`**。例如 `designer` 下单后 `seq=5`，则 `designer` 等 `executor` 时用 `--after-seq 5`；`executor` 交回后 `seq=6`，则 `executor` 等 `designer` 时用 `--after-seq 6`。
- **禁止重置 `seq`**：重新启用总线时不要删 `STATE.json`；使用 `bootstrap --force` 或 `handover --init --force-init` 会自动保留单调递增的 `seq` 与历史 `HISTORY.jsonl`。
- **Order JSON 字段兼容**：默认仅强校验 `round_id`（Report 强校验 `round_id` 与 `status`），适合编码、调研、文档、实验等各类协作任务；若科研实验需要强制预算与用量字段，可传 `--strict-schema`。
- **独立验收原则**：`designer` 验收时必须抽查原始脚本输出、测试日志、数据文件与 SHA-256，不能只看 `reports/<round>.md` 的文字总结。
- **阻塞即停（Fail-Closed）**：`executor` 遇到预算触顶、鉴权失败、规格冲突或不可恢复异常时，直接落盘 `status: "blocked"` 交回 `designer` 裁定，切忌擅自改协议或硬猜参数继续运行。
- **长跑任务防休眠（Windows）**：如执行超过 30 分钟的实验/批量任务，建议在执行器包装脚本中使用 Windows `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)` 防止合盖/空闲休眠中断，并在 `finally` 中恢复。
