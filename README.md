# DSCOMPOSN

ระบบบริหารจัดการค่ายโอลิมปิกวิชาการ (Django 4.2 + Waitress + WhiteNoise) ประกอบด้วย 3 โมดูลหลัก:
- **`composn`** — จัดการผู้ใช้ สิทธิ์เข้าค่าย ระดับชั้น ประกาศ นำเข้า/ส่งออก Excel และ Audit Log
- **`food`** — บันทึกเวลาเรียน คะแนน สั่งอาหาร ที่นั่งสอบ เกียรติบัตร และแบบสอบถาม
- **`activities`** — กิจกรรมและเกมสำหรับนักเรียนในค่าย

---

## โครงสร้างโปรเจกต์

```text
DSCOMPOSN/
├── Dockerfile               # Multi-stage image สำหรับ Production (python:3.12-slim + Waitress)
├── docker-compose.yml       # รันเว็บแอป (SQLite หรือ PostgreSQL ผ่าน --profile postgres)
├── docker/
│   └── entrypoint.sh        # สคริปต์เริ่มต้นคอนเทนเนอร์ (migrate + waitress)
├── .env.example             # แม่แบบตัวแปรสภาพแวดล้อม
├── .gitignore
├── .dockerignore
├── runx.bat                 # ทางลัดเปิดเซิร์ฟเวอร์บน Windows
└── dscomposn/               # Django project root
    ├── manage.py
    ├── requirements.txt
    ├── dscomposn/           # settings, urls, wsgi, asgi
    ├── composn/
    ├── food/
    ├── activities/
    ├── static/              # CSS/JS/ฟอนต์ THSarabunNew แบบออฟไลน์
    └── templates/
```

---

## วิธีรันแบบปกติ (Local / VM)

### 1. เตรียมไฟล์ตั้งค่า `.env`

คัดลอกไฟล์ตัวอย่างแล้วปรับค่าให้เหมาะกับสภาพแวดล้อม (สำหรับรันทดสอบบนเครื่อง สามารถข้ามขั้นตอนนี้หรือตั้ง `DJANGO_DEBUG=1` ได้):

```powershell
# PowerShell (Windows)
Copy-Item .env.example .env
```

```bash
# macOS / Linux
cp .env.example .env
```

> สามารถวาง `.env` ไว้ที่รากโปรเจกต์ (`.env`) หรือใน `dscomposn/.env` ก็ได้ โดยค่า Environment Variable ของระบบปฏิบัติการจะมีลำดับความสำคัญสูงสุด

### 2A. รันด่วนบน Windows (`runx.bat`)

ดับเบิลคลิก `runx.bat` ที่รากโปรเจกต์ หรือรันผ่าน Command Prompt / PowerShell:

```bat
runx.bat
```

- โหมดปกติจะรันผ่าน **Waitress** ที่ `http://127.0.0.1:8000/` (`DJANGO_DEBUG=0`)
- โหมดพัฒนา (Auto-reload): `runx.bat --dev`

### 2B. รันด้วย Python Virtual Environment (Windows / macOS / Linux)

```bash
cd dscomposn
python -m venv .venv

# เปิดใช้งาน venv:
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# macOS / Linux:      source .venv/bin/activate

pip install -r requirements.txt
python manage.py migrate
python manage.py collectstatic --noinput
```

**รันโหมดพัฒนา (Development):**

```bash
python manage.py runserver 0.0.0.0:8000
```

**รันโหมดใช้งานจริง (Production ด้วย Waitress):**

```bash
python -m waitress --host=0.0.0.0 --port=8000 --threads=32 --connection-limit=500 --channel-timeout=60 dscomposn.wsgi:application
```

> **การเข้าสู่ระบบครั้งแรก:** เปิด `http://127.0.0.1:8000/` แล้วเข้าสู่ระบบด้วยค่า `DEFAULT_ADMIN_USERNAME` / `DEFAULT_ADMIN_PASSWORD` (ค่าเริ่มต้นคือ `admin` / `1234` และระบบจะบังคับเปลี่ยนรหัสผ่านเมื่อเข้าสู่ระบบครั้งแรก)  
> - หน้า Admin ของระบบ: `/admin/`  
> - Django Admin: `/django-admin/` (เปิดเมื่อ `DJANGO_ENABLE_ADMIN=1`)

---

## วิธีรันผ่าน Docker

โปรเจกต์รองรับการรันแบบคอนเทนเนอร์ด้วย `Dockerfile` (`python:3.12-slim`) และ `docker-compose.yml` โดยข้อมูลถาวรทั้งหมด (ฐานข้อมูล SQLite, ไฟล์อัปโหลด `media/`, ไฟล์สำรอง `backups/`, และ `audit_logs/`) จะถูกเก็บไว้ใน Docker Volume `dscomposn_data` ที่ path `/data`

### 1. ตั้งค่า `.env` ก่อนรัน Docker

```bash
cp .env.example .env
```

แก้ไขค่าที่สำคัญใน `.env` อย่างน้อยดังนี้:
- `DJANGO_SECRET_KEY` — สุ่มคีย์ยาวอย่างน้อย 50 ตัวอักษร (ห้ามใช้ค่าตัวอย่าง)
- `DJANGO_ALLOWED_HOSTS` — โดเมนหรือ IP ที่อนุญาต (เช่น `localhost,127.0.0.1,camp.example.com`)
- `DEFAULT_ADMIN_PASSWORD` — รหัสผ่านเริ่มต้นของบัญชีผู้ดูแลระบบก่อน `migrate` ครั้งแรก
- `DJANGO_SECURE_COOKIES` — ตั้งเป็น `0` เมื่อทดสอบผ่าน HTTP บนเครื่อง (`http://localhost:8000`) และตั้งเป็น `1` เมื่อรันจริงหลัง HTTPS Reverse Proxy
- `APP_PORT` — พอร์ตฝั่งเครื่องโฮสต์ (ค่าเริ่มต้น `8000`)

### 2. โหมดมาตรฐาน (SQLite WAL — ไม่ต้องมีบริการ DB แยก)

```bash
docker compose up -d --build
```

ตรวจสอบสถานะและ log:

```bash
docker compose ps
docker compose logs -f web
```

เปิดใช้งานได้ที่ `http://127.0.0.1:8000/` (หรือพอร์ตที่กำหนดใน `APP_PORT`)

### 3. โหมด PostgreSQL (ตัวเลือกสำหรับงานขนาดใหญ่)

ใน `.env` ให้ตั้งค่า:

```env
DATABASE_ENGINE=postgresql
DATABASE_NAME=dscomposn
DATABASE_USER=dscomposn
DATABASE_PASSWORD=your-strong-postgres-password
DATABASE_HOST=db
DATABASE_PORT=5432
```

จากนั้นสั่งรันพร้อมโปรไฟล์ `postgres`:

```bash
docker compose --profile postgres up -d --build
```

### คำสั่งจัดการ Docker ที่ใช้บ่อย

```bash
# หยุดคอนเทนเนอร์ (ข้อมูลใน volume ยังอยู่ครบ)
docker compose down

# สร้าง image ใหม่หลังอัปเดตโค้ด
docker compose up -d --build

# รันคำสั่ง Django management ภายในคอนเทนเนอร์
docker compose exec web python manage.py check
```

---

## คำอธิบายตัวแปรใน `.env.example`

### Core Django & Security

| ตัวแปร | ค่าเริ่มต้น | คำอธิบาย |
|---|---|---|
| `DJANGO_DEBUG` | `0` (หรือ `True` เมื่อรัน `runserver`) | โหมด Debug — Production **ต้องเป็น `0`** |
| `DJANGO_SECRET_KEY` | สร้างอัตโนมัติใน `.secret_key` | คีย์ลับของ Django สำหรับ Sign Session/CSRF (Production ควรกำหนดยาว >= 50 ตัวอักษร) |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1,[::1],testserver` | รายชื่อ Host/Domain ที่อนุญาต คั่นด้วย `,` |
| `DJANGO_ALLOW_ALL_HOSTS` | `0` | ตั้งเป็น `1` เฉพาะกรณีทดสอบชั่วคราวที่ไม่ระบุ `DJANGO_ALLOWED_HOSTS` |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | ว่าง | Origin ที่อนุญาตสำหรับ CSRF เมื่อใช้ HTTPS/Proxy เช่น `https://camp.example.com` (คั่นด้วย `,`) |
| `DJANGO_ENABLE_ADMIN` | `0` (เท่ากับ `DJANGO_DEBUG`) | เปิด/ปิดเส้นทาง `/django-admin/` (`1` = เปิด, `0` = ปิด) |
| `DJANGO_SECURE_COOKIES` | `0` (`1` ใน `.env.example`) | บังคับส่ง Session/CSRF cookie เฉพาะ HTTPS (เปิด `1` เมื่อใช้ HTTPS เท่านั้น มิฉะนั้นจะล็อกอินผ่าน HTTP ไม่ได้) |
| `DJANGO_SSL_REDIRECT` | `0` | Redirect HTTP เป็น HTTPS อัตโนมัติ (ทำงานเมื่อ `DJANGO_SECURE_COOKIES=1`) |
| `DJANGO_HSTS_SECONDS` | `31536000` | อายุ HSTS header เป็นวินาที (ทำงานเมื่อ `DJANGO_SECURE_COOKIES=1`) |
| `DJANGO_TRUSTED_PROXY_IPS` | ว่าง | IP ของ Reverse Proxy ที่เชื่อถือได้ (คั่นด้วย `,`) เพื่ออ่าน `X-Forwarded-For` และ `X-Forwarded-Proto` |
| `DJANGO_SERVE_MEDIA` | `1` | ให้ Django เสิร์ฟไฟล์ `/media/` แบบตรวจสอบสิทธิ์ (ตั้งเป็น `0` หากให้ Nginx เสิร์ฟแทน) |

### Initial Superuser Account

| ตัวแปร | ค่าเริ่มต้น | คำอธิบาย |
|---|---|---|
| `DEFAULT_ADMIN_USERNAME` | `admin` | ชื่อบัญชีผู้ดูแลระบบเริ่มต้นที่สร้างตอน `migrate` ครั้งแรก |
| `DEFAULT_ADMIN_PASSWORD` | `1234` | รหัสผ่านเริ่มต้นของบัญชีผู้ดูแลระบบ (ระบบจะบังคับเปลี่ยนรหัสผ่านเมื่อล็อกอินครั้งแรก) |

### Session & Brute-Force Lockout

| ตัวแปร | ค่าเริ่มต้น | คำอธิบาย |
|---|---|---|
| `AUTO_LOGOUT_SECONDS` | `900` | อายุ Session สูงสุดเป็นวินาที (เช่น 900 = 15 นาที; ยังทำงานร่วมกับค่า auto logout ในหน้าตั้งค่าระบบ) |
| `LOGIN_MAX_FAILURES_PER_USER` | `5` | จำนวนครั้งที่ล็อกอินผิดติดต่อกันต่อบัญชี ก่อนถูกล็อกชั่วคราว |
| `LOGIN_MAX_FAILURES_PER_IP` | `200` | จำนวนครั้งที่ล็อกอินผิดต่อ IP (ตั้งเผื่อกรณีโรงเรียนใช้ NAT ร่วมกัน) |
| `LOGIN_LOCKOUT_WINDOW_MINUTES` | `15` | ช่วงเวลานับความผิดพลาดสะสม (นาที) |
| `LOGIN_LOCKOUT_MINUTES` | `15` | ระยะเวลาที่ระงับการเข้าสู่ระบบชั่วคราว (นาที) |

### Database

| ตัวแปร | ค่าเริ่มต้น | คำอธิบาย |
|---|---|---|
| `DATABASE_ENGINE` | `sqlite` | ชนิดฐานข้อมูล (`sqlite` หรือ `postgresql`) |
| `SQLITE_PATH` | `<DATA_DIR>/db.sqlite3` | พาธไฟล์ SQLite แบบกำหนดเอง (ใช้เฉพาะเมื่อ `DATABASE_ENGINE=sqlite`) |
| `DATABASE_NAME` | `dscomposn` | ชื่อฐานข้อมูล PostgreSQL |
| `DATABASE_USER` | `postgres` (`dscomposn` ใน Compose) | ชื่อผู้ใช้ฐานข้อมูล PostgreSQL |
| `DATABASE_PASSWORD` | ว่าง | รหัสผ่านฐานข้อมูล PostgreSQL (จำเป็นเมื่อใช้ `--profile postgres`) |
| `DATABASE_HOST` | `localhost` (`db` ใน Compose) | Hostname ของ PostgreSQL |
| `DATABASE_PORT` | `5432` | พอร์ตของ PostgreSQL |

### Persistent Data Paths & Server / Docker

| ตัวแปร | ค่าเริ่มต้น | คำอธิบาย |
|---|---|---|
| `DJANGO_DATA_DIR` | `dscomposn/` (ใน Docker คือ `/data`) | โฟลเดอร์หลักสำหรับเก็บ `db.sqlite3`, `.secret_key`, `media/`, `backups/`, `audit_logs/` |
| `DJANGO_MEDIA_ROOT` | `<DATA_DIR>/media` | พาธเก็บไฟล์อัปโหลด (Override แยกจาก `DJANGO_DATA_DIR` ได้) |
| `DJANGO_BACKUP_DIR` | `<DATA_DIR>/backups` | พาธเก็บไฟล์สำรอง Excel |
| `DJANGO_AUDIT_LOG_DIR` | `<DATA_DIR>/audit_logs` | พาธเก็บไฟล์ Audit Log รายวัน |
| `APP_PORT` | `8000` | พอร์ตภายนอกบนเครื่องโฮสต์สำหรับ Docker Compose |
| `PORT` | `8000` | พอร์ตที่ Waitress ฟังภายในคอนเทนเนอร์ |
| `WAITRESS_THREADS` | `32` | จำนวน worker threads ของ Waitress |
| `WAITRESS_CONNECTION_LIMIT` | `500` | จำนวน connection สูงสุดพร้อมกันของ Waitress |
| `WAITRESS_CHANNEL_TIMEOUT` | `60` | Channel timeout (วินาที) ของ Waitress |
| `TZ` | `Asia/Bangkok` | Timezone ของระบบ |

---

## การทดสอบ (Tests)

```bash
cd dscomposn
python manage.py check
python manage.py test --verbosity=1
```

บน Windows สามารถรัน `dscomposn\test.bat` ได้

---

## คลังข้อมูลรายปี & Google Drive

เมนู Admin → บันทึกสำรอง → แท็บ **คลังข้อมูลรายปี / Google Drive** (`/admin/year-archives/`)

- สร้างไฟล์ `.zip` ต่อ 1 ปีการศึกษา (ข้อมูลส่วนตัว เวลาเรียน คะแนน ผลคัดเลือก เกียรติบัตร ที่นั่งสอบ อาหาร แบบสอบถาม กิจกรรม + ไฟล์แนบ) และ **กู้คืน** ได้จากหน้าเดียวกัน (upsert ตาม pk ใน transaction เดียว, ไม่เขียนทับบัญชี Admin/Staff, สำรองข้อมูลปัจจุบันอัตโนมัติก่อนกู้คืน)
- เมื่อบันทึกลิงก์โฟลเดอร์ Google Drive ระบบจะสร้างไฟล์ปีเก่า **2566–2568** ให้อัตโนมัติ และอัปโหลดขึ้น Drive พร้อมแสดงสถานะ (รอดำเนินการ → กำลังสร้างไฟล์ → กำลังอัปโหลด → อัปโหลดแล้ว / ผิดพลาด)
- ไฟล์เก็บที่ `<BACKUP_DIR>/year_archives/` (ไม่อยู่ใน Git)

ตั้งค่าการอัปโหลดอัตโนมัติ (ครั้งเดียว):
1. Google Cloud Console → เปิดใช้ **Google Drive API** → สร้าง **Service Account** → สร้าง key แบบ JSON
2. วางไฟล์ key บนเซิร์ฟเวอร์ (เช่น `/data/secrets/google-service-account.json`) แล้วตั้ง `GOOGLE_SERVICE_ACCOUNT_JSON` ใน `.env`
3. แชร์โฟลเดอร์ Drive ปลายทางให้อีเมล service account (สิทธิ์ **Editor**) — อีเมลแสดงในหน้าคลังข้อมูลรายปี
4. วางลิงก์โฟลเดอร์ในหน้าคลังข้อมูลรายปี แล้วกด "บันทึกลิงก์"

หากยังไม่ตั้งค่า key ระบบจะสร้างไฟล์เก็บบนเซิร์ฟเวอร์ให้ และดาวน์โหลดไปวางใน Drive เองได้

## รายการตรวจทานก่อน Push ขึ้น GitHub / Deploy จริง

1. ตรวจสอบ `git status` และ `git diff` ให้แน่ใจว่าไม่มีไฟล์ `.env`, `.secret_key`, `db.sqlite3*`, `media/`, `audit_logs/*.log`, `backups/*.xlsx` หรือข้อมูลส่วนตัวนักเรียนติดเข้าไปใน staging/commit
2. สำหรับ Production ให้สร้าง `.env` จาก `.env.example` แล้วเปลี่ยน `DJANGO_SECRET_KEY`, `DEFAULT_ADMIN_PASSWORD`, `DATABASE_PASSWORD` (ถ้าใช้ PostgreSQL) และกำหนด `DJANGO_ALLOWED_HOSTS` ให้ตรงโดเมนจริง
3. หากวางหลัง Reverse Proxy ที่ให้บริการ HTTPS ให้ตั้ง `DJANGO_SECURE_COOKIES=1`, `DJANGO_CSRF_TRUSTED_ORIGINS=https://...` และ `DJANGO_TRUSTED_PROXY_IPS` ให้ถูกต้อง
