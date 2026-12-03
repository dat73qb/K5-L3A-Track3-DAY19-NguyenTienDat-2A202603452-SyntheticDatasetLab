"""
Generate, verify, and filter a synthetic Text-to-SQL dataset using Gemini API.

Usage:
    set GEMINI_API_KEY=your_key_here
    python src/generate.py --model gemini-2.5-flash-lite --k 4 --temperature 0.7
"""

from __future__ import annotations

import argparse
import json
import os
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List

from dotenv import load_dotenv
from google import genai
from google.genai import types

from env import SQLEnvironment, SQLTask
from verifier import verify_sql

SYSTEM_PROMPT = (
    "You are a SQLite SQL assistant. Given a SQLite schema and a question, "
    "write a single valid SQLite SELECT (or WITH ... SELECT) query that answers "
    "the question. Return ONLY the SQL query inside a ```sql``` code block, "
    "with no explanation."
)


def build_user_prompt(schema_ddl: str, task: SQLTask) -> str:
    return (
        f"### SQLite Schema\n```sql\n{schema_ddl}\n```\n\n"
        f"### Question\n{task.question}\n\n"
        "Return only the SQLite query in a ```sql``` block."
    )


def call_gemini_with_retry(
    client: genai.Client,
    model: str,
    prompt: str,
    temperature: float,
    max_retries: int = 5,
) -> str:
    delay = 2.0
    for attempt in range(max_retries):
        try:
            resp = client.models.generate_content(
                model=model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT,
                    temperature=temperature,
                    max_output_tokens=1024,
                ),
            )
            return resp.text or ""
        except Exception as exc:
            msg = str(exc)
            if attempt == max_retries - 1:
                raise
            if "429" in msg or "RESOURCE_EXHAUSTED" in msg or "503" in msg:
                print(f"    [retry {attempt + 1}/{max_retries}] Rate/server limit, sleeping {delay:.1f}s...")
                time.sleep(delay)
                delay = min(delay * 2, 30.0)
            else:
                raise
    return ""


def main() -> None:
    load_dotenv()

    parser = argparse.ArgumentParser(description="Generate & verify Text-to-SQL dataset via Gemini.")
    parser.add_argument("--model", default="gemini-2.5-flash-lite", help="Gemini model name")
    parser.add_argument("--k", type=int, default=4, help="Number of rollouts per task")
    parser.add_argument("--temperature", type=float, default=0.7, help="Sampling temperature")
    parser.add_argument("--seed", type=int, default=42, help="Environment seed")
    parser.add_argument("--out-dir", default="data", help="Output directory")
    parser.add_argument("--sleep", type=float, default=0.3, help="Delay between requests (seconds)")
    args = parser.parse_args()

    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        raise SystemExit(
            "Missing GEMINI_API_KEY (or GOOGLE_API_KEY) environment variable. "
            "Set it in your shell or in a .env file."
        )

    client = genai.Client(api_key=api_key)
    env = SQLEnvironment(seed=args.seed)
    schema_ddl = env.get_schema_ddl()
    tasks = env.get_tasks()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    all_rollouts: List[Dict[str, Any]] = []
    pass_records: List[Dict[str, Any]] = []
    fail_records: List[Dict[str, Any]] = []
    dpo_pairs: List[Dict[str, Any]] = []

    print(f"Running {len(tasks)} tasks x k={args.k} rollouts = {len(tasks) * args.k} total runs")
    print(f"Model: {args.model} | Temperature: {args.temperature} | Seed: {args.seed}\n")

    per_task_stats: List[Dict[str, Any]] = []

    for task in tasks:
        prompt = build_user_prompt(schema_ddl, task)
        task_passes: List[Dict[str, Any]] = []
        task_fails: List[Dict[str, Any]] = []

        for r_idx in range(1, args.k + 1):
            try:
                raw_out = call_gemini_with_retry(
                    client, args.model, prompt, args.temperature
                )
            except Exception as exc:
                raw_out = ""
                res_passed = False
                res_reason = f"API error: {exc}"
                sql_extracted = ""
            else:
                vr = verify_sql(raw_out, task, env)
                res_passed = vr.passed
                res_reason = vr.reason
                sql_extracted = vr.sql_extracted

            record = {
                "task_id": task.task_id,
                "difficulty": task.difficulty,
                "rollout": r_idx,
                "model": args.model,
                "temperature": args.temperature,
                "seed": args.seed,
                "question": task.question,
                "raw_output": raw_out,
                "sql_extracted": sql_extracted,
                "passed": res_passed,
                "reason": res_reason,
            }
            all_rollouts.append(record)
            if res_passed:
                pass_records.append(record)
                task_passes.append(record)
            else:
                fail_records.append(record)
                task_fails.append(record)

            if args.sleep > 0:
                time.sleep(args.sleep)

        n_pass = len(task_passes)
        n_fail = len(task_fails)
        per_task_stats.append(
            {
                "task_id": task.task_id,
                "difficulty": task.difficulty,
                "pass": n_pass,
                "fail": n_fail,
                "pass_rate": round(n_pass / args.k, 4),
            }
        )
        print(
            f"  {task.task_id:34s} [{task.difficulty:6s}] -> "
            f"PASS {n_pass}/{args.k} | FAIL {n_fail}/{args.k}"
        )

        # Build DPO pair if task has both PASS and FAIL
        if task_passes and task_fails:
            dpo_pairs.append(
                {
                    "task_id": task.task_id,
                    "difficulty": task.difficulty,
                    "prompt": prompt,
                    "chosen": task_passes[0]["raw_output"],
                    "rejected": task_fails[0]["raw_output"],
                    "rejected_reason": task_fails[0]["reason"],
                }
            )

    # Compute summary metrics
    total_runs = len(all_rollouts)
    total_pass = len(pass_records)
    total_fail = len(fail_records)

    by_diff: Dict[str, Dict[str, Any]] = {}
    for diff in ("easy", "medium", "hard"):
        subset = [r for r in all_rollouts if r["difficulty"] == diff]
        p_cnt = sum(1 for r in subset if r["passed"])
        by_diff[diff] = {
            "runs": len(subset),
            "pass": p_cnt,
            "fail": len(subset) - p_cnt,
            "pass_rate": round(p_cnt / len(subset), 4) if subset else 0.0,
        }

    sft_tasks = sum(1 for s in per_task_stats if s["pass"] >= 1)
    dpo_tasks = sum(1 for s in per_task_stats if s["pass"] >= 1 and s["fail"] >= 1)
    all_pass_tasks = sum(1 for s in per_task_stats if s["pass"] == args.k)
    all_fail_tasks = sum(1 for s in per_task_stats if s["fail"] == args.k)

    reason_counts = Counter()
    for r in fail_records:
        # Group error prefix before specific row/col details
        reason_key = r["reason"].split(":")[0]
        reason_counts[reason_key] += 1

    metrics = {
        "config": {
            "model": args.model,
            "k": args.k,
            "temperature": args.temperature,
            "seed": args.seed,
            "num_tasks": len(tasks),
        },
        "totals": {
            "total_rollouts": total_runs,
            "pass_count": total_pass,
            "fail_count": total_fail,
            "overall_pass_rate": round(total_pass / total_runs, 4) if total_runs else 0.0,
        },
        "task_buckets": {
            "sft_usable_tasks_at_least_1_pass": sft_tasks,
            "dpo_usable_tasks_both_pass_and_fail": dpo_tasks,
            "all_pass_tasks": all_pass_tasks,
            "all_fail_tasks": all_fail_tasks,
        },
        "by_difficulty": by_diff,
        "fail_reason_buckets": dict(reason_counts),
        "per_task": per_task_stats,
    }

    def _write_jsonl(path: Path, rows: List[Dict[str, Any]]) -> None:
        with path.open("w", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")

    _write_jsonl(out_dir / "rollouts_all.jsonl", all_rollouts)
    _write_jsonl(out_dir / "dataset_pass.jsonl", pass_records)
    _write_jsonl(out_dir / "dataset_fail.jsonl", fail_records)
    _write_jsonl(out_dir / "dataset_dpo_pairs.jsonl", dpo_pairs)
    (out_dir / "metrics.json").write_text(
        json.dumps(metrics, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    print("\n=== SUMMARY ===")
    print(f"Total rollouts : {total_runs}")
    print(f"PASS           : {total_pass} ({metrics['totals']['overall_pass_rate']*100:.1f}%)")
    print(f"FAIL           : {total_fail}")
    print(f"Tasks >=1 PASS : {sft_tasks}/{len(tasks)} (SFT)")
    print(f"Tasks PASS+FAIL: {dpo_tasks}/{len(tasks)} (DPO/RL)")
    print(f"All PASS       : {all_pass_tasks}/{len(tasks)}")
    print(f"All FAIL       : {all_fail_tasks}/{len(tasks)}")
    print(f"Outputs saved in {out_dir}/")


if __name__ == "__main__":
    main()
