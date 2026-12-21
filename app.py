"""
Capoeira CRM, Registration, Attendance & SUMIT Payment Server.
Zero external dependencies — runs with standard Python 3 + SQLite.
"""

import csv
import datetime
import io
import json
import os
import re
import sqlite3
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None

import sumit_client


def israel_today() -> datetime.date:
    if ZoneInfo is not None:
        try:
            return datetime.datetime.now(ZoneInfo("Asia/Jerusalem")).date()
        except Exception:
            pass
    return datetime.date.today()

DATABASE_URL = os.environ.get("DATABASE_URL", "")
if DATABASE_URL:
    import psycopg2
    import psycopg2.extras

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
DB_PATH = os.path.join(BASE_DIR, "capoeira.db")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "capoeira1234")
OWNER_WHATSAPP_PHONE = os.environ.get("OWNER_WHATSAPP_PHONE", "972549130555")


def notify_owner_whatsapp(message: str) -> None:
    """
    Send an instant WhatsApp notification to Ilay's phone asynchronously (0ms impact on user).
    Supports:
    1. CallMeBot Free Personal WhatsApp API (env: CALLMEBOT_API_KEY)
    2. GREEN-API Free Developer Plan (env: GREEN_API_INSTANCE_ID + GREEN_API_TOKEN)
    """
    callmebot_key = os.environ.get("CALLMEBOT_API_KEY", "").strip()
    green_id = os.environ.get("GREEN_API_INSTANCE_ID", "").strip()
    green_token = os.environ.get("GREEN_API_TOKEN", "").strip()
    phone = re.sub(r"\D", "", OWNER_WHATSAPP_PHONE)
    if phone.startswith("0"):
        phone = "972" + phone[1:]

    if not callmebot_key and not (green_id and green_token):
        return

    def _send():
        try:
            if callmebot_key:
                qs = urllib.parse.urlencode({"phone": phone, "text": message, "apikey": callmebot_key})
                url = f"https://api.callmebot.com/whatsapp.php?{qs}"
                req = urllib.request.Request(url, headers={"User-Agent": "CapoeiraCRM/1.0"})
                with urllib.request.urlopen(req, timeout=15):
                    pass
            elif green_id and green_token:
                url = f"https://api.green-api.com/waInstance{green_id}/sendMessage/{green_token}"
                body = json.dumps({"chatId": f"{phone}@c.us", "message": message}).encode("utf-8")
                req = urllib.request.Request(
                    url, data=body, headers={"Content-Type": "application/json"}, method="POST"
                )
                with urllib.request.urlopen(req, timeout=15):
                    pass
        except Exception as exc:
            print("WhatsApp notify error:", exc)

    threading.Thread(target=_send, daemon=True).start()


def get_db():
    if DATABASE_URL:
        return psycopg2.connect(DATABASE_URL, cursor_factory=psycopg2.extras.RealDictCursor)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _q(sql: str) -> str:
    return sql.replace("?", "%s") if DATABASE_URL else sql


def _fetchall(conn, sql: str, params: tuple = ()):
    cur = conn.cursor()
    cur.execute(_q(sql), params)
    return cur.fetchall()


def _fetchone(conn, sql: str, params: tuple = ()):
    cur = conn.cursor()
    cur.execute(_q(sql), params)
    return cur.fetchone()


def _exec(conn, sql: str, params: tuple = ()):
    cur = conn.cursor()
    cur.execute(_q(sql), params)
    return cur


def init_db() -> None:
    conn = get_db()
    cur = conn.cursor()
    pk = "SERIAL PRIMARY KEY" if DATABASE_URL else "INTEGER PRIMARY KEY AUTOINCREMENT"
    stmts = [
        f"""
        CREATE TABLE IF NOT EXISTS groups (
            id {pk},
            location TEXT NOT NULL,
            name TEXT NOT NULL,
            day_of_week TEXT NOT NULL,
            time_range TEXT NOT NULL,
            monthly_price INTEGER NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS students (
            id {pk},
            group_id INTEGER NOT NULL,
            child_name TEXT NOT NULL,
            child_age TEXT DEFAULT '',
            parent_name TEXT NOT NULL,
            parent_phone TEXT NOT NULL,
            parent_email TEXT DEFAULT '',
            medical_notes TEXT DEFAULT '',
            emergency_name TEXT DEFAULT '',
            emergency_phone TEXT DEFAULT '',
            photo_consent INTEGER DEFAULT 0,
            terms_accepted INTEGER DEFAULT 1,
            plan_type TEXT NOT NULL DEFAULT 'monthly',
            payment_status TEXT NOT NULL DEFAULT 'pending',
            status TEXT NOT NULL DEFAULT 'active',
            leave_date TEXT DEFAULT '',
            leave_reason TEXT DEFAULT '',
            last_paid_month TEXT DEFAULT '',
            monthly_amount INTEGER DEFAULT 0,
            already_paid_current INTEGER DEFAULT 0,
            sumit_customer_id TEXT DEFAULT '',
            sumit_recurring_id TEXT DEFAULT '',
            created_at TEXT NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS attendance (
            id {pk},
            student_id INTEGER NOT NULL,
            group_id INTEGER NOT NULL,
            session_date TEXT NOT NULL,
            present INTEGER NOT NULL DEFAULT 1,
            UNIQUE(student_id, session_date)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS coupons (
            code TEXT PRIMARY KEY,
            discount_percent INTEGER NOT NULL
        )
        """,
    ]
    for s in stmts:
        cur.execute(s)
    conn.commit()

    for col, col_def in (
        ("emergency_name", "TEXT DEFAULT ''"),
        ("emergency_phone", "TEXT DEFAULT ''"),
        ("monthly_amount", "INTEGER DEFAULT 0"),
        ("already_paid_current", "INTEGER DEFAULT 0"),
        ("sumit_customer_id", "TEXT DEFAULT ''"),
        ("sumit_recurring_id", "TEXT DEFAULT ''"),
    ):
        try:
            cur.execute(f"ALTER TABLE students ADD COLUMN {col} {col_def}")
            conn.commit()
        except Exception:
            conn.rollback()

    cur.execute("SELECT COUNT(*) AS cnt FROM groups")
    count = cur.fetchone()["cnt"]
    if count == 0:
        for g in [
            ("יפתח", "קבוצת גנים (4-6)", "שלישי", "16:30-17:15", 200),
            ("יפתח", "קבוצת א׳-ג׳", "שלישי", "17:15-18:00", 200),
            ("עמיר", "קבוצת גנים (4-6)", "חמישי", "16:45-17:30", 240),
            ("עמיר", "קבוצת א׳-ג׳", "חמישי", "17:30-18:15", 240),
            ("דפנה", "קבוצת בוגרים", "רביעי", "20:15-21:30", 260),
        ]:
            cur.execute(_q("INSERT INTO groups (location, name, day_of_week, time_range, monthly_price) VALUES (?, ?, ?, ?, ?)"), g)
    cur.execute("SELECT COUNT(*) AS cnt FROM coupons")
    coupon_count = cur.fetchone()["cnt"]
    if coupon_count == 0:
        for c in [("סטודנט", 10), ("סופרמן", 15)]:
            cur.execute(_q("INSERT INTO coupons (code, discount_percent) VALUES (?, ?)"), c)
    conn.commit()
    conn.close()


def get_consecutive_absences(cur, student_id: int) -> int:
    cur.execute(
        _q("SELECT present FROM attendance WHERE student_id = ? ORDER BY session_date DESC LIMIT 5"),
        (student_id,),
    )
    rows = cur.fetchall()
    streak = 0
    for r in rows:
        if r["present"] == 0:
            streak += 1
        else:
            break
    return streak


def get_all_consecutive_absences(conn) -> dict:
    """Compute consecutive absence streak for all students in ONE batch query."""
    rows = _fetchall(conn, "SELECT student_id, present FROM attendance ORDER BY student_id, session_date DESC")
    streaks = {}
    done = set()
    for r in rows:
        sid = r["student_id"]
        if sid in done:
            continue
        if r["present"] == 0:
            streaks[sid] = streaks.get(sid, 0) + 1
        else:
            streaks.setdefault(sid, 0)
            done.add(sid)
    return streaks


class CapoeiraHandler(BaseHTTPRequestHandler):
    def _send_json(self, data, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, filepath: str, content_type: str) -> None:
        if not os.path.isfile(filepath):
            self.send_error(404, "Not Found")
            return
        with open(filepath, "rb") as f:
            content = f.read()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def _read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def _is_admin(self) -> bool:
        token = self.headers.get("X-Admin-Password", "")
        return token == ADMIN_PASSWORD

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/" or path == "/index.html":
            qs = {k.lower(): v[0] for k, v in parse_qs(parsed.query).items()}
            raw_ids = qs.get("student_ids", "") or qs.get("student_id", "")
            sids = [int(x) for x in raw_ids.split(",") if x.strip().isdigit()]
            pay_id = qs.get("og-paymentid", "")
            cust_id = qs.get("og-customerid", "")
            if sids and (pay_id or qs.get("og-documentnumber") or cust_id):
                try:
                    valid_payment = True
                    if pay_id and pay_id.isdigit() and sumit_client.is_configured():
                        p_info = sumit_client.get_payment(int(pay_id))
                        if p_info:
                            valid_payment = bool(p_info.get("ValidPayment", True))
                            if p_info.get("CustomerID"):
                                cust_id = str(p_info["CustomerID"])

                    if valid_payment:
                        conn = get_db()
                        students_rows = []
                        for sid_int in sids:
                            st = _fetchone(
                                conn,
                                """
                                SELECT s.*, g.location, g.name AS group_name, g.monthly_price
                                FROM students s JOIN groups g ON s.group_id = g.id
                                WHERE s.id = ?
                                """,
                                (sid_int,),
                            )
                            if st:
                                students_rows.append(dict(st))

                        # Collect students needing recurring subscription setup
                        need_rec = [
                            st for st in students_rows
                            if st["plan_type"] in ("monthly", "bank_transfer", "trial")
                            and not (st.get("sumit_recurring_id") or "")
                        ]
                        rec_map = {}
                        if need_rec and cust_id and str(cust_id).isdigit():
                            offset = 2 if need_rec[0].get("already_paid_current") else 1
                            date_start, recurrence = sumit_client.compute_recurring_schedule(
                                israel_today(), offset_months=offset
                            )
                            rec_items = [
                                {
                                    "description": f"חוג קפוארה - {st['location']} {st['group_name']} ({st['child_name']})",
                                    "amount": st.get("monthly_amount") or st["monthly_price"],
                                }
                                for st in need_rec
                            ]
                            rec_res = sumit_client.create_recurring_subscription(
                                customer_id=int(cust_id),
                                items=rec_items,
                                date_start=date_start,
                                recurrence=recurrence,
                            )
                            if rec_res.get("ok"):
                                returned_ids = rec_res.get("recurring_ids") or []
                                for idx, st in enumerate(need_rec):
                                    if idx < len(returned_ids):
                                        rec_map[st["id"]] = returned_ids[idx]
                                    elif returned_ids:
                                        rec_map[st["id"]] = returned_ids[0]

                        newly_paid = [st for st in students_rows if st.get("payment_status") != "paid"]
                        for st in students_rows:
                            rec_id = rec_map.get(st["id"], st.get("sumit_recurring_id") or "")
                            _exec(
                                conn,
                                """
                                UPDATE students
                                SET payment_status = 'paid',
                                    plan_type = CASE WHEN plan_type IN ('bank_transfer', 'trial') THEN 'monthly' ELSE plan_type END,
                                    last_paid_month = ?,
                                    sumit_customer_id = COALESCE(NULLIF(?, ''), sumit_customer_id),
                                    sumit_recurring_id = COALESCE(NULLIF(?, ''), sumit_recurring_id)
                                WHERE id = ?
                                """,
                                (datetime.date.today().strftime("%Y-%m"), str(cust_id), str(rec_id), st["id"]),
                            )
                        conn.commit()
                        conn.close()
                        if newly_paid:
                            names = ", ".join(f"{st['child_name']} ({st['location']} - {st['group_name']})" for st in newly_paid)
                            p0 = newly_paid[0]
                            notify_owner_whatsapp(
                                f"✅ התקבל תשלום והושלמה הרשמה!\nמשתתף/ת: {names}\nהורה: {p0['parent_name']} ({p0['parent_phone']})"
                            )
                except Exception as exc:
                    print("Redirect callback error:", exc)
            self._send_file(os.path.join(STATIC_DIR, "index.html"), "text/html; charset=utf-8")
            return
        if path == "/admin" or path == "/admin.html":
            self._send_file(os.path.join(STATIC_DIR, "admin.html"), "text/html; charset=utf-8")
            return
        if path.startswith("/images/"):
            filename = os.path.basename(path)
            ext = os.path.splitext(filename)[1].lower()
            ctype = "image/png" if ext == ".png" else "image/jpeg"
            self._send_file(os.path.join(STATIC_DIR, "images", filename), ctype)
            return

        if path == "/api/groups":
            conn = get_db()
            rows = _fetchall(conn, "SELECT * FROM groups ORDER BY id")
            conn.close()
            self._send_json([dict(r) for r in rows])
            return

        if path == "/api/check-coupon":
            qs = parse_qs(parsed.query)
            code = qs.get("code", [""])[0].strip()
            conn = get_db()
            row = _fetchone(conn, "SELECT code, discount_percent FROM coupons WHERE code = ?", (code,))
            conn.close()
            if row:
                self._send_json({"valid": True, "code": row["code"], "discount_percent": row["discount_percent"]})
            else:
                self._send_json({"valid": False, "error": "קוד הנחה לא נמצא"}, 404)
            return

        if path == "/api/admin/students":
            if not self._is_admin():
                self._send_json({"error": "Unauthorized"}, 401)
                return
            conn = get_db()
            cur = conn.cursor()
            rows = _fetchall(
                conn,
                """
                SELECT s.*, g.location, g.name AS group_name, g.monthly_price, g.day_of_week, g.time_range
                FROM students s
                JOIN groups g ON s.group_id = g.id
                ORDER BY
                    CASE WHEN s.payment_status = 'failed' THEN 0
                         WHEN s.payment_status = 'pending' THEN 1
                         ELSE 2 END,
                    s.id DESC
                """,
            )
            streaks = get_all_consecutive_absences(conn)
            result = []
            for r in rows:
                item = dict(r)
                item["consecutive_absences"] = streaks.get(r["id"], 0)
                result.append(item)
            conn.close()
            self._send_json(result)
            return

        if path == "/api/admin/attendance":
            if not self._is_admin():
                self._send_json({"error": "Unauthorized"}, 401)
                return
            qs = parse_qs(parsed.query)
            group_id = qs.get("group_id", [""])[0]
            session_date = qs.get("date", [datetime.date.today().isoformat()])[0]
            if not group_id:
                self._send_json({"error": "group_id required"}, 400)
                return
            conn = get_db()
            cur = conn.cursor()
            students = _fetchall(
                conn,
                """
                SELECT s.*, g.location, g.name AS group_name
                FROM students s
                JOIN groups g ON s.group_id = g.id
                WHERE s.group_id = ? AND s.status = 'active' AND s.payment_status != 'pending'
                ORDER BY s.child_name
                """,
                (group_id,),
            )
            att_rows = _fetchall(
                conn,
                "SELECT student_id, present FROM attendance WHERE group_id = ? AND session_date = ?",
                (group_id, session_date),
            )
            prev_row = _fetchone(
                conn,
                "SELECT MAX(session_date) AS prev_date FROM attendance WHERE group_id = ? AND session_date < ?",
                (group_id, session_date),
            )
            prev_date = (dict(prev_row).get("prev_date") if prev_row else None) or ""
            prev_map = {}
            if prev_date:
                prev_att_rows = _fetchall(
                    conn,
                    "SELECT student_id, present FROM attendance WHERE group_id = ? AND session_date = ?",
                    (group_id, prev_date),
                )
                prev_map = {r["student_id"]: r["present"] for r in prev_att_rows}

            streaks = get_all_consecutive_absences(conn)
            att_map = {r["student_id"]: r["present"] for r in att_rows}
            out = []
            for s in students:
                d = dict(s)
                d["present"] = att_map.get(s["id"], None)
                d["prev_date"] = prev_date
                d["prev_present"] = prev_map.get(s["id"], None)
                d["consecutive_absences"] = streaks.get(s["id"], 0)
                out.append(d)
            conn.close()
            self._send_json(out)
            return

        self.send_error(404, "Not Found")

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/register":
            data = self._read_json_body()
            children_input = data.get("children")
            if not children_input:
                children_input = [
                    {
                        "group_id": data.get("group_id"),
                        "child_name": data.get("child_name", ""),
                        "child_age": data.get("child_age", ""),
                        "medical_notes": data.get("medical_notes", ""),
                    }
                ]

            if not data.get("parent_name") or not data.get("parent_phone") or not data.get("plan_type"):
                self._send_json({"error": "חסרים פרטי הורה או סוג הרשמה"}, 400)
                return

            for ch in children_input:
                if not ch.get("group_id") or not (ch.get("child_name") or "").strip():
                    self._send_json({"error": "נא למלא שם וקבוצה לכל משתתף"}, 400)
                    return

            conn = get_db()
            cur = conn.cursor()

            plan_type = data["plan_type"]  # 'trial' | 'monthly' | 'annual'
            initial_payment_status = "trial" if plan_type == "trial" else "pending"
            already_paid_current = 1 if (plan_type == "monthly" and data.get("already_paid_current")) else 0
            now_iso = datetime.datetime.now().isoformat(timespec="seconds")

            coupon_code = (data.get("coupon_code") or "").strip()
            discount_pct = 0
            if coupon_code:
                c_row = _fetchone(conn, "SELECT discount_percent FROM coupons WHERE code = ?", (coupon_code,))
                if c_row:
                    discount_pct = c_row["discount_percent"]

            insert_sql = """
                INSERT INTO students (
                    group_id, child_name, child_age, parent_name, parent_phone, parent_email,
                    medical_notes, emergency_name, emergency_phone, photo_consent, terms_accepted,
                    plan_type, payment_status, monthly_amount, already_paid_current, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)
            """ + (" RETURNING id" if DATABASE_URL else "")

            student_ids = []
            payment_items = []
            today_il = israel_today()
            is_half_month = (plan_type == "monthly" and not already_paid_current and today_il.day >= 16)
            curr_m_label = f"{today_il.month:02d}/{today_il.year}"
            next_m_label = ""
            if plan_type == "monthly" and already_paid_current:
                next_m_date, _ = sumit_client.compute_recurring_schedule(today_il, offset_months=1)
                next_m_label = f"{next_m_date[5:7]}/{next_m_date[0:4]}"

            for ch in children_input:
                grp = _fetchone(conn, "SELECT * FROM groups WHERE id = ?", (ch["group_id"],))
                if not grp:
                    conn.close()
                    self._send_json({"error": "קבוצה לא נמצאה"}, 404)
                    return
                base_monthly = grp["monthly_price"]
                discounted_monthly = round(base_monthly * (100 - discount_pct) / 100)
                if plan_type == "monthly":
                    item_amount = round(discounted_monthly * 0.5) if is_half_month else discounted_monthly
                else:
                    item_amount = round(base_monthly * 10 * (100 - discount_pct) / 100)
                c_name = ch["child_name"].strip()
                clean_phone = "".join(c for c in data["parent_phone"] if c.isdigit())

                # Check if this child already exists as 'trial' or 'pending' to upgrade in-place without duplicates
                candidates = _fetchall(
                    conn,
                    "SELECT id, parent_phone, payment_status FROM students WHERE child_name = ? AND status = 'active' AND payment_status IN ('trial', 'pending')",
                    (c_name,),
                )
                existing_row = None
                for cand in candidates:
                    cand_phone = "".join(c for c in (cand["parent_phone"] or "") if c.isdigit())
                    if cand_phone and cand_phone == clean_phone:
                        existing_row = dict(cand)
                        break

                if existing_row:
                    sid = existing_row["id"]
                    keep_status = "trial" if existing_row["payment_status"] == "trial" else initial_payment_status
                    _exec(
                        conn,
                        """
                        UPDATE students
                        SET group_id = ?, child_age = ?, parent_name = ?, parent_phone = ?, parent_email = ?,
                            medical_notes = ?, emergency_name = ?, emergency_phone = ?, photo_consent = ?,
                            terms_accepted = ?, plan_type = ?, payment_status = ?, monthly_amount = ?,
                            already_paid_current = ?
                        WHERE id = ?
                        """,
                        (
                            grp["id"],
                            (ch.get("child_age") or "").strip(),
                            data["parent_name"].strip(),
                            data["parent_phone"].strip(),
                            data.get("parent_email", "").strip(),
                            (ch.get("medical_notes") or "").strip(),
                            data.get("emergency_name", "").strip(),
                            data.get("emergency_phone", "").strip(),
                            1 if data.get("photo_consent") else 0,
                            1 if data.get("terms_accepted", True) else 0,
                            plan_type,
                            keep_status,
                            discounted_monthly if plan_type == "monthly" else 0,
                            already_paid_current,
                            sid,
                        ),
                    )
                else:
                    cur.execute(
                        _q(insert_sql),
                        (
                            grp["id"],
                            c_name,
                            (ch.get("child_age") or "").strip(),
                            data["parent_name"].strip(),
                            data["parent_phone"].strip(),
                            data.get("parent_email", "").strip(),
                            (ch.get("medical_notes") or "").strip(),
                            data.get("emergency_name", "").strip(),
                            data.get("emergency_phone", "").strip(),
                            1 if data.get("photo_consent") else 0,
                            1 if data.get("terms_accepted", True) else 0,
                            plan_type,
                            initial_payment_status,
                            discounted_monthly if plan_type == "monthly" else 0,
                            already_paid_current,
                            now_iso,
                        ),
                    )
                    sid = cur.fetchone()["id"] if DATABASE_URL else cur.lastrowid
                student_ids.append(sid)

                if plan_type == "monthly" and already_paid_current:
                    desc = f"חוג קפוארה - {grp['location']} {grp['name']} - {c_name} (עבור {next_m_label})"
                elif is_half_month:
                    desc = f"חוג קפוארה - {grp['location']} {grp['name']} - {c_name} (חצי חודש {curr_m_label})"
                else:
                    desc = f"חוג קפוארה - {grp['location']} {grp['name']} - {c_name} ({'תשלום חודשי' if plan_type == 'monthly' else 'תשלום שנתי'})"
                payment_items.append({"description": desc, "amount": item_amount})

            conn.commit()
            conn.close()

            summary_children = ", ".join(
                f"{ch['child_name'].strip()}" for ch in children_input
            )
            if plan_type == "trial":
                notify_owner_whatsapp(
                    f"🆕 הרשמה חדשה לשיעור ניסיון!\nמשתתף/ת: {summary_children}\nהורה: {data['parent_name'].strip()} ({data['parent_phone'].strip()})"
                )
                self._send_json({
                    "ok": True,
                    "student_id": student_ids[0],
                    "student_ids": student_ids,
                    "trial": True,
                    "message": "ההרשמה לשיעור הניסיון התקבלה בהצלחה! נתראה באימון.",
                })
                return

            notify_owner_whatsapp(
                f"📝 מילא/ה טופס הרשמה לחוג (עבר/ה לתשלום):\nמשתתף/ת: {summary_children}\nהורה: {data['parent_name'].strip()} ({data['parent_phone'].strip()})"
            )

            ids_csv = ",".join(str(x) for x in student_ids)
            host = self.headers.get("Host", "localhost:8000")
            scheme = "https" if "onrender.com" in host else "http"
            payment_res = sumit_client.create_payment_page(
                student_id=student_ids[0],
                student_ids_csv=ids_csv,
                parent_name=data["parent_name"],
                parent_email=data.get("parent_email", ""),
                parent_phone=data["parent_phone"],
                items=payment_items,
                is_recurring=(plan_type == "monthly"),
                redirect_url=f"{scheme}://{host}/?paid=1&student_ids={ids_csv}",
                webhook_url=f"{scheme}://{host}/api/sumit/webhook?student_ids={ids_csv}",
            )
            if payment_res.get("demo"):
                conn = get_db()
                for sid in student_ids:
                    _exec(
                        conn,
                        "UPDATE students SET payment_status = 'paid', last_paid_month = ? WHERE id = ?",
                        (datetime.date.today().strftime("%Y-%m"), sid),
                    )
                conn.commit()
                conn.close()

            self._send_json({"ok": True, "student_id": student_ids[0], "student_ids": student_ids, **payment_res})
            return

        if path == "/api/sumit/webhook":
            qs_url = parse_qs(parsed.query)
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length).decode("utf-8", errors="replace") if length > 0 else ""
            ctype = self.headers.get("Content-Type", "")
            if "application/x-www-form-urlencoded" in ctype:
                qs = parse_qs(raw)
                data = {k: v[0] for k, v in qs.items()}
            else:
                try:
                    data = json.loads(raw) if raw else {}
                except Exception:
                    qs = parse_qs(raw)
                    data = {k: v[0] for k, v in qs.items()} if qs else {}

            student_id = None
            if qs_url.get("student_id"):
                try:
                    student_id = int(qs_url["student_id"][0])
                except ValueError:
                    student_id = None
            if not student_id:
                ext_id = str(data.get("ExternalData") or data.get("ExternalIdentifier") or "")
                if ext_id.startswith("student_"):
                    try:
                        student_id = int(ext_id.replace("student_", ""))
                    except ValueError:
                        student_id = None

            if student_id:
                status_val = data.get("Status")
                explicit_fail = (status_val is not None and str(status_val) not in ("0", "Success", "True", "true")) or (
                    data.get("Success") is False or str(data.get("Success")).lower() == "false"
                )
                conn = get_db()
                if not explicit_fail:
                    _exec(
                        conn,
                        "UPDATE students SET payment_status = 'paid', last_paid_month = ? WHERE id = ?",
                        (datetime.date.today().strftime("%Y-%m"), student_id),
                    )
                else:
                    _exec(conn, "UPDATE students SET payment_status = 'failed' WHERE id = ?", (student_id,))
                conn.commit()
                conn.close()
            self._send_json({"ok": True})
            return

        if not self._is_admin():
            self._send_json({"error": "Unauthorized"}, 401)
            return

        if path == "/api/admin/attendance":
            data = self._read_json_body()
            student_id = data.get("student_id")
            group_id = data.get("group_id")
            session_date = data.get("date")
            present = 1 if data.get("present") else 0
            conn = get_db()
            cur = conn.cursor()
            _exec(
                conn,
                """
                INSERT INTO attendance (student_id, group_id, session_date, present)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(student_id, session_date) DO UPDATE SET present = excluded.present
                """,
                (student_id, group_id, session_date, present),
            )
            conn.commit()
            streak = get_consecutive_absences(cur, student_id)
            conn.close()
            self._send_json({"ok": True, "consecutive_absences": streak})
            return

        if path == "/api/admin/student-status":
            data = self._read_json_body()
            student_id = data.get("student_id")
            conn = get_db()
            cancelled_recurring = False
            if data.get("status") == "left":
                st = _fetchone(conn, "SELECT sumit_customer_id, sumit_recurring_id FROM students WHERE id = ?", (student_id,))
                st = dict(st) if st else {}
                if st.get("sumit_customer_id") and st.get("sumit_recurring_id") and data.get("cancel_recurring", True):
                    c_res = sumit_client.cancel_recurring_subscription(
                        customer_id=int(st["sumit_customer_id"]),
                        recurring_item_id=int(st["sumit_recurring_id"]),
                    )
                    if c_res.get("ok"):
                        cancelled_recurring = True
                        _exec(conn, "UPDATE students SET sumit_recurring_id = '' WHERE id = ?", (student_id,))
                _exec(
                    conn,
                    "UPDATE students SET status = 'left', leave_date = ?, leave_reason = ? WHERE id = ?",
                    (datetime.date.today().isoformat(), data.get("leave_reason", ""), student_id),
                )
            elif data.get("status") == "active":
                _exec(
                    conn,
                    "UPDATE students SET status = 'active', leave_date = '', leave_reason = '' WHERE id = ?",
                    (student_id,),
                )
            if data.get("payment_status"):
                _exec(
                    conn,
                    "UPDATE students SET payment_status = ? WHERE id = ?",
                    (data["payment_status"], student_id),
                )
            if data.get("group_id"):
                _exec(
                    conn,
                    "UPDATE students SET group_id = ? WHERE id = ?",
                    (int(data["group_id"]), student_id),
                )
            conn.commit()
            conn.close()
            self._send_json({"ok": True, "cancelled_recurring": cancelled_recurring})
            return

        if path == "/api/admin/add-student":
            data = self._read_json_body()
            child_name = (data.get("child_name") or "").strip()
            parent_name = (data.get("parent_name") or "").strip() or child_name
            parent_phone = (data.get("parent_phone") or "").strip()
            group_id = int(data.get("group_id") or 1)
            pay_status = data.get("payment_status") or "paid"
            if not child_name:
                self._send_json({"error": "חסר שם תלמיד/ה"}, 400)
                return
            conn = get_db()
            grp = _fetchone(conn, "SELECT monthly_price FROM groups WHERE id = ?", (group_id,))
            m_price = grp["monthly_price"] if grp else 0
            now_iso = datetime.datetime.now().isoformat(timespec="seconds")
            _exec(
                conn,
                """
                INSERT INTO students (
                    group_id, child_name, child_age, parent_name, parent_phone, parent_email,
                    medical_notes, photo_consent, terms_accepted, plan_type, payment_status,
                    monthly_amount, status, created_at
                ) VALUES (?, ?, '', ?, ?, ?, '', 0, 1, 'monthly', ?, ?, 'active', ?)
                """,
                (
                    group_id,
                    child_name,
                    parent_name,
                    parent_phone,
                    (data.get("parent_email") or "").strip(),
                    pay_status,
                    m_price,
                    now_iso,
                ),
            )
            conn.commit()
            conn.close()
            self._send_json({"ok": True})
            return

        if path == "/api/admin/payment-link":
            data = self._read_json_body()
            raw_ids = data.get("student_ids") or ([data.get("student_id")] if data.get("student_id") else [])
            sids = [int(x) for x in raw_ids if x]
            if not sids:
                self._send_json({"error": "תלמיד לא נמצא"}, 404)
                return
            conn = get_db()
            rows_dicts = []
            for sid_int in sids:
                r = _fetchone(
                    conn,
                    """
                    SELECT s.*, g.location, g.name AS group_name, g.monthly_price
                    FROM students s JOIN groups g ON s.group_id = g.id
                    WHERE s.id = ?
                    """,
                    (sid_int,),
                )
                if r:
                    rows_dicts.append(dict(r))
            conn.close()
            if not rows_dicts:
                self._send_json({"error": "תלמיד לא נמצא"}, 404)
                return

            first = rows_dicts[0]
            today_il = israel_today()
            payment_items = []
            for rd in rows_dicts:
                full_monthly = rd.get("monthly_amount") or rd["monthly_price"]
                is_half = (not rd.get("already_paid_current")) and (today_il.day >= 16)
                charge_now = round(full_monthly * 0.5) if is_half else full_monthly
                link_desc = (
                    f"חוג קפוארה - {rd['location']} {rd['group_name']} ({rd['child_name']}) - חצי חודש {today_il.month:02d}/{today_il.year}"
                    if is_half
                    else f"חוג קפוארה - {rd['location']} {rd['group_name']} ({rd['child_name']})"
                )
                payment_items.append({"description": link_desc, "amount": charge_now})

            ids_csv = ",".join(str(rd["id"]) for rd in rows_dicts)
            host = self.headers.get("Host", "capoeira-crm.onrender.com")
            scheme = "https" if "onrender.com" in host else "http"
            res = sumit_client.create_payment_page(
                student_id=first["id"],
                student_ids_csv=ids_csv,
                parent_name=first["parent_name"],
                parent_email=first["parent_email"],
                parent_phone=first["parent_phone"],
                items=payment_items,
                is_recurring=True,
                redirect_url=f"{scheme}://{host}/?paid=1&student_ids={ids_csv}",
                webhook_url=f"{scheme}://{host}/api/sumit/webhook?student_ids={ids_csv}",
            )
            self._send_json(res)
            return

        if path == "/api/admin/delete-student":
            data = self._read_json_body()
            student_id = data.get("student_id")
            conn = get_db()
            _exec(conn, "DELETE FROM attendance WHERE student_id = ?", (student_id,))
            _exec(conn, "DELETE FROM students WHERE id = ?", (student_id,))
            conn.commit()
            conn.close()
            self._send_json({"ok": True})
            return

        if path == "/api/admin/issue-receipt":
            data = self._read_json_body()
            student_id = data.get("student_id")
            conn = get_db()
            row = _fetchone(
                conn,
                """
                SELECT s.*, g.location, g.name AS group_name, g.monthly_price
                FROM students s JOIN groups g ON s.group_id = g.id
                WHERE s.id = ?
                """,
                (student_id,),
            )
            if not row:
                conn.close()
                self._send_json({"error": "תלמיד לא נמצא"}, 404)
                return

            res = sumit_client.issue_bank_transfer_receipt(
                parent_name=row["parent_name"],
                parent_email=row["parent_email"],
                parent_phone=row["parent_phone"],
                description=f"חוג קפוארה - {row['location']} {row['group_name']} ({row['child_name']})",
                amount=row["monthly_price"],
            )
            if not res.get("error"):
                _exec(
                    conn,
                    "UPDATE students SET payment_status = 'paid', last_paid_month = ? WHERE id = ?",
                    (datetime.date.today().strftime("%Y-%m"), student_id),
                )
                conn.commit()
            conn.close()
            self._send_json(res)
            return

        if path == "/api/admin/import-csv":
            data = self._read_json_body()
            raw_text = (data.get("csv") or "").strip()
            default_group_id = int(data.get("group_id", 1))
            if not raw_text:
                self._send_json({"ok": False, "imported": 0, "error": "לא הודבק טקסט לייבוא"}, 400)
                return

            first_line = raw_text.splitlines()[0]
            delimiter = "\t" if "\t" in first_line else ","
            rows = list(csv.reader(io.StringIO(raw_text), delimiter=delimiter))
            rows = [r for r in rows if any(cell.strip() for cell in r)]
            if not rows:
                self._send_json({"ok": False, "imported": 0, "error": "לא נמצאו שורות"}, 400)
                return

            header_keywords = ("שם", "ילד", "הורה", "טלפון", "תאריך", "גיל", "קבוצה", "מייל", "חירום", "child", "parent", "phone")
            first_joined = " ".join(rows[0]).lower()
            if not any(k in first_joined for k in header_keywords):
                self._send_json({
                    "ok": False,
                    "imported": 0,
                    "error": "לא זוהתה שורת כותרות — סמני ב-Google Sheets גם את השורה הראשונה עם שמות העמודות (שם הילד, שם הורה וכו׳) והעתיקי שוב.",
                })
                return

            headers = [h.strip() for h in rows[0]]
            conn = get_db()
            all_groups = [dict(g) for g in _fetchall(conn, "SELECT * FROM groups ORDER BY id")]

            def split_name_phone(val: str):
                m = re.search(r"(0\d[\d\-\s]{6,10}\d)", val)
                if not m:
                    return val.strip(" -–—,"), ""
                phone_raw = re.sub(r"[\s\-]", "", m.group(1))
                name_part = (val[:m.start()] + " " + val[m.end():]).strip(" -–—,\t")
                return name_part, phone_raw

            def detect_group_id(grp_text: str) -> int:
                if not grp_text:
                    return default_group_id
                t = grp_text.strip()
                loc = None
                if "דפנה" in t or "בוגר" in t:
                    loc = "דפנה"
                elif "עמיר" in t:
                    loc = "עמיר"
                elif "יפתח" in t:
                    loc = "יפתח"
                if not loc:
                    return default_group_id
                loc_groups = [g for g in all_groups if g["location"] == loc]
                if len(loc_groups) == 1:
                    return loc_groups[0]["id"]
                is_gan = any(k in t for k in ("גן", "גנים", "4-6", "4-5", "16:30", "16:45"))
                is_school = any(k in t for k in ("א-ג", "א׳-ג׳", "א'-ג'", "כיתות", "17:15", "17:30"))
                for g in loc_groups:
                    if is_gan and "גנים" in g["name"]:
                        return g["id"]
                    if is_school and ("א" in g["name"] and "גנים" not in g["name"]):
                        return g["id"]
                return loc_groups[0]["id"] if loc_groups else default_group_id

            imported = 0
            now_iso = datetime.datetime.now().isoformat(timespec="seconds")
            for r in rows[1:]:
                rec = {headers[i]: (r[i].strip() if i < len(r) else "") for i in range(len(headers))}
                child_name = ""
                child_age = ""
                parent_name = ""
                parent_phone = ""
                parent_email = ""
                emergency_name = ""
                emergency_phone = ""
                medical_notes = ""
                group_text = ""
                photo_consent = 0

                for h, val in rec.items():
                    if not val:
                        continue
                    hl = h.lower()
                    if not child_name and (hl == "child_name" or "שם הילד" in h or "שם מתאמן" in h or "שם המשתתף" in h or h == "שם מלא"):
                        child_name = val
                    elif not child_age and (hl == "child_age" or "תאריך לידה" in h or h == "גיל"):
                        child_age = val
                    elif "קבוצה" in h or "סניף" in h or "מיקום" in h:
                        group_text = val
                    elif "חירום" in h or "איש קשר נוסף" in h:
                        ename, ephone = split_name_phone(val)
                        if ename and not emergency_name:
                            emergency_name = ename
                        if ephone and not emergency_phone:
                            emergency_phone = ephone
                    elif "הורה" in h or hl == "parent_name":
                        pname, pphone = split_name_phone(val)
                        if pname and not parent_name:
                            parent_name = pname
                        if pphone and not parent_phone:
                            parent_phone = pphone
                    elif ("טלפון" in h or "נייד" in h or hl == "parent_phone") and "חירום" not in h:
                        _, pphone = split_name_phone(val)
                        parent_phone = pphone or val
                    elif "מייל" in h or "דוא" in h or hl == "parent_email" or ("@" in val and not parent_email):
                        parent_email = val
                    elif "צילום" in h or "תמונות" in h:
                        if ("כן" in val or "מאשר" in val) and "לא" not in val:
                            photo_consent = 1
                    elif any(k in h for k in ("רפוא", "רגישו", "בריאות", "הערות", "אלרגי")) or hl == "medical_notes":
                        medical_notes = (medical_notes + " | " + val).strip(" |") if medical_notes else val

                if not child_name:
                    continue
                if not parent_phone:
                    for h, val in rec.items():
                        if "חירום" not in h and val:
                            _, pphone = split_name_phone(val)
                            if pphone:
                                parent_phone = pphone
                                break
                if not parent_name:
                    parent_name = child_name

                target_group_id = detect_group_id(group_text)
                _exec(
                    conn,
                    """
                    INSERT INTO students (
                        group_id, child_name, child_age, parent_name, parent_phone, parent_email,
                        medical_notes, emergency_name, emergency_phone, photo_consent, terms_accepted,
                        plan_type, payment_status, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 'bank_transfer', 'bank_transfer', 'active', ?)
                    """,
                    (
                        target_group_id,
                        child_name,
                        child_age,
                        parent_name,
                        parent_phone,
                        parent_email,
                        medical_notes,
                        emergency_name,
                        emergency_phone,
                        photo_consent,
                        now_iso,
                    ),
                )
                imported += 1
            conn.commit()
            conn.close()
            self._send_json({"ok": True, "imported": imported})
            return

        self.send_error(404, "Not Found")


if __name__ == "__main__":
    init_db()
    port = int(os.environ.get("PORT", 8000))
    server = ThreadingHTTPServer(("0.0.0.0", port), CapoeiraHandler)
    print(f"Capoeira CRM running on http://localhost:{port}")
    print(f"Admin panel: http://localhost:{port}/admin (password: {ADMIN_PASSWORD})")
    server.serve_forever()
