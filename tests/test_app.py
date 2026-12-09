import io
import shutil
import zipfile
from pathlib import Path
import pytest

from app import create_app
import db


@pytest.fixture()
def client(tmp_path: Path):
    test_db = tmp_path / "test_oposiciones.db"
    shutil.copy2(db.DEFAULT_DB_PATH, test_db)
    app = create_app(db_path=test_db)
    app.config["TESTING"] = True
    with app.test_client() as test_client:
        yield test_client


def test_home_and_meta_report_all_official_exams_and_698_questions(client):
    assert client.get("/").status_code == 200

    res = client.get("/api/meta")
    assert res.status_code == 200
    data = res.get_json()
    assert data["overview"]["total_exams"] == 8
    assert data["overview"]["total_questions"] == 698
    assert len(data["exams"]) == 8


def test_all_modes_create_randomized_mixed_tests(client):
    for mode, expected_count in [("corto", 15), ("similar", 50), ("simulacro", 100)]:
        res = client.post("/api/tests", json={"mode": mode})
        assert res.status_code == 201
        payload = res.get_json()
        assert payload["total_questions"] == expected_count
        assert len(payload["questions"]) == expected_count
        # Answer key must not leak before submission
        assert "correct_option" not in payload["questions"][0]

    # Verify simulacro mixes questions across multiple official exams and randomizes order
    run1 = client.post("/api/tests", json={"mode": "simulacro"}).get_json()
    run2 = client.post("/api/tests", json={"mode": "simulacro"}).get_json()
    exam_codes_in_run1 = {q["exam_code"] for q in run1["questions"]}
    assert len(exam_codes_in_run1) >= 4
    ids1 = [q["id"] for q in run1["questions"]]
    ids2 = [q["id"] for q in run2["questions"]]
    assert ids1 != ids2


def test_submit_scores_accurately_and_persists_in_history(client):
    # Create a short test with penalty enabled on a known exam
    created = client.post(
        "/api/tests",
        json={"mode": "personalizado", "count": 10, "exam_codes": ["OEP2023_LIBRE"], "penalty_enabled": True},
    ).get_json()
    session_id = created["session_id"]
    q_ids = [q["id"] for q in created["questions"]]

    # Fetch true answers via bank search for deterministic grading verification
    with db.get_connection(client.application.config["DB_PATH"]) as conn:
        placeholders = ",".join("?" for _ in q_ids)
        ans_map = {
            str(r["id"]): r["correct_option"]
            for r in conn.execute(f"SELECT id, correct_option FROM questions WHERE id IN ({placeholders})", q_ids)
        }

    # Answer 6 correctly, 3 wrongly, 1 blank -> raw = 6 - 3*(1/3) = 5.0 -> 5.0/10
    submitted_answers = {}
    for idx, qid in enumerate(q_ids):
        k = str(qid)
        correct = ans_map[k]
        if idx < 6:
            submitted_answers[k] = correct
        elif idx < 9:
            submitted_answers[k] = "B" if correct != "B" else "A"
        # idx == 9 left blank

    res = client.post(
        f"/api/tests/{session_id}/submit",
        json={"answers": submitted_answers, "duration_seconds": 185},
    )
    assert res.status_code == 200
    result = res.get_json()
    sess = result["session"]
    assert sess["correct_count"] == 6
    assert sess["wrong_count"] == 3
    assert sess["blank_count"] == 1
    assert sess["score_over_10"] == pytest.approx(5.0, abs=0.05)
    assert len(result["failed_question_ids"]) == 3

    # History records this test and exposes detail + delete
    hist = client.get("/api/history").get_json()
    assert hist["overview"]["total_sessions"] == 1
    assert hist["sessions"][0]["id"] == session_id

    detail = client.get(f"/api/history/{session_id}")
    assert detail.status_code == 200
    assert len(detail.get_json()["items"]) == 10

    assert client.delete(f"/api/history/{session_id}").status_code == 204
    assert client.get("/api/history").get_json()["overview"]["total_sessions"] == 0


def test_question_bank_search_and_filter(client):
    res = client.get("/api/questions?exam_code=OEP2024_PI&q=igualdad")
    assert res.status_code == 200
    data = res.get_json()
    assert data["total"] >= 1
    assert all(item["exam_code"] == "OEP2024_PI" for item in data["items"])
    assert all("correct_option" in item for item in data["items"])

    # Accent-insensitive search across all exams
    res2 = client.get("/api/questions?q=constitucion")
    assert res2.status_code == 200
    assert res2.get_json()["total"] >= 10


def test_pwa_and_mobile_qr_endpoints(client):
    sw = client.get("/sw.js")
    assert sw.status_code == 200
    assert sw.headers.get("Service-Worker-Allowed") == "/"

    manifest = client.get("/static/manifest.json")
    assert manifest.status_code == 200
    assert manifest.get_json()["display"] == "standalone"

    net = client.get("/api/network-info")
    assert net.status_code == 200
    assert net.headers.get("Access-Control-Allow-Origin") == "*"
    net_data = net.get_json()
    assert net_data["mobile_url"].startswith("http://")
    assert net_data["mobile_qr_url"].endswith("/?sync=1&from=qr")
    assert net_data["qr_url"] == "/api/mobile-qr.png"

    qr = client.get("/api/mobile-qr.png")
    assert qr.status_code == 200
    assert qr.mimetype == "image/png"
    assert qr.data.startswith(b"\x89PNG")


def test_bidirectional_sync_between_mobile_and_pc_and_offline_bundle(client):
    # 1. Complete a test on the PC first
    pc_test = client.post("/api/tests", json={"mode": "corto", "count": 5}).get_json()
    pc_qids = [q["id"] for q in pc_test["questions"]]
    client.post(
        f"/api/tests/{pc_test['session_id']}/submit",
        json={"answers": {str(pc_qids[0]): "A"}, "duration_seconds": 90},
    )

    # 2. Simulate an offline test completed on the phone while PC was off
    mobile_uuid = "11111111-2222-4333-8444-555555555555"
    mobile_session = {
        "client_uuid": mobile_uuid,
        "device_origin": "mobile",
        "mode": "corto",
        "mode_label": "Test Corto",
        "exam_filter": "Todos los exámenes (Mezcla completa)",
        "penalty_enabled": 0,
        "time_limit_minutes": 15,
        "total_questions": 2,
        "answered_count": 2,
        "correct_count": 2,
        "wrong_count": 0,
        "blank_count": 0,
        "score_raw": 2.0,
        "score_percent": 100.0,
        "score_over_10": 10.0,
        "duration_seconds": 45,
        "started_at": "2026-12-09T18:00:00",
        "finished_at": "2026-12-09T18:00:45",
        "answers": [
            {"question_id": pc_qids[0], "position": 1, "selected_option": "A", "is_correct": True},
            {"question_id": pc_qids[1], "position": 2, "selected_option": "B", "is_correct": True},
        ],
    }

    # 3. Mobile syncs with PC -> pushes mobile test to PC and pulls PC test to mobile
    sync_resp = client.post(
        "/api/sync",
        json={"sessions": [mobile_session], "deleted_uuids": [], "include_bank": True},
    )
    assert sync_resp.status_code == 200
    assert sync_resp.headers.get("Access-Control-Allow-Origin") == "*"
    data = sync_resp.get_json()
    assert data["pushed_to_pc"] == 1
    assert data["pulled_from_pc"] == 1
    assert len(data["sessions"]) == 2
    assert len(data["bank"]["questions"]) == 698

    # 4. Re-syncing the merged list is idempotent
    resync = client.post(
        "/api/sync",
        json={"sessions": data["sessions"], "deleted_uuids": [], "include_bank": False},
    ).get_json()
    assert resync["pushed_to_pc"] == 0
    assert resync["pulled_from_pc"] == 0
    assert len(resync["sessions"]) == 2

    # 5. Deletion sync removes the mobile test cleanly via tombstones
    del_sync = client.post(
        "/api/sync",
        json={"sessions": [], "deleted_uuids": [mobile_uuid], "include_bank": False},
    ).get_json()
    assert del_sync["deleted_on_pc"] == 1
    assert len(del_sync["sessions"]) == 1

    # 6. Download standalone offline mobile HTML app embeds bank + existing PC history
    offline_resp = client.get("/api/download-offline-app")
    assert offline_resp.status_code == 200
    html = offline_resp.get_data(as_text=True)
    assert "window.__BOOTSTRAP_OFFLINE__" in html
    assert "OEP2024_PI" in html
    assert pc_test["client_uuid"] in html


def test_android_apk_download_is_valid_signed_apk(client):
    resp = client.get("/api/download-apk")
    assert resp.status_code == 200
    assert resp.mimetype == "application/vnd.android.package-archive"
    raw = resp.data
    assert raw.startswith(b"PK\x03\x04")
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        names = set(zf.namelist())
        assert "AndroidManifest.xml" in names
        assert "classes.dex" in names
        assert "assets/index.html" in names
        assert any(n.startswith("META-INF/") and n.endswith(".RSA") for n in names)
