"""日志系统单测（`common/observability/logging_setup.py`）。

覆盖：幂等配置、路径生成、级别过滤、文件实际落盘、JSONL 双写、按天文件命名与保留。
"""
import json
import logging
import re
from datetime import date

import pytest

from common.observability.logging_setup import (
    DailyFileHandler,
    JsonLineFormatter,
    default_run_id,
    setup_logging,
)


@pytest.fixture(autouse=True)
def _restore_root():
    """每个用例后恢复 root logger（避免污染其它测试）。"""
    root = logging.getLogger()
    saved_handlers = list(root.handlers)
    saved_level = root.level
    yield
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()
    for handler in saved_handlers:
        root.addHandler(handler)
    root.setLevel(saved_level)


def _read(path):
    return path.read_text(encoding="utf-8")


def test_setup_creates_run_daily_and_error_files(tmp_path):
    paths = setup_logging(log_dir=tmp_path, run_id="t1", console=False)
    assert paths.run == tmp_path / "run_t1.log"
    assert paths.daily is not None and paths.daily.name.startswith("app_")
    assert paths.error is not None and paths.error.name.startswith("error_")
    assert paths.jsonl is None
    for path in paths.all():
        assert path.exists()


def test_setup_is_idempotent(tmp_path):
    """重复调用不叠加 handler（否则日志会重复多行）。"""
    setup_logging(log_dir=tmp_path, run_id="t1", console=False)
    setup_logging(log_dir=tmp_path, run_id="t1", console=False)
    handlers = logging.getLogger().handlers
    # run + daily + error 各一个（无控制台、无 jsonl）
    assert len(handlers) == 3
    assert len({type(h) for h in handlers}) == 2      # RotatingFileHandler + DailyFileHandler


def test_records_are_written_to_file(tmp_path):
    paths = setup_logging(log_dir=tmp_path, run_id="t1", console=False)
    logging.getLogger("demo").info("hello %s", "world")
    for handler in logging.getLogger().handlers:
        handler.flush()

    text = _read(paths.run)
    assert "hello world" in text
    assert "INFO" in text
    assert "demo" in text
    # 人读格式：时间 | 级别 | logger | 正文
    assert re.search(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3} \| INFO", text)


def test_level_filtering(tmp_path):
    paths = setup_logging(log_dir=tmp_path, run_id="t1", console=False, level="WARNING")
    logging.getLogger("demo").info("不该出现")
    logging.getLogger("demo").warning("该出现")
    for handler in logging.getLogger().handlers:
        handler.flush()

    text = _read(paths.run)
    assert "不该出现" not in text
    assert "该出现" in text


def test_error_file_only_collects_errors(tmp_path):
    paths = setup_logging(log_dir=tmp_path, run_id="t1", console=False)
    logging.getLogger("demo").info("普通信息")
    logging.getLogger("demo").error("炸了")
    for handler in logging.getLogger().handlers:
        handler.flush()

    assert "普通信息" not in _read(paths.error)
    assert "炸了" in _read(paths.error)


def test_jsonl_double_write(tmp_path):
    paths = setup_logging(log_dir=tmp_path, run_id="t1", console=False, jsonl=True)
    logging.getLogger("demo").info("带字段", extra={"flow": ("UAV1", "UAV2"), "delta": 12.0})
    for handler in logging.getLogger().handlers:
        handler.flush()

    rows = [json.loads(line) for line in _read(paths.jsonl).splitlines() if line.strip()]
    assert rows
    last = rows[-1]
    assert last["level"] == "INFO"
    assert last["logger"] == "demo"
    assert last["message"] == "带字段"
    assert last["flow"] == ["UAV1", "UAV2"]        # tuple → JSON array
    assert last["delta"] == 12.0
    assert "ts" in last


def test_daily_file_name_carries_date(tmp_path):
    paths = setup_logging(log_dir=tmp_path, run_id="t1", console=False)
    assert paths.daily.name == f"app_{date.today():%Y%m%d}.log"
    assert paths.error.name == f"error_{date.today():%Y%m%d}.log"


def test_daily_handler_prunes_old_files(tmp_path):
    """只保留最近 N 天的按天文件（按文件名日期序，最旧的先删）。"""
    handler = DailyFileHandler(tmp_path, "app", backup_count=2)
    for day in ("20200101", "20200102", "20200103"):
        (tmp_path / f"app_{day}.log").write_text("x", encoding="utf-8")
    handler._prune()
    left = sorted(p.name for p in tmp_path.glob("app_*.log"))
    # 4 个文件（3 个造的 + 当天那个），保留最近 2 个
    assert left == ["app_20200103.log", f"app_{date.today():%Y%m%d}.log"]
    handler.close()


def test_default_run_id_format():
    rid = default_run_id()
    assert re.fullmatch(r"\d{8}_\d{6}", rid)
    tagged = default_run_id("sce01")
    assert tagged.endswith("_sce01")
    assert re.fullmatch(r"\d{8}_\d{6}_sce01", tagged)


def test_json_formatter_ignores_standard_attributes():
    fmt = JsonLineFormatter()
    record = logging.LogRecord("x", logging.INFO, "p", 1, "msg", (), None)
    payload = json.loads(fmt.format(record))
    assert payload["message"] == "msg"
    assert "args" not in payload and "pathname" not in payload
