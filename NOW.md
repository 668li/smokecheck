# NOW.md — `SmokeCheck` (GenHacks 2026 & Cross-Layer HW–FW Guardrail)

> 更新时间：2026-12-19 | 仓库：`https://github.com/668li/smokecheck`（发布状态：`master`，release `v1.0.0`） | 上游规划：内部选题台账（未公开）

## 1. 当前状态
- **当前阶段**：**`v1.0.0` 已合入 `master`（2026-12-14）并完成英文门面与双环境 CI**（覆盖纯 stdlib 与 `[smt,ast]`）。**2026-12-15 已决定停止 SmokeCheck：不再改代码、不再做新 PoC、不再提论文或新架构；GenHacks 2026 已交卷，项目封箱。**
- **2026-12-19 收尾**：README 修正基准口径（真实 50 仓解析与内存 IR 注入回归分开报告）；`docs/CHANGELOG.md` 补齐 `[1.0.0] - 2026-12-14`；CI 修复两处 Windows bash 步骤；z3 测试增加纯 stdlib skip guard；全量 `269/269 OK`（纯 stdlib 模拟 `12 skipped`）。
- **交付记录**：README 已记录 86 秒 Demo 视频与 Devpost 链接；Devpost 页面状态以站点为准。
- **历史目标 2（分拆复盘）**：`ldo_spec.py` 已独立分拆为 `ldo-verify` 零依赖包（`main @ f9e40fd`、`3/3 OK`），`smokecheck ldo` 保持 100% 向后兼容。

## 2. 历史协作分工与边界
- **Antigravity（历史主控与收口）**：统筹调度、亲自跑全量单测与真机 CLI 冒烟、驱动只读审计并销账全部 P0。
- **独立只读审计**：每轮重大里程碑均经多轮只读对抗审计，P0 清零方允许合并/封口。
- **隔离红线**：本仓库仅维护交付代码；`HANDOFF-TO-GEMINI.md`/`PLAN.md`/`TRI-AUDIT-HANDOFF.md` 与内部选题台账均不进入公开提交。

## 3. 里程碑进度
- **W1 (`12-04 ~ 12-10`) [已完成 · 2026-12-04]**：核心 `physics.py` + `ldo_spec.py` + `cli.py` + 92 项 `unittest`（零第三方依赖），二轮红队 `PASS`。
- **W2 (`12-11 ~ 12-17`) [已完成 · 2026-12-05]**：`kicad_parser.py` + `report_html.py` + 59 块真实开源板实测（`147/147 OK`、`v0.2.0` + `.github/workflows/ci.yml`）。
- **v1.0 M1–M3 (`feat/v1-coverify` → `master`, `v1.0.0`) [已完成 · 2026-12-14]**：
  - **M1 硬件层次化 + PCB DNP + 离线 Silicon DB**：多页层次化原理图组装、`.kicad_pcb`/BOM DNP 过滤、1,778 STM32 + 8 ESP32 家族离线芯片数据库。
  - **M2 + M2.5 跨层验证引擎与真仓召回**：`smokecheck coverify`（9 类 HW×FW 规则 + `INCONCLUSIVE` 防空转 + `.ioc`/`.dts`/ESP-IDF + Z3 4 态求解器 + 零外链双栏 HTML）；Gate 0 27 例故障注入召回 `27/27 (100%)`；两轮红队 `P0 = 0`。
  - **M3 `tree-sitter` AST + Z3 符号可达性 + 50 仓 & 150 故障消融 + `ldo-verify` 分拆**：
    - `fw_ast.py` 延迟导入 `tree-sitter` 支持 C / C++ / Arduino `.ino` / Rust Embassy `.rs`；`state_smt.py` 升级符号化 4 态 Z3 `backpower` 模型；
    - 50 真实 GitHub 双栖仓评测：`0/50` 崩溃（`28 PASS / 7 FAIL / 9 INCONCLUSIVE / 6 UNSUPPORTED_INPUT`），33 个单板 conclusive 仓库误报 `0/33 (0.0%)`，真仓检出 `emertcakir/OpenAirScope` 两处 TX/RX 反接推挽冲突与多起 I2C 缺上拉；
    - 150 内存 IR 故障注入 + 50 构造干净对照 4 路消融：`hw_only`（Recall `16.7%`, F1 `28.6%`）→ `tier1_no_dnp_no_ast`（`40.7%`, F1 `57.8%`）→ `no_smt`（`97.3%`, F1 `98.7%`）→ **`full_v1`（`P=100.0%, R=97.3%, F1=98.7%, FPR=0.0%`, 中位 `0.52 ms`, Z3 `48` 例反例重推导）**；
    - 该消融为内存 IR 注入回归基准，`no_smt` 与 `full_v1` 的 TP/FP/FN/TN 相同，Z3 无额外检出；
    - 全量 `unittest` **`269/269 OK`**（纯 stdlib 模拟 `269 run, 12 skipped, 0 failures/errors`；Core AST 顶层零非标准库导入）。
- **W3 (`12-18 ~ 12-25`) [已完成并封箱 · 2026-12-19]**：`v1.0.0` 英文 `README.md`、CI 双路径（纯 stdlib + `[smt,ast]`）加固与 `master` 合入已完成；README 已记录 Demo 视频与 Devpost 链接；2026-12-15 决定停止 SmokeCheck，不再改代码或新 PoC。
