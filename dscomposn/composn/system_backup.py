"""
Full System Backup & Restore (SQLite database + media files) for Admin.

- create_full_backup(): uses SQLite online backup API to produce a consistent
  snapshot (safe with WAL mode), bundles media/ files and manifest.json into a .zip.
- restore_full_backup(): validates uploaded .zip or raw .sqlite3 file (header,
  zip-slip/bomb limits, PRAGMA integrity_check, required tables, >=1 active admin),
  creates an automatic pre_restore_*.zip safety backup first, replaces the live
  SQLite DB via SQLite's backup API, clears cache/connections, runs migrations,
  and restores media/ contents without deleting the mount directory itself.
"""
import datetime as dt
import json
import shutil
import sqlite3
import tempfile
import threading
import zipfile
from pathlib import Path

from django.conf import settings
from django.core.cache import cache
from django.core.management import call_command
from django.db import connections
from django.utils import timezone

MAX_BACKUP_UPLOAD_BYTES = 200 * 1024 * 1024       # 200 MB
MAX_ZIP_UNCOMPRESSED_BYTES = 500 * 1024 * 1024    # 500 MB
MAX_ZIP_ENTRIES = 10000
SQLITE_HEADER_MAGIC = b'SQLite format 3\x00'
REQUIRED_TABLES = ('composn_user', 'composn_systemsetting', 'django_migrations')
_RESTORE_LOCK = threading.Lock()


class SystemBackupError(Exception):
    """ข้อผิดพลาดระหว่างการสำรองหรือกู้คืนฐานข้อมูลทั้งระบบ"""


def get_sqlite_db_path(db_path=None):
    """คืน Path ของไฟล์ SQLite หากระบบใช้ SQLite แบบไฟล์ หรือ None หากไม่รองรับ"""
    if db_path is not None:
        return Path(db_path)
    cfg = settings.DATABASES.get('default', {})
    engine = str(cfg.get('ENGINE', ''))
    if not engine.endswith('sqlite3'):
        return None
    raw_name = str(cfg.get('NAME') or '').strip()
    if not raw_name or raw_name == ':memory:' or raw_name.startswith('file:memorydb'):
        return None
    return Path(raw_name)


def is_sqlite_backup_supported(db_path=None):
    return get_sqlite_db_path(db_path) is not None


def _get_backup_dir(backup_dir=None):
    out_dir = Path(backup_dir) if backup_dir is not None else Path(settings.BACKUP_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir


def safe_full_backup_path(name, backup_dir=None):
    """ป้องกัน path traversal และคืน Path เฉพาะไฟล์ .zip ในโฟลเดอร์สำรอง"""
    if not name:
        return None
    bdir = _get_backup_dir(backup_dir).resolve()
    p = (bdir / name).resolve()
    if p.parent != bdir or p.suffix.lower() != '.zip' or not p.is_file():
        return None
    return p


def list_full_backups(backup_dir=None):
    """แสดงรายการไฟล์สำรองทั้งระบบ (.zip) เรียงจากใหม่ไปเก่า"""
    bdir = _get_backup_dir(backup_dir)
    files = []
    for p in sorted(bdir.glob('*.zip'), key=lambda x: x.stat().st_mtime, reverse=True):
        st = p.stat()
        files.append({
            'name': p.name,
            'size': st.st_size,
            'modified': timezone.make_aware(dt.datetime.fromtimestamp(st.st_mtime)),
            'is_pre_restore': p.name.startswith(('pre_restore_', 'pre_year_restore_')),
            'is_auto_year': p.name.startswith('auto_year_'),
        })
    return files


def _build_unique_zip_path(out_dir, prefix):
    stamp = timezone.localtime().strftime('%Y%m%d_%H%M%S')
    path = out_dir / f'{prefix}_{stamp}.zip'
    idx = 1
    while path.exists():
        path = out_dir / f'{prefix}_{stamp}_{idx}.zip'
        idx += 1
    return path


def _snapshot_sqlite(src_path, dst_path):
    """สร้าง snapshot ฐานข้อมูล SQLite ที่สมบูรณ์ด้วย Online Backup API (รองรับ WAL)"""
    src_conn = sqlite3.connect(str(src_path), timeout=30)
    dst_conn = sqlite3.connect(str(dst_path), timeout=30)
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()


def _count_users_safe(sqlite_path):
    conn = sqlite3.connect(str(sqlite_path), timeout=15)
    try:
        row = conn.execute('SELECT COUNT(*) FROM composn_user').fetchone()
        return int(row[0]) if row else 0
    except sqlite3.Error:
        return 0
    finally:
        conn.close()


def create_full_backup(prefix='dscomposn_backup', db_path=None, media_root=None, backup_dir=None):
    """สำรองฐานข้อมูล SQLite และไฟล์สื่อ (media/) ทั้งหมดเป็นไฟล์ .zip"""
    db_file = get_sqlite_db_path(db_path)
    if db_file is None:
        raise SystemBackupError('ระบบรองรับการสำรองไฟล์ .zip เฉพาะฐานข้อมูล SQLite เท่านั้น')
    if not db_file.is_file():
        raise SystemBackupError('ไม่พบไฟล์ฐานข้อมูล SQLite')

    media_dir = Path(media_root) if media_root is not None else Path(settings.MEDIA_ROOT)
    out_dir = _get_backup_dir(backup_dir)
    final_path = _build_unique_zip_path(out_dir, prefix)
    tmp_zip = out_dir / f'.{final_path.name}.tmp'

    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_db = Path(tmpdir) / 'db.sqlite3'
            try:
                _snapshot_sqlite(db_file, tmp_db)
            except sqlite3.Error as exc:
                raise SystemBackupError(f'ไม่สามารถสร้างสำเนาฐานข้อมูลได้: {exc}') from exc

            users_count = _count_users_safe(tmp_db)
            media_count = 0

            with zipfile.ZipFile(tmp_zip, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
                zf.write(tmp_db, arcname='db.sqlite3')

                if media_dir.is_dir():
                    for item in sorted(media_dir.rglob('*')):
                        if item.is_symlink() or not item.is_file():
                            continue
                        rel = item.relative_to(media_dir).as_posix()
                        zf.write(item, arcname=f'media/{rel}')
                        media_count += 1

                manifest = {
                    'format_version': 1,
                    'app': 'dscomposn',
                    'created_at': timezone.localtime().isoformat(),
                    'db_size': tmp_db.stat().st_size,
                    'media_count': media_count,
                    'users_count': users_count,
                }
                zf.writestr(
                    'manifest.json',
                    json.dumps(manifest, ensure_ascii=False, indent=2).encode('utf-8'),
                )

        tmp_zip.replace(final_path)
    except SystemBackupError:
        if tmp_zip.exists():
            tmp_zip.unlink(missing_ok=True)
        raise
    except Exception as exc:
        if tmp_zip.exists():
            tmp_zip.unlink(missing_ok=True)
        raise SystemBackupError(f'เกิดข้อผิดพลาดในการสร้างไฟล์สำรอง: {exc}') from exc

    return final_path


def _validate_sqlite_file(sqlite_path):
    """ตรวจสอบความสมบูรณ์ของไฟล์ SQLite และความเข้ากันได้กับระบบ"""
    if not sqlite_path.is_file() or sqlite_path.stat().st_size < 100:
        raise SystemBackupError('ไฟล์ฐานข้อมูล SQLite มีขนาดไม่ถูกต้องหรือเสียหาย')

    with open(sqlite_path, 'rb') as f:
        header = f.read(16)
    if header != SQLITE_HEADER_MAGIC:
        raise SystemBackupError('ไฟล์ที่อัปโหลดไม่ใช่ไฟล์ฐานข้อมูล SQLite ที่ถูกต้อง')

    conn = sqlite3.connect(str(sqlite_path), timeout=15)
    try:
        integrity = conn.execute('PRAGMA integrity_check;').fetchone()
        if not integrity or str(integrity[0]).lower() != 'ok':
            raise SystemBackupError('ไฟล์ฐานข้อมูลไม่ผ่านการตรวจสอบความสมบูรณ์ (integrity_check)')

        rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        tables = {r[0] for r in rows}
        missing = [t for t in REQUIRED_TABLES if t not in tables]
        if missing:
            raise SystemBackupError(f'ไม่พบตารางที่จำเป็นในฐานข้อมูล: {", ".join(missing)}')

        admin_row = conn.execute(
            "SELECT COUNT(*) FROM composn_user WHERE role='admin' AND is_active=1"
        ).fetchone()
        active_admins = int(admin_row[0]) if admin_row else 0
        if active_admins < 1:
            raise SystemBackupError('ฐานข้อมูลนี้ไม่มีบัญชีผู้ดูแลระบบ (Admin) ที่เปิดใช้งานอยู่')

        users_row = conn.execute('SELECT COUNT(*) FROM composn_user').fetchone()
        users_count = int(users_row[0]) if users_row else 0
    except SystemBackupError:
        raise
    except sqlite3.Error as exc:
        raise SystemBackupError(f'ไม่สามารถอ่านไฟล์ฐานข้อมูล SQLite ได้: {exc}') from exc
    finally:
        conn.close()

    return {'users_count': users_count, 'active_admins': active_admins}


def _extract_and_validate_source(source_path, staging_dir):
    """ตรวจสอบและแตกไฟล์สำรอง (.zip หรือ .sqlite3) ลงใน staging_dir"""
    with open(source_path, 'rb') as f:
        header = f.read(16)

    staged_db = staging_dir / 'db.sqlite3'
    if header == SQLITE_HEADER_MAGIC:
        shutil.copy2(source_path, staged_db)
        meta = _validate_sqlite_file(staged_db)
        return staged_db, None, meta

    if not zipfile.is_zipfile(source_path):
        raise SystemBackupError(
            'ไฟล์ไม่ถูกต้อง กรุณาอัปโหลดไฟล์ .zip จากระบบสำรอง หรือไฟล์ .sqlite3 ที่สมบูรณ์'
        )

    staging_media = staging_dir / 'media'
    staging_media.mkdir(parents=True, exist_ok=True)
    found_db = False
    has_media_entry = False
    total_size = 0

    try:
        with zipfile.ZipFile(source_path, 'r') as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ZIP_ENTRIES:
                raise SystemBackupError('ไฟล์สำรองมีจำนวนไฟล์ภายในมากเกินกำหนด')

            for info in infos:
                total_size += max(0, info.file_size)
                if total_size > MAX_ZIP_UNCOMPRESSED_BYTES:
                    raise SystemBackupError('ขนาดข้อมูลหลังแตกไฟล์เกินกำหนด (สูงสุด 500 MB)')

                # ป้องกัน symlink และ path traversal (zip-slip)
                if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                    raise SystemBackupError('ไม่อนุญาตให้มี symlink ภายในไฟล์สำรอง')

                norm = info.filename.replace('\\', '/')
                if norm.startswith('/') or ':' in norm or '..' in norm.split('/'):
                    raise SystemBackupError(f'พบเส้นทางไฟล์ที่ไม่ปลอดภัยในไฟล์สำรอง: {info.filename}')

                if norm == 'db.sqlite3' and not info.is_dir():
                    with zf.open(info, 'r') as src, open(staged_db, 'wb') as dst:
                        shutil.copyfileobj(src, dst)
                    found_db = True
                elif norm.startswith('media/') and not info.is_dir():
                    rel_part = norm[len('media/'):]
                    if not rel_part:
                        continue
                    target = (staging_media / rel_part).resolve()
                    if not target.is_relative_to(staging_media.resolve()):
                        raise SystemBackupError(f'พบเส้นทางไฟล์ media ที่ไม่ปลอดภัย: {info.filename}')
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, 'r') as src, open(target, 'wb') as dst:
                        shutil.copyfileobj(src, dst)
                    has_media_entry = True
    except SystemBackupError:
        raise
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise SystemBackupError(f'ไม่สามารถอ่านไฟล์ .zip ได้: {exc}') from exc

    if not found_db:
        raise SystemBackupError('ไม่พบไฟล์ db.sqlite3 ภายในไฟล์ .zip')

    meta = _validate_sqlite_file(staged_db)
    return staged_db, (staging_media if has_media_entry else None), meta


def _clear_dir_contents(target_dir):
    """ลบเฉพาะไฟล์/โฟลเดอร์ย่อยภายใน target_dir โดยไม่ลบโฟลเดอร์หลัก (รองรับ Docker volume mount)"""
    target_dir.mkdir(parents=True, exist_ok=True)
    for child in list(target_dir.iterdir()):
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink(missing_ok=True)


def _copy_dir_contents(src_dir, dst_dir):
    dst_dir.mkdir(parents=True, exist_ok=True)
    for item in src_dir.rglob('*'):
        rel = item.relative_to(src_dir)
        dest = dst_dir / rel
        if item.is_dir():
            dest.mkdir(parents=True, exist_ok=True)
        elif item.is_file():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, dest)


def _replace_sqlite_db(staged_db, live_db):
    """แทนที่ฐานข้อมูล SQLite อย่างปลอดภัยด้วย SQLite Online Backup API"""
    live_db.parent.mkdir(parents=True, exist_ok=True)
    src_conn = sqlite3.connect(str(staged_db), timeout=30)
    dst_conn = sqlite3.connect(str(live_db), timeout=30)
    try:
        dst_conn.execute('PRAGMA busy_timeout = 30000;')
        try:
            dst_conn.execute('PRAGMA wal_checkpoint(TRUNCATE);')
        except sqlite3.Error:
            pass
        try:
            dst_conn.execute('PRAGMA journal_mode = DELETE;')
        except sqlite3.Error:
            pass
        src_conn.backup(dst_conn)
        try:
            dst_conn.execute('PRAGMA journal_mode = WAL;')
        except sqlite3.Error:
            pass
    except sqlite3.Error as exc:
        raise SystemBackupError(f'ไม่สามารถเขียนทับฐานข้อมูลได้: {exc}') from exc
    finally:
        dst_conn.close()
        src_conn.close()


def restore_full_backup(source_path_or_uploaded, db_path=None, media_root=None,
                        backup_dir=None, run_migrate=True):
    """กู้คืนฐานข้อมูล SQLite (และ media/ หากเป็นไฟล์ .zip ที่มีโฟลเดอร์ media/)"""
    live_db = get_sqlite_db_path(db_path)
    if live_db is None:
        raise SystemBackupError('ระบบรองรับการกู้คืนฐานข้อมูลเฉพาะโหมด SQLite เท่านั้น')

    live_media = Path(media_root) if media_root is not None else Path(settings.MEDIA_ROOT)
    is_live_django_db = db_path is None

    if not _RESTORE_LOCK.acquire(blocking=False):
        raise SystemBackupError('กำลังดำเนินการกู้คืนข้อมูลอยู่ กรุณารอสักครู่')

    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            staging_dir = tmp_root / 'staging'
            staging_dir.mkdir(parents=True, exist_ok=True)

            if hasattr(source_path_or_uploaded, 'chunks'):
                size = getattr(source_path_or_uploaded, 'size', 0) or 0
                if size <= 0:
                    raise SystemBackupError('ไฟล์ที่อัปโหลดว่างเปล่า')
                if size > MAX_BACKUP_UPLOAD_BYTES:
                    raise SystemBackupError('ไฟล์มีขนาดใหญ่เกินกำหนด (สูงสุด 200 MB)')
                source_path = tmp_root / 'upload.bin'
                written = 0
                with open(source_path, 'wb') as out:
                    for chunk in source_path_or_uploaded.chunks():
                        written += len(chunk)
                        if written > MAX_BACKUP_UPLOAD_BYTES:
                            raise SystemBackupError('ไฟล์มีขนาดใหญ่เกินกำหนด (สูงสุด 200 MB)')
                        out.write(chunk)
            else:
                source_path = Path(source_path_or_uploaded)
                if not source_path.is_file():
                    raise SystemBackupError('ไม่พบไฟล์สำรองที่ต้องการกู้คืน')
                if source_path.stat().st_size > MAX_BACKUP_UPLOAD_BYTES:
                    raise SystemBackupError('ไฟล์มีขนาดใหญ่เกินกำหนด (สูงสุด 200 MB)')

            staged_db, staged_media, meta = _extract_and_validate_source(source_path, staging_dir)

            # สำรองข้อมูลปัจจุบันอัตโนมัติก่อนเขียนทับ
            pre_backup = create_full_backup(
                prefix='pre_restore',
                db_path=live_db,
                media_root=live_media,
                backup_dir=backup_dir,
            )

            if is_live_django_db:
                connections.close_all()

            _replace_sqlite_db(staged_db, live_db)

            if is_live_django_db:
                connections.close_all()
                cache.clear()
                if run_migrate:
                    call_command('migrate', '--noinput', verbosity=0)

            media_restored = False
            if staged_media is not None:
                _clear_dir_contents(live_media)
                _copy_dir_contents(staged_media, live_media)
                media_restored = True

            return {
                'pre_restore_file': pre_backup.name,
                'users_count': meta['users_count'],
                'media_restored': media_restored,
            }
    finally:
        _RESTORE_LOCK.release()
