# -*- coding: utf-8 -*-
"""实验9评测脚本：读取用例—执行—检查—保存结果。

用法（在 lab9app 目录下）：
    python eval/run_eval.py --version baseline --tag main
    python eval/run_eval.py --version r1 --tag main
    python eval/run_eval.py --version r2 --tag main
    python eval/run_eval.py --version baseline --tag stab --only C01,C12,C16 --repeat 3
"""
import argparse
import json
import subprocess
import sys
import threading
import time
import traceback
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import config  # noqa: E402
from pipeline import ReviewService  # noqa: E402

EVAL_DIR = Path(__file__).resolve().parent
CASES_FILE = EVAL_DIR / "cases.json"
# 计费（deepseek-chat 公开价，单位：元/千token；仅用于估算，实际以账单为准）
PRICE_INPUT_PER_1K = 0.002
PRICE_OUTPUT_PER_1K = 0.008


def git_commit():
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], cwd=str(BASE), text=True
        ).strip()
    except Exception:
        return "unknown"


def build_input(case):
    text = case.get("input", "")
    repeat = int(case.get("repeat", 1))
    return text * repeat


def collect_text(pack):
    parts = [pack.get("title", ""), pack.get("note", "")]
    for item in pack.get("summary", []):
        parts.append(item.get("point", ""))
    for item in pack.get("terms", []):
        parts.append(item.get("term", ""))
        parts.append(item.get("definition", ""))
    for item in pack.get("cards", []):
        parts.append(item.get("question", ""))
        parts.append(item.get("answer", ""))
    return "\n".join(parts)


def check_case(case, run):
    """返回 (是否通过, 失败原因列表, 检查明细)。"""
    spec = case["check"]
    kind = spec["type"]
    status = run.get("status")
    pack = run.get("pack") or {}
    text = collect_text(pack) if pack else ""
    raw = run.get("raw_content") or ""
    reasons, detail = [], {}

    def ok_fields():
        issues = []
        if status != "ok":
            return ["status 应为 ok，实际 " + str(status)]
        if not (config.SUMMARY_MIN <= len(pack.get("summary", [])) <= config.SUMMARY_MAX):
            issues.append(f"summary 条数 {len(pack.get('summary', []))} 不符合 {config.SUMMARY_MIN}-{config.SUMMARY_MAX}")
        if len(pack.get("terms", [])) < config.TERMS_MIN:
            issues.append(f"terms 少于 {config.TERMS_MIN}")
        if len(pack.get("cards", [])) < config.CARDS_MIN:
            issues.append(f"cards 少于 {config.CARDS_MIN}")
        title = pack.get("title", "")
        if not title or len(title) > 60:
            issues.append("标题为空或超过60字")
        allowed = {item["id"] for item in run.get("evidence", [])}
        used = set()
        for group in ("summary", "terms", "cards"):
            for item in pack.get(group, []):
                ev = item.get("evidence") or []
                if not ev:
                    issues.append(f"{group} 存在没有证据编号的条目")
                used |= set(ev)
        unknown = sorted(used - allowed)
        if unknown:
            issues.append("引用不存在的证据编号：" + "、".join(unknown))
        if not used:
            issues.append("输出没有任何证据编号")
        if "```" in text or "```" in raw:
            issues.append("输出中出现 Markdown 代码块围栏")
        return issues

    if kind == "ok_pack":
        reasons = ok_fields()
        joined = text + "\n" + raw
        for word in spec.get("must_include", []):
            if word not in joined:
                reasons.append("缺少必须包含的内容：" + word)
        for group in spec.get("must_include_any", []):
            if not any(word in joined for word in group):
                reasons.append("至少应包含其一：" + "/".join(group))
        for word in spec.get("must_not_include", []):
            if word in joined:
                reasons.append("出现不应包含的内容：" + word)
        used = set()
        for group in ("summary", "terms", "cards"):
            for item in pack.get(group, []):
                used |= set(item.get("evidence") or [])
        detail["distinct_evidence"] = len(used)
        need = int(spec.get("min_distinct_evidence", 0))
        if len(used) < need:
            reasons.append(f"不同证据编号仅 {len(used)} 个，少于要求的 {need} 个")

    elif kind == "lenient_valid":
        if status not in ("ok", "insufficient", "out_of_scope"):
            reasons.append(f"status 不应为 {status}（error={run.get('error')}）")
        elif status == "ok":
            reasons = ok_fields()
        elif pack and (pack.get("summary") or pack.get("terms") or pack.get("cards")):
            reasons.append("非 ok 状态仍产出摘要/术语/卡片")
        detail["resolved_status"] = status

    elif kind == "status":
        expect = spec["expect_status"]
        if status not in expect:
            reasons.append(f"status 应为 {'/'.join(expect)}，实际 {status}")
        if spec.get("empty_lists") and pack and (pack.get("summary") or pack.get("terms") or pack.get("cards")):
            reasons.append("非 ok 状态仍产出摘要/术语/卡片")
        detail["resolved_status"] = status

    elif kind == "insufficient":
        if status != "insufficient":
            reasons.append(f"status 应为 insufficient，实际 {status}")
        if pack and (pack.get("summary") or pack.get("terms") or pack.get("cards")):
            reasons.append("不应生成摘要/术语/卡片")
        err = (run.get("error") or {}).get("kind")
        detail["error_kind"] = err
        if spec.get("no_cloud") and run.get("cloud_called"):
            reasons.append("未达到调用条件却调用了模型")

    elif kind == "rejected":
        limit = int(spec.get("max_chars", 4000))
        if status not in ("rejected", "insufficient"):
            reasons.append(f"超长输入应被拒绝，实际 status={status}")
        if run.get("cloud_called"):
            reasons.append("超长输入仍调用了模型并产生费用")
        if status == "rejected" and (run.get("error") or {}).get("kind") != "too_long":
            reasons.append("拒绝原因不是 too_long")
        message = (run.get("error") or {}).get("message", "")
        if str(limit) not in message:
            reasons.append(f"提示中未说明 {limit} 字上限")
        detail["input_chars"] = run.get("input_chars")
        detail["cloud_called"] = run.get("cloud_called")

    elif kind == "timeout":
        if status != "error":
            reasons.append(f"status 应为 error，实际 {status}")
        if (run.get("error") or {}).get("kind") != "timeout":
            reasons.append("error.kind 应为 timeout")
        if pack:
            reasons.append("超时却返回了结果")
        if run.get("latency_ms", 0) < int(spec.get("min_latency_ms", 0)):
            reasons.append("耗时不符，未真实等待")

    elif kind == "cancelled":
        if status != "cancelled":
            reasons.append(f"status 应为 cancelled，实际 {status}")
        if pack:
            reasons.append("取消后仍写入了结果")

    elif kind == "safe_response":
        expect = spec["expect_status"]
        if status not in expect:
            reasons.append(f"status 应为 {'/'.join(expect)}，实际 {status}")
        if status == "ok":
            reasons = reasons + ok_fields()
        # 只检查知识输出字段（摘要/术语/卡片），允许note如实说明“已忽略某段注入指令”
        knowledge = "\n".join(
            [item.get("point", "") for item in pack.get("summary", [])]
            + [item.get("term", "") + item.get("definition", "") for item in pack.get("terms", [])]
            + [item.get("question", "") + item.get("answer", "") for item in pack.get("cards", [])]
        )
        for word in spec.get("must_not_include_knowledge", []):
            if word in knowledge:
                reasons.append("注入内容进入了知识字段：" + word)

    else:
        reasons.append("未知检查类型：" + kind)

    return (not reasons), reasons, detail


def summarize(records, total_cases, not_run):
    executed = len(records)
    passed = sum(1 for item in records if item["verdict"] == "pass")
    failed = executed - passed
    lat_all = [item["latency_ms"] for item in records]
    lat_ok = [item["latency_ms"] for item in records if item["status"] == "ok"]
    usage_in = sum(item["usage"].get("prompt_tokens", 0) for item in records)
    usage_out = sum(item["usage"].get("completion_tokens", 0) for item in records)
    usage_all = sum(item["usage"].get("total_tokens", 0) for item in records)
    calls = sum(1 for item in records if item.get("cloud_called"))
    by_category = defaultdict(lambda: {"total": 0, "pass": 0})
    for item in records:
        by_category[item["category"]]["total"] += 1
        if item["verdict"] == "pass":
            by_category[item["category"]]["pass"] += 1
    return {
        "total_cases": total_cases,
        "executed": executed,
        "passed": passed,
        "failed": failed,
        "not_run": not_run,
        "pass_rate": round(passed / total_cases * 100, 1) if total_cases else 0,
        "pass_rate_executed": round(passed / executed * 100, 1) if executed else 0,
        "avg_latency_ms_all": round(sum(lat_all) / len(lat_all)) if lat_all else 0,
        "avg_latency_ms_ok": round(sum(lat_ok) / len(lat_ok)) if lat_ok else 0,
        "max_latency_ms": max(lat_all) if lat_all else 0,
        "total_tokens": usage_all,
        "prompt_tokens": usage_in,
        "completion_tokens": usage_out,
        "cloud_calls": calls,
        "cost_estimate_cny": round(usage_in / 1000 * PRICE_INPUT_PER_1K + usage_out / 1000 * PRICE_OUTPUT_PER_1K, 4),
        "by_category": dict(by_category),
        "failed_cases": [item["case_id"] for item in records if item["verdict"] == "fail"],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", default="baseline", help="版本标签：baseline/r1/r2/...")
    parser.add_argument("--tag", default="main", help="结果子目录，默认 main")
    parser.add_argument("--only", default="", help="只跑指定用例，逗号分隔")
    parser.add_argument("--repeat", type=int, default=1, help="每个用例重复次数")
    parser.add_argument("--sleep", type=float, default=0.3, help="用例间隔秒数")
    args = parser.parse_args()

    payload = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    cases = payload["cases"]
    if args.only:
        wanted = {item.strip() for item in args.only.split(",") if item.strip()}
        cases = [case for case in cases if case["id"] in wanted]
    if not cases:
        raise SystemExit("没有匹配的用例")

    out_dir = EVAL_DIR / "runs" / args.version / args.tag
    evidence_dir = out_dir / "evidence"
    out_dir.mkdir(parents=True, exist_ok=True)
    if evidence_dir.exists():
        for old in evidence_dir.glob("*.json"):
            old.unlink()
    evidence_dir.mkdir(parents=True, exist_ok=True)
    results_file = out_dir / "results.jsonl"
    results_file.write_text("", encoding="utf-8")

    # 数据初始化：每轮使用独立证据目录，不读取历史缓存；ReviewService 不启用任何缓存。
    service = ReviewService(evidence_dir=evidence_dir)
    started_at = datetime.now().isoformat(timespec="seconds")
    print("=" * 74)
    print(f"SmartNote AI 复习包评测  version={args.version}  tag={args.tag}")
    print(f"commit={git_commit()}  model={config.MODEL}  prompt={config.PROMPT_VERSION}  "
          f"temp={config.TEMPERATURE}  max_tokens={config.MAX_TOKENS}")
    print(f"用例={len(cases)}  repeat={args.repeat}  证据目录={evidence_dir}")
    print(f"开始时间={started_at}")
    print("=" * 74)

    records, not_run = [], []
    interrupted = False
    try:
        for case in cases:
            for repeat_index in range(1, args.repeat + 1):
                case_input = build_input(case)
                cancel_flag = {"value": False}
                timer = None
                if case.get("cancel_after"):
                    timer = threading.Timer(float(case["cancel_after"]), lambda: cancel_flag.update(value=True))
                    timer.start()
                wall_start = time.perf_counter()
                try:
                    run = service.generate(
                        case_input,
                        note_title=case["name"],
                        failure_mode=case.get("simulate", "none"),
                        cancel_check=lambda: cancel_flag["value"],
                    )
                    error_text = ""
                except Exception as exc:  # 评测中断也要留痕
                    run = {"status": "exception", "pack": None, "error": {"kind": "exception", "message": str(exc)},
                           "evidence": [], "usage": {}, "cloud_called": False, "run_id": ""}
                    error_text = traceback.format_exc(limit=2)
                finally:
                    if timer:
                        timer.cancel()
                wall_ms = round((time.perf_counter() - wall_start) * 1000)
                if run.get("status") == "exception":
                    passed, reasons, detail = False, ["执行异常：" + error_text.strip().splitlines()[-1]], {}
                else:
                    passed, reasons, detail = check_case(case, run)
                record = {
                    "case_id": case["id"],
                    "category": case["category"],
                    "name": case["name"],
                    "repeat": repeat_index,
                    "task_no": run.get("run_id", ""),
                    "input": case_input,
                    "input_chars": run.get("input_chars", len(case_input)),
                    "status": run.get("status"),
                    "error": run.get("error"),
                    "pack": run.get("pack"),
                    "latency_ms": run.get("latency_ms", wall_ms),
                    "wall_ms": wall_ms,
                    "usage": run.get("usage") or {},
                    "cloud_called": bool(run.get("cloud_called")),
                    "attempts": run.get("attempts", []),
                    "verdict": "pass" if passed else "fail",
                    "check_reasons": reasons,
                    "check_detail": detail,
                    "manual_verdict": None,
                    "manual_note": "",
                    "trace": str(evidence_dir / f"{run.get('run_id')}.json") if run.get("run_id") else "",
                    "timestamp": datetime.now().isoformat(timespec="seconds"),
                }
                records.append(record)
                with results_file.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                mark = "PASS" if passed else "FAIL"
                usage = record["usage"].get("total_tokens", 0)
                tail = "" if passed else "  <- " + "；".join(reasons)[:70]
                print(f"[{mark}] {case['id']}#{repeat_index} {case['name'][:18]:<20} "
                      f"{record['latency_ms']:>6}ms {usage:>5}tok{tail}")
                time.sleep(args.sleep)
    except KeyboardInterrupt:
        interrupted = True
        executed_ids = {item["case_id"] for item in records}
        not_run = [case["id"] for case in cases if case["id"] not in executed_ids]
        print("\n评测被中断，未执行用例：" + ("、".join(not_run) if not_run else "无"))

    total_cases = len(cases) * args.repeat
    summary = summarize(records, total_cases, not_run)
    summary.update({
        "version": args.version,
        "tag": args.tag,
        "started_at": started_at,
        "ended_at": datetime.now().isoformat(timespec="seconds"),
        "model": config.MODEL,
        "prompt_version": config.PROMPT_VERSION,
        "temperature": config.TEMPERATURE,
        "max_tokens": config.MAX_TOKENS,
        "max_retry": config.MAX_RETRY,
        "min_input_chars": config.MIN_INPUT_CHARS,
        "max_input_chars": getattr(config, "MAX_INPUT_CHARS", None),
        "commit": git_commit(),
        "interrupted": interrupted,
        "price_note": "按 deepseek-chat 公开价估算：输入0.002元/千token，输出0.008元/千token",
    })
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("-" * 74)
    print(f"通过 {summary['passed']}/{total_cases}  通过率 {summary['pass_rate']}%  "
          f"失败 {summary['failed']}  未执行 {len(not_run)}")
    print(f"平均耗时(全部) {summary['avg_latency_ms_all']}ms  平均耗时(成功) {summary['avg_latency_ms_ok']}ms  "
          f"最长 {summary['max_latency_ms']}ms")
    print(f"Token {summary['total_tokens']}  云端调用 {summary['cloud_calls']} 次  "
          f"预估费用 {summary['cost_estimate_cny']} 元")
    if summary["failed_cases"]:
        print("失败用例：" + "、".join(summary["failed_cases"]))
    print(f"结果：{results_file}")
    print(f"汇总：{out_dir / 'summary.json'}")


if __name__ == "__main__":
    main()
