"""Bounded build history for both test dashboards."""

PAGE_SIZE = 10


def result_page(conn, current, page, hashes=None):
    offset = max(0, page) * PAGE_SIZE
    builds = [] if offset else [current]
    rows = conn.execute(
        "SELECT build_id FROM results WHERE build_id <> ? GROUP BY build_id "
        "ORDER BY MAX(started_at) DESC, build_id DESC LIMIT ? OFFSET ?",
        (current, PAGE_SIZE + 1 - len(builds), max(0, offset - 1)),
    )
    builds.extend(row["build_id"] for row in rows)
    has_more = len(builds) > PAGE_SIZE
    builds   = builds[:PAGE_SIZE]
    fields   = ", ".join("?" for _ in builds)
    extra = ", case_hash" if hashes is not None else ""
    rows     = conn.execute(
        f"SELECT test_id, build_id, status, finished_at{extra} FROM results WHERE build_id IN ({fields})", builds,
    )
    return builds, has_more, {
        (row["test_id"], row["build_id"]): row for row in rows
        if hashes is None or row["build_id"] != current or hashes.get(row["test_id"]) == row["case_hash"]
    }
