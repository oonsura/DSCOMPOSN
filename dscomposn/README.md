# dscomposn

ระบบรวม **COMPOSN** (สิทธิ์ค่าย) + **Food** (เวลาเรียน / คะแนน / สั่งอาหาร / ที่นั่งสอบ / เกียรติบัตร) + **Activities** (กิจกรรมในค่าย) — Django 4.2

> ดูคู่มือฉบับเต็ม ทั้งวิธีรันผ่าน **Docker / Docker Compose** และคำอธิบายตัวแปร `.env.example` ได้ที่ [../README.md](../README.md)

## เริ่มใช้งานแบบปกติ

```powershell
# คัดลอกและปรับค่าใน .env (ไม่บังคับสำหรับรันทดสอบบนเครื่อง)
Copy-Item .env.example .env

pip install -r requirements.txt
python manage.py migrate        # สร้าง DB + Fixtures (admin/1234, เหตุผลขาดเรียน, สีเตือนภัย, ค่าเริ่มต้น)
python manage.py collectstatic --noinput
python manage.py runserver
```

หรือบน Windows ใช้ `runx.bat` (Production Waitress) / `runx.bat --dev` (Development)

เปิด `http://127.0.0.1:8000/` — เข้าสู่ระบบด้วย `DEFAULT_ADMIN_USERNAME` / `DEFAULT_ADMIN_PASSWORD` (ค่าเริ่มต้น `admin` / `1234` และต้องเปลี่ยนรหัสผ่านครั้งแรก)

- Member: Username = รหัสค่าย 1 (เช่น `69DS01`), รหัสค่าย 2 (ถ้ามี) หรือรหัสสอบ (ถ้าเปิดใช้งาน)
- Django Admin อยู่ที่ `/django-admin/` (เปิดเมื่อ `DJANGO_ENABLE_ADMIN=1`)
- ทดสอบ: `python manage.py check` และ `python manage.py test`

## โครงสร้างหลัก

- `dscomposn/` — Settings, URLs, WSGI/ASGI
- `composn/` — User, สิทธิ์ (`rights.py`), ระดับชั้น (`levels.py`), Excel/Backup (`excel.py`), Audit (`audit.py`), Middleware
- `food/` — เวลาเรียน, คะแนน, สั่งอาหาร, ที่นั่งสอบ, เกียรติบัตร, แบบสอบถาม
- `activities/` — เกมและกิจกรรมนักเรียนในค่าย
- `static/` — ไฟล์ static และฟอนต์ `THSarabunNew`
