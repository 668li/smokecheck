# NOW.md — `SmokeCheck` (GenHacks 2026 & LDO Spec Verifier)

> 更新时间：2026-12-07 | 仓库：`https://github.com/668li/smokecheck`（当前 HEAD：`d2141d6`，`master`） | 上游规划：内部选题台账（未公开）

## 1. 当前状态与双目标
- **当前阶段**：**W2 已完成并完成独立总控验收与缺陷收口（2026-12-06）**：清理公开泄露分支与 10 个残留 worktree、重绑本地 `pip install -e D:\smokecheck`、修复 3 项 `kicad_parser.py` 缺陷与 HTML 节点高亮、补齐 `.github/workflows/ci.yml` 与回归单测（`145/145 OK`）。下一步进入 **W3 收口（YouTube 演示视频 + Devpost 提交）**。
- **目标 1（短期死线 `2026-12-26 17:00 ET`）**：交付 GenHacks Track 3 (`AI, Agentic Systems, Cybersecurity, and Dev Tools`) 英文开源仓 + ≤2 分钟 Demo 视频，拿到第一个真实外部签收物并测试 GitHub 吸 Star。
- **目标 2（明年复用）**：模块 2（`ldo_spec.py`）直接复用至 2027 第十一届集创赛·曾益慧创 LDO 赛道（SPICE 仿真 CSV 与芯片实测数据自动验收）。

## 2. 协作分工与铁律
- **Antigravity（当前新会话主控）**：统筹调度、亲自跑全量单测与真机 CLI 冒烟、派发**零共享上下文独立只读红队**审查并督促销账所有 P0。
- **Claude Code (`claude -p`)**：负责在本仓库编写纯 Python ≥3.10 零第三方运行依赖的核心代码、Demo 夹具与 `unittest` 全量测试。
- **隔离红线**：本仓库只维护交付代码；内部选题与流程材料不进入本仓库。

## 3. 里程碑进度
- **W1 (`12-04 ~ 12-10`) [已完成 · 2026-12-04]**：
  - 交付：`pyproject.toml`（`setuptools.build_meta`，`dependencies = []`）+ `src/smokecheck/{__init__,__main__,cli,physics,ldo_spec}.py`（零第三方运行依赖，AST 校验通过）+ 7 份 `examples/` 夹具 + 92 项 `unittest`。
  - 实测：`pip install -e D:\smokecheck --no-build-isolation --no-deps`（`rc=0`）；`smokecheck --version`（`rc=0`，`smokecheck 0.1.0`）；`unittest` `92/92` 全绿（8.35s）；`audit` 坏板 `rc=1`（命中全 7 类规则码）、好板 `--strict --strict-derating` `rc=0`；`ldo` 通过 `rc=0`（8/8）、失败 `rc=1`（0/8）；`demo` 外部目录运行 `rc=0`；缺失文件/缺 CSV/畸形 JSON 均 `rc=2`。
  - 红队：独立只读红队一审（`BLOCK`，检出 `calc_load_reg` 死机 0V 假通过与 I2C/USB-C 负阻未抛 `InputError` 2 项 P0）→ Claude Code（`workbuddy/minimax-m4[1m]`）修复并补回归测试（`5033e5a`）→ 红队二审 `PASS`（`P0_block: []`）。
- **W2 (`12-11 ~ 12-17`) [已完成 · 2026-12-05]**：
  - 交付：`src/smokecheck/kicad_parser.py`（KiCad 9 `.kicad_sch` 子集：元件/引脚/网络/电源符号、轨名推电压、电容值与耐压解析）、`report_html.py`（单页零依赖 HTML 报告）、CLI `audit .kicad_sch` / `report`、examples 作为包数据、`tests/test_kicad_parser.py` + `test_report_html.py` + `test_real_board_regressions.py`。
  - 实测（59 块真实开源板 / 90 张图，同一把尺子 `tools/measure.py`）：问题 41→35（I2C 16→12、USB-C 4→2），知道电压的轨 85→103，可读容值电容 490/741→724/741，崩溃 0，中位解析 0.0295→0.0282 s，测试 121→140 全绿；6 条消失的 I2C/USB-C 全部核实为误报。
  - 红队：独立只读一审 REVISE，3 个 P0（`3V3_IO` 读丢、双电压字段假报警、`V24`→2.4V）全部复现并修复、19 条回归测试钉住；按「一轮复核修完即收尾」未开二审。
  - 如实未达：LDO 可审计 0/21（缺手册三参数）、电容耐压实际检查 0/741（图上无耐压）；「优化 100 倍」未达到。
  - 验收补修（2026-12-06）：修复 `_collect_i2c` 仅 SCL 上拉被丢弃、`params.rails` 未合并、`_ldo_voltage_from_value` 误读型号后缀及 HTML `node-smoke` 高亮；新增 `.github/workflows/ci.yml`，单测扩至 `145/145 OK`；已删远端泄露分支 `668li/feat-integrate-innovation-folder`。
  - 许可证：MIT（`LICENSE`，2026-12-05）。
- **W3 (`12-18 ~ 12-25`) [进行中 · 2026-12-07]**：已完成解析器低风险补丁（`parse_voltage_rating()` 支持 `25VDC`/`1kV`/`275VAC` 及自定义 `Rating`/`Voltage` 属性，单测扩至 `147/147 OK`、`STDLIB_ONLY_OK: True`）、真实渲染 GIF/截图（`docs/assets/smokecheck-demo.gif`、`docs/assets/report-demo.png`）、英文 `README.md` 徽章与 `v1.0` 跨层路线图更新，以及桌面交卷包 `D:\Hub\OneDrive\Desktop\SmokeCheck-GenHacks-W3-Submission-Kit.md`；仅剩推送远端、录 ≤2 分钟英文 YouTube Demo 与 `12-25` 前提交 Devpost + 社区试水。
