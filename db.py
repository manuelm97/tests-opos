from __future__ import annotations

import random
import sqlite3
import unicodedata
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "oposiciones.db"

TEST_MODES: dict[str, dict[str, Any]] = {
    "corto": {
        "label": "Test Corto",
        "description": "15 preguntas aleatorias mezcladas para repaso rápido.",
        "default_questions": 15,
        "default_minutes": 15,
        "default_penalty": False,
    },
    "similar": {
        "label": "Test Similar",
        "description": "50 preguntas aleatorias mezcladas (formato medio de entrenamiento).",
        "default_questions": 50,
        "default_minutes": 60,
        "default_penalty": True,
    },
    "simulacro": {
        "label": "Simulacro Oficial C1.2003",
        "description": "100 preguntas aleatorias mezcladas, 120 minutos y penalización oficial de fallos.",
        "default_questions": 100,
        "default_minutes": 120,
        "default_penalty": True,
    },
    "personalizado": {
        "label": "Test Personalizado",
        "description": "Configura número de preguntas, exámenes a mezclar, tiempo y penalización.",
        "default_questions": 25,
        "default_minutes": None,
        "default_penalty": True,
    },
}


def normalize_text(value: str | None) -> str:
    if not value:
        return ""
    nfkd = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch)).lower()


def get_connection(db_path: Path | str = DEFAULT_DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.create_function("norm", 1, normalize_text)
    return conn


def ensure_sync_schema(db_path: Path | str = DEFAULT_DB_PATH) -> None:
    """Idempotently ensure sync columns (client_uuid, device_origin) and deleted_sessions table exist."""
    with get_connection(db_path) as conn:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(test_sessions)").fetchall()}
        if "client_uuid" not in cols:
            conn.execute("ALTER TABLE test_sessions ADD COLUMN client_uuid TEXT")
        if "device_origin" not in cols:
            conn.execute("ALTER TABLE test_sessions ADD COLUMN device_origin TEXT NOT NULL DEFAULT 'pc'")

        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_test_sessions_client_uuid ON test_sessions(client_uuid)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS deleted_sessions (
                client_uuid TEXT PRIMARY KEY,
                deleted_at TEXT NOT NULL
            )
            """
        )

        # Backfill UUIDs for any existing sessions that predate sync
        missing = conn.execute("SELECT id FROM test_sessions WHERE client_uuid IS NULL OR client_uuid = ''").fetchall()
        for row in missing:
            conn.execute(
                "UPDATE test_sessions SET client_uuid = ? WHERE id = ?",
                (str(uuid.uuid4()), row["id"]),
            )
        conn.commit()


def list_exams(db_path: Path | str = DEFAULT_DB_PATH) -> list[dict[str, Any]]:
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT e.*,
                   SUM(CASE WHEN q.option_d IS NOT NULL THEN 1 ELSE 0 END) AS four_option_count,
                   SUM(CASE WHEN q.section = 'Reserva' THEN 1 ELSE 0 END) AS reserve_count
            FROM exams e
            LEFT JOIN questions q ON q.exam_id = e.id
            GROUP BY e.id
            ORDER BY e.year DESC, e.id ASC
            """
        ).fetchall()
    return [dict(r) for r in rows]


def get_bank_overview(db_path: Path | str = DEFAULT_DB_PATH) -> dict[str, Any]:
    with get_connection(db_path) as conn:
        total_exams = conn.execute("SELECT COUNT(*) FROM exams").fetchone()[0]
        total_questions = conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0]
        total_sessions = conn.execute("SELECT COUNT(*) FROM test_sessions WHERE finished_at IS NOT NULL").fetchone()[0]
        stats_row = conn.execute(
            """
            SELECT
                COALESCE(AVG(score_over_10), 0) AS avg_score_10,
                COALESCE(MAX(score_over_10), 0) AS best_score_10,
                COALESCE(SUM(answered_count), 0) AS total_answered,
                COALESCE(SUM(correct_count), 0) AS total_correct,
                COALESCE(SUM(wrong_count), 0) AS total_wrong,
                COALESCE(SUM(blank_count), 0) AS total_blank
            FROM test_sessions
            WHERE finished_at IS NOT NULL
            """
        ).fetchone()

    total_answered = int(stats_row["total_answered"])
    total_correct = int(stats_row["total_correct"])
    accuracy = round((total_correct / total_answered) * 100, 1) if total_answered > 0 else 0.0

    return {
        "total_exams": total_exams,
        "total_questions": total_questions,
        "total_sessions": total_sessions,
        "avg_score_10": round(float(stats_row["avg_score_10"]), 2),
        "best_score_10": round(float(stats_row["best_score_10"]), 2),
        "total_answered": total_answered,
        "total_correct": total_correct,
        "total_wrong": int(stats_row["total_wrong"]),
        "total_blank": int(stats_row["total_blank"]),
        "accuracy_percent": accuracy,
    }


def serialize_question(row: sqlite3.Row, include_answer: bool = False) -> dict[str, Any]:
    options = [
        {"key": "A", "text": row["option_a"]},
        {"key": "B", "text": row["option_b"]},
        {"key": "C", "text": row["option_c"]},
    ]
    if row["option_d"]:
        options.append({"key": "D", "text": row["option_d"]})

    data: dict[str, Any] = {
        "id": row["id"],
        "exam_id": row["exam_id"],
        "exam_code": row["exam_code"],
        "exam_title": row["exam_title"],
        "exam_year": row["exam_year"],
        "question_number": row["question_number"],
        "section": row["section"],
        "context_text": row["context_text"],
        "question_text": row["question_text"],
        "options": options,
    }
    if include_answer:
        data["correct_option"] = row["correct_option"]
    return data


def export_full_bank(db_path: Path | str = DEFAULT_DB_PATH) -> dict[str, Any]:
    """Export all exams and all 698 questions with official answers for offline mobile caching."""
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT q.*, e.code AS exam_code, e.title AS exam_title, e.year AS exam_year
            FROM questions q
            JOIN exams e ON e.id = q.exam_id
            ORDER BY e.year DESC, e.id ASC, q.question_number ASC
            """
        ).fetchall()
    return {
        "exams": list_exams(db_path),
        "questions": [serialize_question(r, include_answer=True) for r in rows],
    }


def export_completed_sessions(db_path: Path | str = DEFAULT_DB_PATH) -> tuple[list[dict[str, Any]], list[str]]:
    """Export all completed test sessions (with answers) and tombstone deleted UUIDs."""
    ensure_sync_schema(db_path)
    with get_connection(db_path) as conn:
        sessions = conn.execute(
            """
            SELECT * FROM test_sessions
            WHERE finished_at IS NOT NULL
            ORDER BY finished_at DESC, id DESC
            """
        ).fetchall()

        result: list[dict[str, Any]] = []
        for s in sessions:
            answers = conn.execute(
                """
                SELECT question_id, position, selected_option, is_correct
                FROM test_answers
                WHERE session_id = ?
                ORDER BY position ASC
                """,
                (s["id"],),
            ).fetchall()
            s_dict = dict(s)
            s_dict["answers"] = [dict(a) for a in answers]
            result.append(s_dict)

        deleted_uuids = [
            r["client_uuid"]
            for r in conn.execute("SELECT client_uuid FROM deleted_sessions").fetchall()
        ]
    return result, deleted_uuids


def sync_sessions(
    db_path: Path | str,
    incoming_sessions: list[dict[str, Any]],
    incoming_deleted_uuids: list[str] | None = None,
    include_bank: bool = True,
) -> dict[str, Any]:
    """
    Bidirectional merge between a mobile/web client and the PC SQLite database.
    - Deduplicates strictly by `client_uuid`.
    - Applies deletions (`incoming_deleted_uuids`) cleanly.
    - Returns merged sessions, tombstones, updated overview, and optionally the full question bank.
    """
    ensure_sync_schema(db_path)
    incoming_deleted = {str(u).strip() for u in (incoming_deleted_uuids or []) if u}
    pushed_to_pc = 0
    deleted_on_pc = 0
    now_iso = datetime.now().isoformat(timespec="seconds")

    with get_connection(db_path) as conn:
        cur = conn.cursor()

        # 1. Record & apply deletions coming from client
        for del_uuid in incoming_deleted:
            cur.execute(
                "INSERT OR IGNORE INTO deleted_sessions (client_uuid, deleted_at) VALUES (?, ?)",
                (del_uuid, now_iso),
            )
            cur.execute("DELETE FROM test_sessions WHERE client_uuid = ?", (del_uuid,))
            if cur.rowcount > 0:
                deleted_on_pc += 1

        # Known tombstones and existing UUIDs on PC
        pc_deleted = {
            r["client_uuid"] for r in cur.execute("SELECT client_uuid FROM deleted_sessions").fetchall()
        }
        existing_uuids = {
            r["client_uuid"]
            for r in cur.execute("SELECT client_uuid FROM test_sessions WHERE client_uuid IS NOT NULL").fetchall()
        }
        valid_qids = {r["id"] for r in cur.execute("SELECT id FROM questions").fetchall()}

        # 2. Import new completed sessions from client
        for s in incoming_sessions:
            c_uuid = str(s.get("client_uuid") or "").strip()
            if not c_uuid or c_uuid in existing_uuids or c_uuid in pc_deleted:
                continue
            if not s.get("finished_at"):
                continue

            cur.execute(
                """
                INSERT INTO test_sessions (
                    client_uuid, device_origin, mode, mode_label, exam_filter,
                    penalty_enabled, time_limit_minutes, total_questions,
                    answered_count, correct_count, wrong_count, blank_count,
                    score_raw, score_percent, score_over_10, duration_seconds,
                    started_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    c_uuid,
                    str(s.get("device_origin") or "mobile"),
                    str(s.get("mode") or "personalizado"),
                    str(s.get("mode_label") or "Test Sincronizado"),
                    str(s.get("exam_filter") or "Todos los exámenes"),
                    1 if s.get("penalty_enabled") else 0,
                    s.get("time_limit_minutes"),
                    int(s.get("total_questions") or 0),
                    int(s.get("answered_count") or 0),
                    int(s.get("correct_count") or 0),
                    int(s.get("wrong_count") or 0),
                    int(s.get("blank_count") or 0),
                    float(s.get("score_raw") or 0.0),
                    float(s.get("score_percent") or 0.0),
                    float(s.get("score_over_10") or 0.0),
                    int(s.get("duration_seconds") or 0),
                    str(s.get("started_at") or now_iso),
                    str(s.get("finished_at") or now_iso),
                ),
            )
            new_session_id = cur.lastrowid
            for pos, ans in enumerate(s.get("answers") or [], start=1):
                qid = int(ans.get("question_id") or 0)
                if qid not in valid_qids:
                    continue
                sel = ans.get("selected_option")
                sel_clean = sel.upper().strip() if isinstance(sel, str) and sel.upper().strip() in {"A", "B", "C", "D"} else None
                cur.execute(
                    """
                    INSERT INTO test_answers (session_id, question_id, position, selected_option, is_correct)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        new_session_id,
                        qid,
                        int(ans.get("position") or pos),
                        sel_clean,
                        1 if ans.get("is_correct") else 0,
                    ),
                )
            existing_uuids.add(c_uuid)
            pushed_to_pc += 1

        conn.commit()

    all_sessions, all_deleted = export_completed_sessions(db_path)
    incoming_uuids = {str(s.get("client_uuid") or "").strip() for s in incoming_sessions if s.get("client_uuid")}
    pulled_from_pc = sum(1 for s in all_sessions if s["client_uuid"] not in incoming_uuids)

    payload: dict[str, Any] = {
        "synced_at": now_iso,
        "pushed_to_pc": pushed_to_pc,
        "pulled_from_pc": pulled_from_pc,
        "deleted_on_pc": deleted_on_pc,
        "sessions": all_sessions,
        "deleted_uuids": all_deleted,
        "overview": get_bank_overview(db_path),
    }
    if include_bank:
        payload["bank"] = export_full_bank(db_path)
    return payload


def generate_test_questions(
    db_path: Path | str,
    count: int,
    exam_codes: list[str] | None = None,
    include_reserve: bool = True,
    prioritize_failed: bool = False,
    only_question_ids: list[int] | None = None,
) -> list[dict[str, Any]]:
    with get_connection(db_path) as conn:
        params: list[Any] = []
        clauses: list[str] = []

        if only_question_ids:
            placeholders = ",".join("?" for _ in only_question_ids)
            clauses.append(f"q.id IN ({placeholders})")
            params.extend(only_question_ids)
        else:
            if exam_codes:
                placeholders = ",".join("?" for _ in exam_codes)
                clauses.append(f"e.code IN ({placeholders})")
                params.extend(exam_codes)
            if not include_reserve:
                clauses.append("q.section != 'Reserva'")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        rows = conn.execute(
            f"""
            SELECT q.*, e.code AS exam_code, e.title AS exam_title, e.year AS exam_year
            FROM questions q
            JOIN exams e ON e.id = q.exam_id
            {where_sql}
            """,
            params,
        ).fetchall()

        if not rows:
            return []

        pool = list(rows)
        if only_question_ids:
            random.shuffle(pool)
            selected = pool[:count] if count else pool
        elif prioritize_failed:
            failed_ids = {
                r[0]
                for r in conn.execute(
                    """
                    SELECT DISTINCT ta.question_id
                    FROM test_answers ta
                    JOIN test_sessions ts ON ts.id = ta.session_id
                    WHERE ts.finished_at IS NOT NULL
                      AND ta.selected_option IS NOT NULL
                      AND ta.is_correct = 0
                    """
                ).fetchall()
            }
            seen_ids = {
                r[0]
                for r in conn.execute(
                    """
                    SELECT DISTINCT ta.question_id
                    FROM test_answers ta
                    JOIN test_sessions ts ON ts.id = ta.session_id
                    WHERE ts.finished_at IS NOT NULL
                    """
                ).fetchall()
            }
            tier1 = [r for r in pool if r["id"] in failed_ids]
            tier2 = [r for r in pool if r["id"] not in seen_ids and r["id"] not in failed_ids]
            tier3 = [r for r in pool if r["id"] in seen_ids and r["id"] not in failed_ids]
            random.shuffle(tier1)
            random.shuffle(tier2)
            random.shuffle(tier3)
            combined = tier1 + tier2 + tier3
            selected = combined[: min(count, len(combined))]
            random.shuffle(selected)
        else:
            random.shuffle(pool)
            selected = pool[: min(count, len(pool))]

    return [serialize_question(r, include_answer=False) for r in selected]


def create_test_session(
    db_path: Path | str,
    mode: str,
    count: int | None = None,
    exam_codes: list[str] | None = None,
    penalty_enabled: bool | None = None,
    time_limit_minutes: int | None = None,
    include_reserve: bool = True,
    prioritize_failed: bool = False,
    only_question_ids: list[int] | None = None,
    custom_label: str | None = None,
    device_origin: str = "pc",
) -> dict[str, Any]:
    ensure_sync_schema(db_path)
    mode_cfg = TEST_MODES.get(mode, TEST_MODES["personalizado"])
    target_count = count or mode_cfg["default_questions"]
    target_count = max(1, min(int(target_count), 200))

    use_penalty = mode_cfg["default_penalty"] if penalty_enabled is None else bool(penalty_enabled)
    limit_min = mode_cfg["default_minutes"] if (time_limit_minutes is None and mode != "personalizado") else time_limit_minutes

    questions = generate_test_questions(
        db_path=db_path,
        count=target_count,
        exam_codes=exam_codes,
        include_reserve=include_reserve,
        prioritize_failed=prioritize_failed,
        only_question_ids=only_question_ids,
    )
    if not questions:
        raise ValueError("No hay preguntas disponibles para el filtro seleccionado.")

    exam_filter_label = (
        "Repaso de fallos"
        if only_question_ids
        else (", ".join(exam_codes) if exam_codes else "Todos los exámenes (Mezcla completa)")
    )
    now_iso = datetime.now().isoformat(timespec="seconds")
    client_uuid = str(uuid.uuid4())

    with get_connection(db_path) as conn:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO test_sessions (
                client_uuid, device_origin, mode, mode_label, exam_filter,
                penalty_enabled, time_limit_minutes, total_questions, started_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                client_uuid,
                device_origin,
                mode,
                custom_label or mode_cfg["label"],
                exam_filter_label,
                1 if use_penalty else 0,
                limit_min,
                len(questions),
                now_iso,
            ),
        )
        session_id = cur.lastrowid

        for idx, q in enumerate(questions, start=1):
            cur.execute(
                """
                INSERT INTO test_answers (session_id, question_id, position, selected_option, is_correct)
                VALUES (?, ?, ?, NULL, 0)
                """,
                (session_id, q["id"], idx),
            )
        conn.commit()

    return {
        "session_id": session_id,
        "client_uuid": client_uuid,
        "mode": mode,
        "mode_label": custom_label or mode_cfg["label"],
        "exam_filter": exam_filter_label,
        "penalty_enabled": use_penalty,
        "time_limit_minutes": limit_min,
        "total_questions": len(questions),
        "started_at": now_iso,
        "questions": questions,
    }


def submit_test_session(
    db_path: Path | str,
    session_id: int,
    answers_map: dict[str, str | None],
    duration_seconds: int = 0,
) -> dict[str, Any]:
    with get_connection(db_path) as conn:
        session = conn.execute("SELECT * FROM test_sessions WHERE id = ?", (session_id,)).fetchone()
        if not session:
            raise LookupError("Sesión de test no encontrada.")

        rows = conn.execute(
            """
            SELECT ta.id AS answer_id, ta.position, q.*, e.code AS exam_code, e.title AS exam_title, e.year AS exam_year
            FROM test_answers ta
            JOIN questions q ON q.id = ta.question_id
            JOIN exams e ON e.id = q.exam_id
            WHERE ta.session_id = ?
            ORDER BY ta.position ASC
            """,
            (session_id,),
        ).fetchall()

        penalty_enabled = bool(session["penalty_enabled"])
        correct_count = 0
        wrong_count = 0
        blank_count = 0
        raw_score = 0.0

        cur = conn.cursor()
        for r in rows:
            qid_str = str(r["id"])
            raw_sel = answers_map.get(qid_str)
            selected = raw_sel.upper().strip() if isinstance(raw_sel, str) and raw_sel.strip() in {"A", "B", "C", "D"} else None

            if selected is None:
                blank_count += 1
                is_correct = 0
            elif selected == r["correct_option"]:
                correct_count += 1
                is_correct = 1
                raw_score += 1.0
            else:
                wrong_count += 1
                is_correct = 0
                if penalty_enabled:
                    num_opts = 4 if r["option_d"] else 3
                    raw_score -= 1.0 / (num_opts - 1)

            cur.execute(
                "UPDATE test_answers SET selected_option = ?, is_correct = ? WHERE id = ?",
                (selected, is_correct, r["answer_id"]),
            )

        total = len(rows)
        answered_count = correct_count + wrong_count
        clamped_raw = max(0.0, raw_score)
        score_percent = round((clamped_raw / total) * 100, 2) if total > 0 else 0.0
        score_over_10 = round((clamped_raw / total) * 10, 2) if total > 0 else 0.0
        finished_iso = datetime.now().isoformat(timespec="seconds")

        cur.execute(
            """
            UPDATE test_sessions
            SET answered_count = ?,
                correct_count = ?,
                wrong_count = ?,
                blank_count = ?,
                score_raw = ?,
                score_percent = ?,
                score_over_10 = ?,
                duration_seconds = ?,
                finished_at = ?
            WHERE id = ?
            """,
            (
                answered_count,
                correct_count,
                wrong_count,
                blank_count,
                round(raw_score, 3),
                score_percent,
                score_over_10,
                max(0, int(duration_seconds)),
                finished_iso,
                session_id,
            ),
        )
        conn.commit()

    return get_session_detail(db_path, session_id)


def get_session_detail(db_path: Path | str, session_id: int) -> dict[str, Any]:
    with get_connection(db_path) as conn:
        session = conn.execute("SELECT * FROM test_sessions WHERE id = ?", (session_id,)).fetchone()
        if not session:
            raise LookupError("Sesión de test no encontrada.")

        rows = conn.execute(
            """
            SELECT ta.position, ta.selected_option, ta.is_correct,
                   q.*, e.code AS exam_code, e.title AS exam_title, e.year AS exam_year
            FROM test_answers ta
            JOIN questions q ON q.id = ta.question_id
            JOIN exams e ON e.id = q.exam_id
            WHERE ta.session_id = ?
            ORDER BY ta.position ASC
            """,
            (session_id,),
        ).fetchall()

    items = []
    failed_ids = []
    for r in rows:
        q = serialize_question(r, include_answer=True)
        q["position"] = r["position"]
        q["selected_option"] = r["selected_option"]
        q["is_correct"] = bool(r["is_correct"])
        items.append(q)
        if r["selected_option"] is not None and not r["is_correct"]:
            failed_ids.append(r["id"])

    return {
        "session": dict(session),
        "items": items,
        "failed_question_ids": failed_ids,
    }


def list_history(db_path: Path | str = DEFAULT_DB_PATH) -> dict[str, Any]:
    ensure_sync_schema(db_path)
    with get_connection(db_path) as conn:
        sessions = [
            dict(r)
            for r in conn.execute(
                """
                SELECT *
                FROM test_sessions
                WHERE finished_at IS NOT NULL
                ORDER BY finished_at DESC, id DESC
                LIMIT 100
                """
            ).fetchall()
        ]

        per_exam = [
            dict(r)
            for r in conn.execute(
                """
                SELECT e.code, e.title, e.year,
                       COUNT(ta.id) AS total_seen,
                       SUM(CASE WHEN ta.selected_option IS NOT NULL THEN 1 ELSE 0 END) AS answered,
                       SUM(CASE WHEN ta.is_correct = 1 THEN 1 ELSE 0 END) AS correct
                FROM exams e
                JOIN questions q ON q.exam_id = e.id
                JOIN test_answers ta ON ta.question_id = q.id
                JOIN test_sessions ts ON ts.id = ta.session_id
                WHERE ts.finished_at IS NOT NULL
                GROUP BY e.id
                ORDER BY e.year DESC, e.id ASC
                """
            ).fetchall()
        ]

    for row in per_exam:
        ans = row["answered"] or 0
        row["accuracy_percent"] = round((row["correct"] / ans) * 100, 1) if ans > 0 else 0.0

    return {
        "overview": get_bank_overview(db_path),
        "sessions": sessions,
        "per_exam": per_exam,
    }


def delete_session(db_path: Path | str, session_id: int) -> bool:
    ensure_sync_schema(db_path)
    with get_connection(db_path) as conn:
        row = conn.execute("SELECT client_uuid FROM test_sessions WHERE id = ?", (session_id,)).fetchone()
        if not row:
            return False
        if row["client_uuid"]:
            conn.execute(
                "INSERT OR IGNORE INTO deleted_sessions (client_uuid, deleted_at) VALUES (?, ?)",
                (row["client_uuid"], datetime.now().isoformat(timespec="seconds")),
            )
        cur = conn.execute("DELETE FROM test_sessions WHERE id = ?", (session_id,))
        conn.commit()
        return cur.rowcount > 0


def search_questions(
    db_path: Path | str,
    exam_code: str = "",
    query: str = "",
    page: int = 1,
    per_page: int = 25,
) -> dict[str, Any]:
    page = max(1, page)
    per_page = max(1, min(per_page, 100))
    offset = (page - 1) * per_page

    clauses = []
    params: list[Any] = []
    if exam_code:
        clauses.append("e.code = ?")
        params.append(exam_code)
    if query:
        like = f"%{normalize_text(query)}%"
        clauses.append("(norm(q.question_text) LIKE ? OR norm(q.option_a) LIKE ? OR norm(q.option_b) LIKE ? OR norm(q.option_c) LIKE ? OR norm(COALESCE(q.option_d, '')) LIKE ?)")
        params.extend([like, like, like, like, like])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    with get_connection(db_path) as conn:
        total = conn.execute(
            f"SELECT COUNT(*) FROM questions q JOIN exams e ON e.id = q.exam_id {where_sql}",
            params,
        ).fetchone()[0]

        rows = conn.execute(
            f"""
            SELECT q.*, e.code AS exam_code, e.title AS exam_title, e.year AS exam_year
            FROM questions q
            JOIN exams e ON e.id = q.exam_id
            {where_sql}
            ORDER BY e.year DESC, e.id ASC, q.question_number ASC
            LIMIT ? OFFSET ?
            """,
            [*params, per_page, offset],
        ).fetchall()

    return {
        "total": total,
        "page": page,
        "per_page": per_page,
        "total_pages": max(1, (total + per_page - 1) // per_page),
        "items": [serialize_question(r, include_answer=True) for r in rows],
    }
