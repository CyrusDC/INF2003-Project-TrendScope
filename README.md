# TrendScope: YouTube Trending Analytics

INF2003 Database Systems, Group 058 (Singapore Institute of Technology)

TrendScope is a Flask web app for exploring YouTube trending-video data. It uses two databases, each for the job it suits best:

- **PostgreSQL (AWS RDS)** stores the structured, related data: channels, categories, videos and their trending records.
- **MongoDB Atlas** stores the flexible, nested revenue documents and runs analytics with aggregation pipelines.

## Features

**Relational (PostgreSQL)**
- Normalised schema (BCNF) with primary and foreign keys: one channel has many videos, one category has many videos, and one video has many trending records.
- Admin-only CRUD for videos.
- Fast keyword search on video titles, using a GIN trigram index (`pg_trgm`).
- Analytical SQL queries for the dashboard (aggregates, grouping and joins).

**Non-relational (MongoDB)**
- A revenue collection checked by a `$jsonSchema` validator.
- CRUD on revenue documents.
- Aggregation pipelines (`$unwind`, `$group`, `$sum`, `$avg`) that summarise estimated revenue by country and by video.

**Security**
- Two roles, viewer and admin, checked on every protected page. Viewers cannot reach the CRUD pages, even by typing the URL.
- All credentials are kept in a `.env` file that is excluded from Git.
- Both database connections are encrypted with TLS (`sslmode="require"` for PostgreSQL, and `tls=True` with `mongodb+srv` for MongoDB).

**Performance**
- `benchmark.py` compares PostgreSQL and MongoDB on equivalent operations and saves the results as a chart.

## Project structure

```
app.py              Flask routes and login/role checks
logic_manager.py    Business logic and queries
data_manager.py     Database connections (PostgreSQL + MongoDB, TLS)
benchmark.py        PostgreSQL vs MongoDB benchmark
check_tls.py        Confirms both connections are encrypted
templates/          HTML pages (Jinja2)
static/js/          Front-end scripts
```

## Setup

1. Install Python 3.10 or later, then install the dependencies:
   ```
   pip install -r requirements.txt
   ```
2. Create a `.env` file in the project folder:
   ```
   PG_HOST=your-rds-endpoint
   PG_PORT=5432
   PG_DBNAME=youtube_db
   PG_USER=your-user
   PG_PASSWORD=your-password
   MONGO_URI=mongodb+srv://user:password@cluster.mongodb.net/
   MONGO_DB=youtube_db
   SECRET_KEY=any-long-random-string
   ADMIN_USERNAME=admin
   ADMIN_PASSWORD=choose-a-password
   VIEWER_USERNAME=viewer
   VIEWER_PASSWORD=choose-a-password
   ```
3. Run the app:
   ```
   python app.py
   ```
   Then open http://127.0.0.1:5000 and log in as either the admin or the viewer.

Optional:
- `python check_tls.py` prints the TLS version and cipher used by each database connection.
- `python benchmark.py` runs the performance comparison.

## Tech stack

Python, Flask, Jinja2, psycopg2, PyMongo, pandas, matplotlib, python-dotenv, PostgreSQL (AWS RDS), MongoDB Atlas, Git and GitHub.
