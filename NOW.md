# NOW.md — `SmokeCheck` (GenHacks 2026 & LDO Spec Verifier)

> 更新时间：2026-12-04 | 仓库：`D:\smokecheck`（当前 HEAD：`c4dc22b`） | 远端：`github.com/668li/smokecheck`（私有） | 上游规划源：`D:\创新\训练场\08-深度选题管道\选题-GenHacks-20261203\04-交付推进清单.md`

## 1. 当前状态与双目标
- **当前阶段**：**W1 已完成验收并清零红队 P0（2026-12-04）**，下一步进入 **W2（12-11 ~ 12-17）**。
- **目标 1（短期死线 `2026-12-26 17:00 ET`）**：交付 GenHacks Track 3 (`AI, Agentic Systems, Cybersecurity, and Dev Tools`) 英文开源仓 + ≤2 分钟 Demo 视频，拿到第一个真实外部签收物并测试 GitHub 吸 Star。
- **目标 2（明年复用）**：模块 2（`ldo_spec.py`）直接复用至 2027 第十一届集创赛·曾益慧创 LDO 赛道（SPICE 仿真 CSV 与芯片实测数据自动验收）。

## 2. 协作分工与铁律
- **Antigravity（当前新会话主控）**：统筹调度、亲自跑全量单测与真机 CLI 冒烟、派发**零共享上下文独立只读红队**审查并督促销账所有 P0。
- **Claude Code (`claude -p`)**：负责在 `D:\smokecheck` 编写纯 Python ≥3.10 零第三方运行依赖的核心代码、Demo 夹具与 `unittest` 全量测试。
- **隔离红线**：严禁修改 `D:\创新` 内任何业务或工具文件（仅可于里程碑完成时更新 `选题-GenHacks-20261203\04-交付推进清单.md` 登记表）。

## 3. 里程碑进度
- **W1 (`12-04 ~ 12-10`) [已完成 · 2026-12-04]**：
  - 交付：`pyproject.toml`（`setuptools.build_meta`，`dependencies = []`）+ `src/smokecheck/{__init__,__main__,cli,physics,ldo_spec}.py`（零第三方运行依赖，AST 校验通过）+ 7 份 `examples/` 夹具 + 92 项 `unittest`。
  - 实测：`pip install -e D:\smokecheck --no-build-isolation --no-deps`（`rc=0`）；`smokecheck --version`（`rc=0`，`smokecheck 0.1.0`）；`unittest` `92/92` 全绿（8.35s）；`audit` 坏板 `rc=1`（命中全 7 类规则码）、好板 `--strict --strict-derating` `rc=0`；`ldo` 通过 `rc=0`（8/8）、失败 `rc=1`（0/8）；`demo` 外部目录运行 `rc=0`；缺失文件/缺 CSV/畸形 JSON 均 `rc=2`。
  - 红队：独立只读红队一审（`BLOCK`，检出 `calc_load_reg` 死机 0V 假通过与 I2C/USB-C 负阻未抛 `InputError` 2 项 P0）→ Claude Code（`workbuddy/minimax-m4[1m]`）修复并补回归测试（`5033e5a`）→ 红队二审 `PASS`（`P0_block: []`）。
- **W2 (`12-11 ~ 12-17`) [下一步]**：`.kicad_sch` S-expression 轻量解析器 (`kicad_parser.py`) + 单页交互 HTML 体检报告 (`report_html.py`) + 开源硬件实例验证 + 红队二审。
- **W3 (`12-18 ~ 12-25`)**：1000-Star 级英文 `README.md` + 30 秒 GIF + ≤2 分钟英文 Demo 视频上 YouTube + `12-25` 提前交卷 Devpost + V2EX/Reddit/HN 试水。

## 4. 与 `D:\创新` 的联动对账
- 两个仓库一起跑：`D:\创新` 管 S1→S4 流程与台账（上游），`D:\smokecheck` 管交付代码（下游）。
- 只读对账桥：`python -X utf8 tools/innovation_bridge.py`（`--json` 可机读）。它读创新侧 `state.json` + `04-交付推进清单.md`，对照本仓真实 git HEAD 与 `NOW.md`，报告里程碑/HEAD/死线漂移；退出码 `0`=一致、`1`=漂移、`2`=输入错误。**绝不写 `D:\创新`**，不破隔离红线。
- 详见 `docs/INNOVATION_LINK.md`。
