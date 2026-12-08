"""PostgreSQL connection. Uses the libpq service 'mca' (~/.pg_service.conf) and ~/.pgpass: no credentials in code."""
import os
import psycopg

DEFAULT = os.environ.get("MCA_PG", "service=mca")


def connect(conninfo: str = DEFAULT) -> psycopg.Connection:
    return psycopg.connect(conninfo, options="-c statement_timeout=600000")   # 10 min safety cap
