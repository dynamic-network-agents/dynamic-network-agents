# 1203_logging_system

**修改日期**：2026-12-03

**修改内容**：新增日志系统，运行日志落盘到 `src/log/`（此前只有 `basicConfig(INFO)` 输出到 stderr，**完全不落盘**）。

## 一、文件组织（`src/log/`，运行时创建、不提交）

| 文件 | 内容 | 切换 | 保留 |
|---|---|---|---|
| `run_<run_id>.log` | 主日志：一次启动的完整轨迹 | 每次启动新文件；单文件超 20MB 按大小轮转 | 5 份 |
| `app_<YYYYMMDD>.log` | 长期日志（跨 run 趋势） | 按天切换（文件名带当天日期） | 14 天 |
| `error_<YYYYMMDD>.log` | 仅 ERROR/CRITICAL | 按天切换 | 30 天 |
| `run_<run_id>.jsonl` | 机读副本（可选） | 同主日志大小轮转 | 5 份 |

`run_id` = `<YYYYMMDD>_<HHMMSS>[_<标签>]`，标签由入口传入（如场景名 `sce01`）。

## 二、格式

- **人读文本**：`<本地时间+毫秒> | <级别7位> | <logger名> | <正文>`，关键字段内联为 `key=value`；
- **JSONL**：每行一个 JSON（`ts`/`level`/`logger`/`message` + `extra` 结构化字段），
  供实验统计用（赛题「实验验证 / 结果分析」需要可机读证据）。

## 三、代码落点

- `src/common/observability/logging_setup.py`（stdlib only，符合 observability 的依赖约束）：
  - `setup_logging(level, log_dir, run_id, tag, console, jsonl) -> LogPaths`——**幂等**
    （先清 root handler，不叠加输出）；
  - `DailyFileHandler`——按天切换且**文件名始终带当天日期**（标准
    `TimedRotatingFileHandler` 的当前文件名不带日期），跨天自动切换 + 按天数清理；
  - `JsonLineFormatter`——机读副本格式化（排除 Formatter 回填的 `asctime`/`message`）。
- 环境变量：`B03_LOG_DIR`（目录）/ `B03_LOG_LEVEL`（级别）/ `B03_LOG_JSONL`（1/0）。
- 入口接入：`src/baseline/main.py`（当前唯一入口）。
- `.gitignore` 追加 `src/log/`。

## 四、纪律

令牌/密钥不入日志；不打印完整响应包络；写盘失败只 `handleError` 不影响主流程；
关键数值用 `extra=` 结构化（便于 JSONL 统计），不要只塞进正文。

## 五、验证

- 新增 `src/common/observability/tests/test_logging_setup.py`（10 个用例）：幂等、路径生成、
  级别过滤、实际落盘、error 文件只收 ERROR、JSONL 双写与 extra 字段、按天文件命名与保留、
  `run_id` 格式、JSON 格式化排除标准属性。
- `uv run pytest src/ tests/`：226 passed / 7 skipped。
- 端到端手工验证：真实调用 `setup_logging` 后确认 `src/log/` 产出
  `run_*.log` / `app_*.log` / `error_*.log` / `run_*.jsonl` 四类文件，内容与格式符合规格。

**文档同步**：新增 `docs/common/observability/日志系统.md`（文件组织 / 格式 / 级别纪律 /
代码接口 / 环境变量），登记进 `docs/index.md`（目录结构 + 完整索引），
`src/CLAUDE.md` 模块地图更新 observability 行。
