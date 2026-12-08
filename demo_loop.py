#!/usr/bin/env python3
"""Multi-loop DeepSeek demo on TokenHub /v1/responses.

Demonstrates preserving `type: "reasoning"` items in `input[]` across consecutive
tool-call loops and follow-up user turns, with full JSONL, CSV, and text logs.

Usage:
    python3 demo_loop.py             # run correct loop only
    python3 demo_loop.py --compare   # run correct vs broken (reasoning stripped)
"""

import argparse
import csv
import json
import os
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

from tools import TOOL_SCHEMAS, execute_tool

HERE = Path(__file__).resolve().parent

USER_TURNS = [
    (
        "Audit all flagged invoices. For each invoice, fetch its details, look up the "
        "official FX rate on the invoice date, convert billed_amount to USD, compare "
        "against the bank ledger payment, and report the exact discrepancy "
        "(paid_usd minus expected_usd) for each invoice plus the combined net difference."
    ),
    (
        "For each invoice with a discrepancy, look up the vendor contact and tell me "
        "which email address to contact and what settlement action applies."
    ),
]


def load_dotenv(path: Path) -> dict[str, str]:
    cfg: dict[str, str] = {}
    if not path.exists():
        return cfg
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        cfg[k.strip()] = v.strip().strip('"').strip("'")
    return cfg


def load_config() -> dict:
    env = {**load_dotenv(HERE / ".env"), **os.environ}
    api_key = env.get("TOKENHUB_API_KEY", "").strip()
    if not api_key and env.get("TOKENHUB_API_KEY_FILE"):
        key_path = Path(env["TOKENHUB_API_KEY_FILE"])
        if not key_path.is_absolute():
            key_path = (HERE / key_path).resolve()
        api_key = key_path.read_text(encoding="utf-8").strip()
    if not api_key:
        raise SystemExit("Missing TOKENHUB_API_KEY or TOKENHUB_API_KEY_FILE in .env")
    return {
        "base_url": env.get("TOKENHUB_BASE_URL", "https://tokenhub-intl.tencentcloudmaas.com/v1").rstrip("/"),
        "model": env.get("TOKENHUB_MODEL", "deepseek-v4.1-flash-1017"),
        "api_key": api_key,
        "reasoning_effort": env.get("REASONING_EFFORT", "high"),
        "temperature": float(env.get("TEMPERATURE", "0.3")),
        "top_p": float(env.get("TOP_P", "0.9")),
        "max_loops": int(env.get("MAX_LOOPS", "10")),
    }


def call_responses_api(cfg: dict, session_id: str, input_items: list[dict]) -> tuple[dict, float]:
    url = f"{cfg['base_url']}/responses"
    payload = {
        "model": cfg["model"],
        "input": input_items,
        "tools": TOOL_SCHEMAS,
        "reasoning": {"effort": cfg["reasoning_effort"]},
        "temperature": cfg["temperature"],
        "top_p": cfg["top_p"],
    }
    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Content-Type": "application/json",
        "X-Session-Id": session_id,
    }
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers)
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        raise RuntimeError(f"HTTP {e.code} from {url}: {body[:500]}") from e
    return data, round(time.perf_counter() - t0, 3)


def extract_reasoning_text(item: dict) -> str:
    parts = []
    for block in item.get("content") or []:
        if isinstance(block, dict) and block.get("text"):
            parts.append(block["text"])
    for block in item.get("summary") or []:
        if isinstance(block, dict) and block.get("text"):
            parts.append(block["text"])
    return " ".join(parts).strip()


def extract_assistant_text(output_items: list[dict]) -> str:
    parts = []
    for item in output_items:
        if item.get("type") == "message":
            for block in item.get("content") or []:
                if isinstance(block, dict) and block.get("text"):
                    parts.append(block["text"])
    return "\n".join(parts).strip()


def sanitize_output_item_for_input(item: dict) -> dict:
    """Keep the response output item in the exact schema /v1/responses expects on input[]."""
    item_type = item.get("type")
    if item_type == "reasoning":
        out = {"type": "reasoning", "id": item.get("id")}
        if item.get("content"):
            out["content"] = item["content"]
        if item.get("summary") is not None:
            out["summary"] = item["summary"]
        return out
    if item_type == "function_call":
        return {
            "type": "function_call",
            "call_id": item["call_id"],
            "name": item["name"],
            "arguments": item["arguments"],
        }
    if item_type == "message":
        return {
            "type": "message",
            "role": item.get("role", "assistant"),
            "content": item.get("content") or [],
        }
    return item


def run_mode(cfg: dict, mode: str, log_dir: Path) -> list[dict]:
    preserve_reasoning = mode == "correct"
    session_id = f"demo-{mode}-{uuid.uuid4().hex[:8]}"
    input_items: list[dict] = []
    csv_rows: list[dict] = []

    trace_path = log_dir / f"trace_{mode}.jsonl"
    transcript_path = log_dir / f"transcript_{mode}.log"
    lines: list[str] = [
        f"=== MODE: {mode} (preserve_reasoning={preserve_reasoning}) ===",
        f"model={cfg['model']} effort={cfg['reasoning_effort']} session_id={session_id}",
        "",
    ]

    with trace_path.open("w", encoding="utf-8") as trace_fp:
        for turn_idx, prompt in enumerate(USER_TURNS, start=1):
            input_items.append({"role": "user", "content": prompt})
            lines.append(f"--- USER TURN {turn_idx} ---")
            lines.append(f"Prompt: {prompt}")
            lines.append("")

            for loop_idx in range(1, cfg["max_loops"] + 1):
                reasoning_items_sent = sum(1 for it in input_items if it.get("type") == "reasoning")
                item_types_sent = [it.get("type") or it.get("role") for it in input_items]

                # Snapshot input before the call so trace reflects exact wire payload
                request_input_snapshot = json.loads(json.dumps(input_items))
                resp, latency_s = call_responses_api(cfg, session_id, request_input_snapshot)

                output_items = resp.get("output") or []
                usage = resp.get("usage") or {}
                in_tok = usage.get("input_tokens", 0)
                cached_tok = (usage.get("input_tokens_details") or {}).get("cached_tokens", 0)
                out_tok = usage.get("output_tokens", 0)
                reas_tok = (usage.get("output_tokens_details") or {}).get("reasoning_tokens", 0)

                func_calls = [it for it in output_items if it.get("type") == "function_call"]
                reas_items = [it for it in output_items if it.get("type") == "reasoning"]
                tool_names = [fc["name"] for fc in func_calls]

                trace_record = {
                    "mode": mode,
                    "session_id": session_id,
                    "turn": turn_idx,
                    "loop": loop_idx,
                    "response_id": resp.get("id"),
                    "latency_s": latency_s,
                    "request_input_item_types": item_types_sent,
                    "reasoning_items_sent": reasoning_items_sent,
                    "request_input": request_input_snapshot,
                    "response_output": output_items,
                    "usage": usage,
                }
                trace_fp.write(json.dumps(trace_record, ensure_ascii=False) + "\n")

                row = {
                    "mode": mode,
                    "turn": turn_idx,
                    "loop": loop_idx,
                    "input_items": len(request_input_snapshot),
                    "reasoning_items_sent": reasoning_items_sent,
                    "input_tokens": in_tok,
                    "cached_tokens": cached_tok,
                    "output_tokens": out_tok,
                    "reasoning_tokens": reas_tok,
                    "latency_s": latency_s,
                    "tool_calls": ";".join(tool_names) if tool_names else "FINAL_ANSWER",
                }
                csv_rows.append(row)

                lines.append(
                    f"[Turn {turn_idx} | Loop {loop_idx}] response_id={resp.get('id')} ({latency_s:.2f}s)"
                )
                lines.append(
                    f"  Sent input[] ({len(request_input_snapshot)} items, "
                    f"{reasoning_items_sent} reasoning): {item_types_sent}"
                )
                lines.append(
                    f"  Usage: input={in_tok} (cached={cached_tok}), "
                    f"output={out_tok} (reasoning={reas_tok})"
                )
                for ri in reas_items:
                    snippet = extract_reasoning_text(ri)[:180].replace("\n", " ")
                    lines.append(f"  Model reasoning ({ri.get('id')}): {snippet}...")

                # Append response items back into input[] for the next round
                for it in output_items:
                    if it.get("type") == "reasoning" and not preserve_reasoning:
                        lines.append(f"  [DROPPED reasoning item {it.get('id')} - broken mode]")
                        continue
                    input_items.append(sanitize_output_item_for_input(it))

                if not func_calls:
                    answer = extract_assistant_text(output_items)
                    lines.append(f"  Assistant final answer:\n{answer}")
                    lines.append("")
                    break

                # Execute every tool call and append function_call_output items
                for fc in func_calls:
                    result_json = execute_tool(fc["name"], fc.get("arguments", "{}"))
                    lines.append(f"  Tool call: {fc['name']}({fc.get('arguments')}) -> {result_json}")
                    input_items.append(
                        {
                            "type": "function_call_output",
                            "call_id": fc["call_id"],
                            "output": result_json,
                        }
                    )
                lines.append("")

    transcript_path.write_text("\n".join(lines), encoding="utf-8")
    return csv_rows


def main() -> None:
    parser = argparse.ArgumentParser(description="DeepSeek /v1/responses multi-loop demo")
    parser.add_argument(
        "--compare",
        action="store_true",
        help="Run both correct (reasoning preserved) and broken (reasoning dropped) modes",
    )
    args = parser.parse_args()

    cfg = load_config()
    run_id = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    log_dir = HERE / "logs" / run_id
    log_dir.mkdir(parents=True, exist_ok=True)

    modes = ["correct", "broken"] if args.compare else ["correct"]
    all_rows: list[dict] = []
    for mode in modes:
        all_rows.extend(run_mode(cfg, mode, log_dir))

    csv_path = log_dir / "loop_summary.csv"
    fieldnames = [
        "mode",
        "turn",
        "loop",
        "input_items",
        "reasoning_items_sent",
        "input_tokens",
        "cached_tokens",
        "output_tokens",
        "reasoning_tokens",
        "latency_s",
        "tool_calls",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as fp:
        writer = csv.DictWriter(fp, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(all_rows)

    print(f"Logs written to: {log_dir}")
    print(f"CSV summary:     {csv_path}")
    print()
    header = (
        f"{'mode':<8} {'turn':>4} {'loop':>4} {'items':>5} {'reas_in':>7} "
        f"{'in_tok':>6} {'cached':>6} {'out_tok':>7} {'reas_out':>8} {'sec':>5}  tool_calls"
    )
    print(header)
    print("-" * len(header))
    for r in all_rows:
        print(
            f"{r['mode']:<8} {r['turn']:>4} {r['loop']:>4} {r['input_items']:>5} "
            f"{r['reasoning_items_sent']:>7} {r['input_tokens']:>6} {r['cached_tokens']:>6} "
            f"{r['output_tokens']:>7} {r['reasoning_tokens']:>8} {r['latency_s']:>5.2f}  {r['tool_calls']}"
        )


if __name__ == "__main__":
    main()
