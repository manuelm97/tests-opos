import json
import os
import re
import sqlite3
from pathlib import Path
import pdfplumber

PROJECT_ROOT = Path(r"C:\wamp64\www\oposiciones_c1_informatica")
MANIFEST_PATH = PROJECT_ROOT / "data" / "pdfs" / "manifest.json"
DB_PATH = PROJECT_ROOT / "data" / "oposiciones.db"
JSON_EXPORT_PATH = PROJECT_ROOT / "data" / "questions_bank.json"

# Lines that belong to repeating page headers/footers/watermarks in IAAP PDFs
NOISE_PATTERNS = [
    r"^Página\s+\d+\s+de\s+\d+$",
    r"^\d+\s+de\s+\d+$",
    r"^PÁG\.\s*\d+/\d+$",
    r"^Consejería de .+",
    r"^Instituto Andaluz de Administración Pública\.?$",
    r"^INSTITUTO ANDALUZ DE ADMINISTRACIÓN PÚBLICA\.?$",
    r"^VERIFICACIÓN\s+Pk2jm.+",
    r"^Puede verificar la integridad.+",
    r"^a la dirección https://ws050\.juntadeandalucia\.es.+",
    r"^FIRMADO POR\s+.+",
    r"^Es copia auténtica.+",
    r"^(ocinórtcele|otnemucod|ed|acitnétua|aipoc|sE|\.)\s*$",
    r"^C1\.?2003\b.*",
    r"^PROCESO SELECTIVO DE .+",
    r"^CUERPO DE AYUDANTES TÉCNICOS.*",
    r"^CORRESPONDIENTE A LA.*OFERTA.*DE EMPLEO.*",
    r"^OPCIÓN INFORMÁTICA.*",
    r"^EJERCICIO ÚNICO$",
    r"^PRIMER EJERCICIO.*$",
    r"^SEGUNDO EJERCICIO.*$",
    r"^\(O\.E\.P\..*\)\.?$",
    r"^\(C1\.?2003\).*$",
]
NOISE_RE = [re.compile(p, re.I) for p in NOISE_PATTERNS]


def is_noise_line(line: str) -> bool:
    s = line.strip()
    if not s:
        return True
    if re.fullmatch(r"\d{1,2}", s):
        # Standalone page number
        return True
    for rx in NOISE_RE:
        if rx.match(s):
            return True
    return False


def parse_answer_key_pdf(pdf_path: str) -> dict[int, str]:
    answers: dict[int, str] = {}
    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            # First extract from structured tables
            for table in (page.extract_tables() or []):
                for row in table:
                    cells = [((c or "").strip()) for c in row]
                    # Iterate pairs of cells or tokens
                    i = 0
                    while i < len(cells) - 1:
                        c1 = cells[i]
                        c2 = cells[i + 1]
                        if re.fullmatch(r"\d{1,3}", c1) and re.fullmatch(r"[ABCD]|ANULADA|\*", c2, re.I):
                            answers[int(c1)] = c2.upper()
                            i += 2
                        else:
                            i += 1
            # Fallback/complement via text lines (catches any cell missed by table lines)
            txt = page.extract_text() or ""
            for line in txt.splitlines():
                if any(w in line.lower() for w in ["verificación", "pág.", "juntadeandalucia", "codigo", "código"]):
                    continue
                # Match pairs like "1 A 14 C 27 B" or "151 B"
                pairs = re.findall(r"(?<!\d)(\d{1,3})\s+([ABCD])(?=\s|$)", line)
                if pairs and not re.search(r"de\s+\d+", line.lower()):
                    for num_s, opt in pairs:
                        num = int(num_s)
                        if (1 <= num <= 125 or 151 <= num <= 165) and num not in answers:
                            answers[num] = opt.upper()
    return answers


def extract_clean_lines(pdf_path: str, start_page: int = 1, end_page: int | None = None) -> list[str]:
    """Extract clean lines from 1-based inclusive page range (skipping cover page 1 by default -> start_page=2)."""
    lines: list[str] = []
    with pdfplumber.open(pdf_path) as pdf:
        p_end = end_page or len(pdf.pages)
        for p_idx in range(start_page - 1, min(p_end, len(pdf.pages))):
            page = pdf.pages[p_idx]
            # Crop out very narrow vertical margin watermarks if present
            txt = page.extract_text(x_tolerance=2, y_tolerance=2) or ""
            for raw_line in txt.splitlines():
                line = re.sub(r"\s+", " ", raw_line).strip()
                if not line:
                    continue
                if is_noise_line(line):
                    continue
                lines.append(line)
    return lines


def parse_questions_from_lines(
    lines: list[str],
    valid_numbers: set[int],
    is_practical_case: bool = False,
) -> tuple[list[dict], list[str]]:
    """Parse numbered multiple-choice questions and options A/B/C(/D) from cleaned lines."""
    questions: list[dict] = []
    warnings: list[str] = []

    current_q: dict | None = None
    current_opt: str | None = None
    section = "Ordinaria"
    pending_context: list[str] = []
    active_case_context: str = ""

    q_start_re = re.compile(r"^(\d{1,3})\s*[\.\-]\s*(.*)$")
    opt_start_re = re.compile(r"^([ABCD])\)\s*(.*)$")

    def finalize_current():
        nonlocal current_q, current_opt
        if current_q is not None:
            current_q["question_text"] = re.sub(r"\s+", " ", current_q["question_text"]).strip()
            for k in list(current_q["options"].keys()):
                current_q["options"][k] = re.sub(r"\s+", " ", current_q["options"][k]).strip()
            questions.append(current_q)
        current_q = None
        current_opt = None

    for line in lines:
        up = line.upper()

        # Detect section headers
        if "PREGUNTAS DE RESERVA" in up:
            finalize_current()
            section = "Reserva"
            pending_context = []
            continue
        if "PREGUNTAS ORDINARIAS Y EVALUABLES" in up or up.startswith("APARTADO 1.") or up.startswith("APARTADO 2."):
            finalize_current()
            if "APARTADO 2" in up:
                section = "Práctica (Apartado 2)"
            else:
                section = "Ordinaria"
            pending_context = []
            continue
        if up.startswith("SUPUESTO PRÁCTICO") or up.startswith("CASO PRÁCTICO"):
            finalize_current()
            pending_context = [line]
            continue

        # Check option line first (A), B), C), D))
        m_opt = opt_start_re.match(line)
        if m_opt and current_q is not None:
            opt_letter = m_opt.group(1)
            opt_text = m_opt.group(2).strip()
            # Guard against false positives if option already exists and next letter not yet seen
            if opt_letter not in current_q["options"]:
                current_opt = opt_letter
                current_q["options"][opt_letter] = opt_text
                continue

        # Check question start line
        m_q = q_start_re.match(line)
        if m_q:
            num = int(m_q.group(1))
            rest = m_q.group(2).strip()
            # Only start a new question if num is in valid_numbers and either no current_q
            # or current_q already has options (avoiding numbered lists inside stems)
            can_start = num in valid_numbers and (
                current_q is None
                or len(current_q["options"]) >= 2
                or (current_q["number"] != num and rest.endswith("?"))
            )
            # Also ensure we don't accidentally re-trigger on a duplicate number already parsed
            already_parsed = any(q["number"] == num for q in questions) or (
                current_q is not None and current_q["number"] == num
            )
            if can_start and not already_parsed:
                finalize_current()
                if is_practical_case and pending_context:
                    active_case_context = " ".join(pending_context).strip()
                    pending_context = []
                current_q = {
                    "number": num,
                    "section": "Reserva" if num >= 150 else section,
                    "context_text": active_case_context if is_practical_case else None,
                    "question_text": rest,
                    "options": {},
                }
                current_opt = None
                continue

        # Detect narrative context blocks between questions in practical-case exams
        if (
            is_practical_case
            and current_q is not None
            and current_opt in ("C", "D")
            and len(current_q["options"]) >= 4
            and re.match(r"^(Tras |Posteriormente|Seguidamente|A continuación|Finalmente|Para |Una vez |Por último|Entre las|El usuario|Un usuario|En el |En la |Como parte)", line)
        ):
            finalize_current()
            pending_context = [line]
            continue

        # Append continuation line
        if current_q is None:
            if is_practical_case:
                pending_context.append(line)
            continue

        if current_opt is not None:
            # Sometimes an option line contains an inline next option like "A) foo B) bar" - handle cleanly
            current_q["options"][current_opt] += " " + line
        else:
            current_q["question_text"] += " " + line

    finalize_current()

    # Handle edge case where two options appeared on the same line (e.g. "A) Sí   B) No")
    for q in questions:
        for letter in ["A", "B", "C"]:
            next_letter = chr(ord(letter) + 1)
            if letter in q["options"] and next_letter not in q["options"]:
                parts = re.split(rf"\s+{next_letter}\)\s+", q["options"][letter], maxsplit=1)
                if len(parts) == 2:
                    q["options"][letter] = parts[0].strip()
                    q["options"][next_letter] = parts[1].strip()

    return questions, warnings


def split_ej2_pages(pdf_path: str) -> tuple[list[str], list[str]]:
    """Split OEP2019_ESTAB_EJ2 cleanly into Supuesto Práctico A and Supuesto Práctico B lines."""
    lines_a: list[str] = []
    lines_b: list[str] = []
    in_b = False
    with pdfplumber.open(pdf_path) as pdf:
        for p_idx in range(1, len(pdf.pages)):  # skip cover page 1
            txt = pdf.pages[p_idx].extract_text(x_tolerance=2, y_tolerance=2) or ""
            if "SUPUESTO PRÁCTICO B" in txt.upper() and "PREGUNTAS DE RESERVA (SUPUESTO PRÁCTICO A)" not in txt.upper():
                in_b = True
            for raw_line in txt.splitlines():
                line = re.sub(r"\s+", " ", raw_line).strip()
                if not line or is_noise_line(line):
                    continue
                if in_b:
                    lines_b.append(line)
                else:
                    lines_a.append(line)
    return lines_a, lines_b


def build_database():
    with open(MANIFEST_PATH, encoding="utf-8") as f:
        manifest = json.load(f)

    parsed_exams: list[dict] = []
    total_questions = 0
    total_warnings = 0

    for exam in manifest:
        code = exam["code"]
        if code in ("OEP2018_PI", "OEP2016_PI"):
            # Scanned PDFs (no native text layer in answer key/questionnaire)
            continue

        if code == "OEP2019_ESTAB_EJ2":
            lines_a, lines_b = split_ej2_pages(exam["questionnaire_file"])
            key_a = parse_answer_key_pdf(exam["key_files"][0]["file"])
            key_b = parse_answer_key_pdf(exam["key_files"][1]["file"])

            for sub_code, sub_title, sub_lines, sub_keys in [
                ("OEP2019_ESTAB_EJ2_A", "OEP 2019 - Libre Estabilización (2º Ej. Supuesto Práctico A)", lines_a, key_a),
                ("OEP2019_ESTAB_EJ2_B", "OEP 2019 - Libre Estabilización (2º Ej. Supuesto Práctico B)", lines_b, key_b),
            ]:
                qs, warns = parse_questions_from_lines(sub_lines, set(sub_keys.keys()), is_practical_case=True)
                matched = []
                for q in qs:
                    ans = sub_keys.get(q["number"])
                    if ans and ans in q["options"]:
                        q["correct_option"] = ans
                        matched.append(q)
                    else:
                        warns.append(f"Q{q['number']}: answer={ans}, opts={list(q['options'].keys())}")
                missing = sorted(set(sub_keys.keys()) - {q["number"] for q in matched})
                if missing:
                    warns.append(f"Missing numbers: {missing}")
                print(f"[{sub_code}] keys={len(sub_keys)} parsed={len(qs)} matched={len(matched)} warns={len(warns)}")
                for w in warns[:5]:
                    print("  WARN:", w)
                total_warnings += len(warns)
                total_questions += len(matched)
                parsed_exams.append({
                    "code": sub_code,
                    "title": sub_title,
                    "year": exam["year"],
                    "turn": exam["turn"],
                    "exercise_type": exam["exercise_type"],
                    "source_page": exam["source_page"],
                    "questionnaire_url": exam["questionnaire_url"],
                    "answer_key_url": exam["key_files"][0]["url"] if sub_code.endswith("_A") else exam["key_files"][1]["url"],
                    "questions": matched,
                })
            continue

        keys = parse_answer_key_pdf(exam["key_files"][0]["file"])
        lines = extract_clean_lines(exam["questionnaire_file"], start_page=2)
        qs, warns = parse_questions_from_lines(lines, set(keys.keys()), is_practical_case=False)

        matched = []
        for q in qs:
            ans = keys.get(q["number"])
            if ans and ans in q["options"]:
                q["correct_option"] = ans
                matched.append(q)
            else:
                warns.append(f"Q{q['number']}: answer={ans}, opts={list(q['options'].keys())}, text={q['question_text'][:60]}")

        missing = sorted(set(keys.keys()) - {q["number"] for q in matched})
        if missing:
            warns.append(f"Missing numbers from key: {missing}")

        print(f"[{code}] keys={len(keys)} parsed={len(qs)} matched={len(matched)} warns={len(warns)}")
        for w in warns[:10]:
            print("  WARN:", w)

        total_warnings += len(warns)
        total_questions += len(matched)
        parsed_exams.append({
            "code": code,
            "title": exam["title"],
            "year": exam["year"],
            "turn": exam["turn"],
            "exercise_type": exam["exercise_type"],
            "source_page": exam["source_page"],
            "questionnaire_url": exam["questionnaire_url"],
            "answer_key_url": exam["key_files"][0]["url"],
            "questions": matched,
        })

    print("=" * 90)
    print(f"TOTAL EXAMS PARSED: {len(parsed_exams)} | TOTAL VERIFIED QUESTIONS: {total_questions} | WARNINGS: {total_warnings}")

    # Save JSON export
    with open(JSON_EXPORT_PATH, "w", encoding="utf-8") as f:
        json.dump(parsed_exams, f, ensure_ascii=False, indent=2)

    # Build SQLite database
    if DB_PATH.exists():
        DB_PATH.unlink()

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.executescript(
        """
        PRAGMA foreign_keys = ON;

        CREATE TABLE exams (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT UNIQUE NOT NULL,
            title TEXT NOT NULL,
            year INTEGER NOT NULL,
            turn TEXT NOT NULL,
            exercise_type TEXT NOT NULL,
            source_page TEXT NOT NULL,
            questionnaire_url TEXT NOT NULL,
            answer_key_url TEXT NOT NULL,
            question_count INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE questions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            exam_id INTEGER NOT NULL,
            question_number INTEGER NOT NULL,
            section TEXT NOT NULL,
            context_text TEXT,
            question_text TEXT NOT NULL,
            option_a TEXT NOT NULL,
            option_b TEXT NOT NULL,
            option_c TEXT NOT NULL,
            option_d TEXT,
            correct_option TEXT NOT NULL,
            FOREIGN KEY (exam_id) REFERENCES exams(id) ON DELETE CASCADE,
            UNIQUE (exam_id, question_number)
        );

        CREATE TABLE test_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mode TEXT NOT NULL,
            mode_label TEXT NOT NULL,
            exam_filter TEXT,
            penalty_enabled INTEGER NOT NULL DEFAULT 1,
            time_limit_minutes INTEGER,
            total_questions INTEGER NOT NULL,
            answered_count INTEGER NOT NULL DEFAULT 0,
            correct_count INTEGER NOT NULL DEFAULT 0,
            wrong_count INTEGER NOT NULL DEFAULT 0,
            blank_count INTEGER NOT NULL DEFAULT 0,
            score_raw REAL NOT NULL DEFAULT 0,
            score_percent REAL NOT NULL DEFAULT 0,
            score_over_10 REAL NOT NULL DEFAULT 0,
            duration_seconds INTEGER NOT NULL DEFAULT 0,
            started_at TEXT NOT NULL,
            finished_at TEXT
        );

        CREATE TABLE test_answers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id INTEGER NOT NULL,
            question_id INTEGER NOT NULL,
            position INTEGER NOT NULL,
            selected_option TEXT,
            is_correct INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (session_id) REFERENCES test_sessions(id) ON DELETE CASCADE,
            FOREIGN KEY (question_id) REFERENCES questions(id) ON DELETE CASCADE
        );
        """
    )

    for ex in parsed_exams:
        cur.execute(
            """
            INSERT INTO exams (code, title, year, turn, exercise_type, source_page, questionnaire_url, answer_key_url, question_count)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ex["code"],
                ex["title"],
                ex["year"],
                ex["turn"],
                ex["exercise_type"],
                ex["source_page"],
                ex["questionnaire_url"],
                ex["answer_key_url"],
                len(ex["questions"]),
            ),
        )
        exam_id = cur.lastrowid
        for q in ex["questions"]:
            cur.execute(
                """
                INSERT INTO questions (
                    exam_id, question_number, section, context_text, question_text,
                    option_a, option_b, option_c, option_d, correct_option
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    exam_id,
                    q["number"],
                    q["section"],
                    q["context_text"],
                    q["question_text"],
                    q["options"].get("A", ""),
                    q["options"].get("B", ""),
                    q["options"].get("C", ""),
                    q["options"].get("D"),
                    q["correct_option"],
                ),
            )

    conn.commit()
    conn.close()
    print(f"SQLite DB created at: {DB_PATH}")


if __name__ == "__main__":
    build_database()
