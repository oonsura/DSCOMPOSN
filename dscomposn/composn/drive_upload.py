"""
อัปโหลดไฟล์สำรองขึ้น Google Drive ด้วย Service Account (Drive API v3, resumable upload)

ตั้งค่า:
  1) สร้าง Service Account ใน Google Cloud (เปิดใช้ Google Drive API) แล้วดาวน์โหลดไฟล์ key (JSON)
  2) ตั้ง environment variable  GOOGLE_SERVICE_ACCOUNT_JSON  เป็น path ของไฟล์ key (หรือเนื้อหา JSON ทั้งก้อน)
  3) แชร์โฟลเดอร์ Google Drive ปลายทางให้อีเมลของ Service Account (สิทธิ์ Editor)
  4) นำลิงก์โฟลเดอร์ไปใส่ในหน้า "คลังข้อมูลรายปี"
"""
import json
import re
from pathlib import Path

from django.conf import settings

DRIVE_SCOPE = 'https://www.googleapis.com/auth/drive'
_FOLDER_RE = re.compile(r'/folders/([A-Za-z0-9_-]{10,})')
_ID_PARAM_RE = re.compile(r'[?&]id=([A-Za-z0-9_-]{10,})')
_BARE_ID_RE = re.compile(r'^[A-Za-z0-9_-]{15,}$')


class DriveUploadError(Exception):
    """ข้อผิดพลาดระหว่างอัปโหลดขึ้น Google Drive"""


def parse_folder_id(value):
    """ดึง Folder ID จากลิงก์ Google Drive (หรือรับ ID เปล่า) คืน '' หากไม่ใช่ลิงก์โฟลเดอร์"""
    text = (value or '').strip()
    if not text:
        return ''
    m = _FOLDER_RE.search(text) or _ID_PARAM_RE.search(text)
    if m:
        return m.group(1)
    if _BARE_ID_RE.match(text):
        return text
    return ''


def _load_credentials_info():
    raw = (getattr(settings, 'GOOGLE_SERVICE_ACCOUNT_JSON', '') or '').strip()
    if not raw:
        raise DriveUploadError('ยังไม่ได้ตั้งค่า GOOGLE_SERVICE_ACCOUNT_JSON บนเซิร์ฟเวอร์')
    try:
        if raw.startswith('{'):
            return json.loads(raw)
        p = Path(raw).expanduser()
        if not p.is_file():
            raise DriveUploadError('ไม่พบไฟล์ Service Account key ตาม path ที่ตั้งไว้')
        return json.loads(p.read_text(encoding='utf-8'))
    except (ValueError, OSError) as exc:
        raise DriveUploadError(f'อ่านไฟล์ Service Account key ไม่ได้: {exc}') from exc


def credentials_status():
    """คืน (พร้อมใช้งาน?, อีเมล service account, ข้อความข้อผิดพลาด)"""
    try:
        info = _load_credentials_info()
    except DriveUploadError as exc:
        return False, '', str(exc)
    email = info.get('client_email', '')
    if not email or not info.get('private_key'):
        return False, email, 'ไฟล์ Service Account key ไม่สมบูรณ์ (ไม่มี client_email/private_key)'
    try:
        import google.auth  # noqa: F401
        import requests  # noqa: F401
    except ImportError:
        return False, email, 'เซิร์ฟเวอร์ยังไม่ได้ติดตั้งไลบรารี google-auth และ requests'
    return True, email, ''


def _session():
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2 import service_account
    info = _load_credentials_info()
    creds = service_account.Credentials.from_service_account_info(info, scopes=[DRIVE_SCOPE])
    return AuthorizedSession(creds)


def _explain(resp):
    try:
        err = resp.json().get('error', {})
        msg = err.get('message') or resp.text[:200]
    except ValueError:
        msg = resp.text[:200]
    if resp.status_code in (403, 404):
        msg += ' (ตรวจสอบว่าแชร์โฟลเดอร์ให้ Service Account เป็น Editor แล้ว และลิงก์ถูกต้อง)'
    return f'HTTP {resp.status_code}: {msg}'


def upload_file(path, name, folder_id, existing_file_id=''):
    """อัปโหลด (หรืออัปเดตทับไฟล์เดิม) คืน dict {'id', 'webViewLink'}"""
    path = Path(path)
    if not folder_id:
        raise DriveUploadError('ยังไม่ได้ระบุโฟลเดอร์ Google Drive')
    try:
        session = _session()
    except DriveUploadError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise DriveUploadError(f'เชื่อมต่อ Google ไม่สำเร็จ: {exc}') from exc

    base = 'https://www.googleapis.com/upload/drive/v3/files'
    params = {'uploadType': 'resumable', 'supportsAllDrives': 'true', 'fields': 'id,webViewLink'}
    size = path.stat().st_size
    try:
        init = None
        if existing_file_id:
            init = session.patch(f'{base}/{existing_file_id}', params=params, json={'name': name})
            if init.status_code == 404:
                init = None
        if init is None:
            init = session.post(base, params=params, json={'name': name, 'parents': [folder_id]})
        if init.status_code >= 400:
            raise DriveUploadError(_explain(init))
        location = init.headers.get('Location')
        if not location:
            raise DriveUploadError('Google Drive ไม่ส่งที่อยู่สำหรับอัปโหลดกลับมา')
        with open(path, 'rb') as fh:
            put = session.put(location, data=fh, headers={
                'Content-Length': str(size), 'Content-Type': 'application/zip',
            }, timeout=3600)
        if put.status_code >= 400:
            raise DriveUploadError(_explain(put))
        return put.json()
    except DriveUploadError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise DriveUploadError(f'อัปโหลดไม่สำเร็จ: {exc}') from exc
