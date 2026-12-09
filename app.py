from __future__ import annotations

import io
import json
import os
import socket
from pathlib import Path
from flask import Flask, Response, jsonify, render_template, request, send_from_directory
import qrcode

import db


def detect_lan_ip() -> str:
    """Best-effort detection of the machine's private LAN IPv4 address for mobile access."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.5)
        try:
            sock.connect(("10.255.255.255", 1))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        finally:
            sock.close()
    except OSError:
        pass

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and not ip.startswith("169.254."):
                return ip
    except OSError:
        pass

    return "127.0.0.1"


def create_app(db_path: Path | str | None = None) -> Flask:
    app = Flask(__name__)
    app.config["DB_PATH"] = Path(db_path) if db_path else db.DEFAULT_DB_PATH
    app.config["JSON_AS_ASCII"] = False
    app.config["TEMPLATES_AUTO_RELOAD"] = True
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
    app.config["SERVER_PORT"] = int(os.environ.get("PORT", "5050"))

    def current_db() -> Path:
        return Path(app.config["DB_PATH"])

    if current_db().exists():
        db.ensure_sync_schema(current_db())

    @app.after_request
    def add_cors_headers(response: Response) -> Response:
        if request.path.startswith("/api/"):
            response.headers["Access-Control-Allow-Origin"] = "*"
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
            response.headers["Access-Control-Allow-Headers"] = "Content-Type"
        return response

    @app.route("/api/<path:_subpath>", methods=["OPTIONS"])
    def api_preflight(_subpath: str):
        return Response("", status=204)

    @app.route("/")
    def index():
        return render_template("index.html", inline_css=None, inline_js=None, offline_bootstrap_json=None)

    @app.get("/sw.js")
    def service_worker():
        resp = send_from_directory(app.static_folder, "sw.js", mimetype="application/javascript")
        resp.headers["Service-Worker-Allowed"] = "/"
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.get("/api/network-info")
    def api_network_info():
        port = request.host.split(":")[1] if ":" in request.host else str(app.config["SERVER_PORT"])
        lan_ip = detect_lan_ip()
        mobile_base = f"http://{lan_ip}:{port}"
        mobile_qr_target = f"{mobile_base}/?sync=1&from=qr"
        local_url = f"http://127.0.0.1:{port}"
        return jsonify({
            "ip": lan_ip,
            "port": port,
            "local_url": local_url,
            "mobile_url": mobile_base,
            "mobile_qr_url": mobile_qr_target,
            "qr_url": "/api/mobile-qr.png",
        })

    @app.get("/api/mobile-qr.png")
    def api_mobile_qr():
        port = request.host.split(":")[1] if ":" in request.host else str(app.config["SERVER_PORT"])
        lan_ip = detect_lan_ip()
        target_url = f"http://{lan_ip}:{port}/?sync=1&from=qr"
        qr = qrcode.QRCode(version=1, box_size=8, border=2)
        qr.add_data(target_url)
        qr.make(fit=True)
        img = qr.make_image(fill_color="#0b1120", back_color="#ffffff")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return Response(buf.getvalue(), mimetype="image/png")

    @app.post("/api/sync")
    def api_sync():
        payload = request.get_json(silent=True) or {}
        incoming_sessions = payload.get("sessions") or []
        incoming_deleted = payload.get("deleted_uuids") or []
        include_bank = bool(payload.get("include_bank", True))

        result = db.sync_sessions(
            db_path=current_db(),
            incoming_sessions=incoming_sessions,
            incoming_deleted_uuids=incoming_deleted,
            include_bank=include_bank,
        )
        return jsonify(result)

    @app.get("/api/download-apk")
    def api_download_apk():
        apk_path = db.PROJECT_ROOT / "data" / "Oposiciones_C1_Informatica.apk"
        if not apk_path.exists():
            return jsonify({"error": "APK todavía no compilado."}), 404
        return Response(
            apk_path.read_bytes(),
            mimetype="application/vnd.android.package-archive",
            headers={
                "Content-Disposition": 'attachment; filename="Oposiciones_C1_Informatica.apk"',
                "Cache-Control": "no-store",
            },
        )

    @app.get("/api/download-offline-app")
    def api_download_offline_app():
        """Generate a single self-contained offline mobile HTML app with all 698 questions + current history."""
        port = request.host.split(":")[1] if ":" in request.host else str(app.config["SERVER_PORT"])
        lan_ip = detect_lan_ip()
        pc_url = f"http://{lan_ip}:{port}"

        bank = db.export_full_bank(current_db())
        sessions, deleted_uuids = db.export_completed_sessions(current_db())
        bootstrap = {
            "pc_url": pc_url,
            "exported_at": db.datetime.now().isoformat(timespec="seconds"),
            "bank": bank,
            "sessions": sessions,
            "deleted_uuids": deleted_uuids,
        }
        bootstrap_json = json.dumps(bootstrap, ensure_ascii=False).replace("</", "<\\/")

        static_dir = Path(app.static_folder)
        inline_css = (static_dir / "styles.css").read_text(encoding="utf-8")
        inline_js = (static_dir / "app.js").read_text(encoding="utf-8").replace("</script>", "<\\/script>")

        html = render_template(
            "index.html",
            inline_css=inline_css,
            inline_js=inline_js,
            offline_bootstrap_json=bootstrap_json,
        )
        return Response(
            html,
            mimetype="text/html; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="Oposiciones_C1_Informatica_Movil.html"',
                "Cache-Control": "no-store",
            },
        )

    @app.get("/api/meta")
    def api_meta():
        return jsonify({
            "overview": db.get_bank_overview(current_db()),
            "exams": db.list_exams(current_db()),
            "modes": db.TEST_MODES,
        })

    @app.post("/api/tests")
    def api_create_test():
        payload = request.get_json(silent=True) or {}
        mode = str(payload.get("mode", "corto"))
        count = payload.get("count")
        exam_codes = payload.get("exam_codes") or None
        if isinstance(exam_codes, list):
            exam_codes = [str(c) for c in exam_codes if c]
        penalty_enabled = payload.get("penalty_enabled")
        time_limit_minutes = payload.get("time_limit_minutes")
        if time_limit_minutes == "" or time_limit_minutes == 0:
            time_limit_minutes = None
        elif time_limit_minutes is not None:
            time_limit_minutes = int(time_limit_minutes)

        include_reserve = bool(payload.get("include_reserve", True))
        prioritize_failed = bool(payload.get("prioritize_failed", False))
        only_question_ids = payload.get("only_question_ids") or None
        if isinstance(only_question_ids, list):
            only_question_ids = [int(x) for x in only_question_ids]
        custom_label = payload.get("custom_label")
        device_origin = str(payload.get("device_origin") or "pc")

        try:
            session_data = db.create_test_session(
                db_path=current_db(),
                mode=mode,
                count=int(count) if count else None,
                exam_codes=exam_codes,
                penalty_enabled=penalty_enabled,
                time_limit_minutes=time_limit_minutes,
                include_reserve=include_reserve,
                prioritize_failed=prioritize_failed,
                only_question_ids=only_question_ids,
                custom_label=custom_label,
                device_origin=device_origin,
            )
            return jsonify(session_data), 201
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

    @app.post("/api/tests/<int:session_id>/submit")
    def api_submit_test(session_id: int):
        payload = request.get_json(silent=True) or {}
        answers = payload.get("answers") or {}
        duration_seconds = int(payload.get("duration_seconds") or 0)
        try:
            result = db.submit_test_session(
                db_path=current_db(),
                session_id=session_id,
                answers_map=answers,
                duration_seconds=duration_seconds,
            )
            return jsonify(result)
        except LookupError as exc:
            return jsonify({"error": str(exc)}), 404

    @app.get("/api/history")
    def api_history():
        return jsonify(db.list_history(current_db()))

    @app.get("/api/history/<int:session_id>")
    def api_history_detail(session_id: int):
        try:
            return jsonify(db.get_session_detail(current_db(), session_id))
        except LookupError as exc:
            return jsonify({"error": str(exc)}), 404

    @app.delete("/api/history/<int:session_id>")
    def api_history_delete(session_id: int):
        deleted = db.delete_session(current_db(), session_id)
        if not deleted:
            return jsonify({"error": "Registro no encontrado."}), 404
        return "", 204

    @app.get("/api/questions")
    def api_questions():
        exam_code = request.args.get("exam_code", "").strip()
        query = request.args.get("q", "").strip()
        page = int(request.args.get("page", 1))
        per_page = int(request.args.get("per_page", 25))
        return jsonify(db.search_questions(current_db(), exam_code=exam_code, query=query, page=page, per_page=per_page))

    return app


app = create_app()

if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "5050"))
    app.run(host=host, port=port, debug=False, threaded=True)
