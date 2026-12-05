"""Benchmark cache performance for RAG search.

Runs 20 distinct queries x 10 repeats, measures p50/p95 for cold vs warm cache.
Prints a table suitable for PR description.

Usage (from repo root, with USE_REAL_RAG=1 or 0):
    python scripts/bench_cache.py
    python scripts/bench_cache.py --fake  # adds 150ms delay to fake store
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.core.env import load_repo_env

load_repo_env()  # repo-root .env; variables already set win

from app.rag.search import get_rag


# 20 diverse queries covering different topics
QUERIES = [
    "الشيخ زايد مناسبة للعائلات؟",
    "سوديك شركة مقيدة في البورصة؟",
    "كورنيش النيل في المعادي",
    "مشروعات في التجمع الخامس",
    "أسعار الشقق في 6 أكتوبر",
    "مطاعم ومقاهي في مدينتي",
    "النقل العام في العاصمة الإدارية",
    "مساحات الوحدات في أرمادا",
    "المدارس في الشيخ زايد",
    "تاريخ شركة طلعت مصطفى",
    "مشروعات على البحر",
    "الكمبوندات المغلقة في القاهرة الجديدة",
    "أنظمة السداد المرنة",
    "الخدمات في كمبوند سوان ليك",
    "موقع إعمار في القاهرة",
    "مساحات خضراء في المشروعات",
    "فيلات للبيع في الساحل الشمالي",
    "استثمار عقاري طويل الأجل",
    "شركات التطوير الكبرى",
    "أماكن ترفيهية للأطفال",
]


def benchmark(fake_delay: bool = False) -> dict:
    """Run benchmark: cold queries first, then 10 repeats of same queries."""
    
    # Patch fake store to add delay if requested
    if fake_delay:
        import app.rag.store
        original_search = app.rag.store.InMemoryStore.search
        
        def delayed_search(self, *args, **kwargs):
            time.sleep(0.150)  # 150ms artificial delay
            return original_search(self, *args, **kwargs)
        
        app.rag.store.InMemoryStore.search = delayed_search
    
    rag = get_rag()
    
    # Cold run: each query once
    print("Running cold queries (cache miss)...")
    cold_times = []
    for q in QUERIES:
        start = time.perf_counter()
        rag.search(q, k=4)
        elapsed = time.perf_counter() - start
        cold_times.append(elapsed * 1000)  # convert to ms
    
    # Warm runs: repeat same queries 10 times
    print("Running warm queries (cache hit expected)...")
    warm_times = []
    for _ in range(10):
        for q in QUERIES:
            start = time.perf_counter()
            rag.search(q, k=4)
            elapsed = time.perf_counter() - start
            warm_times.append(elapsed * 1000)
    
    return {
        "cold_p50": statistics.median(cold_times),
        "cold_p95": statistics.quantiles(cold_times, n=20)[18],  # 95th percentile
        "warm_p50": statistics.median(warm_times),
        "warm_p95": statistics.quantiles(warm_times, n=20)[18],
    }


def print_table(results: dict) -> None:
    """Print benchmark results as markdown table."""
    print("\n## Cache Benchmark Results\n")
    print("| Metric | Cold (ms) | Warm (ms) | Improvement |")
    print("|--------|-----------|-----------|-------------|")
    
    p50_cold = results["cold_p50"]
    p50_warm = results["warm_p50"]
    p50_improvement = (p50_cold - p50_warm) / p50_cold * 100
    
    p95_cold = results["cold_p95"]
    p95_warm = results["warm_p95"]
    p95_improvement = (p95_cold - p95_warm) / p95_cold * 100
    
    print(f"| p50    | {p50_cold:7.1f}   | {p50_warm:7.1f}   | {p50_improvement:5.1f}%     |")
    print(f"| p95    | {p95_cold:7.1f}   | {p95_warm:7.1f}   | {p95_improvement:5.1f}%     |")
    print()
    print(f"**Setup:** {len(QUERIES)} distinct queries × 10 repeats = {len(QUERIES) * 10} warm lookups")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--fake", action="store_true", help="add 150ms delay to fake store")
    args = ap.parse_args()
    
    results = benchmark(fake_delay=args.fake)
    print_table(results)
    
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
