# MacroFlow Copilot — 阶段研发交接单（HANDOFF）

> **说明**：本文件用于跨会话 / 跨阶段的工程状态交接。每次完成 Phase 检查点（Checkpoint）或关键子任务后更新。

## 1. 当前阶段与状态

- **当前所处阶段**：`Phase 0（工程初始化）` / `待填写`
- **更新时间（UTC / 美东）**：`YYYY-MM-DD HH:MM`
- **人工 Checkpoint 状态**：`待审批` / `已通过`

## 2. 本次已完成交付物

- [ ] 待填写（列出新增或修改的核心模块与文件路径）

## 3. 自动化测试与黄金断言结果

- **测试命令**：`uv run pytest`
- **通过情况**：`N/A（尚未进入业务代码阶段）`
- **黄金单元测试核验**：
  - [ ] 跨币种基差合成（`fx_offshore.py`）
  - [ ] 双资产风险平价去杠杆（`positioning_flows.py`）
  - [ ] 波动率缩放定仓（`risk_engine.py`）
  - [ ] 临界态合成与防穿越校验（`tests/test_criticality.py`）

## 4. 数据库 Schema 与数据管道状态

- **当前 Schema 版本 / 变更记录**：参见 `docs/migrations/`
- **本地验证说明**：（注：严禁提交 `*.duckdb`、`*.parquet` 与 `.env`）

## 5. 遗留问题与风险提示

- 暂无 / 待填写

## 6. 下一阶段待办清单（Next Steps）

1. 待填写
