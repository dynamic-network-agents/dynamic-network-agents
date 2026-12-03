"""日志系统：把运行日志落到 `src/log/` 下的文件。

**三类文件，职责分离**：

| 文件 | 内容 | 切换方式 |
|---|---|---|
| `run_<run_id>.log` | **主日志**：一次进程启动的完整轨迹 | 每次启动新文件；超 20MB 按大小轮转，保留 5 份 |
| `app_<YYYYMMDD>.log` | 长期日志（跨 run 的趋势） | 按天切换，保留 14 天 |
| `error_<YYYYMMDD>.log` | 仅 ERROR/CRITICAL | 按天切换，保留 30 天 |

可选 `run_<run_id>.jsonl`：**同一批记录的机读副本**（每行一个 JSON 对象），
供实验统计使用（赛题「实验验证 / 结果分析」需要可机读证据）。

**人读格式**（`.log`）：

```
2026-12-03 14:25:30.123 | INFO     | reroute_loop            | epoch 下发 2/2 条 flow（repair=0, Δscore=12.0）
```

**JSONL 格式**（每行一个对象）：`ts` / `level` / `logger` / `message` + `extra` 字段。

**纪律**（沿用项目既有约定）：

- **令牌、密钥一律不入日志**；不打印完整响应包络；
- 日志**不参与决策**（本模块只依赖 stdlib，符合 `common/observability` 的依赖约束）；
- 重复调用 `setup_logging` **幂等**（先清 root handler，不叠加）。

**环境变量**：`B03_LOG_DIR`（目录）、`B03_LOG_LEVEL`（级别）、`B03_LOG_JSONL`（1/0）。
"""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import date, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

#: 默认日志目录：`src/log/`（本文件在 src/common/observability/，上溯两级到 src/）。
DEFAULT_LOG_DIR = Path(__file__).resolve().parents[2] / "log"

#: 主日志大小轮转：单文件上限与保留份数。
RUN_MAX_BYTES = 20 * 1024 * 1024
RUN_BACKUP_COUNT = 5

#: 按天文件的保留天数。
DAILY_BACKUP_COUNT = 14
ERROR_BACKUP_COUNT = 30

#: 人读格式：本地时间（毫秒） | 级别 | logger 名 | 正文。
HUMAN_FORMAT = "%(asctime)s.%(msecs)03d | %(levelname)-7s | %(name)-24s | %(message)s"
HUMAN_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

#: `LogRecord` 的标准属性（不算 extra 字段）。
_STANDARD_ATTRS = frozenset(
    logging.LogRecord("", 0, "", 0, "", (), None).__dict__.keys()
) | {"asctime", "message"}   # 这两个是 Formatter 回填的，不是用户 extra


@dataclass(frozen=True)
class LogPaths:
    """本次配置产出的日志文件路径（不存在的成员为 None）。"""

    run: Path | None = None
    daily: Path | None = None
    error: Path | None = None
    jsonl: Path | None = None

    def all(self) -> list[Path]:
        return [p for p in (self.run, self.daily, self.error, self.jsonl) if p]


def default_run_id(tag: str | None = None) -> str:
    """run 标识：`<YYYYMMDD>_<HHMMSS>[_<标签>]`（标签由入口传入，如场景名）。"""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    if not tag:
        return stamp
    safe = re.sub(r"[^\w.-]+", "_", tag).strip("_")
    return f"{stamp}_{safe}" if safe else stamp


class JsonLineFormatter(logging.Formatter):
    """把一条记录格式化成单行 JSON（机读副本用）。"""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        # extra 字段（`logger.info(msg, extra={...})`）
        for key, value in record.__dict__.items():
            if key not in _STANDARD_ATTRS and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


class DailyFileHandler(logging.Handler):
    """按天切换的文件 handler：文件名带日期（`app_20261203.log`）。

    与 `TimedRotatingFileHandler` 的差别：文件名**始终带当天日期**（标准实现的
    当前文件名不带日期，轮转后才带），便于按日期直接检索。

    - 跨天自动切换（写入时检查日期）；
    - 保留最近 `backup_count` 天的文件，更早的删除。
    """

    def __init__(
        self,
        log_dir: Path,
        prefix: str,
        *,
        backup_count: int = DAILY_BACKUP_COUNT,
        encoding: str = "utf-8",
    ):
        super().__init__()
        self._dir = Path(log_dir)
        self._prefix = prefix
        self._backup_count = backup_count
        self._encoding = encoding
        self._day: date | None = None
        self._stream = None
        self._open_today()

    # -------------------------------------------------------------- 内部
    def _path_for(self, day: date) -> Path:
        return self._dir / f"{self._prefix}_{day:%Y%m%d}.log"

    def _open_today(self) -> None:
        self._day = date.today()
        path = self._path_for(self._day)
        self._stream = path.open("a", encoding=self._encoding)
        self.baseFilename = str(path)
        self._prune()

    def _close_stream(self) -> None:
        if self._stream is not None:
            try:
                self._stream.close()
            finally:
                self._stream = None

    def _prune(self) -> None:
        """只保留最近 `backup_count` 天的文件。"""
        files = sorted(self._dir.glob(f"{self._prefix}_*.log"))
        for old in files[: max(0, len(files) - self._backup_count)]:
            try:
                old.unlink()
            except OSError:
                pass

    # -------------------------------------------------------------- Handler 接口
    def emit(self, record: logging.LogRecord) -> None:
        try:
            if date.today() != self._day:
                self._close_stream()
                self._open_today()
            self._stream.write(self.format(record) + "\n")
            self._stream.flush()
        except Exception:  # noqa: BLE001 - 日志失败不能影响主流程
            self.handleError(record)

    def close(self) -> None:
        self._close_stream()
        super().close()


def _resolve_level(level: str | int) -> int:
    """级别字符串/数字 → logging 级别（未知名按 INFO 处理）。"""
    if isinstance(level, int):
        return level
    resolved = logging.getLevelName(level.upper())
    return resolved if isinstance(resolved, int) else logging.INFO


def setup_logging(
    *,
    level: str | int | None = None,
    log_dir: str | Path | None = None,
    run_id: str | None = None,
    tag: str | None = None,
    console: bool = True,
    jsonl: bool | None = None,
    daily: bool = True,
    error_file: bool = True,
) -> LogPaths:
    """配置全局日志（落盘 + 可选控制台），返回产出路径。

    - **幂等**：重复调用会先清掉 root 的既有 handler，不叠加输出。
    - `level`：默认取环境变量 `B03_LOG_LEVEL`，再默认 `INFO`。
    - `log_dir`：默认取环境变量 `B03_LOG_DIR`，再默认 `src/log/`（自动创建）。
    - `run_id`：主日志文件名标识；默认按当前时间生成（`tag` 可附场景名）。
    - `jsonl`：是否额外写机读副本；默认取环境变量 `B03_LOG_JSONL`。
    """
    if level is None:
        level = os.environ.get("B03_LOG_LEVEL", "INFO")
    if log_dir is None:
        log_dir = os.environ.get("B03_LOG_DIR") or DEFAULT_LOG_DIR
    if jsonl is None:
        jsonl = os.environ.get("B03_LOG_JSONL", "").strip() not in ("", "0", "false")

    directory = Path(log_dir).expanduser()
    directory.mkdir(parents=True, exist_ok=True)

    run = run_id or default_run_id(tag)
    run_path = directory / f"run_{run}.log"
    jsonl_path = directory / f"run_{run}.jsonl"
    daily_path = directory / f"app_{date.today():%Y%m%d}.log"
    error_path = directory / f"error_{date.today():%Y%m%d}.log"

    human = logging.Formatter(HUMAN_FORMAT, datefmt=HUMAN_DATE_FORMAT)
    json_fmt = JsonLineFormatter()

    root = logging.getLogger()
    for handler in list(root.handlers):          # 幂等：先清干净
        root.removeHandler(handler)
        handler.close()
    root.setLevel(_resolve_level(level))

    if console:
        stream = logging.StreamHandler()
        stream.setFormatter(human)
        root.addHandler(stream)

    run_handler = RotatingFileHandler(
        run_path, maxBytes=RUN_MAX_BYTES, backupCount=RUN_BACKUP_COUNT, encoding="utf-8",
    )
    run_handler.setFormatter(human)
    root.addHandler(run_handler)

    if daily:
        daily_handler = DailyFileHandler(directory, "app", backup_count=DAILY_BACKUP_COUNT)
        daily_handler.setFormatter(human)
        root.addHandler(daily_handler)

    if error_file:
        error_handler = DailyFileHandler(directory, "error", backup_count=ERROR_BACKUP_COUNT)
        error_handler.setLevel(logging.ERROR)
        error_handler.setFormatter(human)
        root.addHandler(error_handler)

    if jsonl:
        json_handler = RotatingFileHandler(
            jsonl_path, maxBytes=RUN_MAX_BYTES, backupCount=RUN_BACKUP_COUNT,
            encoding="utf-8",
        )
        json_handler.setFormatter(json_fmt)
        root.addHandler(json_handler)

    return LogPaths(
        run=run_path,
        daily=daily_path if daily else None,
        error=error_path if error_file else None,
        jsonl=jsonl_path if jsonl else None,
    )
