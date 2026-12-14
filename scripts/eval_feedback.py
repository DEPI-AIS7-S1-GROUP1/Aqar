"""Feedback round 1: replay the regression conversations against the configured LLM.

Real LLM calls: the provider, key and model come from the environment the app loads
(the repo-root .env, read the same way as the API; variables already set win). Listings, finance and
leads are the in-repo fakes (mock listings with real payment-plan math), so only the
LLM differs between runs and Gemini vs OpenAI is a fair comparison.

    python scripts/eval_feedback.py                       # LLM_PROVIDER from .env
    LLM_PROVIDER=openai python scripts/eval_feedback.py   # same cases on OpenAI
    python scripts/eval_feedback.py --case A --case D     # some cases only

Prints PASS/FAIL and seconds for every checked turn, then a summary. Exit code 1 when
a check fails. Each run costs a few LLM calls (at most one per turn).
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.core.env import load_repo_env

load_repo_env()

from app.agent import feedback_eval, llm
from app.agent.deps import AgentDeps
from app.agent.graph import RealAgent
from app.finance.service import RealFinance
from app.services.fakes import FakeLeadStore, FakeListingRepoWithPlans, FakeRag


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--case", action="append", help="case id to run (default: all)")
    args = ap.parse_args()

    try:
        provider, _key, _base, model = llm._get_provider_config()
    except llm.LLMError as exc:
        print(f"LLM not configured: {exc}")
        return 2
    print(f"provider={provider} model={model}")

    cases = [c for c in feedback_eval.load_cases() if not args.case or c["id"] in args.case]
    agent = RealAgent(AgentDeps(repo=FakeListingRepoWithPlans(), finance=RealFinance(),
                                rag=FakeRag(), lead_store=FakeLeadStore()))
    run = uuid.uuid4().hex[:6]
    checked = passed = 0
    seconds: list[float] = []
    for case in cases:
        print(f"\n[{case['id']}] {case['title']}")
        try:
            results = feedback_eval.run_case(agent, case, f"eval-{run}-{case['id']}")
        except llm.LLMRateLimitError:
            print("  rate limited: try again in a minute")
            return 2
        for r in results:
            seconds.append(r.seconds)
            if not r.checked:
                print(f"  ....  {r.seconds:5.2f}s  {r.say}")
                continue
            checked += 1
            passed += r.passed
            status = "PASS" if r.passed else "FAIL"
            print(f"  {status}  {r.seconds:5.2f}s  {r.say}")
            for problem in r.problems:
                print(f"          - {problem}")

    total = sum(seconds)
    mean = total / len(seconds) if seconds else 0.0
    worst = max(seconds) if seconds else 0.0
    print(f"\n{passed}/{checked} checked turns passed | {len(seconds)} turns, "
          f"{mean:.2f}s mean, {worst:.2f}s max, {total:.1f}s total "
          f"({provider} {model}, LLM_PROVIDER={os.getenv('LLM_PROVIDER') or 'gemini'})")
    return 0 if passed == checked else 1


if __name__ == "__main__":
    raise SystemExit(main())
