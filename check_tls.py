import os, ssl, socket
from dotenv import load_dotenv
import psycopg2, pymongo

load_dotenv()

# PostgreSQL (AWS RDS)
pg = psycopg2.connect(host=os.getenv("PG_HOST"), port=os.getenv("PG_PORT"),
                      dbname=os.getenv("PG_DBNAME"), user=os.getenv("PG_USER"),
                      password=os.getenv("PG_PASSWORD"), sslmode="require")
cur = pg.cursor()
cur.execute("SELECT ssl, version, cipher FROM pg_stat_ssl WHERE pid = pg_backend_pid()")
ssl_on, version, cipher = cur.fetchone()
print("PostgreSQL (AWS RDS)")
print(f"  Encrypted: {ssl_on} | Protocol: {version} | Cipher: {cipher}")
pg.close()

# MongoDB Atlas
client = pymongo.MongoClient(os.getenv("MONGO_URI"), tls=True)
client.admin.command("ping")
host, port = client.address
with socket.create_connection((host, port), timeout=10) as s:
    with ssl.create_default_context().wrap_socket(s, server_hostname=host) as t:
        print("MongoDB Atlas")
        print(f"  Encrypted: True | Protocol: {t.version()} | Cipher: {t.cipher()[0]}")
client.close()