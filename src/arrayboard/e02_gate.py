"""V0.6.0-B：E02 启动前的只读门禁审计。

只检查文件存在性、任务书哈希、试次目录和密钥隔离；不读取密钥值，
不启动 E02，不发起任何模型请求，不修改历史实验结果。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any


PROJECT_ROOT = next(
    (
        parent for parent in Path(__file__).resolve().parents
        if (parent / "03_基准实验" / "Benchmark_01_3DViTac").is_dir()
    ),
    Path(__file__).resolve().parents[2],
)
BENCH = PROJECT_ROOT / "03_基准实验" / "Benchmark_01_3DViTac"
CONFIG = BENCH / "00_测试任务与规则" / "E02_试次配置_V1.0.md"
REPORT = BENCH / "06_实验结果与分析" / "E02_启动前整改与回归报告_V1.0.md"
TASK_BOOK = BENCH / "02_人工复刻版" / "B1_独立重绘" / "B1-I_标准化测试任务书_V1.3.1_脱敏通用版.md"
TRIALS = BENCH / "tools" / "eda_bridge" / "trials"
E02_TRIAL = TRIALS / "E02"
KEY_FILE = Path.home() / ".config" / "asda" / "bailian_api_key.txt"
EXPECTED_TASK_SHA = "25fde6390bb5c17da3545a579725b64b77aba8efe4f109ac6e9933579ed9fe53"
EXPECTED_TASK_LEN = 10554
REGRESSION_TESTS = (
    "layout_unit_test.py",
    "e01_readback_test.py",
    "e02_context_test.py",
    "mock_api_test.py",
    "adapter_acceptance_test.py",
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def audit(budget_approved: bool = False) -> dict[str, Any]:
    task_hash = _sha256(TASK_BOOK) if TASK_BOOK.is_file() else None
    task_size = TASK_BOOK.stat().st_size if TASK_BOOK.is_file() else None
    key_inside_project = False
    if KEY_FILE.is_file():
        try:
            key_inside_project = str(KEY_FILE.resolve()).lower().startswith(
                str(PROJECT_ROOT.resolve()).lower()
            )
        except OSError:
            key_inside_project = False

    tests_found = {name: (BENCH / "tools" / "eda_bridge" / name).is_file() for name in REGRESSION_TESTS}
    report_text = REPORT.read_text(encoding="utf-8") if REPORT.is_file() else ""
    checks = {
        "config_exists": CONFIG.is_file(),
        "report_exists": REPORT.is_file(),
        "task_book_exists": TASK_BOOK.is_file(),
        "task_book_size_ok": task_size == EXPECTED_TASK_LEN,
        "task_book_hash_ok": task_hash == EXPECTED_TASK_SHA,
        "trials_dir_exists": TRIALS.is_dir(),
        "trials_e02_absent": not E02_TRIAL.exists(),
        "key_file_exists": KEY_FILE.is_file(),
        "key_outside_project": (not key_inside_project) if KEY_FILE.is_file() else False,
        "dashscope_env_present": bool(os.environ.get("DASHSCOPE_API_KEY")),
        "regression_files_present": all(tests_found.values()),
        "regression_reported_pass": "PASS" in report_text and "E02" in report_text,
        "budget_approved": bool(budget_approved),
    }
    technical_ready = all(
        checks[key] for key in (
            "config_exists", "report_exists", "task_book_exists", "task_book_size_ok",
            "task_book_hash_ok", "trials_dir_exists", "trials_e02_absent",
            "regression_files_present", "regression_reported_pass",
        )
    )
    # 密钥环境是运行凭据，不是技术门禁：单元测试不得因本机缺少 DASHSCOPE_API_KEY 而失败。
    credential_ready = checks["key_file_exists"] and checks["key_outside_project"]
    credential_ready = credential_ready or checks["dashscope_env_present"]
    go = technical_ready and credential_ready and checks["budget_approved"]
    reasons = []
    if not technical_ready:
        reasons.extend(
            key for key, value in checks.items()
            if not value and key not in {"budget_approved", "dashscope_env_present", "key_file_exists", "key_outside_project"}
        )
    if not credential_ready:
        reasons.append("credential_not_ready")
    if not checks["budget_approved"]:
        reasons.append("budget_not_approved")
    return {
        "audit": "E02 preflight",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "decision": "GO" if go else "NO_GO",
        "technical_ready": technical_ready,
        "credential_ready": credential_ready,
        "paid_calls": 0,
        "e02_started": False,
        "budget_limit_yuan": 10.0,
        "provider": "bailian",
        "model": "deepseek-v4.1-flash",
        "task_book": {
            "path": str(TASK_BOOK),
            "size": task_size,
            "sha256": task_hash,
            "expected_sha256": EXPECTED_TASK_SHA,
            "match": task_hash == EXPECTED_TASK_SHA,
        },
        "e02_trial_dir": {
            "path": str(E02_TRIAL),
            "exists": E02_TRIAL.exists(),
            "allowed_to_create": not E02_TRIAL.exists(),
        },
        "key_isolation": {
            "path": str(KEY_FILE),
            "exists": KEY_FILE.is_file(),
            "inside_project": key_inside_project,
            "value_read": False,
            "env_present": bool(os.environ.get("DASHSCOPE_API_KEY")),
        },
        "regression": {
            "files_found": tests_found,
            "reported_pass": checks["regression_reported_pass"],
            "rerun_this_round": False,
            "evidence": str(REPORT),
        },
        "checks": checks,
        "blocking_reasons": reasons,
        "note": (
            "技术门禁存在未通过项；不得启动 E02。"
            if not technical_ready else
            "技术门禁只读复核通过；密钥凭据未就绪，整体 NO_GO。"
            if not credential_ready else
            "技术门禁与密钥凭据均就绪；预算/试次窗口未获用户批准，整体 NO_GO。"
            if not checks["budget_approved"] else
            "技术门禁、密钥凭据与预算均就绪；可进入 E02，但仍需用户启动指令。"
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="arrayboard-e02-gate")
    parser.add_argument("--budget-approved", action="store_true", help="仅由用户明确批准后传入")
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)
    result = audit(budget_approved=args.budget_approved)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
    print(text)
    return 0 if result["decision"] == "GO" else 1


if __name__ == "__main__":
    raise SystemExit(main())
