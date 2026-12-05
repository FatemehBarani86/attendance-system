import os
from datetime import timedelta

class Config:
    # مسیر پایه پروژه
    BASE_DIR = os.path.abspath(os.path.dirname(__file__))

    # کلید امنیتی (در Render باید از Environment Variable تنظیم شود)
    SECRET_KEY = os.environ.get("SECRET_KEY", "change-this-secret-key-in-production-2024")

    # دیتابیس
    # اگر DATABASE_URL وجود داشته باشد (مثل Render Postgres) از آن استفاده می‌کند
    # در غیر این صورت از SQLite محلی استفاده می‌کند
    database_url = os.environ.get("DATABASE_URL")
    if database_url:
        # Render گاهی لینک را با postgres:// می‌دهد که باید به postgresql:// تغییر کند
        if database_url.startswith("postgres://"):
            database_url = database_url.replace("postgres://", "postgresql://", 1)
        SQLALCHEMY_DATABASE_URI = database_url
    else:
        SQLALCHEMY_DATABASE_URI = "sqlite:///" + os.path.join(BASE_DIR, "instance", "attendance.db")

    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # تنظیمات جلسه
    PERMANENT_SESSION_LIFETIME = timedelta(hours=8)

    # تنظیمات QR
    QR_REFRESH_SECONDS = 120          # هر ۲ دقیقه
    QR_TOKEN_LENGTH = 32

    # محدودیت مکانی - مجتمع آموزش عالی بم (شهر بم، استان کرمان)
    # مختصات تقریبی دانشگاه. در صورت نیاز بعداً از پنل قابل تغییر است.
    CLASSROOM_LATITUDE = float(os.environ.get("CLASSROOM_LAT", 29.1062))
    CLASSROOM_LONGITUDE = float(os.environ.get("CLASSROOM_LON", 58.3569))
    LOCATION_RADIUS_METERS = int(os.environ.get("LOCATION_RADIUS", 250))  # شعاع ۲۵۰ متر برای پوشش محوطه

    # تنظیمات حضور
    ALLOW_LATE_MINUTES = 15
