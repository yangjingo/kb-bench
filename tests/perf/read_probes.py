"""串行审计 SQL 取回行数与契约。使用单独引擎，不干扰耗时及分配测量。"""

import hashlib
import json
import sqlite3

from sqlalchemy import create_engine, event

import read_paths_bench as bench


class Cursor(sqlite3.Cursor):
    rows = 0

    def fetchall(self):
        batch = super().fetchall()
        self.rows += len(batch)
        return batch

    def fetchmany(self, *args):
        batch = super().fetchmany(*args)
        self.rows += len(batch)
        return batch

    def fetchone(self):
        row = super().fetchone()
        self.rows += row is not None
        return row


class Connection(sqlite3.Connection):
    def cursor(self):
        return super().cursor(Cursor)


def probe(url, scale, mixed=False):
    """固定夹具与双租户变体分别运行。保存每条 SQL 返回的行数，不记录身份和答卷。"""
    engine = create_engine(url, connect_args={"factory": Connection})
    cursors, audit = [], {}

    def check(name, request):
        cursors.clear()
        response = request()
        assert response.status_code == 200, (name, response.text[:200])
        body = response.json()
        items = body.get("items", body.get("examples"))
        audit[name] = {
            "sql": len(cursors), "rows_per_sql": [c.rows for c in cursors], "items": len(items),
            "sha256": hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
        }
        return items

    try:
        if mixed:
            bench.seed(engine, 4, 2, True, edge_cases=True)
        client = bench.build_client(engine)
        event.listen(engine, "after_cursor_execute", lambda conn, cursor, *_: cursors.append(cursor))
        data = {name: check(name, request) for name, request in bench.make_requests(client).items()}
        if mixed:
            assert {r["submission_id"] for r in data["review"]} == {f"sub_pending_0_{i}" for i in (0, 1, 3)}
            assert {r["assessment_set_id"] for r in data["entries"]} == {
                f"{prefix}_sub_verified_{tenant}_{index}"
                for tenant in (0, 1) for index, prefix in ((0, "new"), (1, "asmt"))
            }
            boards = "/api/v2/leaderboards"
            auth = {"X-Api-Token": "perf-tenant-reader"}
            assert not check("empty", lambda: client.get(boards + "?profile=absent"))
            assert not check("anonymous", lambda: client.get(boards + "?profile=certified"))
            hidden, = check("private_groups", lambda: client.get(boards + "?profile=certified", headers=auth))
            path = f"{boards}/{hidden['board_id']}/entries"
            row, = check("private_entries", lambda: client.get(path, headers=auth))
            assert row["submission_id"] == "sub_verified_0_2"
            assert client.get(path).status_code == 404
        else:
            assert len(data["groups"]) == 1 and len(data["entries"]) == min(scale, 20)
        return audit
    finally:
        engine.dispose()
