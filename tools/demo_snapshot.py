"""Save the demo database and put it back, so a review session can be repeated from the same state.

`restore` replaces the whole database with the saved copy: everything entered since `save` is lost.
It is therefore limited to demo databases: KKOTSUNI_DEV_AUTH=true and the demo notice
(system_setting DEMO_NOTICE, written by tools/prepare_demo_data.py) must both be present.
The copy lives next to the database as "<database>_demo_snapshot". Stop the app server first, or
its sessions are disconnected.

    python tools/demo_snapshot.py save              # report only
    python tools/demo_snapshot.py save --apply
    python tools/demo_snapshot.py restore           # report only
    python tools/demo_snapshot.py restore --apply
"""

import sys
from urllib.parse import urlsplit, urlunsplit

import psycopg
from psycopg import sql

from kkotsuni.app.errors import BusinessError
from kkotsuni.app.settings import Settings

SUFFIX = "_demo_snapshot"
SUMMARY = """SELECT (SELECT string_agg(status||' '||n, ', ' ORDER BY status)
                     FROM (SELECT status,count(*) AS n FROM order_hdr GROUP BY status) s) AS orders,
                    (SELECT count(*) FROM ship_order) AS ship_orders,
                    (SELECT string_agg(status||' '||n, ', ' ORDER BY status)
                     FROM (SELECT status,count(*) AS n FROM invoice_hdr GROUP BY status) s) AS invoices,
                    (SELECT count(*) FROM work_note) AS notes"""


def database_name(url):
    name = urlsplit(url).path.lstrip("/")
    if not name:
        raise BusinessError("KKOTSUNI_DATABASE_URL에 데이터베이스 이름이 없습니다")
    return name


def with_database(url, name):
    parts = urlsplit(url)
    return urlunsplit(parts._replace(path="/" + name))


def snapshot_name(url):
    return database_name(url) + SUFFIX


def check_demo(settings, notice):
    if not settings.dev_auth:
        raise BusinessError("시연 DB 전용입니다: KKOTSUNI_DEV_AUTH=true 환경에서만 실행할 수 있습니다")
    if database_name(settings.database_url).endswith(SUFFIX):
        raise BusinessError("저장본 자체를 대상으로 실행할 수 없습니다")
    if not notice:
        raise BusinessError("시연용 안내(DEMO_NOTICE)가 없는 DB입니다. 시연용으로 준비한 DB에서만 실행합니다")


def one(url, query):
    with psycopg.connect(url, autocommit=True, connect_timeout=5) as conn:
        return conn.execute(query).fetchone()


def exists(admin_url, name):
    with psycopg.connect(admin_url, autocommit=True, connect_timeout=5) as conn:
        return bool(conn.execute("SELECT 1 FROM pg_database WHERE datname=%s", (name,)).fetchone())


def summary(url):
    orders, ship_orders, invoices, notes = one(url, SUMMARY)
    return f"수주 {orders or '0'} · 출고지시 {ship_orders} · 거래명세서 {invoices or '0'} · Note {notes}"


def copy(admin_url, source, target):
    """Replace `target` with a copy of `source`. Sessions on either database are disconnected."""
    with psycopg.connect(admin_url, autocommit=True, connect_timeout=5) as conn:
        conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = ANY(%s) AND pid<>pg_backend_pid()",
            ([source, target],),
        )
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(target)))
        conn.execute(
            sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(sql.Identifier(target), sql.Identifier(source))
        )


def run(settings, action, apply):
    if action not in ("save", "restore"):
        raise BusinessError("save 또는 restore 중 하나를 지정하세요")
    url = settings.database_url
    name, saved = database_name(url), snapshot_name(url)
    admin_url = with_database(url, "postgres")
    notice = one(url, "SELECT value FROM system_setting WHERE key='DEMO_NOTICE'")
    check_demo(settings, notice and notice[0])
    has_saved = exists(admin_url, saved)
    print(f"현재 {name}: {summary(url)}")
    if has_saved:
        print(f"저장본 {saved}: {summary(with_database(url, saved))}")
    if action == "restore" and not has_saved:
        raise BusinessError(f"저장본이 없습니다: 먼저 save --apply 로 {saved} 를 만드세요")
    plan = (
        f"{name} 의 지금 상태를 {saved} 로 저장합니다" + (" (기존 저장본을 덮어씁니다)" if has_saved else "")
        if action == "save"
        else f"{name} 을 {saved} 상태로 되돌립니다. 저장 이후 입력한 내용은 모두 사라집니다"
    )
    if not apply:
        print(f"DRY-RUN: {plan}. --apply 를 붙이면 실행합니다.")
        return False
    copy(admin_url, *((name, saved) if action == "save" else (saved, name)))
    print(f"완료: {plan}.")
    print(f"현재 {name}: {summary(url)}")
    return True


if __name__ == "__main__":
    try:
        run(Settings(), sys.argv[1] if len(sys.argv) > 1 else "", "--apply" in sys.argv)
    except BusinessError as exc:
        sys.exit(str(exc))
