"""V0.6.0-B：LLM 需求理解的最小调用门禁。

本模块只做四件事：
1. 把 OpenAI 兼容请求封装成可测试的 transport；
2. 在请求前做预算预留，在响应后按 usage 结算；
3. 记录可审计的调用元数据，但绝不记录 Authorization/API key；
4. 默认只允许 mock，真实付费调用必须显式授权。

它不替代 ``agent.requirement_from_text``，也不在 agent.py 里建立第二套需求校验。
LLM 输出仍必须交给 ``requirement_from_mapping``，再由确定性领域引擎计算。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import socket
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Protocol


class LLMError(RuntimeError):
    """LLM 门禁基类。"""

    code = "LLM-000"


class LLMConfigError(LLMError):
    code = "LLM-001"


class LLMPaidCallNotAuthorized(LLMError):
    code = "LLM-002"


class LLMBudgetError(LLMError):
    code = "LLM-003"


class LLMProtocolError(LLMError):
    code = "LLM-004"


class LLMTimeoutError(LLMError):
    code = "LLM-005"


class LLMHTTPError(LLMError):
    code = "LLM-006"

    def __init__(self, status: int, detail: str):
        self.status = int(status)
        self.detail = redact(detail)
        super().__init__(f"LLM HTTP {self.status}：{self.detail[:500]}")


class LLMConnectionError(LLMError):
    code = "LLM-007"


def redact(text: str) -> str:
    """删除错误文本中的密钥/授权头；日志和异常都走这里。"""
    text = str(text)
    text = re.sub(
        r"(?i)(authorization\s*:\s*bearer\s+)[^\s\"']+",
        r"\1[REDACTED]",
        text,
    )
    text = re.sub(
        r"(?i)((?:api[_-]?key|dashscope_api_key|llm_api_key)\s*[:=]\s*[\"']?)[^\s\"',}]+",
        r"\1[REDACTED]",
        text,
    )
    text = re.sub(r"\bsk-[A-Za-z0-9][A-Za-z0-9_-]{12,}\b", "[REDACTED_KEY]", text)
    return text


def estimate_tokens(obj: Any) -> int:
    """保守估算；真实 token 以 API usage 为准。"""
    if isinstance(obj, str):
        raw = obj.encode("utf-8")
    else:
        raw = json.dumps(obj, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return max(1, len(raw) + 256)


# 这些字段必须由 LLMConfig / _request_body 唯一控制，不能由 extra_body 覆盖。
_CONTROLLED_BODY_KEYS = frozenset({
    "model",
    "max_tokens",
    "max_completion_tokens",
    "messages",
    "stream",
    "temperature",
    "response_format",
    "n",
    "stop",
    "tools",
    "tool_choice",
})


def _finite_number(value: Any, name: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise LLMConfigError(f"{name} 必须是有限数值，不接受布尔或字符串")
    number = float(value)
    if not math.isfinite(number):
        raise LLMConfigError(f"{name} 必须是有限数值，拒绝 NaN/Infinity")
    return number


def _strict_int(value: Any, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise LLMConfigError(f"{name} 必须是整数，不接受布尔或小数")
    return int(value)


def _strict_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise LLMConfigError(f"{name} 必须是布尔值 true/false，不接受字符串或数字")
    return value


@dataclass(frozen=True)
class LLMPrice:
    input_per_million_cny: float = 0.0
    output_per_million_cny: float = 0.0

    @classmethod
    def from_mapping(cls, raw: Any) -> "LLMPrice":
        if raw is None:
            raw = {}
        if not isinstance(raw, dict):
            raise LLMConfigError("price 必须是映射")
        price = cls(
            input_per_million_cny=_finite_number(raw.get("input_per_million_cny", 0), "price.input_per_million_cny"),
            output_per_million_cny=_finite_number(raw.get("output_per_million_cny", 0), "price.output_per_million_cny"),
        )
        price.validate()
        return price

    def validate(self) -> None:
        for name, value in (
            ("price.input_per_million_cny", self.input_per_million_cny),
            ("price.output_per_million_cny", self.output_per_million_cny),
        ):
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                raise LLMConfigError(f"{name} 必须是有限数值")
            if not math.isfinite(float(value)):
                raise LLMConfigError(f"{name} 拒绝 NaN/Infinity")
            if float(value) < 0:
                raise LLMConfigError(f"{name} 不能为负数")

    def cost(self, prompt_tokens: int, completion_tokens: int) -> float:
        return round(
            max(0, prompt_tokens) / 1e6 * self.input_per_million_cny
            + max(0, completion_tokens) / 1e6 * self.output_per_million_cny,
            9,
        )

    def to_dict(self) -> dict[str, float]:
        return {
            "input_per_million_cny": self.input_per_million_cny,
            "output_per_million_cny": self.output_per_million_cny,
        }


@dataclass
class TokenUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    source: str = "api"  # api | estimated

    def to_dict(self) -> dict[str, Any]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens or self.prompt_tokens + self.completion_tokens,
            "source": self.source,
        }


@dataclass(frozen=True)
class LLMConfig:
    provider: str = "mock"  # mock | openai | bailian
    model: str = "mock-requirement-v1"
    base_url: str = "https://api.openai.com/v1"
    api_key_env: str = "LLM_API_KEY"
    timeout_s: float = 60.0
    max_output_tokens: int = 1024
    temperature: float = 0.0
    budget_yuan: float = 0.0
    price: LLMPrice = field(default_factory=LLMPrice)
    allow_paid: bool = False
    max_retries: int = 0
    response_format_json: bool = True
    extra_body: dict[str, Any] = field(default_factory=dict)
    budget_ledger: str | None = None
    # 真实 provider 只允许经过人工确认的默认 HTTPS 接口与模型前缀。
    # 变更这里必须走代码审查，配置文件的 base_url/model 不能自行扩展。
    CONFIRMED_BASE_URLS = {
        "openai": ("https://api.openai.com/v1",),
        "bailian": (
            "https://dashscope.aliyuncs.com/compatible-mode/v1",
            # E01 已实际使用的华北2（北京）工作空间 OpenAI 兼容端点。
            # 只放行这个精确地址，不接受任意 {WorkspaceId} 或相似域名。
            "https://ws-evqs2fjrz8l58ffw.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
        ),
    }
    CONFIRMED_MODEL_PREFIXES = {
        "openai": ("gpt-", "o1", "o3", "o4"),
        "bailian": ("qwen", "qwq"),
    }
    # 精确模型白名单：前缀白名单之外，只放行已经人工确认的完整模型名。
    CONFIRMED_MODELS = {
        "bailian": ("deepseek-v4.1-flash",),
    }

    @classmethod
    def from_mapping(cls, raw: Any) -> "LLMConfig":
        if raw is None:
            raw = {}
        if not isinstance(raw, dict):
            raise LLMConfigError("LLM 配置顶层必须是映射")

        provider_raw = raw.get("provider", "mock")
        if not isinstance(provider_raw, str):
            raise LLMConfigError("provider 必须是字符串")
        provider = provider_raw.strip().lower()
        if provider not in {"mock", "openai", "bailian"}:
            raise LLMConfigError("provider 只支持 mock/openai/bailian")

        model_raw = raw.get("model", "mock-requirement-v1")
        if not isinstance(model_raw, str) or not model_raw.strip():
            raise LLMConfigError("model 必须是非空字符串")
        model = model_raw.strip()

        base_url_raw = raw.get("base_url", "https://api.openai.com/v1")
        if not isinstance(base_url_raw, str):
            raise LLMConfigError("base_url 必须是字符串")
        api_key_env_raw = raw.get("api_key_env", "LLM_API_KEY")
        if not isinstance(api_key_env_raw, str) or not api_key_env_raw.strip():
            raise LLMConfigError("api_key_env 必须是非空字符串")

        extra_raw = raw.get("extra_body")
        if extra_raw is None:
            extra_raw = {}
        if not isinstance(extra_raw, dict):
            raise LLMConfigError("extra_body 必须是映射")
        extra_body: dict[str, Any] = {}
        for key, value in extra_raw.items():
            if not isinstance(key, str) or not key.strip():
                raise LLMConfigError("extra_body 的键必须是非空字符串")
            if key.strip().lower() in _CONTROLLED_BODY_KEYS:
                raise LLMConfigError(
                    f"extra_body 不允许覆盖受控字段 {key!r}；"
                    "model/max_tokens/messages/stream/temperature/response_format 只能由门禁设置"
                )
            extra_body[key] = value
        try:
            json.dumps(extra_body, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise LLMConfigError(f"extra_body 必须可 JSON 序列化：{exc}") from exc

        ledger_raw = raw.get("budget_ledger")
        if ledger_raw is None:
            budget_ledger = None
        elif not isinstance(ledger_raw, str) or not ledger_raw.strip():
            raise LLMConfigError("budget_ledger 必须是非空路径字符串")
        else:
            budget_ledger = ledger_raw.strip()

        config = cls(
            provider=provider,
            model=model,
            base_url=base_url_raw.rstrip("/"),
            api_key_env=api_key_env_raw.strip(),
            timeout_s=_finite_number(raw.get("timeout_s", 60.0), "timeout_s"),
            max_output_tokens=_strict_int(raw.get("max_output_tokens", 1024), "max_output_tokens"),
            temperature=_finite_number(raw.get("temperature", 0.0), "temperature"),
            budget_yuan=_finite_number(raw.get("budget_yuan", 0.0), "budget_yuan"),
            price=LLMPrice.from_mapping(raw.get("price")),
            allow_paid=_strict_bool(raw.get("allow_paid", False), "allow_paid"),
            max_retries=_strict_int(raw.get("max_retries", 0), "max_retries"),
            response_format_json=_strict_bool(raw.get("response_format_json", True), "response_format_json"),
            extra_body=extra_body,
            budget_ledger=budget_ledger,
        )
        config.validate()
        return config

    def validate(self) -> None:
        if not isinstance(self.provider, str) or self.provider not in {"mock", "openai", "bailian"}:
            raise LLMConfigError("provider 只支持 mock/openai/bailian")
        if not isinstance(self.model, str) or not self.model:
            raise LLMConfigError("model 不能为空")
        if self.provider != "mock" and not self.base_url.startswith(("http://", "https://")):
            raise LLMConfigError("base_url 必须是 http(s) URL")
        if self.provider != "mock":
            expected_urls = self.CONFIRMED_BASE_URLS.get(self.provider, ())
            if not expected_urls or self.base_url.rstrip("/") not in expected_urls:
                raise LLMConfigError(
                    f"{self.provider} 只允许已确认的 HTTPS 接口 {expected_urls!r}；"
                    "不得用配置或 extra_body 改接到未确认端点"
                )
            prefixes = self.CONFIRMED_MODEL_PREFIXES.get(self.provider, ())
            exact_models = self.CONFIRMED_MODELS.get(self.provider, ())
            if self.model not in exact_models and not any(
                self.model.startswith(prefix) for prefix in prefixes
            ):
                raise LLMConfigError(
                    f"{self.provider} 只允许已确认的模型前缀 {prefixes} 或精确模型 "
                    f"{exact_models}；当前 {self.model!r} 未确认"
                )
        if not self.api_key_env:
            raise LLMConfigError("api_key_env 不能为空")
        if not math.isfinite(float(self.timeout_s)) or not (0 < self.timeout_s <= 600):
            raise LLMConfigError("timeout_s 必须在 (0, 600] 秒且为有限数")
        if not (1 <= self.max_output_tokens <= 128000):
            raise LLMConfigError("max_output_tokens 必须在 1–128000")
        if not math.isfinite(float(self.temperature)) or not (0 <= self.temperature <= 2):
            raise LLMConfigError("temperature 必须在 0–2 且为有限数")
        if not math.isfinite(float(self.budget_yuan)) or self.budget_yuan < 0:
            raise LLMConfigError("budget_yuan 必须是有限非负数")
        if self.budget_ledger is not None and (
            not isinstance(self.budget_ledger, str) or not self.budget_ledger.strip()
        ):
            raise LLMConfigError("budget_ledger 必须是非空路径字符串")
        if self.provider != "mock":
            if self.budget_yuan <= 0:
                raise LLMConfigError("真实 provider 必须设置正数 budget_yuan")
            if (
                self.price.input_per_million_cny <= 0
                or self.price.output_per_million_cny <= 0
            ):
                raise LLMConfigError(
                    "真实 provider 的输入/输出单价都必须为正数；任一分项零单价配置拒绝"
                )
        if self.max_retries < 0 or self.max_retries > 2:
            raise LLMConfigError("max_retries 只允许 0–2")
        if self.max_retries != 0:
            raise LLMConfigError("V0.6.0-B 不自动重试；max_retries 必须为 0，避免重复计费")
        if not isinstance(self.extra_body, dict):
            raise LLMConfigError("extra_body 必须是映射")
        for key in self.extra_body:
            if str(key).strip().lower() in _CONTROLLED_BODY_KEYS:
                raise LLMConfigError(f"extra_body 不允许覆盖受控字段 {key!r}")
        self.price.validate()

    def api_key_present(self) -> bool:
        """只检查是否存在，不把值返回给调用方或日志。"""
        return bool(os.environ.get(self.api_key_env))

    def public_dict(self) -> dict[str, Any]:
        """可写入证据的配置；不含任何密钥值。"""
        return {
            "provider": self.provider,
            "model": self.model,
            "base_url": self.base_url,
            "api_key_env": self.api_key_env,
            "api_key_present": self.api_key_present(),
            "timeout_s": self.timeout_s,
            "max_output_tokens": self.max_output_tokens,
            "temperature": self.temperature,
            "budget_yuan": self.budget_yuan,
            "price": self.price.to_dict(),
            "allow_paid": self.allow_paid,
            "max_retries": self.max_retries,
            "response_format_json": self.response_format_json,
            "extra_body_keys": sorted(self.extra_body.keys()),
            "budget_ledger": self.budget_ledger,
        }

    def request_fingerprint(self) -> str:
        """冻结实际请求配置的指纹；不含密钥值，也不随密钥是否存在变化。"""
        snapshot = self.public_dict()
        snapshot.pop("api_key_present", None)
        raw = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass
class LLMResult:
    data: dict[str, Any]
    raw_text: str
    usage: TokenUsage
    cost_yuan: float
    elapsed_ms: float
    call_id: str
    status: str = "ok"
    finish_reason: str | None = None
    reasoning_tokens: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "data": self.data,
            "usage": self.usage.to_dict(),
            "cost_yuan": self.cost_yuan,
            "elapsed_ms": self.elapsed_ms,
            "call_id": self.call_id,
            "status": self.status,
            "finish_reason": self.finish_reason,
            "reasoning_tokens": self.reasoning_tokens,
            "raw_sha256": hashlib.sha256(
                self.raw_text.encode("utf-8", errors="replace")
            ).hexdigest(),
        }


class BudgetLedger:
    """单目录持久化预算账本；金额单位人民币元。

    强制性单实例：账本旁使用 O_CREAT|O_EXCL 锁文件，整个账本生命周期只允许
    一个进程/实例进入；并发第二个实例直接失败，不允许“读旧余额再各自预留”。
    这借鉴 Benchmark ``BudgetLedger`` 的独占锁与预留/结算语义，但账本格式独立。
    """

    def __init__(self, path: Path, limit_yuan: float):
        self.path = Path(path)
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self.limit = round(_finite_number(limit_yuan, "budget limit"), 6)
        if self.limit < 0:
            raise LLMBudgetError("预算上限不能为负数")
        self._lock_acquired = False
        self._acquire_lock()
        try:
            self.data = self._load()
            if float(self.data.get("limit_yuan", self.limit)) != self.limit:
                raise LLMBudgetError(
                    f"账本上限 {self.data.get('limit_yuan')} 与本次 {self.limit} 不一致；不允许中途改预算"
                )
            if not self.path.is_file():
                self._save()
        except Exception:
            self.close()
            raise

    def _read_lock(self) -> dict[str, Any]:
        try:
            data = json.loads(self.lock_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    @staticmethod
    def _pid_alive(pid: int) -> bool:
        if pid <= 0:
            return False
        if os.name == "nt":
            try:
                import ctypes

                kernel32 = ctypes.windll.kernel32
                handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
                if not handle:
                    return False
                try:
                    return True
                finally:
                    kernel32.CloseHandle(handle)
            except Exception:
                return False
        try:
            os.kill(int(pid), 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False

    def _acquire_lock(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(4):
            try:
                fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                info = self._read_lock()
                try:
                    pid = int(info.get("pid") or 0)
                except (TypeError, ValueError):
                    pid = 0
                if pid == os.getpid():
                    raise LLMBudgetError("同一进程重复打开同一账本；拒绝并发执行")
                if pid and self._pid_alive(pid):
                    raise LLMBudgetError(f"另一个进程正在使用预算账本（pid={pid}）；拒绝并发执行")
                try:
                    age = time.time() - self.lock_path.stat().st_mtime
                except FileNotFoundError:
                    continue
                if not pid and age < 2.0:
                    time.sleep(0.2)
                    continue
                try:
                    self.lock_path.unlink()
                except FileNotFoundError:
                    pass
                continue
            else:
                payload = {
                    "pid": os.getpid(),
                    "created_at": datetime.now().isoformat(timespec="seconds"),
                    "path": str(self.path),
                }
                try:
                    os.write(fd, json.dumps(payload, ensure_ascii=False).encode("utf-8"))
                except Exception:
                    try:
                        os.close(fd)
                    finally:
                        self.lock_path.unlink(missing_ok=True)
                    raise
                else:
                    os.close(fd)
                self._lock_acquired = True
                return
        raise LLMBudgetError("无法取得预算账本独占锁；拒绝并发执行")

    def close(self) -> None:
        if not self._lock_acquired:
            return
        try:
            info = self._read_lock()
            if int(info.get("pid") or 0) in (0, os.getpid()):
                self.lock_path.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass
        finally:
            self._lock_acquired = False

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    def _load(self) -> dict[str, Any]:
        if self.path.is_file():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise LLMBudgetError(f"预算账本损坏：{exc}") from exc
            if not isinstance(data, dict):
                raise LLMBudgetError("预算账本必须是 JSON 对象")
            return data
        return {
            "limit_yuan": self.limit,
            "spent_yuan": 0.0,
            "reserved_yuan": 0.0,
            "reservations": {},
            "entries": [],
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def available(self) -> float:
        return round(
            self.limit
            - float(self.data.get("spent_yuan", 0))
            - float(self.data.get("reserved_yuan", 0)),
            9,
        )

    def reserve(self, amount: float, meta: dict[str, Any]) -> str:
        amount = round(_finite_number(amount, "reserve amount"), 9)
        if amount <= 0:
            raise LLMBudgetError("预留金额必须为正")
        if amount > self.available() + 1e-9:
            raise LLMBudgetError(
                f"预算不足：需要预留 {amount:.6f} 元，剩余 {self.available():.6f} 元；未发送请求"
            )
        rid = uuid.uuid4().hex
        self.data.setdefault("reservations", {})[rid] = {
            "amount_yuan": amount,
            "ts": datetime.now().isoformat(timespec="seconds"),
            "meta": dict(meta),
        }
        self.data["reserved_yuan"] = round(
            float(self.data.get("reserved_yuan", 0)) + amount, 9
        )
        self.data.setdefault("entries", []).append({
            "ts": datetime.now().isoformat(timespec="seconds"),
            "kind": "reserve",
            "id": rid,
            "amount_yuan": amount,
            "meta": dict(meta),
        })
        self._save()
        return rid

    def commit(self, rid: str, actual_yuan: float, note: str = "") -> dict[str, Any]:
        actual = round(_finite_number(actual_yuan, "actual cost"), 9)
        if actual < 0:
            raise LLMBudgetError("实际费用不能为负数")
        reservation = (self.data.get("reservations") or {}).pop(rid, None)
        if not reservation:
            raise LLMBudgetError(f"预留不存在或已结算：{rid}")
        reserved = float(reservation["amount_yuan"])
        self.data["reserved_yuan"] = round(
            max(0.0, float(self.data.get("reserved_yuan", 0)) - reserved), 9
        )
        self.data["spent_yuan"] = round(
            float(self.data.get("spent_yuan", 0)) + actual, 9
        )
        over = actual > reserved + 1e-9
        self.data.setdefault("entries", []).append({
            "ts": datetime.now().isoformat(timespec="seconds"),
            "kind": "commit",
            "id": rid,
            "reserved_yuan": reserved,
            "actual_yuan": actual,
            "note": note,
            "over_reservation": over,
        })
        self._save()
        return {"reserved": reserved, "actual": actual, "over": over}

    def charge_failure(self, rid: str, note: str) -> dict[str, Any]:
        reservation = (self.data.get("reservations") or {}).get(rid)
        amount = float(reservation["amount_yuan"]) if reservation else 0.0
        return self.commit(rid, amount, note=note)

    def snapshot(self) -> dict[str, Any]:
        return {
            "limit_yuan": self.limit,
            "spent_yuan": round(float(self.data.get("spent_yuan", 0)), 9),
            "reserved_yuan": round(float(self.data.get("reserved_yuan", 0)), 9),
            "available_yuan": self.available(),
            "entries": len(self.data.get("entries", [])),
        }


class CallLogger:
    def __init__(self, path: Path):
        self.path = Path(path)

    def write(self, record: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        clean = json.loads(json.dumps(record, ensure_ascii=False, default=str))
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(clean, ensure_ascii=False, sort_keys=True) + "\n")
            handle.flush()


class Transport(Protocol):
    def post(
        self,
        url: str,
        headers: dict[str, str],
        body: bytes,
        timeout: float,
        *,
        case_id: str | None = None,
    ) -> tuple[int, bytes]:
        ...


class UrllibTransport:
    """真实 HTTP transport，只能由 ``LLMGate`` 持有。

    V0.7.0 起不再允许“空手套”式直接 POST：构造时必须传入真实 ``LLMGate``，
    每次 ``post`` 也会回查门禁（授权、预算、账本、受控调用窗口）。这样即使有人
    绕过 CLI 自己 import 这个类，也会在发出请求前被拒绝，而不是先花钱再说。
    """

    def __init__(self, gate: "LLMGate"):
        if not isinstance(gate, LLMGate):
            raise LLMPaidCallNotAuthorized(
                "UrllibTransport 必须绑定 LLMGate 实例；裸 transport 直连 HTTP 已被停用"
            )
        self._gate = gate

    def post(
        self,
        url: str,
        headers: dict[str, str],
        body: bytes,
        timeout: float,
        *,
        case_id: str | None = None,
    ) -> tuple[int, bytes]:
        # 发请求前再查一次：授权/预算/账本/是否处于 gate 的受控调用窗口。
        self._gate.assert_transport_allowed()
        request = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return int(response.status), response.read()
        except urllib.error.HTTPError as exc:
            return int(exc.code), exc.read()
        except (TimeoutError, socket.timeout) as exc:
            raise LLMTimeoutError(f"LLM 请求超时（>{timeout:g}s）") from exc
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, (TimeoutError, socket.timeout)):
                raise LLMTimeoutError(f"LLM 请求超时（>{timeout:g}s）") from exc
            raise LLMConnectionError(f"LLM 连接失败：{redact(str(exc))}") from exc


class ScriptedTransport:
    """Mock transport：按 case_id 返回冻结的 OpenAI 兼容响应。

    值可以是完整 response（含 choices/usage），也可以是需求 JSON；
    后者会被包装成 ``choices[0].message.content``。
    """

    def __init__(self, responses: dict[str, Any], *, usage: dict[str, int] | None = None):
        self.responses = dict(responses)
        self.usage = usage or {"prompt_tokens": 32, "completion_tokens": 64}
        self.calls: list[dict[str, Any]] = []

    def post(
        self,
        url: str,
        headers: dict[str, str],
        body: bytes,
        timeout: float,
        *,
        case_id: str | None = None,
    ) -> tuple[int, bytes]:
        self.calls.append({
            "case_id": case_id,
            "url": url,
            "body_sha256": hashlib.sha256(body).hexdigest(),
            "body_chars": len(body),
            "authorization_present": "Authorization" in headers,
        })
        key = case_id or "default"
        if key not in self.responses:
            key = "default"
        if key not in self.responses:
            raise LLMProtocolError(f"mock 没有为 {case_id!r} 配置响应")
        value = self.responses[key]
        if callable(value):
            value = value()
        if isinstance(value, dict) and "choices" in value:
            payload = value
        else:
            payload = {
                "choices": [{"message": {"role": "assistant", "content": json.dumps(value, ensure_ascii=False)}}],
                "usage": dict(self.usage),
            }
        return 200, json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _extract_json(content: str) -> dict[str, Any]:
    text = content.strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        # 只容忍完整代码围栏，不做“从任意文本里抠 JSON”的宽松修复。
        fence = re.fullmatch(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
        if not fence:
            raise LLMProtocolError(f"LLM 返回的不是 JSON：{redact(text)[:300]}")
        try:
            data = json.loads(fence.group(1))
        except json.JSONDecodeError as exc:
            raise LLMProtocolError(f"LLM 返回的 JSON 无法解析：{redact(text)[:300]}") from exc
    if not isinstance(data, dict):
        raise LLMProtocolError("LLM 顶层输出必须是 JSON 对象")
    if "error" in data and not isinstance(data["error"], str):
        raise LLMProtocolError("LLM error 字段必须是字符串")
    return data


class LLMGate:
    """模型调用门禁。

    默认 provider=mock；真实 provider 必须同时满足：
    - allow_paid=True
    - 预算 > 0
    - 对应环境变量存在（值不打印）
    """

    def __init__(
        self,
        config: LLMConfig,
        out_dir: str | Path,
        *,
        transport: Transport | None = None,
    ):
        config.validate()
        self.config = config
        self.out_dir = Path(out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        # 受控调用窗口：只有 complete() 在真正发请求的那一瞬间会置 True。
        self._transport_guard_active = False
        # 每次启动都落一份不含密钥的请求配置快照；参数变化直接留档。
        (self.out_dir / "llm_request_config.json").write_text(
            json.dumps(
                {
                    "request_config_sha256": config.request_fingerprint(),
                    "config": config.public_dict(),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        self.transport = transport or (
            ScriptedTransport({}) if config.provider == "mock" else UrllibTransport(self)
        )
        self.logger = CallLogger(self.out_dir / "calls.jsonl")
        ledger_path = Path(config.budget_ledger) if config.budget_ledger else self.out_dir / "budget_ledger.json"
        self.ledger = (
            BudgetLedger(ledger_path, config.budget_yuan)
            if config.budget_yuan > 0
            else None
        )

    def preflight(self) -> dict[str, Any]:
        checks: list[dict[str, Any]] = []

        def add(check_id: str, ok: bool, detail: str) -> None:
            checks.append({"id": check_id, "ok": bool(ok), "detail": detail})

        add("config.provider", self.config.provider in {"mock", "openai", "bailian"}, self.config.provider)
        add("config.model", bool(self.config.model), self.config.model)
        add("config.timeout", 0 < self.config.timeout_s <= 600, f"{self.config.timeout_s:g}s")
        add("config.max_output", 1 <= self.config.max_output_tokens <= 128000, str(self.config.max_output_tokens))
        if self.config.provider == "mock":
            add("config.mock_transport", isinstance(self.transport, ScriptedTransport), type(self.transport).__name__)
            add("config.paid", True, "mock 不发起付费请求")
        else:
            add("config.allow_paid", self.config.allow_paid, str(self.config.allow_paid))
            add(
                "config.budget_ledger",
                bool(self.config.budget_ledger),
                self.config.budget_ledger or "未配置稳定账本（真实调用将拒绝）",
            )
            add("config.budget", self.config.budget_yuan > 0, f"{self.config.budget_yuan:.6f} 元")
            add("config.api_key_present", self.config.api_key_present(), self.config.api_key_env)
            if self.ledger is not None:
                add("budget.available", self.ledger.available() >= 0, f"{self.ledger.available():.6f} 元")
        return {"ok": all(item["ok"] for item in checks), "checks": checks, "config": self.config.public_dict()}

    def assert_transport_allowed(self) -> None:
        """transport 发请求前的最后一道闸门。

        直接 import ``UrllibTransport`` 或绕过 CLI 调它，都会在这里被拒；
        真正的调用只允许发生在 ``complete()`` 打开的受控窗口内。
        """
        if not isinstance(self, LLMGate):
            raise LLMPaidCallNotAuthorized("transport 必须绑定真实 LLMGate")
        if self.config.provider == "mock":
            raise LLMPaidCallNotAuthorized("mock provider 不得走真实 HTTP transport")
        if not self.config.allow_paid:
            raise LLMPaidCallNotAuthorized("真实模型调用未授权：必须显式 allow_paid=True")
        if self.config.budget_yuan <= 0:
            raise LLMBudgetError("真实模型调用必须设置正数 budget_yuan")
        if not self.config.budget_ledger:
            raise LLMConfigError("真实模型调用必须设置稳定的 budget_ledger")
        if not self._transport_guard_active:
            raise LLMPaidCallNotAuthorized(
                "已拒绝未受控的 HTTP 调用：必须经 LLMGate.complete() 完成预算预留后再发请求"
            )

    def _validate_runtime(self) -> None:
        if self.config.provider != "mock":
            if not self.config.allow_paid:
                raise LLMPaidCallNotAuthorized("真实模型调用未授权：必须显式 allow_paid=True")
            if self.config.budget_yuan <= 0:
                raise LLMBudgetError("真实模型调用必须设置正数 budget_yuan")
            if not self.config.budget_ledger:
                raise LLMConfigError(
                    "真实模型调用必须设置稳定的 budget_ledger；不得因更换输出目录重置授权预算"
                )
            if not self.config.api_key_present():
                raise LLMConfigError(
                    f"真实模型调用缺少环境变量 {self.config.api_key_env}（不读取/不输出其值）"
                )

    def _request_body(self, text: str, system_prompt: str) -> bytes:
        payload: dict[str, Any] = {
            "model": self.config.model,
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_output_tokens,
            "stream": False,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": text},
            ],
        }
        if self.config.response_format_json:
            payload["response_format"] = {"type": "json_object"}
        for key, value in self.config.extra_body.items():
            if str(key).strip().lower() in _CONTROLLED_BODY_KEYS:
                raise LLMConfigError(f"extra_body 不允许覆盖受控字段 {key!r}")
            payload[key] = value
        return json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def close(self) -> None:
        if self.ledger is not None:
            self.ledger.close()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    def complete(
        self,
        text: str,
        system_prompt: str,
        *,
        case_id: str | None = None,
    ) -> LLMResult:
        if not isinstance(text, str) or not text.strip():
            raise LLMProtocolError("LLM 输入需求不能为空")
        if not isinstance(system_prompt, str) or not system_prompt.strip():
            raise LLMProtocolError("LLM system prompt 不能为空")
        self._validate_runtime()

        body = self._request_body(text, system_prompt)
        call_id = uuid.uuid4().hex
        started = time.perf_counter()
        reservation_id: str | None = None
        reserved_yuan = 0.0
        if self.ledger is not None:
            input_upper = len(body) + 512
            input_cost = input_upper / 1e6 * self.config.price.input_per_million_cny
            output_cost = self.config.max_output_tokens / 1e6 * self.config.price.output_per_million_cny
            reserved_yuan = round(input_cost + output_cost + 0.0002, 9)
            reservation_id = self.ledger.reserve(reserved_yuan, {
                "call_id": call_id,
                "case_id": case_id,
                "model": self.config.model,
                "max_output_tokens": self.config.max_output_tokens,
            })

        headers = {
            "Content-Type": "application/json",
            # Mock 不接触真实密钥；真实 provider 才读取环境变量，且只放在请求头中。
            "Authorization": (
                "Bearer mock"
                if self.config.provider == "mock"
                else f"Bearer {os.environ.get(self.config.api_key_env, '')}"
            ),
        }
        status_code = 0
        raw_body = b""
        try:
            # 只有这一次 post 在受控窗口内；异常路径也在 finally 里关窗。
            self._transport_guard_active = True
            try:
                status_code, raw_body = self.transport.post(
                    f"{self.config.base_url}/chat/completions",
                    headers,
                    body,
                    self.config.timeout_s,
                    case_id=case_id,
                )
            finally:
                self._transport_guard_active = False
            if not (200 <= status_code < 300):
                detail = raw_body.decode("utf-8", errors="replace")
                raise LLMHTTPError(status_code, detail)
            try:
                payload = json.loads(raw_body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise LLMProtocolError(f"LLM 响应不是 JSON：{redact(raw_body[:300].decode('utf-8', errors='replace'))}") from exc
            choices = payload.get("choices")
            if not isinstance(choices, list) or not choices:
                raise LLMProtocolError("LLM 响应缺少 choices")
            choice = choices[0] if isinstance(choices[0], dict) else {}
            message = choice.get("message") if isinstance(choice, dict) else None
            content = message.get("content") if isinstance(message, dict) else None
            finish_reason_raw = choice.get("finish_reason") if isinstance(choice, dict) else None
            finish_reason = (
                str(finish_reason_raw).strip()
                if finish_reason_raw is not None and str(finish_reason_raw).strip()
                else None
            )
            if isinstance(content, list):
                content = "".join(
                    item.get("text", "") if isinstance(item, dict) else str(item)
                    for item in content
                )
            if not isinstance(content, str) or not content.strip():
                raise LLMProtocolError("LLM 响应 content 为空")
            data = _extract_json(content)

            usage_raw = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
            prompt_tokens = int(usage_raw.get("prompt_tokens") or 0)
            completion_tokens = int(usage_raw.get("completion_tokens") or 0)
            if prompt_tokens > 0 or completion_tokens > 0:
                usage = TokenUsage(
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=int(usage_raw.get("total_tokens") or prompt_tokens + completion_tokens),
                    source="api",
                )
            else:
                usage = TokenUsage(
                    prompt_tokens=estimate_tokens({"system": system_prompt, "user": text}),
                    completion_tokens=estimate_tokens(content),
                    total_tokens=0,
                    source="estimated",
                )
                usage.total_tokens = usage.prompt_tokens + usage.completion_tokens

            details_raw = usage_raw.get("completion_tokens_details")
            reasoning_tokens: int | None = None
            if isinstance(details_raw, dict) and details_raw.get("reasoning_tokens") is not None:
                try:
                    reasoning_tokens = int(details_raw["reasoning_tokens"])
                except (TypeError, ValueError):
                    reasoning_tokens = None

            actual_cost = self.config.price.cost(usage.prompt_tokens, usage.completion_tokens)
            if reservation_id is not None:
                charge = actual_cost if usage.source == "api" else reserved_yuan
                committed = self.ledger.commit(
                    reservation_id,
                    charge,
                    note=f"case={case_id or '-'} usage={usage.source}",
                )
                reservation_id = None
                actual_cost = committed["actual"]
                if self.ledger.data.get("spent_yuan", 0) > self.ledger.limit + 1e-9:
                    raise LLMBudgetError(
                        f"实际费用 {self.ledger.data['spent_yuan']:.6f} 超过预算 "
                        f"{self.ledger.limit:.6f} 元；已记录并停止"
                    )

            elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
            result = LLMResult(
                data=data,
                raw_text=content,
                usage=usage,
                cost_yuan=actual_cost,
                elapsed_ms=elapsed_ms,
                call_id=call_id,
                status="ok" if usage.source == "api" else "ok_estimated_usage",
                finish_reason=finish_reason,
                reasoning_tokens=reasoning_tokens,
            )
            self.logger.write({
                "ts": datetime.now().isoformat(timespec="seconds"),
                "call_id": call_id,
                "case_id": case_id,
                "status": result.status,
                "provider": self.config.provider,
                "model": self.config.model,
                "http_status": status_code,
                "finish_reason": finish_reason,
                "reasoning_tokens": reasoning_tokens,
                "elapsed_ms": elapsed_ms,
                "request_config_sha256": self.config.request_fingerprint(),
                "request_sha256": hashlib.sha256(body).hexdigest(),
                "response_sha256": hashlib.sha256(raw_body).hexdigest(),
                "prompt_chars": len(system_prompt) + len(text),
                "usage": usage.to_dict(),
                "cost_yuan": actual_cost,
                "budget": None if self.ledger is None else self.ledger.snapshot(),
                "data_keys": sorted(data.keys()),
                "error": redact(str(data["error"])) if "error" in data else None,
            })
            return result
        except Exception as exc:
            if reservation_id is not None and self.ledger is not None:
                try:
                    self.ledger.charge_failure(reservation_id, note=f"failed: {type(exc).__name__}")
                except LLMBudgetError:
                    pass
            elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
            self.logger.write({
                "ts": datetime.now().isoformat(timespec="seconds"),
                "call_id": call_id,
                "case_id": case_id,
                "status": "error",
                "provider": self.config.provider,
                "model": self.config.model,
                "http_status": status_code,
                "finish_reason": None,
                "reasoning_tokens": None,
                "elapsed_ms": elapsed_ms,
                "request_config_sha256": self.config.request_fingerprint(),
                "request_sha256": hashlib.sha256(body).hexdigest(),
                "response_sha256": hashlib.sha256(raw_body).hexdigest() if raw_body else None,
                "prompt_chars": len(system_prompt) + len(text),
                "error_code": getattr(exc, "code", "LLM-999"),
                "error_type": type(exc).__name__,
                "error_message": redact(str(exc))[:1000],
                "budget": None if self.ledger is None else self.ledger.snapshot(),
            })
            raise

    def parse_requirement(
        self,
        text: str,
        system_prompt: str,
        *,
        case_id: str | None = None,
    ) -> LLMResult:
        result = self.complete(text, system_prompt, case_id=case_id)
        if "error" in result.data:
            result.status = "model_error"
        return result
