from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse


def _is_api_request(request):
    return request.path.startswith('/api/') or request.headers.get('x-requested-with') == 'XMLHttpRequest'


def _log_unauthorized(request, reason='forbidden'):
    try:
        from .audit import log_action
        user = request.user if getattr(request, 'user', None) and request.user.is_authenticated else None
        log_action(
            user,
            'unauthorized_access',
            target_model='URL',
            new_value={'path': request.path, 'method': request.method, 'reason': reason},
            request=request,
        )
    except Exception:
        pass


def role_required(*roles):
    """จำกัดสิทธิ์ตามบทบาท: @role_required('admin'), @role_required('admin', 'staff')"""

    def decorator(view_func):
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            if not request.user.is_authenticated:
                if _is_api_request(request):
                    return JsonResponse({'ok': False, 'error': 'กรุณาเข้าสู่ระบบ'}, status=401)
                return redirect_to_login(request.get_full_path())
            if request.user.role not in roles:
                _log_unauthorized(request, f'role:{request.user.role}')
                if _is_api_request(request):
                    return JsonResponse({'ok': False, 'error': 'คุณไม่มีสิทธิ์เข้าถึงส่วนนี้'}, status=403)
                raise PermissionDenied('คุณไม่มีสิทธิ์เข้าถึงหน้านี้')
            return view_func(request, *args, **kwargs)

        return _wrapped

    return decorator


def staff_perm_required(perm_field):
    """อนุญาต Admin เสมอ หรือ Staff ที่ได้รับสิทธิ์ perm_field เป็น True"""

    def decorator(view_func):
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            if not request.user.is_authenticated:
                if _is_api_request(request):
                    return JsonResponse({'ok': False, 'error': 'กรุณาเข้าสู่ระบบ'}, status=401)
                return redirect_to_login(request.get_full_path())
            if request.user.role == 'admin':
                return view_func(request, *args, **kwargs)
            if request.user.role == 'staff' and getattr(request.user, perm_field, False):
                return view_func(request, *args, **kwargs)
            _log_unauthorized(request, f'perm:{perm_field}')
            if _is_api_request(request):
                return JsonResponse({'ok': False, 'error': 'คุณไม่มีสิทธิ์เข้าถึงส่วนนี้'}, status=403)
            raise PermissionDenied('คุณไม่มีสิทธิ์เข้าถึงหน้านี้')

        return _wrapped

    return decorator


admin_required = role_required('admin')
staff_required = role_required('admin', 'staff')
camp2_manager_required = role_required('admin', 'camp2_staff')
member_required = role_required('member')


def require_member_event_menu_open(request, message='เมนูนี้ถูกปิดแล้ว (ผ่านปีการศึกษาหรือเปิดแสดงเกียรติบัตรแล้ว)'):
    """บล็อกการเข้า URL ตรงของเมนูนักเรียนที่ซ่อนไว้เมื่อผ่านปีการศึกษาหรือเปิดแสดงเกียรติบัตรแล้ว"""
    user = getattr(request, 'user', None)
    if not user or not getattr(user, 'is_authenticated', False) or getattr(user, 'role', '') != 'member':
        return
    from .context_processors import is_member_event_menus_hidden
    if is_member_event_menus_hidden(request):
        _log_unauthorized(request, 'event_menus_hidden')
        if _is_api_request(request):
            raise PermissionDenied(message)
        raise PermissionDenied(message)
