"""Agent 层：自然语言 -> 规格。

默认使用规则解析（零依赖、可离线测试）；
设置 LLM_API_KEY 后可用 `--llm` 走 OpenAI 兼容接口。
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import yaml

from .spec import DesignSpec, SpecError, load_spec

SYSTEM_PROMPT = """你是柔性触觉阵列读出板的设计规格解析器。
把用户的一句话需求转换成严格 JSON，不要输出解释。
JSON 结构：
{
  "name": "小写字母/数字/中划线，2-41 位",
  "title": "中文标题",
  "description": "一句话说明",
  "array": {"rows": 2-16 的整数, "cols": 2-16 的整数, "pitch_mm": 5-100 的数字, "connector": "header-1x8"},
  "host": {"board": "nano", "supply_v": 5, "adc_pin": "A0"},
  "board": {"width_mm": 30-100 的数字, "height_mm": 30-100 的数字, "layers": 2}
}
规则：
- 只支持 Arduino Nano 宿主和 CD4051 扫描架构。
- 用户说“几乘几/几行几列”时填 rows/cols。
- 用户说“板子多大/板框”时填 board.width_mm/height_mm；没说就按 50×35。
- 用户没说电极间距就填 20。
- 不要编造用户没有提到的器件型号。
"""


def _first_int(pattern: str, text: str) -> int | None:
    match = re.search(pattern, text)
    return int(match.group(1)) if match else None


def parse_text_rules(text: str) -> dict[str, Any]:
    text = text.strip()
    if not text:
        raise SpecError("输入为空")

    rows = cols = None
    # 8x8 / 8×8 / 8*8 / 8 行 8 列
    m = re.search(r"(\d{1,2})\s*[xX×*]\s*(\d{1,2})", text)
    if m:
        rows, cols = int(m.group(1)), int(m.group(2))
    if rows is None:
        r = _first_int(r"(\d{1,2})\s*行", text)
        c = _first_int(r"(\d{1,2})\s*列", text)
        if r is not None and c is not None:
            rows, cols = r, c
    if rows is None or cols is None:
        raise SpecError(
            "没识别出阵列规模。请写成“8×8”“8 行 8 列”这样的形式。"
        )
    if not (2 <= rows <= 16) or not (2 <= cols <= 16):
        raise SpecError(f"阵列规模必须在 2–16 之间，当前为 {rows}×{cols}")

    # 板框：优先找“板框/板子/尺寸”后面的两个数
    width, height = 50.0, 35.0
    m = re.search(
        r"(?:板框|板子|尺寸|board)[^\d]{0,10}(\d{2,3}(?:\.\d+)?)\s*[xX×*]\s*(\d{2,3}(?:\.\d+)?)",
        text,
    )
    if m:
        width, height = float(m.group(1)), float(m.group(2))

    if "esp32" in text.lower() or "esp32" in text:
        raise SpecError("v1 只支持 Arduino Nano 宿主，ESP32 宿主在路线图中。")
    if "4067" in text:
        raise SpecError("v1 只支持 CD4051 扫描架构，CD4067 在路线图中。")

    pitch = 20.0
    m = re.search(r"(?:间距|pitch)[^\d]{0,6}(\d+(?:\.\d+)?)", text)
    if m:
        pitch = float(m.group(1))

    slug = f"tactile-{rows}x{cols}-nano"
    return {
        "name": slug,
        "title": f"{rows}×{cols} 触觉阵列读出板",
        "description": f"由自然语言生成：{text[:80]}",
        "array": {
            "rows": rows,
            "cols": cols,
            "pitch_mm": pitch,
            "connector": "header-1x8",
        },
        "host": {"board": "nano", "supply_v": 5, "adc_pin": "A0"},
        "board": {
            "width_mm": width,
            "height_mm": height,
            "layers": 2,
        },
    }


def _llm_chat(text: str) -> dict[str, Any]:
    api_key = os.environ.get("LLM_API_KEY")
    if not api_key:
        raise SpecError("启用了 --llm 但没有设置 LLM_API_KEY")
    base = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    model = os.environ.get("LLM_MODEL", "gpt-4o-mini")
    payload = {
        "model": model,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": text},
        ],
    }
    req = urllib.request.Request(
        f"{base}/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise SpecError(f"LLM 调用失败（HTTP {exc.code}）：{detail[:300]}") from exc
    except urllib.error.URLError as exc:
        raise SpecError(f"LLM 连接失败：{exc}") from exc

    content = body["choices"][0]["message"]["content"]
    try:
        return json.loads(content)
    except json.JSONDecodeError as exc:
        raise SpecError(f"LLM 返回的不是 JSON：{content[:300]}") from exc


def spec_from_text(
    text: str,
    out_path: str | Path,
    *,
    use_llm: bool = False,
) -> DesignSpec:
    data = _llm_chat(text) if use_llm else parse_text_rules(text)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return load_spec(out_path)
