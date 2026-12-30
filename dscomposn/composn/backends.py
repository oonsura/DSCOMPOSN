"""Custom authentication backend สำหรับรองรับการเข้าสู่ระบบด้วยรหัสค่าย 1 / รหัสค่าย 2 / รหัสสอบ"""
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend


class CampCodeAuthBackend(ModelBackend):
    """รองรับการเข้าสู่ระบบด้วยรหัสค่าย 1 / รหัสค่าย 2 / รหัสสอบ
    และจับคู่รหัสผ่านเริ่มต้นตามชื่อผู้ใช้ (รหัสค่าย 1 -> รหัสค่าย 1, รหัสค่าย 2 -> รหัสค่าย 2)
    """

    def authenticate(self, request, username=None, password=None, **kwargs):
        UserModel = get_user_model()
        if username is None:
            username = kwargs.get(UserModel.USERNAME_FIELD)
        if username is None or password is None:
            return None
        uname = str(username).strip()
        if not uname:
            return None
        try:
            user = UserModel._default_manager.get_by_natural_key(uname)
        except UserModel.DoesNotExist:
            UserModel().set_password(password)
            return None
        if user.check_password_for_login(password, login_identifier=uname) and self.user_can_authenticate(user):
            return user
        return None
