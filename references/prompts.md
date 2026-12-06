# 双智能体通信提示词模板

可用脚本自动结合当前 `STATE.json` 生成带准确路径和 `--after-seq` 的提示词：

```powershell
python -X utf8 collab/bus.py prompt --target executor-init
python -X utf8 collab/bus.py prompt --target executor-relay
python -X utf8 collab/bus.py prompt --target designer-relay
python -X utf8 collab/bus.py prompt --target manager-init
```

以下为各场景标准模板参考：

---

## 1. 首次握手 + 开启方案二自动接力（发给 GPT / Codex 窗口）

```text
我们现在切换为双智能体联合协作模式：由当前工作区 `<ROOT>` 中的另一个会话（Gemini / Antigravity）担任「设计者与验收者（designer）」，你担任「执行者（executor）」。

请立刻执行首次握手（零外部付费调用）：
1. 阅读 `collab/PROTOCOL.md`、`collab/STATE.json` 以及 `collab/orders/handshake-001.md`（及 `.json`）。
2. 按 `handshake-001.md` 的清单完成核对，并将握手回执写入 `collab/reports/handshake-001.md` 与 `collab/reports/handshake-001.json`。
3. 执行 `python -X utf8 collab/bus.py handover ...` 把令牌交回 `designer`。
4. 交接完成后，只要 `STATE.json` 的 `status` 不是 `"completed"`，请不要直接结束回复，立即在同一回合运行方案二自动接力监听（如单次命令有短超时限制，可在持久终端运行并短轮询收集）：
   python -X utf8 collab/bus.py wait --for executor --after-seq 2 --timeout 1800 --interval 2.0
   一旦返回码为 0 且收到新指令单，直接继续读取并执行下一轮，形成持续自动接力；如果返回 `status == "completed"` 或超时退出码 2，再把控制权交回给我。
```

---

## 2. 方案一：手工短口令接力（随时兜底 / 断点重连）

- **唤醒 GPT（Executor）执行当前指令单**：
  ```text
  读取 collab/STATE.json 和当前 active_order，按 collab/PROTOCOL.md 执行并回报；完成后用 collab/bus.py handover 交回 designer，并继续运行 wait 等待下一单。
  ```
- **唤醒 Gemini（Designer）验收最新回执**：
  ```text
  验收 collab/STATE.json 中的最新 report，核查原始产物后决定下一轮方案。
  ```

---

## 3. 可选第三方纠偏者（Manager）启动提示词

```text
你担任当前工作区 `<ROOT>` 协作系统的第三方纠偏者（Manager）。请阅读 `collab/PROTOCOL.md`、`collab/MANAGER.md` 和 `collab/STATE.json`。
你不持有接力令牌、不修改 `turn`，仅在发现实验或任务偏航时编写 `collab/manager/M-001.md` 并执行：
python -X utf8 collab/bus.py directive --id M-001 --level advisory|required|hold --file collab/manager/M-001.md --summary "<简明摘要>"
```
