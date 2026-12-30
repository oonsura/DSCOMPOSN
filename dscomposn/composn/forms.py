import re

from django import forms
from django.contrib.auth import password_validation
from django.contrib.auth.forms import AuthenticationForm

from . import levels
from .excel import parse_date

from .models import (
    CAMP_LEVEL_CHOICES, DEFAULT_ACADEMIC_YEARS, PROFILE_EDITABLE_CHOICES,
    SystemSetting, User, normalize_school_name,
)


def _get_dynamic_academic_years(setting_obj=None, extra_year=None):
    """ดึงรายการปีการศึกษาที่ใช้ได้ในระบบ (เรียงจากปีล่าสุดลงไป)"""
    try:
        from .context_processors import get_academic_year_choices
        target_setting = setting_obj if setting_obj is not None else SystemSetting.get()
        cur_year = getattr(target_setting, 'current_academic_year', 2569)
        years = list(get_academic_year_choices(cur_year=cur_year, setting=target_setting))
    except Exception:
        years = sorted(DEFAULT_ACADEMIC_YEARS, reverse=True)
    if extra_year is not None:
        try:
            ey = int(extra_year)
            if ey not in years:
                years = sorted(set(years) | {ey}, reverse=True)
        except (TypeError, ValueError):
            pass
    return years


class BootstrapMixin:
    def _bootstrap(self):
        for name, field in self.fields.items():
            w = field.widget
            if isinstance(w, (forms.CheckboxInput,)):
                w.attrs.setdefault('class', 'form-check-input')
            elif isinstance(w, forms.CheckboxSelectMultiple):
                pass
            elif isinstance(w, forms.Select):
                w.attrs.setdefault('class', 'form-select')
            else:
                w.attrs.setdefault('class', 'form-control')


class LoginForm(BootstrapMixin, AuthenticationForm):
    username = forms.CharField(label='รหัสสอบ / รหัสค่าย / ชื่อผู้ใช้', max_length=32,
                               widget=forms.TextInput(attrs={'autofocus': True, 'placeholder': 'กรอกรหัสสอบ / รหัสค่าย / ชื่อผู้ใช้'}))
    password = forms.CharField(label='รหัสผ่าน', strip=False, widget=forms.PasswordInput)

    error_messages = {
        'invalid_login': 'ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง',
        'inactive': 'บัญชีนี้ถูกปิดการใช้งาน กรุณาติดต่อผู้ดูแลระบบ',
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._bootstrap()


class ExamLoginForm(BootstrapMixin, forms.Form):
    """ฟอร์มเข้าสู่ระบบครั้งแรกสำหรับนักเรียนใหม่ด้วย รหัสสอบ + วันเกิด + เบอร์ผู้ปกครอง"""
    exam_code = forms.CharField(
        label='รหัสสอบ', max_length=32,
        widget=forms.TextInput(attrs={'placeholder': 'กรอกรหัสสอบ'}),
    )
    birth_date_text = forms.CharField(
        label='วันเดือนปีเกิด', max_length=20,
        widget=forms.TextInput(attrs={'placeholder': 'วว/ดด/ปปปป (พ.ศ. หรือ ค.ศ.) เช่น 15/05/2552'}),
    )
    parent_phone = forms.CharField(
        label='เบอร์โทรผู้ปกครอง', max_length=30,
        widget=forms.TextInput(attrs={'placeholder': 'เช่น 0812345678'}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._bootstrap()

    def clean_exam_code(self):
        return (self.cleaned_data.get('exam_code') or '').strip().upper()

    def clean_birth_date_text(self):
        raw = (self.cleaned_data.get('birth_date_text') or '').strip()
        try:
            parsed = parse_date(raw)
        except ValueError as e:
            raise forms.ValidationError(str(e))
        if not parsed:
            raise forms.ValidationError('กรุณากรอกวันเดือนปีเกิด เช่น 15/05/2552')
        return parsed

    def clean_parent_phone(self):
        digits = re.sub(r'\D', '', self.cleaned_data.get('parent_phone') or '')
        if len(digits) < 8:
            raise forms.ValidationError('กรุณากรอกเบอร์โทรผู้ปกครองให้ถูกต้อง')
        return digits


def _validate_new_password_strength(form_obj, user, p1):
    """ตรวจสอบความปลอดภัยรหัสผ่านใหม่ร่วมกันระหว่าง ChangePasswordForm และ FirstLoginSetPasswordForm"""
    if len(p1) < 8:
        form_obj.add_error('new_password1', 'รหัสผ่านใหม่ต้องมีความยาวอย่างน้อย 8 ตัวอักษร')
        return
    disallowed = {
        (user.camp1_code or '').upper(),
        (user.camp2_code or '').upper(),
        (user.exam_code or '').upper(),
        '1234',
    } - {''}
    if p1.upper() in disallowed:
        form_obj.add_error('new_password1', 'ไม่อนุญาตให้ใช้รหัสผ่านเริ่มต้นหรือรหัสสอบ/รหัสค่าย')
        return
    try:
        password_validation.validate_password(p1, user)
    except forms.ValidationError as e:
        form_obj.add_error('new_password1', e)


class FirstLoginSetPasswordForm(BootstrapMixin, forms.Form):
    """ฟอร์มตั้งรหัสผ่านครั้งแรกหลังยืนยันด้วยรหัสสอบ (ไม่ต้องกรอกรหัสผ่านเดิม)"""
    new_password1 = forms.CharField(label='รหัสผ่านใหม่', widget=forms.PasswordInput, strip=False)
    new_password2 = forms.CharField(label='ยืนยันรหัสผ่านใหม่', widget=forms.PasswordInput, strip=False)

    def __init__(self, user, *args, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        self._bootstrap()

    def clean(self):
        cd = super().clean()
        p1, p2 = cd.get('new_password1'), cd.get('new_password2')
        if p1 and p2:
            if p1 != p2:
                self.add_error('new_password2', 'รหัสผ่านใหม่ทั้งสองช่องไม่ตรงกัน')
            else:
                _validate_new_password_strength(self, self.user, p1)
        return cd


class ChangePasswordForm(BootstrapMixin, forms.Form):
    old_password = forms.CharField(label='รหัสผ่านปัจจุบัน', widget=forms.PasswordInput, strip=False)
    new_password1 = forms.CharField(label='รหัสผ่านใหม่', widget=forms.PasswordInput, strip=False)
    new_password2 = forms.CharField(label='ยืนยันรหัสผ่านใหม่', widget=forms.PasswordInput, strip=False)

    def __init__(self, user, *args, login_identifier='', **kwargs):
        self.user = user
        self.login_identifier = login_identifier
        super().__init__(*args, **kwargs)
        self._bootstrap()

    def clean_old_password(self):
        pw = self.cleaned_data['old_password']
        if not self.user.check_password_for_login(pw, login_identifier=self.login_identifier):
            raise forms.ValidationError('รหัสผ่านปัจจุบันไม่ถูกต้อง')
        return pw

    def clean(self):
        cd = super().clean()
        p1, p2 = cd.get('new_password1'), cd.get('new_password2')
        if p1 and p2:
            if p1 != p2:
                self.add_error('new_password2', 'รหัสผ่านใหม่ทั้งสองช่องไม่ตรงกัน')
            elif p1 == cd.get('old_password'):
                self.add_error('new_password1', 'รหัสผ่านใหม่ต้องไม่ซ้ำกับรหัสผ่านเดิม')
            else:
                _validate_new_password_strength(self, self.user, p1)
        return cd


class AdminSetPasswordForm(BootstrapMixin, forms.Form):
    new_password = forms.CharField(
        label='รหัสผ่านใหม่',
        widget=forms.PasswordInput(attrs={'placeholder': 'รหัสผ่านใหม่'}),
        strip=False,
        min_length=4,
    )
    new_password_confirm = forms.CharField(
        label='ยืนยันรหัสผ่านใหม่',
        widget=forms.PasswordInput(attrs={'placeholder': 'ยืนยันรหัสผ่านใหม่'}),
        strip=False,
    )
    force_change = forms.BooleanField(label='บังคับเปลี่ยนรหัสผ่านเมื่อ Login ครั้งถัดไป', required=False,
                                      initial=True)

    def __init__(self, *args, target_user=None, **kwargs):
        self.target_user = target_user
        super().__init__(*args, **kwargs)
        if target_user is not None and getattr(target_user, 'role', '') in (User.ROLE_ADMIN, User.ROLE_STAFF, User.ROLE_CAMP2_STAFF):
            self.fields['new_password'].min_length = 8
        self._bootstrap()

    def clean_new_password(self):
        pw = self.cleaned_data['new_password']
        u = self.target_user
        if u is not None and getattr(u, 'role', '') in (User.ROLE_ADMIN, User.ROLE_STAFF, User.ROLE_CAMP2_STAFF):
            if len(pw) < 8:
                raise forms.ValidationError('รหัสผ่านสำหรับผู้ดูแลระบบ/เจ้าหน้าที่ต้องมีอย่างน้อย 8 ตัวอักษร')
            if pw.upper() in {(u.camp1_code or '').upper(), '1234', '12345678', 'PASSWORD'}:
                raise forms.ValidationError('กรุณาตั้งรหัสผ่านที่ปลอดภัยกว่านี้สำหรับบัญชีผู้ดูแลระบบ/เจ้าหน้าที่')
        return pw

    def clean(self):
        cd = super().clean()
        p1 = cd.get('new_password')
        p2 = cd.get('new_password_confirm')
        if p1 and p2 and p1 != p2:
            self.add_error('new_password_confirm', 'รหัสผ่านใหม่ทั้งสองช่องไม่ตรงกัน')
        return cd


class AdminUserCreateForm(BootstrapMixin, forms.Form):
    """ฟอร์มเพิ่มผู้ดูแลระบบ (Admin), เจ้าหน้าที่ (Staff) หรือ เจ้าหน้าที่ค่าย 2 พร้อมกำหนดสิทธิ์รายบุคคลของ Staff"""
    camp1_code = forms.CharField(label='รหัสผู้ใช้ (Username)', max_length=30, help_text='ใช้สำหรับ Login เข้าระบบ')
    role = forms.ChoiceField(
        label='บทบาท',
        choices=[
            (User.ROLE_STAFF, 'เจ้าหน้าที่ (Staff)'),
            (User.ROLE_CAMP2_STAFF, 'เจ้าหน้าที่ค่าย 2'),
            (User.ROLE_ADMIN, 'ผู้ดูแลระบบ (Admin)'),
        ],
        initial=User.ROLE_STAFF,
    )
    password = forms.CharField(label='รหัสผ่าน (อย่างน้อย 8 ตัวอักษร)', widget=forms.PasswordInput, strip=False, min_length=8)
    password_confirm = forms.CharField(label='ยืนยันรหัสผ่าน', widget=forms.PasswordInput, strip=False)
    staff_can_view_users = forms.BooleanField(
        label='นักเรียน — ดูอย่างเดียว', required=False, initial=False,
    )
    staff_can_attendance = forms.BooleanField(label='บันทึกเวลาเรียน', required=False, initial=True)
    staff_can_signin_sheet = forms.BooleanField(label='แบบลงชื่อ', required=False, initial=True)
    staff_can_manage_food = forms.BooleanField(
        label='รายการอาหาร / แบบสอบถาม', required=False, initial=True,
    )
    staff_can_scores = forms.BooleanField(label='บันทึกคะแนน / เอกสารประกาศผล', required=False, initial=True)
    staff_can_exam_seating = forms.BooleanField(label='จัดที่นั่งสอบ', required=False, initial=True)
    staff_can_activities = forms.BooleanField(label='กิจกรรม (จับกลุ่ม / เกม)', required=False, initial=True)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._bootstrap()

    def clean_camp1_code(self):
        from django.db.models import Q
        code = self.cleaned_data['camp1_code'].strip()
        if User.objects.filter(Q(camp1_code__iexact=code) | Q(camp2_code__iexact=code)).exists():
            raise forms.ValidationError('รหัสผู้ใช้นี้มีอยู่ในระบบแล้ว')
        return code

    def clean(self):
        cd = super().clean()
        pw = cd.get('password') or ''
        pw2 = cd.get('password_confirm') or ''
        code = (cd.get('camp1_code') or '').upper()
        if pw and pw.upper() in {code, '1234', '12345678', 'PASSWORD'}:
            self.add_error('password', 'กรุณาตั้งรหัสผ่านที่ปลอดภัยกว่านี้สำหรับบัญชีผู้ดูแลระบบ/เจ้าหน้าที่')
        if pw and pw2 and pw != pw2:
            self.add_error('password_confirm', 'รหัสผ่านทั้งสองช่องไม่ตรงกัน')
        return cd


STAFF_PERM_FIELDS = [
    'staff_can_view_users', 'staff_can_attendance', 'staff_can_signin_sheet',
    'staff_can_manage_food', 'staff_can_scores', 'staff_can_exam_seating',
    'staff_can_activities',
]

USER_FIELDS = ['camp1_code', 'camp2_code', 'first_name', 'last_name', 'nickname', 'school_name', 'birth_date',
               'camp_center', 'academic_year', 'current_level', 'year_plus_1', 'year_plus_2', 'year_plus_3',
               'year_plus_4', 'year_plus_5', 'student_phone', 'parent_phone', 'email', 'chronic_disease',
               'food_allergy', 'is_muslim', 'role', 'is_active', 'note'] + STAFF_PERM_FIELDS


def split_full_name(full_name):
    """แยกชื่อ-นามสกุลออกจากช่องเดียวกัน (หรือเก็บใน first_name หากมีคำเดียว)"""
    s = (full_name or '').strip()
    if not s:
        return '', ''
    parts = s.split(None, 1)
    return (parts[0], parts[1]) if len(parts) > 1 else (parts[0], '')


class UserForm(BootstrapMixin, forms.ModelForm):
    full_name = forms.CharField(label='ชื่อ-นามสกุล', required=False, max_length=300)
    password = forms.CharField(label='รหัสผ่าน (เว้นว่าง = ใช้รหัสค่าย 1 / 1234 สำหรับ admin/staff)',
                               required=False, widget=forms.PasswordInput, strip=False)
    password_confirm = forms.CharField(label='ยืนยันรหัสผ่าน',
                                       required=False, widget=forms.PasswordInput, strip=False)
    auto_levels = forms.BooleanField(label='คำนวณระดับชั้น +1 ถึง +5 อัตโนมัติจากระดับชั้นปัจจุบัน',
                                     required=False, initial=True)

    class Meta:
        model = User
        fields = ['camp1_code', 'camp2_code', 'full_name', 'nickname', 'school_name', 'birth_date',
                  'student_phone', 'parent_phone', 'email', 'chronic_disease', 'food_allergy', 'is_muslim',
                  'academic_year', 'current_level', 'year_plus_1', 'year_plus_2', 'year_plus_3', 'year_plus_4',
                  'year_plus_5', 'role', 'is_active',
                  'staff_can_view_users', 'staff_can_attendance', 'staff_can_signin_sheet',
                  'staff_can_manage_food', 'staff_can_scores', 'staff_can_exam_seating',
                  'staff_can_activities',
                  'note']
        widgets = {
            'birth_date': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
            'academic_year': forms.Select(),
            'note': forms.Textarea(attrs={'rows': 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        extra_year = self.instance.academic_year if (self.instance and self.instance.pk) else None
        years = _get_dynamic_academic_years(extra_year=extra_year)
        self.fields['academic_year'].widget.choices = [('', '-- เลือกปีการศึกษา --')] + [
            (y, f'ปีการศึกษา {y}') for y in years
        ]
        if self.instance and self.instance.pk:
            self.fields.pop('password', None)
            self.fields.pop('password_confirm', None)
            self.fields['full_name'].initial = self.instance.get_full_name()
        self.fields['camp1_code'].help_text = 'ใช้เป็น Username ตลอดไป'
        self.fields['camp2_code'].required = False
        self.fields['school_name'].widget.attrs.setdefault('placeholder', 'เช่น โรงเรียนเทพศิรินทร์')
        self.fields['school_name'].help_text = 'หากไม่ระบุคำว่า "โรงเรียน" นำหน้า ระบบจะเติมให้อัตโนมัติ'
        self._bootstrap()

    def clean_camp1_code(self):
        return (self.cleaned_data.get('camp1_code') or '').strip()

    def clean_camp2_code(self):
        return (self.cleaned_data.get('camp2_code') or '').strip().upper() or None

    def clean_school_name(self):
        return normalize_school_name(self.cleaned_data.get('school_name'))

    def clean(self):
        cd = super().clean()
        if 'password' in self.fields:
            p1 = cd.get('password') or ''
            p2 = cd.get('password_confirm') or ''
            if (p1 or p2) and p1 != p2:
                self.add_error('password_confirm', 'รหัสผ่านทั้งสองช่องไม่ตรงกัน')
        return cd

    def save(self, commit=True):
        orig_camp1 = (self.instance.camp1_code or '').upper() if (self.instance and self.instance.pk) else ''
        obj = super().save(commit=False)
        fn, ln = split_full_name(self.cleaned_data.get('full_name', ''))
        obj.first_name = fn
        obj.last_name = ln
        new_camp1 = (obj.camp1_code or '').upper()
        if len(new_camp1) >= 4 and (not obj.camp_center or new_camp1[:4] != orig_camp1[:4]):
            center_part = new_camp1[2:4]
            if center_part in ('DS', 'KM'):
                obj.camp_center = center_part
        if commit:
            obj.save()
        return obj


class ProfileForm(BootstrapMixin, forms.ModelForm):
    """ฟอร์มแก้ไขโปรไฟล์ของ Member — แสดงเฉพาะฟิลด์ที่ Admin อนุญาต (ชื่อ-นามสกุลเป็นช่องเดียว)"""
    full_name = forms.CharField(label='ชื่อ-นามสกุล', required=False, max_length=300)

    class Meta:
        model = User
        fields = [
            'full_name', 'nickname', 'birth_date',
            'student_phone', 'parent_phone', 'email',
            'chronic_disease', 'food_allergy', 'is_muslim',
            'note',
        ]
        widgets = {
            'birth_date': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
            'nickname': forms.TextInput(attrs={'placeholder': 'ชื่อเล่น'}),
            'student_phone': forms.TextInput(attrs={'placeholder': 'เช่น 081-234-5678'}),
            'parent_phone': forms.TextInput(attrs={'placeholder': 'เช่น 089-876-5432'}),
            'email': forms.EmailInput(attrs={'placeholder': 'example@email.com'}),
            'chronic_disease': forms.TextInput(attrs={'placeholder': 'ระบุโรคประจำตัว (หากไม่มีเว้นว่าง)'}),
            'food_allergy': forms.TextInput(attrs={'placeholder': 'ระบุอาหารที่แพ้ เช่น กุ้ง ถั่ว นม (หากไม่มีเว้นว่าง)'}),
            'note': forms.Textarea(attrs={'rows': 2}),
        }

    def __init__(self, *args, allowed_fields=None, **kwargs):
        super().__init__(*args, **kwargs)
        allowed = set(allowed_fields or [])
        if self.instance and self.instance.pk:
            self.fields['full_name'].initial = self.instance.get_full_name()
        if 'first_name' not in allowed and 'last_name' not in allowed and 'full_name' not in allowed:
            self.fields.pop('full_name', None)
        for name in ('nickname', 'birth_date', 'student_phone', 'parent_phone', 'email',
                     'chronic_disease', 'food_allergy', 'is_muslim', 'note'):
            if name not in allowed:
                self.fields.pop(name, None)
        self._bootstrap()

    def save(self, commit=True):
        obj = super().save(commit=False)
        if 'full_name' in self.cleaned_data:
            fn, ln = split_full_name(self.cleaned_data.get('full_name', ''))
            obj.first_name = fn
            obj.last_name = ln
        if commit:
            obj.save()
        return obj


class SchoolRequestForm(BootstrapMixin, forms.Form):
    new_school_name = forms.CharField(
        label='ชื่อโรงเรียนใหม่', max_length=255,
        help_text='หากไม่ระบุคำว่า "โรงเรียน" นำหน้า ระบบจะเติมให้อัตโนมัติ',
        widget=forms.TextInput(attrs={'placeholder': 'เช่น โรงเรียนเทพศิรินทร์'}),
    )
    reason = forms.CharField(label='เหตุผล', required=False, widget=forms.Textarea(attrs={'rows': 2}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._bootstrap()

    def clean_new_school_name(self):
        val = normalize_school_name(self.cleaned_data.get('new_school_name'))
        if not val:
            raise forms.ValidationError('กรุณากรอกชื่อโรงเรียนใหม่ให้ถูกต้อง')
        return val


class LevelRequestForm(BootstrapMixin, forms.Form):
    new_level = forms.ChoiceField(label='ระดับชั้นที่ถูกต้อง', choices=levels.LEVEL_REQUEST_CHOICES)
    reason = forms.CharField(label='เหตุผล (ไม่บังคับ)', required=False,
                             widget=forms.Textarea(attrs={'rows': 2}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._bootstrap()

    def clean_new_level(self):
        norm = levels.normalize_level(self.cleaned_data.get('new_level'))
        if not norm:
            raise forms.ValidationError('กรุณาเลือกระดับชั้นที่ถูกต้อง')
        return norm


class SystemSettingForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = SystemSetting
        fields = ['site_title', 'site_title_line2', 'auto_logout_minutes']
        widgets = {
            'site_title_line2': forms.TextInput(attrs={'placeholder': 'บรรทัดที่ 2 (ไม่บังคับ เช่น ศูนย์อบรม สอวน. วิชาคอมพิวเตอร์)'}),
            'auto_logout_minutes': forms.NumberInput(attrs={'min': 0, 'max': 1440}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._bootstrap()
        for f in self.fields.values():
            f.widget.attrs['form'] = 'master-settings-form'


class OpenRoundForm(BootstrapMixin, forms.Form):
    academic_year = forms.IntegerField(label='ปีการศึกษา (พ.ศ.)', min_value=2500, max_value=2700)
    camp_level = forms.TypedChoiceField(label='ค่าย', choices=CAMP_LEVEL_CHOICES, coerce=int)
    title = forms.CharField(label='ชื่อรอบ (ไม่บังคับ)', required=False, max_length=150)
    scheduled_open_at = forms.DateTimeField(
        label='เวลาเปิดอัตโนมัติ (ไม่บังคับ)', required=False,
        widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M'),
    )
    scheduled_close_at = forms.DateTimeField(
        label='เวลาปิดอัตโนมัติ (ไม่บังคับ)', required=False,
        widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M'),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._bootstrap()

    def clean(self):
        cleaned = super().clean()
        s_open = cleaned.get('scheduled_open_at')
        s_close = cleaned.get('scheduled_close_at')
        if s_open and s_close and s_close <= s_open:
            raise forms.ValidationError('เวลาปิดอัตโนมัติต้องมากกว่าเวลาเปิดอัตโนมัติ')
        return cleaned


class ExcelUploadForm(BootstrapMixin, forms.Form):
    file = forms.FileField(label='ไฟล์ Excel (.xlsx) หรือ CSV (.csv)')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['file'].widget.attrs['accept'] = '.xlsx,.csv'
        self._bootstrap()

    def clean_file(self):
        f = self.cleaned_data['file']
        if not f.name.lower().endswith(('.xlsx', '.csv')):
            raise forms.ValidationError('รองรับเฉพาะไฟล์ .xlsx หรือ .csv')
        return f
