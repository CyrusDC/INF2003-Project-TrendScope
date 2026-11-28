import time
import json
import random
import pandas as pd
import matplotlib.pyplot as plt
import pymongo
from psycopg2.extras import execute_values
from dotenv import load_dotenv
from data_manager import DataManager

load_dotenv()

CREATE_MONGO_INDEXES = True


def extract_pg_server_ms(cur, sql, params=None):
    """Runs EXPLAIN (ANALYZE, FORMAT JSON) and returns server-side Execution Time (ms)."""
    cur.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) {sql}", params)
    plan = cur.fetchone()[0]
    if isinstance(plan, str):
        plan = json.loads(plan)
    return float(plan[0]["Execution Time"])


def extract_mongo_server_ms(explain_doc):
    """Extracts server-side executionTimeMillis from MongoDB explain output."""
    if "executionStats" in explain_doc:
        return float(explain_doc["executionStats"].get("executionTimeMillis", 0))
    if "stages" in explain_doc:
        estimates = [
            s.get("executionTimeMillisEstimate", 0)
            for s in explain_doc["stages"]
            if "executionTimeMillisEstimate" in s
        ]
        if estimates:
            return float(max(estimates))
        first = explain_doc["stages"][0].get("$cursor", {}).get("executionStats", {})
        return float(first.get("executionTimeMillis", 0))
    return 0.0


def run_fair_benchmarks(iterations=30):
    print(f"[*] Starting Fair Benchmark ({iterations} iterations per read test)...")

    conn = DataManager.get_pg_connection()
    cur = conn.cursor()

    mongo_col = DataManager.get_mongo_collection("revenue")
    mongo_db = mongo_col.database

    # Fetch shared video_ids and category_ids that exist in BOTH databases
    all_docs = list(mongo_col.find({}, {"_id": 0, "video_id": 1, "category_id": 1}))
    all_vids = [d["video_id"] for d in all_docs if "video_id" in d]
    all_cats = sorted({int(d["category_id"]) for d in all_docs if d.get("category_id") is not None})

    sample_vids = random.sample(all_vids, min(100, len(all_vids)))
    sample_cats = all_cats[:4]  # Top 4 categories for a multi-hundred-row filtered sort
    print(f"[*] Using {len(sample_vids)} shared video_ids and categories {sample_cats}")

    if CREATE_MONGO_INDEXES:
        mongo_col.create_index("video_id")
        mongo_col.create_index("category_id")

    read_results = []
    e2e_results = []
    proj = {"_id": 0, "video_id": 1, "channel_id": 1, "category_id": 1}

    # ------------------------------------------------------------------
    # WORKLOAD 1: Indexed Multi-ID Lookup (100 videos via IN / $in)
    # ------------------------------------------------------------------
    print("[1/4] Running Indexed ID Lookup (100 videos)...")
    pg_srv, mg_srv, pg_e2e, mg_e2e = [], [], [], []
    sql_1 = "SELECT video_id, channel_id, category_id FROM Video WHERE video_id IN %s;"
    vids_tuple = tuple(sample_vids)

    for _ in range(iterations):
        pg_srv.append(extract_pg_server_ms(cur, sql_1, (vids_tuple,)))
        exp = mongo_db.command({
            "explain": {"find": "revenue", "filter": {"video_id": {"$in": sample_vids}}, "projection": proj},
            "verbosity": "executionStats"
        })
        mg_srv.append(extract_mongo_server_ms(exp))

        t0 = time.perf_counter()
        cur.execute(sql_1, (vids_tuple,))
        cur.fetchall()
        pg_e2e.append((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        list(mongo_col.find({"video_id": {"$in": sample_vids}}, proj))
        mg_e2e.append((time.perf_counter() - t0) * 1000)

    read_results.append({
        "Workload": "1. Indexed Lookup\n(100 video_ids)",
        "PostgreSQL (ms)": round(sum(pg_srv) / len(pg_srv), 2),
        "MongoDB (ms)": round(sum(mg_srv) / len(mg_srv), 2),
    })
    e2e_results.append({
        "Workload": "1. Indexed Lookup\n(100 video_ids)",
        "PostgreSQL (ms)": round(sum(pg_e2e) / len(pg_e2e), 1),
        "MongoDB (ms)": round(sum(mg_e2e) / len(mg_e2e), 1),
    })

    # ------------------------------------------------------------------
    # WORKLOAD 2: Indexed Filtered & Sorted Scan (250 rows)
    # ------------------------------------------------------------------
    print("[2/4] Running Filtered + Sorted Scan (250 rows)...")
    pg_srv, mg_srv, pg_e2e, mg_e2e = [], [], [], []
    sql_2 = """
        SELECT video_id, channel_id, category_id
        FROM Video
        WHERE category_id IN %s
        ORDER BY channel_id DESC
        LIMIT 250;
    """
    cats_tuple = tuple(sample_cats)

    for _ in range(iterations):
        pg_srv.append(extract_pg_server_ms(cur, sql_2, (cats_tuple,)))
        exp = mongo_db.command({
            "explain": {
                "find": "revenue",
                "filter": {"category_id": {"$in": sample_cats}},
                "projection": proj,
                "sort": {"channel_id": -1},
                "limit": 250
            },
            "verbosity": "executionStats"
        })
        mg_srv.append(extract_mongo_server_ms(exp))

        t0 = time.perf_counter()
        cur.execute(sql_2, (cats_tuple,))
        cur.fetchall()
        pg_e2e.append((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        list(mongo_col.find({"category_id": {"$in": sample_cats}}, proj).sort("channel_id", -1).limit(250))
        mg_e2e.append((time.perf_counter() - t0) * 1000)

    read_results.append({
        "Workload": "2. Filtered + Sort\n(250 rows)",
        "PostgreSQL (ms)": round(sum(pg_srv) / len(pg_srv), 2),
        "MongoDB (ms)": round(sum(mg_srv) / len(mg_srv), 2),
    })
    e2e_results.append({
        "Workload": "2. Filtered + Sort\n(250 rows)",
        "PostgreSQL (ms)": round(sum(pg_e2e) / len(pg_e2e), 1),
        "MongoDB (ms)": round(sum(mg_e2e) / len(mg_e2e), 1),
    })

    # ------------------------------------------------------------------
    # WORKLOAD 3: Identical Aggregation (Count Videos per Category)
    # ------------------------------------------------------------------
    print("[3/4] Running Group-By Aggregation...")
    pg_srv, mg_srv, pg_e2e, mg_e2e = [], [], [], []
    sql_3 = """
        SELECT category_id, COUNT(*) AS total_videos
        FROM Video
        GROUP BY category_id
        ORDER BY total_videos DESC;
    """
    mongo_pipe = [
        {"$group": {"_id": "$category_id", "total_videos": {"$sum": 1}}},
        {"$sort": {"total_videos": -1}}
    ]

    for _ in range(iterations):
        pg_srv.append(extract_pg_server_ms(cur, sql_3))
        exp = mongo_db.command({
            "explain": {"aggregate": "revenue", "pipeline": mongo_pipe, "cursor": {}},
            "verbosity": "executionStats"
        })
        mg_srv.append(extract_mongo_server_ms(exp))

        t0 = time.perf_counter()
        cur.execute(sql_3)
        cur.fetchall()
        pg_e2e.append((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        list(mongo_col.aggregate(mongo_pipe))
        mg_e2e.append((time.perf_counter() - t0) * 1000)

    read_results.append({
        "Workload": "3. Aggregation\n(COUNT by category)",
        "PostgreSQL (ms)": round(sum(pg_srv) / len(pg_srv), 2),
        "MongoDB (ms)": round(sum(mg_srv) / len(mg_srv), 2),
    })
    e2e_results.append({
        "Workload": "3. Aggregation\n(COUNT by category)",
        "PostgreSQL (ms)": round(sum(pg_e2e) / len(pg_e2e), 1),
        "MongoDB (ms)": round(sum(mg_e2e) / len(mg_e2e), 1),
    })

    # ------------------------------------------------------------------
    # WORKLOAD 4: Single-Round-Trip Batch Upsert (100 identical rows)
    # ------------------------------------------------------------------
    print("[4/4] Running Single-Round-Trip Batch Upsert (100 items)...")
    cur.execute("""
        CREATE TEMP TABLE bench_temp (
            video_id VARCHAR(11) PRIMARY KEY,
            channel_id INT,
            category_id INT
        );
    """)
    conn.commit()

    temp_col = mongo_db["bench_temp"]
    temp_col.create_index("video_id", unique=True)

    batch_rows = [(f"bench_{i:05d}", i, i % 15 + 1) for i in range(100)]
    batch_docs = [
        {"video_id": f"bench_{i:05d}", "channel_id": i, "category_id": i % 15 + 1}
        for i in range(100)
    ]

    pg_write_e2e, mg_write_e2e = [], []
    upsert_sql = """
        INSERT INTO bench_temp (video_id, channel_id, category_id)
        VALUES %s
        ON CONFLICT (video_id) DO UPDATE
        SET channel_id = EXCLUDED.channel_id, category_id = EXCLUDED.category_id;
    """

    for _ in range(15):
        t0 = time.perf_counter()
        execute_values(cur, upsert_sql, batch_rows)
        conn.commit()
        pg_write_e2e.append((time.perf_counter() - t0) * 1000)

        ops = [
            pymongo.UpdateOne({"video_id": d["video_id"]}, {"$set": d}, upsert=True)
            for d in batch_docs
        ]
        t0 = time.perf_counter()
        temp_col.bulk_write(ops, ordered=False)
        mg_write_e2e.append((time.perf_counter() - t0) * 1000)

    e2e_results.append({
        "Workload": "4. Batch Upsert\n(100 rows, 1 trip)",
        "PostgreSQL (ms)": round(sum(pg_write_e2e) / len(pg_write_e2e), 1),
        "MongoDB (ms)": round(sum(mg_write_e2e) / len(mg_write_e2e), 1),
    })

    temp_col.drop()
    cur.close()
    conn.close()

    df_srv = pd.DataFrame(read_results)
    df_e2e = pd.DataFrame(e2e_results)

    print("\n================ SERVER-SIDE EXECUTION TIME (ms) ================")
    print(df_srv.to_string(index=False))
    print("\n================= END-TO-END LATENCY (ms) =======================")
    print(df_e2e.to_string(index=False))
    print("=================================================================\n")

    plot_results(df_srv, df_e2e)


def plot_results(df_srv, df_e2e):
    plt.style.use("ggplot")
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.5, 5.2))

    for ax, df, title in [
        (ax1, df_srv, "Server-Side Execution Time (EXPLAIN)"),
        (ax2, df_e2e, "End-to-End Client Latency (Includes Network)")
    ]:
        x = range(len(df))
        w = 0.35
        pg_vals = df["PostgreSQL (ms)"].tolist()
        mg_vals = df["MongoDB (ms)"].tolist()

        # Give 0ms values a tiny visible bar height so they never vanish on the chart
        pg_heights = [v if v > 0 else 0.05 for v in pg_vals]
        mg_heights = [v if v > 0 else 0.05 for v in mg_vals]

        b1 = ax.bar([i - w / 2 for i in x], pg_heights, w, label="PostgreSQL (AWS RDS)", color="#007acc")
        b2 = ax.bar([i + w / 2 for i in x], mg_heights, w, label="MongoDB Atlas", color="#13aa52")
        ax.set_title(title, fontweight="bold")
        ax.set_ylabel("Avg Time (ms — Lower is Better)")
        ax.set_xticks(x)
        ax.set_xticklabels(df["Workload"], fontsize=9)
        ax.set_ylim(0, max(pg_heights + mg_heights) * 1.18)
        ax.legend()

        for bar, raw_val in zip(list(b1) + list(b2), pg_vals + mg_vals):
            h = bar.get_height()
            if raw_val == 0:
                label = "<1.0ms"
            elif ax is ax1:
                label = f"{raw_val:.2f}ms"
            else:
                label = f"{raw_val:.1f}ms"

            ax.annotate(label, xy=(bar.get_x() + bar.get_width() / 2, h),
                        xytext=(0, 3), textcoords="offset points",
                        ha="center", va="bottom", fontsize=8)

    plt.tight_layout()
    plt.savefig("benchmark_fair_results.png", dpi=300)
    print("[✓] Saved dual chart to benchmark_fair_results.png")


if __name__ == "__main__":
    run_fair_benchmarks(iterations=30)