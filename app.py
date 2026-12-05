from datetime import datetime, timedelta
from functools import wraps

from flask import (
    Flask, render_template, request, redirect, url_for,
    flash, jsonify, session, send_file
)
from flask_login import (
    LoginManager, login_user, logout_user,
    login_required, current_user
)
from werkzeug.security import generate_password_hash

from config import Config
from models import db, Professor, Student, ClassSession, Attendance, Setting
from utils.qr_generator import generate_token, create_qr_base64, should_refresh_qr
from utils.location import is_within_radius

app = Flask(__name__)
app.config.from_object(Config)

db.init_app(app)

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = "login"
login_manager.login_message = "لطفاً ابتدا وارد شوید."
login_manager.login_message_category = "warning"


@login_manager.user_loader
def load_user(user_id: str):
    """تشخیص نوع کاربر (استاد یا دانشجو)"""
    if user_id.startswith("student_"):
        student_id = int(user_id.split("_")[1])
        return Student.query.get(student_id)
    else:
        return Professor.query.get(int(user_id))


def professor_required(f):
    """دکوراتور برای صفحاتی که فقط استاد می‌تواند ببیند"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated:
            return redirect(url_for("login"))
        if not isinstance(current_user, Professor):
            flash("دسترسی فقط برای استاد مجاز است.", "danger")
            return redirect(url_for("student_dashboard"))
        return f(*args, **kwargs)
    return decorated_function


def student_required(f):
    """دکوراتور برای صفحاتی که فقط دانشجو می‌تواند ببیند"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated:
            return redirect(url_for("login"))
        if not isinstance(current_user, Student):
            flash("دسترسی فقط برای دانشجو مجاز است.", "danger")
            return redirect(url_for("professor_dashboard"))
        return f(*args, **kwargs)
    return decorated_function


# ==================== صفحات عمومی ====================

@app.route("/")
def index():
    if current_user.is_authenticated:
        if isinstance(current_user, Professor):
            return redirect(url_for("professor_dashboard"))
        return redirect(url_for("student_dashboard"))
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("index"))

    if request.method == "POST":
        user_type = request.form.get("user_type")
        identifier = request.form.get("identifier", "").strip()
        password = request.form.get("password", "")

        if user_type == "professor":
            user = Professor.query.filter_by(username=identifier).first()
        else:
            user = Student.query.filter_by(student_id=identifier).first()

        if user and user.check_password(password):
            login_user(user, remember=True)
            flash("با موفقیت وارد شدید.", "success")
            if user_type == "professor":
                return redirect(url_for("professor_dashboard"))
            return redirect(url_for("student_dashboard"))
        else:
            flash("نام کاربری یا رمز عبور اشتباه است.", "danger")

    return render_template("login.html")


@app.route("/logout")
@login_required
def logout():
    logout_user()
    flash("با موفقیت خارج شدید.", "info")
    return redirect(url_for("login"))


@app.route("/change-password", methods=["GET", "POST"])
@login_required
def change_password():
    if request.method == "POST":
        current = request.form.get("current_password", "")
        new_pass = request.form.get("new_password", "")
        confirm = request.form.get("confirm_password", "")

        if not current_user.check_password(current):
            flash("رمز فعلی اشتباه است.", "danger")
            return redirect(url_for("change_password"))

        if len(new_pass) < 4:
            flash("رمز جدید باید حداقل ۴ کاراکتر باشد.", "danger")
            return redirect(url_for("change_password"))

        if new_pass != confirm:
            flash("رمز جدید و تکرار آن یکسان نیستند.", "danger")
            return redirect(url_for("change_password"))

        current_user.set_password(new_pass)
        db.session.commit()
        flash("رمز عبور با موفقیت تغییر کرد.", "success")
        return redirect(url_for("index"))

    return render_template("change_password.html")


# ==================== پنل استاد ====================

@app.route("/professor")
@login_required
@professor_required
def professor_dashboard():
    total_students = Student.query.filter_by(is_active=True).count()
    total_sessions = ClassSession.query.count()
    return render_template(
        "professor/dashboard.html",
        total_students=total_students,
        total_sessions=total_sessions
    )


@app.route("/professor/students", methods=["GET", "POST"])
@login_required
@professor_required
def manage_students():
    if request.method == "POST":
        # تشخیص نوع درخواست: افزودن تکی یا آپلود اکسل
        if "excel_file" in request.files and request.files["excel_file"].filename:
            return _import_students_from_excel(request.files["excel_file"])

        # افزودن تکی
        student_id = request.form.get("student_id", "").strip()
        full_name = request.form.get("full_name", "").strip()
        password = request.form.get("password", "").strip()

        if not student_id or not full_name:
            flash("شماره دانشجویی و نام کامل الزامی است.", "danger")
            return redirect(url_for("manage_students"))

        existing = Student.query.filter_by(student_id=student_id).first()
        if existing:
            flash(f"شماره دانشجویی «{student_id}» قبلاً ثبت شده است.", "danger")
            return redirect(url_for("manage_students"))

        if not password:
            password = student_id

        student = Student(student_id=student_id, full_name=full_name)
        student.set_password(password)
        db.session.add(student)
        db.session.commit()

        flash(f"دانشجو «{full_name}» با موفقیت اضافه شد. رمز عبور: {password}", "success")
        return redirect(url_for("manage_students"))

    students = Student.query.order_by(Student.student_id).all()
    return render_template("professor/students.html", students=students)


def _import_students_from_excel(file):
    """وارد کردن دانشجویان از فایل اکسل"""
    from openpyxl import load_workbook

    try:
        wb = load_workbook(file, data_only=True)
        ws = wb.active

        added = 0
        skipped = 0
        errors = []

        # از ردیف ۲ شروع کن (ردیف ۱ هدر است)
        for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
            if not row or not row[0]:
                continue

            student_id = str(row[0]).strip() if row[0] else ""
            full_name = str(row[1]).strip() if len(row) > 1 and row[1] else ""
            password = str(row[2]).strip() if len(row) > 2 and row[2] else student_id

            if not student_id or not full_name:
                errors.append(f"ردیف {row_idx}: شماره دانشجویی یا نام خالی است")
                skipped += 1
                continue

            if Student.query.filter_by(student_id=student_id).first():
                skipped += 1
                continue

            student = Student(student_id=student_id, full_name=full_name)
            student.set_password(password)
            db.session.add(student)
            added += 1

        db.session.commit()

        msg = f"{added} دانشجو با موفقیت اضافه شد."
        if skipped:
            msg += f" {skipped} مورد رد شد (تکراری یا ناقص)."
        flash(msg, "success" if added else "warning")

        if errors:
            for err in errors[:5]:  # حداکثر ۵ خطا نشان بده
                flash(err, "danger")

    except Exception as e:
        flash(f"خطا در خواندن فایل اکسل: {str(e)}", "danger")

    return redirect(url_for("manage_students"))


@app.route("/professor/students/template")
@login_required
@professor_required
def download_students_template():
    """دانلود فایل نمونه اکسل برای وارد کردن دانشجویان"""
    import os
    template_path = os.path.join(app.root_path, "static", "students_template.xlsx")
    return send_file(
        template_path,
        as_attachment=True,
        download_name="قالب_لیست_دانشجویان.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )


@app.route("/professor/students/<int:student_id>/toggle", methods=["POST"])
@login_required
@professor_required
def toggle_student(student_id):
    student = Student.query.get_or_404(student_id)
    student.is_active = not student.is_active
    db.session.commit()
    status = "فعال" if student.is_active else "غیرفعال"
    flash(f"وضعیت دانشجو «{student.full_name}» به {status} تغییر کرد.", "success")
    return redirect(url_for("manage_students"))


@app.route("/professor/students/<int:student_id>/delete", methods=["POST"])
@login_required
@professor_required
def delete_student(student_id):
    student = Student.query.get_or_404(student_id)
    name = student.full_name
    db.session.delete(student)
    db.session.commit()
    flash(f"دانشجو «{name}» حذف شد.", "info")
    return redirect(url_for("manage_students"))


@app.route("/professor/students/<int:student_id>/reset-password", methods=["POST"])
@login_required
@professor_required
def reset_student_password(student_id):
    student = Student.query.get_or_404(student_id)
    new_password = student.student_id  # رمز جدید = شماره دانشجویی
    student.set_password(new_password)
    db.session.commit()
    flash(f"رمز عبور «{student.full_name}» به شماره دانشجویی بازنشانی شد: {new_password}", "success")
    return redirect(url_for("manage_students"))


# ==================== مدیریت جلسات و QR ====================

@app.route("/professor/sessions")
@login_required
@professor_required
def list_sessions():
    sessions = ClassSession.query.filter_by(professor_id=current_user.id)\
        .order_by(ClassSession.start_time.desc()).all()
    active_session = ClassSession.query.filter_by(
        professor_id=current_user.id, is_active=True
    ).first()
    return render_template(
        "professor/sessions.html",
        sessions=sessions,
        active_session=active_session
    )


@app.route("/professor/sessions/start", methods=["POST"])
@login_required
@professor_required
def start_session():
    title = request.form.get("title", "").strip()
    if not title:
        title = f"جلسه {datetime.now().strftime('%Y/%m/%d - %H:%M')}"

    # اگر جلسه فعالی وجود دارد، آن را ببند
    active = ClassSession.query.filter_by(
        professor_id=current_user.id, is_active=True
    ).first()
    if active:
        active.is_active = False
        active.end_time = datetime.utcnow()

    # ساخت جلسه جدید
    token = generate_token(Config.QR_TOKEN_LENGTH)
    session_obj = ClassSession(
        professor_id=current_user.id,
        title=title,
        start_time=datetime.utcnow(),
        is_active=True,
        current_qr_token=token,
        qr_updated_at=datetime.utcnow()
    )
    db.session.add(session_obj)
    db.session.commit()

    flash(f"جلسه «{title}» شروع شد.", "success")
    return redirect(url_for("live_session", session_id=session_obj.id))


@app.route("/professor/sessions/<int:session_id>/end", methods=["POST"])
@login_required
@professor_required
def end_session(session_id):
    session_obj = ClassSession.query.filter_by(
        id=session_id, professor_id=current_user.id
    ).first_or_404()

    session_obj.is_active = False
    session_obj.end_time = datetime.utcnow()
    db.session.commit()

    flash(f"جلسه «{session_obj.title}» پایان یافت.", "info")
    return redirect(url_for("list_sessions"))


@app.route("/professor/sessions/<int:session_id>/live")
@login_required
@professor_required
def live_session(session_id):
    session_obj = ClassSession.query.filter_by(
        id=session_id, professor_id=current_user.id
    ).first_or_404()

    # اگر زمان عوض شدن QR رسیده، توکن جدید بساز
    if should_refresh_qr(session_obj.qr_updated_at, Config.QR_REFRESH_SECONDS):
        session_obj.current_qr_token = generate_token(Config.QR_TOKEN_LENGTH)
        session_obj.qr_updated_at = datetime.utcnow()
        db.session.commit()

    # داده داخل QR: شناسه جلسه + توکن
    qr_data = f"ATTEND:{session_obj.id}:{session_obj.current_qr_token}"
    qr_image = create_qr_base64(qr_data)

    # تعداد حاضرین تا این لحظه
    attendance_count = Attendance.query.filter_by(session_id=session_obj.id).count()

    return render_template(
        "professor/live_session.html",
        session=session_obj,
        qr_image=qr_image,
        attendance_count=attendance_count,
        refresh_seconds=Config.QR_REFRESH_SECONDS
    )


@app.route("/professor/sessions/<int:session_id>/qr-data")
@login_required
@professor_required
def get_qr_data(session_id):
    """API برای به‌روزرسانی خودکار QR بدون رفرش کامل صفحه"""
    session_obj = ClassSession.query.filter_by(
        id=session_id, professor_id=current_user.id
    ).first_or_404()

    if not session_obj.is_active:
        return jsonify({"active": False})

    if should_refresh_qr(session_obj.qr_updated_at, Config.QR_REFRESH_SECONDS):
        session_obj.current_qr_token = generate_token(Config.QR_TOKEN_LENGTH)
        session_obj.qr_updated_at = datetime.utcnow()
        db.session.commit()

    qr_data = f"ATTEND:{session_obj.id}:{session_obj.current_qr_token}"
    qr_image = create_qr_base64(qr_data)
    attendance_count = Attendance.query.filter_by(session_id=session_obj.id).count()

    return jsonify({
        "active": True,
        "qr_image": qr_image,
        "attendance_count": attendance_count,
        "token": session_obj.current_qr_token
    })


# ==================== گزارش‌ها ====================

@app.route("/professor/reports")
@login_required
@professor_required
def reports():
    sessions = ClassSession.query.filter_by(professor_id=current_user.id)\
        .order_by(ClassSession.start_time.desc()).all()
    students = Student.query.filter_by(is_active=True).order_by(Student.student_id).all()

    # محاسبه درصد حضور هر دانشجو
    total_sessions = len(sessions)
    student_stats = []
    for st in students:
        present_count = Attendance.query.join(ClassSession).filter(
            Attendance.student_id == st.id,
            ClassSession.professor_id == current_user.id
        ).count()
        percentage = round((present_count / total_sessions * 100) if total_sessions > 0 else 0, 1)
        student_stats.append({
            "student": st,
            "present": present_count,
            "total": total_sessions,
            "percentage": percentage
        })

    return render_template(
        "professor/reports.html",
        sessions=sessions,
        student_stats=student_stats,
        total_sessions=total_sessions
    )


@app.route("/professor/reports/session/<int:session_id>")
@login_required
@professor_required
def session_report(session_id):
    session_obj = ClassSession.query.filter_by(
        id=session_id, professor_id=current_user.id
    ).first_or_404()

    attendances = Attendance.query.filter_by(session_id=session_id)\
        .join(Student).order_by(Student.student_id).all()

    all_students = Student.query.filter_by(is_active=True).order_by(Student.student_id).all()
    present_ids = {a.student_id for a in attendances}

    return render_template(
        "professor/session_report.html",
        session=session_obj,
        attendances=attendances,
        all_students=all_students,
        present_ids=present_ids
    )


@app.route("/professor/reports/export")
@login_required
@professor_required
def export_excel():
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
    from io import BytesIO

    wb = Workbook()

    # شیت ۱: خلاصه درصد حضور
    ws1 = wb.active
    ws1.title = "خلاصه حضور"

    headers1 = ["شماره دانشجویی", "نام و نام خانوادگی", "تعداد حضور", "تعداد کل جلسات", "درصد حضور"]
    header_fill = PatternFill(start_color="4F46E5", end_color="4F46E5", fill_type="solid")
    header_font = Font(bold=True, color="FFFFFF")
    thin = Border(
        left=Side(style="thin"), right=Side(style="thin"),
        top=Side(style="thin"), bottom=Side(style="thin")
    )

    for col, h in enumerate(headers1, 1):
        cell = ws1.cell(1, col, h)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center")
        cell.border = thin

    sessions = ClassSession.query.filter_by(professor_id=current_user.id).all()
    total_sessions = len(sessions)
    students = Student.query.filter_by(is_active=True).order_by(Student.student_id).all()

    for row_idx, st in enumerate(students, 2):
        present = Attendance.query.join(ClassSession).filter(
            Attendance.student_id == st.id,
            ClassSession.professor_id == current_user.id
        ).count()
        pct = round((present / total_sessions * 100) if total_sessions > 0 else 0, 1)

        values = [st.student_id, st.full_name, present, total_sessions, pct]
        for col, val in enumerate(values, 1):
            cell = ws1.cell(row_idx, col, val)
            cell.border = thin
            cell.alignment = Alignment(horizontal="center")

    ws1.column_dimensions["A"].width = 16
    ws1.column_dimensions["B"].width = 24
    ws1.column_dimensions["C"].width = 14
    ws1.column_dimensions["D"].width = 16
    ws1.column_dimensions["E"].width = 12

    # شیت ۲: جزئیات هر جلسه
    ws2 = wb.create_sheet("جزئیات جلسات")
    headers2 = ["عنوان جلسه", "تاریخ", "شماره دانشجویی", "نام دانشجو", "زمان ثبت"]
    for col, h in enumerate(headers2, 1):
        cell = ws2.cell(1, col, h)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center")
        cell.border = thin

    row = 2
    for s in sorted(sessions, key=lambda x: x.start_time):
        atts = Attendance.query.filter_by(session_id=s.id).join(Student).order_by(Student.student_id).all()
        for a in atts:
            values = [
                s.title,
                s.start_time.strftime("%Y/%m/%d %H:%M"),
                a.student.student_id,
                a.student.full_name,
                a.scanned_at.strftime("%Y/%m/%d %H:%M")
            ]
            for col, val in enumerate(values, 1):
                cell = ws2.cell(row, col, val)
                cell.border = thin
                cell.alignment = Alignment(horizontal="center")
            row += 1

    ws2.column_dimensions["A"].width = 28
    ws2.column_dimensions["B"].width = 18
    ws2.column_dimensions["C"].width = 16
    ws2.column_dimensions["D"].width = 24
    ws2.column_dimensions["E"].width = 18

    output = BytesIO()
    wb.save(output)
    output.seek(0)

    filename = f"attendance_report_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"
    return send_file(
        output,
        as_attachment=True,
        download_name=filename,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )


# ==================== تنظیمات مکانی ====================

@app.route("/professor/settings/location", methods=["GET", "POST"])
@login_required
@professor_required
def location_settings():
    if request.method == "POST":
        lat = request.form.get("latitude", "").strip()
        lon = request.form.get("longitude", "").strip()
        radius = request.form.get("radius", "").strip()

        try:
            lat_f = float(lat)
            lon_f = float(lon)
            radius_f = float(radius)
            if not (-90 <= lat_f <= 90 and -180 <= lon_f <= 180):
                raise ValueError("مختصات نامعتبر")
            if radius_f < 20 or radius_f > 2000:
                raise ValueError("شعاع باید بین ۲۰ تا ۲۰۰۰ متر باشد")
        except (ValueError, TypeError):
            flash("مقادیر وارد شده نامعتبر هستند.", "danger")
            return redirect(url_for("location_settings"))

        for key, value in [
            ("classroom_lat", str(lat_f)),
            ("classroom_lon", str(lon_f)),
            ("location_radius", str(int(radius_f))),
        ]:
            setting = Setting.query.filter_by(key=key).first()
            if setting:
                setting.value = value
            else:
                db.session.add(Setting(key=key, value=value))
        db.session.commit()
        flash("مختصات کلاس با موفقیت ذخیره شد.", "success")
        return redirect(url_for("location_settings"))

    # خواندن مقادیر فعلی
    lat_s = Setting.query.filter_by(key="classroom_lat").first()
    lon_s = Setting.query.filter_by(key="classroom_lon").first()
    rad_s = Setting.query.filter_by(key="location_radius").first()

    current = {
        "lat": float(lat_s.value) if lat_s else Config.CLASSROOM_LATITUDE,
        "lon": float(lon_s.value) if lon_s else Config.CLASSROOM_LONGITUDE,
        "radius": int(float(rad_s.value)) if rad_s else Config.LOCATION_RADIUS_METERS,
    }

    return render_template("professor/location_settings.html", current=current)


# ==================== پنل دانشجو + اسکن QR ====================

@app.route("/student")
@login_required
@student_required
def student_dashboard():
    # آخرین حضورهای دانشجو
    recent_attendances = Attendance.query.filter_by(student_id=current_user.id)\
        .order_by(Attendance.scanned_at.desc()).limit(10).all()

    # جلسه فعال فعلی (اگر وجود داشته باشد)
    active_session = ClassSession.query.filter_by(is_active=True).first()

    return render_template(
        "student/dashboard.html",
        recent_attendances=recent_attendances,
        active_session=active_session
    )


@app.route("/student/scan", methods=["POST"])
@login_required
@student_required
def student_scan():
    """ثبت حضور از طریق اسکن QR"""
    data = request.get_json() or {}
    qr_content = data.get("qr_content", "").strip()
    latitude = data.get("latitude")
    longitude = data.get("longitude")

    if not qr_content:
        return jsonify({"success": False, "message": "محتوای QR دریافت نشد."}), 400

    # فرمت QR: ATTEND:session_id:token
    if not qr_content.startswith("ATTEND:"):
        return jsonify({"success": False, "message": "QR نامعتبر است."}), 400

    try:
        parts = qr_content.split(":")
        session_id = int(parts[1])
        token = parts[2]
    except (IndexError, ValueError):
        return jsonify({"success": False, "message": "فرمت QR اشتباه است."}), 400

    # پیدا کردن جلسه
    session_obj = ClassSession.query.get(session_id)
    if not session_obj or not session_obj.is_active:
        return jsonify({"success": False, "message": "این جلسه فعال نیست یا پایان یافته."}), 400

    # بررسی اعتبار توکن QR
    if session_obj.current_qr_token != token:
        return jsonify({
            "success": False,
            "message": "این QR منقضی شده است. لطفاً QR جدید روی صفحه کلاس را اسکن کنید."
        }), 400

    # بررسی اینکه قبلاً ثبت نشده باشد
    already = Attendance.query.filter_by(
        session_id=session_id,
        student_id=current_user.id
    ).first()
    if already:
        return jsonify({
            "success": False,
            "message": "حضور شما قبلاً برای این جلسه ثبت شده است."
        }), 400

    # بررسی موقعیت مکانی
    if latitude is None or longitude is None:
        return jsonify({
            "success": False,
            "message": "دسترسی به موقعیت مکانی لازم است. لطفاً مجوز Location را فعال کنید."
        }), 400

    try:
        lat = float(latitude)
        lon = float(longitude)
    except (TypeError, ValueError):
        return jsonify({"success": False, "message": "مختصات مکانی نامعتبر است."}), 400

    # خواندن مختصات کلاس از تنظیمات
    lat_setting = Setting.query.filter_by(key="classroom_lat").first()
    lon_setting = Setting.query.filter_by(key="classroom_lon").first()
    radius_setting = Setting.query.filter_by(key="location_radius").first()

    classroom_lat = float(lat_setting.value) if lat_setting else Config.CLASSROOM_LATITUDE
    classroom_lon = float(lon_setting.value) if lon_setting else Config.CLASSROOM_LONGITUDE
    radius = float(radius_setting.value) if radius_setting else Config.LOCATION_RADIUS_METERS

    if not is_within_radius(lat, lon, classroom_lat, classroom_lon, radius):
        return jsonify({
            "success": False,
            "message": f"شما در محدوده کلاس نیستید. لطفاً نزدیک کلاس باشید (شعاع مجاز: {int(radius)} متر)."
        }), 400

    # ثبت حضور
    attendance = Attendance(
        session_id=session_id,
        student_id=current_user.id,
        latitude=lat,
        longitude=lon,
        ip_address=request.remote_addr
    )
    db.session.add(attendance)
    db.session.commit()

    return jsonify({
        "success": True,
        "message": f"حضور شما در جلسه «{session_obj.title}» با موفقیت ثبت شد."
    })


# ==================== راه‌اندازی اولیه دیتابیس ====================

def init_db():
    """ایجاد جداول و یک حساب استاد پیش‌فرض"""
    with app.app_context():
        db.create_all()

        # اگر استادی وجود نداشت، یکی بساز
        if not Professor.query.first():
            professor = Professor(
                username="admin",
                full_name="استاد درس"
            )
            professor.set_password("admin123")
            db.session.add(professor)
            db.session.commit()
            print("✅ حساب استاد پیش‌فرض ساخته شد → username: admin | password: admin123")

        # تنظیمات مختصات کلاس (مجتمع آموزش عالی بم)
        # همیشه با مقادیر فعلی config هماهنگ می‌شود
        for key, value in [
            ("classroom_lat", str(Config.CLASSROOM_LATITUDE)),
            ("classroom_lon", str(Config.CLASSROOM_LONGITUDE)),
            ("location_radius", str(Config.LOCATION_RADIUS_METERS)),
        ]:
            setting = Setting.query.filter_by(key=key).first()
            if setting:
                setting.value = value
            else:
                db.session.add(Setting(key=key, value=value))
        db.session.commit()
        print("✅ تنظیمات مکانی روی مجتمع آموزش عالی بم تنظیم شد")


# هنگام اجرای gunicorn هم دیتابیس راه‌اندازی شود
with app.app_context():
    try:
        init_db()
    except Exception as e:
        print(f"هشدار هنگام راه‌اندازی دیتابیس: {e}")


if __name__ == "__main__":
    app.run(debug=True, host="0.0.0.0", port=5000)
