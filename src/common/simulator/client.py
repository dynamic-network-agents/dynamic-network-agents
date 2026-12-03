"""仿真公开 API client：鉴权、轮询、path 下发、事件、启动仿真。

统一处理响应包络 {code,msg,data}、超时重试（X-Retry-Of）、频控退避（1005）、
提交类幂等（requestId）。只做 HTTP 层，返回 data 原文；解析交给 math_modeling。

结构：`_send`（发一次 HTTP）→ `_decode`（解析包络）→ `_request`（重试/退避/抛错），
查询类方法只负责拼查询参数。
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any

import requests
import logging

log = logging.getLogger("SimulatorClient")

#: 频控错误码：退避后重试（见官方接口文档「响应包络」）。
_RATE_LIMIT_CODE = 1005


class SimulatorError(Exception):
    """仿真器返回非 0 错误码。"""

    def __init__(self, code: int, msg: str, envelope: dict | None = None):
        self.code = code
        self.msg = msg
        self.envelope = envelope
        super().__init__(f"simulator error {code}: {msg}")


class SimulatorClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        agent_id: str = "",
        timeout: float = 6.0,
        max_retries: int = 3,
        backoff_base: float = 0.5,
    ):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.agent_id = agent_id
        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self._req_seq = 0
        # 最近一次成功响应包络里的仿真器时间戳（Unix 纪元微秒），供时间对齐/延迟测量
        self.last_ts_us = 0
        log.info("SimulatorClient base_url=%s", self.base_url)

    # ------------------------------------------------------------------ 基础
    def _headers(self, retry_of: str | None = None) -> dict[str, str]:
        h = {"X-Open-Token": self.token}
        if self.agent_id:
            h["X-Agent-Id"] = self.agent_id
        if retry_of:
            h["X-Retry-Of"] = retry_of
        return h

    def gen_request_id(self) -> str:
        """幂等 requestId：{agentId}-{YYYYMMddHHmmss}-{三位序号}。"""
        prefix = self.agent_id or "agent"
        ts = datetime.now().strftime("%Y%m%d%H%M%S")
        seq = self._req_seq
        self._req_seq += 1
        return f"{prefix}-{ts}-{seq:03d}"

    @staticmethod
    def _params(**kwargs: Any) -> dict:
        """拼查询参数：**值为 None 的不传**；其余按原样带上（可为空字典）。"""
        return {k: v for k, v in kwargs.items() if v is not None}

    def _send(
        self,
        method: str,
        url: str,
        *,
        json: dict | None = None,
        params: dict | None = None,
        retry_of: str | None = None,
    ) -> requests.Response:
        """发一次 HTTP 请求（不重试）。"""
        return requests.request(
            method,
            url,
            headers=self._headers(retry_of),
            params=params,
            json=json,
            timeout=self.timeout,
        )

    def _decode(self, resp: requests.Response) -> dict:
        """解析响应包络 {code,msg,data}；非 JSON 响应抛 `SimulatorError`。"""
        try:
            envelope = resp.json()
        except ValueError:
            raise SimulatorError(2000, f"非 JSON 响应: {resp.status_code}") from None

        # 包络自带仿真器时钟快照（time/tsUs，见接口文档「响应包络」），
        # 只返回 data 会丢掉它，这里留一份供时间对齐用。
        self.last_ts_us = int(envelope.get("tsUs") or 0)
        return envelope

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict | None = None,
        params: dict | None = None,
        retry_of: str | None = None,
    ) -> Any:
        """发请求 + 处理包络：超时重传、频控退避、错误码抛 `SimulatorError`。"""
        url = self.base_url + path
        for attempt in range(self.max_retries + 1):
            try:
                resp = self._send(
                    method, url, json=json, params=params, retry_of=retry_of,
                )
            except requests.Timeout:
                # 超时重传：带上 X-Retry-Of 关联原请求
                if attempt < self.max_retries:
                    retry_of = retry_of or self.gen_request_id()
                    time.sleep(self.backoff_base * (2 ** attempt))
                    continue
                raise
            except requests.RequestException as exc:
                raise SimulatorError(2000, f"连接失败: {exc}") from exc

            envelope = self._decode(resp)
            code = envelope.get("code")
            if code == 0:
                return envelope.get("data")
            if code == _RATE_LIMIT_CODE and attempt < self.max_retries:
                time.sleep(self.backoff_base * (2 ** attempt))
                continue
            raise SimulatorError(code, envelope.get("msg", ""), envelope)

        raise SimulatorError(_RATE_LIMIT_CODE, "频控重试次数耗尽")

    # ------------------------------------------------------------------ 查询
    def get_topology(self, type: str | None = None) -> dict:
        params = {"type": type} if type else None
        return self._request("GET", "/topology", params=params)

    def get_nodes(
        self,
        type: str | None = None,
        status: str | None = None,
        page: int | None = None,
        size: int | None = None,
    ) -> dict:
        return self._request("GET", "/nodes", params=self._params(
            type=type or None, status=status or None, page=page, size=size,
        ))

    def get_node(self, node_id: str) -> dict:
        return self._request("GET", f"/nodes/{node_id}")

    def get_links(
        self,
        node_id: str | None = None,
        status: str | None = None,
        page: int | None = None,
        size: int | None = None,
    ) -> dict:
        return self._request("GET", "/links", params=self._params(
            nodeId=node_id or None, status=status or None, page=page, size=size,
        ))

    def get_link(self, link_id: str) -> dict:
        return self._request("GET", f"/links/{link_id}")

    def get_services(
        self,
        status: str | None = None,
        node_id: str | None = None,
        page: int | None = None,
        size: int | None = None,
    ) -> dict:
        return self._request("GET", "/services", params=self._params(
            status=status or None, nodeId=node_id or None, page=page, size=size,
        ))

    def get_service(self, service_id: str) -> dict:
        return self._request("GET", f"/services/{service_id}")

    def get_service_path(self, service_id: str) -> dict:
        return self._request("GET", f"/services/{service_id}/path")

    def get_events(self, since_ts_us: int = 0, limit: int = 100) -> dict:
        return self._request("GET", "/events", params={"sinceTsUs": since_ts_us, "limit": limit})

    def get_time(self) -> dict:
        return self._request("GET", "/time")

    # ------------------------------------------------------------------ 提交
    def set_service_path(
        self,
        service_id: str,
        src_node_id: str,
        dst_node_id: str,
        segments: list[dict],
        request_id: str | None = None,
    ) -> dict:
        """segments: [{"type":"link","id":"L00201"}, ...]，必须连续贯通。"""
        body = {
            "requestId": request_id or self.gen_request_id(),
            "srcNodeId": src_node_id,
            "dstNodeId": dst_node_id,
            "segments": segments,
        }
        return self._request("POST", f"/services/{service_id}/path", json=body)

    def start_simulation(
        self,
        suite_id: str,
        scenario_id: str,
        script_id: str,
        request_id: str | None = None,
    ) -> dict:
        body = {
            "requestId": request_id or self.gen_request_id(),
            "suiteId": suite_id,
            "scenarioId": scenario_id,
            "scriptId": script_id,
        }
        return self._request("POST", "/simulation/start", json=body)
