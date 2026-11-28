import time

import matplotlib
matplotlib.use("Agg")  # no GUI window: the chart is only saved to a file, and Flask runs this off the main thread
import matplotlib.pyplot as plt
import pandas as pd

from data_manager import DataManager

# Marks the temporary MongoDB documents so cleanup removes exactly the ones made here
BENCH_TAG = "BENCHMARK / TEMPORARY"


def timed_ms(action):
    start = time.perf_counter()
    action()
    return (time.perf_counter() - start) * 1000


def time_sql(sql, params=None):
    # The connection is opened before the timer starts, because pymongo also
    # reuses an open connection and we want to compare the queries themselves
    conn = DataManager.get_pg_connection()
    try:
        return timed_ms(lambda: pd.read_sql(sql, conn, params=params))
    finally:
        conn.close()


def average(times):
    return round(sum(times) / len(times), 2)


def bench_revenue_doc(i):
    # Carries every field the collection's JSON-schema validator requires,
    # otherwise Atlas rejects the write and the benchmark stops
    return {
        "video_id": f"bench_{i:04d}",
        "channel_id": 0,
        "category_id": 99,
        "creator_tier": "small",
        "data_source": BENCH_TAG,
        "monetization": {"status": "not_monetized", "reason": "benchmark"},
        "revenue_by_country": [],
        "revenue_summary": {
            "total_gross_usd": 0,
            "total_creator_usd": 0,
            "total_claimant_usd": 0,
            "total_sponsorship_usd": 0,
            "basis": "benchmark",
            "formula": "benchmark",
            "is_synthetic": True,
        },
    }


def remove_bench_rows(mongo_col):
    conn = DataManager.get_pg_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM Category WHERE category_id BETWEEN 990 AND 999 "
                "AND category_name LIKE 'Test Bench %';"
            )
        conn.commit()
    finally:
        conn.close()
    mongo_col.delete_many({"data_source": BENCH_TAG})


def run_benchmarks(iterations=50):
    print(f"[*] Starting SQL vs. NoSQL Benchmark ({iterations} iterations per test)...")

    # Use a video that really exists so the lookups do real work
    conn = DataManager.get_pg_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT video_id FROM Video LIMIT 1;")
            row = cur.fetchone()
    finally:
        conn.close()
    test_vid = row[0] if row else "test_id_001"

    mongo_col = DataManager.get_mongo_collection("revenue")
    results = []

    def record(scenario, sql_times, nosql_times):
        results.append({
            "Scenario": scenario,
            "PostgreSQL (ms)": average(sql_times),
            "MongoDB (ms)": average(nosql_times),
        })

    print("[1/4] Running Point Lookup Benchmark...")
    sql_times, nosql_times = [], []
    for _ in range(iterations):
        sql_times.append(time_sql("SELECT * FROM Video WHERE video_id = %s;", (test_vid,)))
        nosql_times.append(timed_ms(lambda: mongo_col.find_one({"video_id": test_vid})))
    record("1. Point Lookup (Single ID)", sql_times, nosql_times)

    print("[2/4] Running Filtered Query Benchmark...")
    sql_times, nosql_times = [], []
    for _ in range(iterations):
        sql_times.append(time_sql("SELECT * FROM Video WHERE tag_count > 10 LIMIT 100;"))
        # list() forces the cursor to actually fetch the documents
        nosql_times.append(timed_ms(lambda: list(mongo_col.find({"creator_tier": "large"}).limit(100))))
    record("2. Filtered Range Scan", sql_times, nosql_times)

    print("[3/4] Running Aggregation Benchmark...")
    sql_agg = """
        SELECT c.category_name, COUNT(v.video_id) AS total_videos, AVG(tr.views) AS avg_views
        FROM Video v
        JOIN Category c ON v.category_id = c.category_id
        JOIN Trending_Record tr ON v.video_id = tr.video_id
        GROUP BY c.category_name;
    """
    mongo_agg = [
        {"$unwind": "$revenue_by_country"},
        {"$group": {
            "_id": "$revenue_by_country.country_code",
            "total_estimated_revenue": {"$sum": "$revenue_by_country.estimated_gross_usd"},
        }},
    ]
    sql_times, nosql_times = [], []
    for _ in range(iterations):
        sql_times.append(time_sql(sql_agg))
        nosql_times.append(timed_ms(lambda: list(mongo_col.aggregate(mongo_agg))))
    record("3. Aggregation (Join vs $unwind)", sql_times, nosql_times)

    print("[4/4] Running Batch Upsert Benchmark...")
    sql_batch = [{"category_id": 990 + i, "category_name": f"Test Bench {i}"} for i in range(10)]
    mongo_batch = [bench_revenue_doc(i) for i in range(10)]
    sql_times, nosql_times = [], []
    try:
        # Writes are slower, so this test runs fewer rounds than the reads
        for _ in range(max(5, iterations // 5)):
            sql_times.append(timed_ms(lambda: DataManager.upsert_postgres("Category", sql_batch)))
            nosql_times.append(timed_ms(lambda: DataManager.upsert_revenue(mongo_batch)))
    finally:
        # Runs even if a write fails, so test rows never stay in the real tables
        remove_bench_rows(mongo_col)
    record("4. Batch Upsert (10 items)", sql_times, nosql_times)

    df_results = pd.DataFrame(results)
    print("\n================== BENCHMARK SUMMARY (Avg Latency in ms) ==================")
    print(df_results.to_string(index=False))
    print("===========================================================================\n")

    generate_chart(df_results)
    return df_results


def generate_chart(df):
    plt.style.use("ggplot")
    fig, ax = plt.subplots(figsize=(10, 5))

    x = range(len(df))
    width = 0.35
    sql_bars = ax.bar([i - width / 2 for i in x], df["PostgreSQL (ms)"], width,
                      label="PostgreSQL (AWS RDS)", color="#007acc")
    mongo_bars = ax.bar([i + width / 2 for i in x], df["MongoDB (ms)"], width,
                        label="MongoDB Atlas", color="#13aa52")

    ax.set_ylabel("Average Latency (Milliseconds - Lower is Better)")
    ax.set_title("Database Performance Benchmark: PostgreSQL vs MongoDB Atlas", fontweight="bold")
    ax.set_xticks(x)
    ax.set_xticklabels(df["Scenario"], rotation=15, ha="right")
    ax.legend()

    # Write the value above each bar so the chart can be read without the table
    for bar in list(sql_bars) + list(mongo_bars):
        height = bar.get_height()
        ax.annotate(f"{height:.1f}ms",
                    xy=(bar.get_x() + bar.get_width() / 2, height),
                    xytext=(0, 3), textcoords="offset points",
                    ha="center", va="bottom", fontsize=9)

    plt.tight_layout()
    output_path = "benchmark_results.png"
    plt.savefig(output_path, dpi=300)
    plt.close(fig)
    print(f"[✓] Benchmark comparison chart saved to: {output_path}")


if __name__ == "__main__":
    run_benchmarks(iterations=30)
