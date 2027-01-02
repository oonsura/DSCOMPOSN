"""
Models สำหรับระบบกิจกรรม (เฉพาะนักเรียนปัจจุบัน):
1. จับกลุ่ม (ActivityGroupSession / ActivityGroup / ActivityGroupMember)
2. MasterLogic (MasterLogicGame / MasterLogicBoard / MasterLogicGuess)
3. Position X (PositionXGame / PositionXTable / PositionXPlayer)
"""
from django.conf import settings
from django.core.cache import cache
from django.db import models
from django.db.models import F, Q
from django.utils import timezone


def invalidate_activity_badge_cache(year=None):
    try:
        if year is not None:
            cache.delete(f'dscomposn:active_activities_count:{int(year)}')
    except Exception:
        pass
    # การบันทึก/สลับ/ลบเกมเรียกฟังก์ชันนี้เสมอ จึงล้างแคชเมนู/สถานะเปิด-ปิดเกมด้วย
    invalidate_activity_menu_cache()


def invalidate_activity_menu_cache():
    try:
        cache.delete('dscomposn:activity_menu_games')
        for key in ('masterlogic', 'positionx', 'trophyline', 'fruitbasket'):
            cache.delete(f'dscomposn:builtin_enabled:{key}')
    except Exception:
        pass


# =============================================================================
# 1. ระบบจับกลุ่ม
# =============================================================================
GROUP_COLORS = [
    '#f43f5e', '#0ea5e9', '#8b5cf6', '#10b981',
    '#d97706', '#06b6d4', '#d946ef', '#65a30d',
    '#6366f1', '#ec4899', '#14b8a6', '#ea580c',
    '#475569', '#be123c', '#059669', '#9333ea',
]


class ActivityGroupSession(models.Model):
    MODE_TEACHER = 'teacher'
    MODE_SELF = 'self'
    MODE_CHOICES = [
        (MODE_TEACHER, 'ครูจับกลุ่มเอง (สุ่มแบบมีเงื่อนไข / จัดเอง)'),
        (MODE_SELF, 'ให้นักเรียนจับกลุ่มเอง (ลากชื่อเข้ากลุ่ม)'),
    ]

    STATUS_DRAFT = 'draft'
    STATUS_OPEN = 'open'
    STATUS_FINALIZED = 'finalized'
    STATUS_CHOICES = [
        (STATUS_DRAFT, 'ฉบับร่าง (ครูจัด)'),
        (STATUS_OPEN, 'เปิดให้นักเรียนจับกลุ่ม'),
        (STATUS_FINALIZED, 'สรุปกลุ่มแล้ว (ล็อก)'),
    ]

    academic_year = models.IntegerField('ปีการศึกษา', db_index=True)
    title = models.CharField('ชื่อกิจกรรมจับกลุ่ม', max_length=150)
    mode = models.CharField('รูปแบบการจับกลุ่ม', max_length=16, choices=MODE_CHOICES, default=MODE_TEACHER)
    group_count = models.PositiveSmallIntegerField('จำนวนกลุ่ม', default=5)
    distribute_school = models.BooleanField('กระจายตามโรงเรียน', default=False)
    distribute_level = models.BooleanField('กระจายตามระดับชั้น', default=False)
    distribute_gender = models.BooleanField('กระจายตามเพศ (คำนำหน้า)', default=False)
    show_all_members_to_students = models.BooleanField('ให้นักเรียนเห็นสมาชิกทุกกลุ่ม', default=False)
    only_logged_in_students = models.BooleanField('เฉพาะนักเรียนที่มาอบรม (ตรวจจากการ Login)', default=False)
    has_custom_participants = models.BooleanField('เลือกรายชื่อนักเรียนเข้าร่วมเอง', default=False)
    selected_student_ids = models.JSONField('รายชื่อ ID นักเรียนที่เลือกเข้าร่วม', default=list, blank=True)
    status = models.CharField('สถานะ', max_length=16, choices=STATUS_CHOICES, default=STATUS_DRAFT, db_index=True)
    revision = models.PositiveIntegerField('Revision', default=1)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='created_group_sessions', verbose_name='สร้างโดย',
    )
    finalized_at = models.DateTimeField('สรุปกลุ่มเมื่อ', null=True, blank=True)
    created_at = models.DateTimeField('สร้างเมื่อ', auto_now_add=True)
    updated_at = models.DateTimeField('แก้ไขเมื่อ', auto_now=True)

    class Meta:
        verbose_name = 'ชุดจับกลุ่มกิจกรรม'
        verbose_name_plural = 'ชุดจับกลุ่มกิจกรรม'
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f'{self.title} ({self.group_count} กลุ่ม)'

    def bump_revision(self):
        now = timezone.now()
        ActivityGroupSession.objects.filter(pk=self.pk).update(revision=F('revision') + 1, updated_at=now)
        self.refresh_from_db(fields=['revision', 'updated_at'])
        invalidate_activity_badge_cache(self.academic_year)


class ActivityGroup(models.Model):
    session = models.ForeignKey(
        ActivityGroupSession, on_delete=models.CASCADE, related_name='groups', verbose_name='ชุดจับกลุ่ม',
    )
    number = models.PositiveSmallIntegerField('หมายเลขกลุ่ม')
    name = models.CharField('ชื่อกลุ่ม', max_length=100)
    color = models.CharField('สีกลุ่ม', max_length=16, default='#1a73e8')
    max_members = models.PositiveSmallIntegerField('จำนวนสมาชิกสูงสุด', default=10)

    class Meta:
        verbose_name = 'กลุ่มกิจกรรม'
        verbose_name_plural = 'กลุ่มกิจกรรม'
        ordering = ['number', 'id']
        constraints = [
            models.UniqueConstraint(fields=['session', 'number'], name='uniq_act_group_num'),
        ]

    def __str__(self):
        return f'{self.name} ({self.session.title})'


class ActivityGroupMember(models.Model):
    session = models.ForeignKey(
        ActivityGroupSession, on_delete=models.CASCADE, related_name='memberships', verbose_name='ชุดจับกลุ่ม',
    )
    group = models.ForeignKey(
        ActivityGroup, on_delete=models.CASCADE, related_name='members', verbose_name='กลุ่ม',
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='activity_group_memberships',
        verbose_name='นักเรียน',
    )
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='+', verbose_name='จัดโดย',
    )
    assigned_at = models.DateTimeField('จัดเมื่อ', auto_now=True)

    class Meta:
        verbose_name = 'สมาชิกกลุ่มกิจกรรม'
        verbose_name_plural = 'สมาชิกกลุ่มกิจกรรม'
        ordering = ['group__number', 'user__camp1_code']
        constraints = [
            models.UniqueConstraint(fields=['session', 'user'], name='uniq_act_session_user'),
        ]

    def __str__(self):
        return f'{self.user.camp1_code} -> {self.group.name}'


# =============================================================================
# 2. เกม MasterLogic
# =============================================================================
MASTERLOGIC_COLORS = [
    {'key': 'red', 'label': 'แดง', 'hex': '#e53935', 'text': '#ffffff', 'border': '#b71c1c'},
    {'key': 'blue', 'label': 'น้ำเงิน', 'hex': '#1e88e5', 'text': '#ffffff', 'border': '#0d47a1'},
    {'key': 'yellow', 'label': 'เหลือง', 'hex': '#fdd835', 'text': '#212529', 'border': '#f9a825'},
    {'key': 'green', 'label': 'เขียว', 'hex': '#43a047', 'text': '#ffffff', 'border': '#1b5e20'},
    {'key': 'purple', 'label': 'ม่วง', 'hex': '#8e24aa', 'text': '#ffffff', 'border': '#4a148c'},
    {'key': 'pink', 'label': 'ชมพู', 'hex': '#f06292', 'text': '#ffffff', 'border': '#ad1457'},
    {'key': 'white', 'label': 'ขาว', 'hex': '#ffffff', 'text': '#212529', 'border': '#90a4ae'},
    {'key': 'orange', 'label': 'ส้ม', 'hex': '#fb8c00', 'text': '#ffffff', 'border': '#e65100'},
]
MASTERLOGIC_COLOR_MAP = {c['key']: c for c in MASTERLOGIC_COLORS}
MASTERLOGIC_ALL_KEYS = [c['key'] for c in MASTERLOGIC_COLORS]


class MasterLogicGame(models.Model):
    MODE_SOLO = 'solo'
    MODE_GROUP = 'group'
    MODE_CHOICES = [
        (MODE_SOLO, 'เล่นแบบเดี่ยว'),
        (MODE_GROUP, 'เล่นแบบกลุ่ม (ผลัดกันลงคนละ Turn)'),
    ]

    STATUS_WAITING = 'waiting'
    STATUS_PLAYING = 'playing'
    STATUS_FINISHED = 'finished'
    STATUS_CHOICES = [
        (STATUS_WAITING, 'รอเริ่มเกม'),
        (STATUS_PLAYING, 'กำลังเล่น'),
        (STATUS_FINISHED, 'จบเกมแล้ว'),
    ]

    academic_year = models.IntegerField('ปีการศึกษา', db_index=True)
    title = models.CharField('ชื่อรอบ MasterLogic', max_length=150)
    mode = models.CharField('โหมดการเล่น', max_length=12, choices=MODE_CHOICES, default=MODE_SOLO)
    group_session = models.ForeignKey(
        ActivityGroupSession, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='masterlogic_games', verbose_name='ชุดกลุ่มที่ใช้',
    )
    slots = models.PositiveSmallIntegerField('จำนวนช่อง', default=4)
    available_colors = models.JSONField('สีที่เปิดใช้', default=list)
    allow_duplicates = models.BooleanField('อนุญาตวางสีซ้ำได้', default=True)
    secret_code = models.JSONField('รหัสสีลับ', default=list)
    max_attempts = models.PositiveSmallIntegerField('จำนวนรอบสูงสุด', default=12)
    show_scoreboard_to_students = models.BooleanField('แสดงตารางคะแนน (Scoreboard) ให้นักเรียนเห็น', default=False)
    status = models.CharField('สถานะ', max_length=12, choices=STATUS_CHOICES, default=STATUS_WAITING, db_index=True)
    started_at = models.DateTimeField('เริ่มเกมเมื่อ', null=True, blank=True)
    finished_at = models.DateTimeField('จบเกมเมื่อ', null=True, blank=True)
    revision = models.PositiveIntegerField('Revision', default=1)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='created_masterlogic_games', verbose_name='สร้างโดย',
    )
    created_at = models.DateTimeField('สร้างเมื่อ', auto_now_add=True)
    updated_at = models.DateTimeField('แก้ไขเมื่อ', auto_now=True)

    class Meta:
        verbose_name = 'เกม MasterLogic'
        verbose_name_plural = 'เกม MasterLogic'
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f'{self.title} ({self.slots} ช่อง)'

    def bump_revision(self):
        now = timezone.now()
        MasterLogicGame.objects.filter(pk=self.pk).update(revision=F('revision') + 1, updated_at=now)
        self.refresh_from_db(fields=['revision', 'updated_at'])
        invalidate_activity_badge_cache(self.academic_year)


class MasterLogicBoard(models.Model):
    game = models.ForeignKey(
        MasterLogicGame, on_delete=models.CASCADE, related_name='boards', verbose_name='เกม',
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.CASCADE,
        related_name='masterlogic_boards', verbose_name='ผู้เล่น (เดี่ยว)',
    )
    group = models.ForeignKey(
        ActivityGroup, null=True, blank=True, on_delete=models.CASCADE,
        related_name='masterlogic_boards', verbose_name='กลุ่ม (โหมดกลุ่ม)',
    )
    turn_order = models.JSONField('ลำดับ Turn สมาชิก', default=list)
    current_turn_index = models.PositiveIntegerField('ลำดับ Turn ปัจจุบัน', default=0)
    attempts_count = models.PositiveSmallIntegerField('จำนวนรอบที่ทาย', default=0)
    is_solved = models.BooleanField('ทายถูกแล้ว', default=False)
    is_failed = models.BooleanField('หมดรอบทาย', default=False)
    finished_at = models.DateTimeField('จบกระดานเมื่อ', null=True, blank=True)
    elapsed_seconds = models.PositiveIntegerField('เวลาที่ใช้ (วินาที)', default=0)
    score = models.IntegerField('คะแนน', default=0)
    revision = models.PositiveIntegerField('Revision', default=1)

    class Meta:
        verbose_name = 'กระดาน MasterLogic'
        verbose_name_plural = 'กระดาน MasterLogic'
        ordering = ['-is_solved', '-score', 'attempts_count', 'elapsed_seconds', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['game', 'user'],
                condition=Q(user__isnull=False),
                name='uniq_ml_board_game_user',
            ),
            models.UniqueConstraint(
                fields=['game', 'group'],
                condition=Q(group__isnull=False),
                name='uniq_ml_board_game_group',
            ),
        ]

    def __str__(self):
        owner = self.group.name if self.group else (self.user.camp1_code if self.user else '-')
        return f'{self.game.title} - {owner}'


class MasterLogicGuess(models.Model):
    board = models.ForeignKey(
        MasterLogicBoard, on_delete=models.CASCADE, related_name='guesses', verbose_name='กระดาน',
    )
    turn_number = models.PositiveSmallIntegerField('รอบที่')
    guessed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='+', verbose_name='ผู้ทาย',
    )
    colors = models.JSONField('ชุดสีที่ทาย')
    exact_matches = models.PositiveSmallIntegerField('ถูกสีถูกตำแหน่ง (ดำ)', default=0)
    color_matches = models.PositiveSmallIntegerField('ถูกสีผิดตำแหน่ง (ขาว)', default=0)
    created_at = models.DateTimeField('ทายเมื่อ', auto_now_add=True)

    class Meta:
        verbose_name = 'การทาย MasterLogic'
        verbose_name_plural = 'การทาย MasterLogic'
        ordering = ['turn_number', 'id']


# =============================================================================
# 3. เกม Position X (ดัดแปลงจาก 6 nimmt!)
# =============================================================================
class PositionXGame(models.Model):
    MODE_SOLO = 'solo'
    MODE_GROUP = 'group'
    MODE_CHOICES = [
        (MODE_SOLO, 'เล่นแบบเดี่ยว (พร้อมกันทั้งหมด)'),
        (MODE_GROUP, 'เล่นแบบกลุ่ม (แต่ละกลุ่มเล่นกันเอง)'),
    ]

    STATUS_WAITING = 'waiting'
    STATUS_PLAYING = 'playing'
    STATUS_FINISHED = 'finished'
    STATUS_CHOICES = [
        (STATUS_WAITING, 'รอเริ่มเกม'),
        (STATUS_PLAYING, 'กำลังเล่น'),
        (STATUS_FINISHED, 'จบเกมแล้ว'),
    ]

    academic_year = models.IntegerField('ปีการศึกษา', db_index=True)
    title = models.CharField('ชื่อรอบ Position X', max_length=150)
    mode = models.CharField('โหมดการเล่น', max_length=12, choices=MODE_CHOICES, default=MODE_GROUP)
    group_session = models.ForeignKey(
        ActivityGroupSession, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='positionx_games', verbose_name='ชุดกลุ่มที่ใช้',
    )
    total_cards = models.PositiveIntegerField('จำนวนการ์ดทั้งหมด', default=104)
    position_x = models.PositiveSmallIntegerField('ตำแหน่งที่ X (ใบที่เก็บแถว)', default=6)
    num_rows = models.PositiveSmallIntegerField('จำนวนแถวบนกระดาน', default=4)
    hand_size = models.PositiveSmallIntegerField('จำนวนการ์ดต่อคน (จำนวนรอบ)', default=10)
    auto_pick_min_row = models.BooleanField(
        'เลือกแถวการ์ดน้อยสุดอัตโนมัติเมื่อการ์ดต่ำกว่าทุกแถว', default=False,
    )
    show_scoreboard_to_students = models.BooleanField('แสดงตารางคะแนน (Scoreboard) ให้นักเรียนเห็น', default=False)
    status = models.CharField('สถานะ', max_length=12, choices=STATUS_CHOICES, default=STATUS_WAITING, db_index=True)
    started_at = models.DateTimeField('เริ่มเกมเมื่อ', null=True, blank=True)
    finished_at = models.DateTimeField('จบเกมเมื่อ', null=True, blank=True)
    revision = models.PositiveIntegerField('Revision', default=1)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='created_positionx_games', verbose_name='สร้างโดย',
    )
    created_at = models.DateTimeField('สร้างเมื่อ', auto_now_add=True)
    updated_at = models.DateTimeField('แก้ไขเมื่อ', auto_now=True)

    class Meta:
        verbose_name = 'เกม Position X'
        verbose_name_plural = 'เกม Position X'
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f'{self.title} (X={self.position_x}, การ์ด={self.total_cards})'

    def bump_revision(self):
        now = timezone.now()
        PositionXGame.objects.filter(pk=self.pk).update(revision=F('revision') + 1, updated_at=now)
        self.refresh_from_db(fields=['revision', 'updated_at'])
        invalidate_activity_badge_cache(self.academic_year)


class PositionXTable(models.Model):
    PHASE_SELECTING = 'selecting'
    PHASE_CHOOSING_ROW = 'choosing_row'
    PHASE_FINISHED = 'finished'
    PHASE_CHOICES = [
        (PHASE_SELECTING, 'กำลังเลือกการ์ด'),
        (PHASE_CHOOSING_ROW, 'รอผู้เล่นเลือกแถว'),
        (PHASE_FINISHED, 'จบรอบเกมแล้ว'),
    ]

    game = models.ForeignKey(
        PositionXGame, on_delete=models.CASCADE, related_name='tables', verbose_name='เกม',
    )
    group = models.ForeignKey(
        ActivityGroup, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='positionx_tables', verbose_name='กลุ่ม',
    )
    current_round = models.PositiveSmallIntegerField('รอบที่', default=1)
    phase = models.CharField('สถานะโต๊ะ', max_length=16, choices=PHASE_CHOICES, default=PHASE_SELECTING)
    rows_state = models.JSONField('แถวการ์ดบนโต๊ะ', default=list)
    pending_resolution = models.JSONField('การ์ดที่รอวางต่อ', default=list)
    choosing_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='+', verbose_name='ผู้ที่ต้องเลือกแถว',
    )
    choosing_card = models.PositiveIntegerField('การ์ดที่รอเลือกแถว', null=True, blank=True)
    last_round_log = models.JSONField('บันทึกผลรอบล่าสุด', default=list)
    history_logs = models.JSONField('ประวัติทุกรอบ', default=list)
    revision = models.PositiveIntegerField('Revision', default=1)

    class Meta:
        verbose_name = 'โต๊ะเกม Position X'
        verbose_name_plural = 'โต๊ะเกม Position X'
        ordering = ['group__number', 'id']

    def __str__(self):
        label = self.group.name if self.group else 'ทั้งห้อง'
        return f'{self.game.title} - {label}'


class PositionXPlayer(models.Model):
    table = models.ForeignKey(
        PositionXTable, on_delete=models.CASCADE, related_name='players', verbose_name='โต๊ะ',
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='positionx_players',
        verbose_name='ผู้เล่น',
    )
    hand = models.JSONField('การ์ดในมือ', default=list)
    selected_card = models.PositiveIntegerField('การ์ดที่เลือกในรอบนี้', null=True, blank=True)
    penalty_cards = models.JSONField('การ์ดที่เก็บได้', default=list)
    penalty_score = models.PositiveIntegerField('คะแนน (1 ต่อใบ)', default=0)
    bust_count = models.PositiveSmallIntegerField('จำนวนครั้งที่โดนเก็บแถว', default=0)

    class Meta:
        verbose_name = 'ผู้เล่น Position X'
        verbose_name_plural = 'ผู้เล่น Position X'
        ordering = ['penalty_score', 'user__camp1_code']
        constraints = [
            models.UniqueConstraint(fields=['table', 'user'], name='uniq_px_table_user'),
        ]

    def __str__(self):
        return f'{self.user.camp1_code} ({self.penalty_score} คะแนน)'


# =============================================================================
# 4. เกม Trophy Line (เล่น 3 รอบ สะสมผลต่อเนื่อง เฉลยและคิดคะแนนผู้ชนะในรอบที่ 3)
# =============================================================================
class TrophyLineGame(models.Model):
    MODE_SOLO = 'solo'
    MODE_GROUP = 'group'
    MODE_CHOICES = [
        (MODE_SOLO, 'เล่นแบบเดี่ยว (ทั้งห้อง)'),
        (MODE_GROUP, 'เล่นแบบกลุ่ม (แต่ละกลุ่มเล่นกันเอง)'),
    ]

    STATUS_WAITING = 'waiting'
    STATUS_ROUND_OPEN = 'round_open'
    STATUS_ROUND_CLOSED = 'round_closed'
    STATUS_REVEALED = 'revealed'
    STATUS_CHOICES = [
        (STATUS_WAITING, 'รอเริ่มรอบที่ 1'),
        (STATUS_ROUND_OPEN, 'กำลังเปิดรับตัวเลข'),
        (STATUS_ROUND_CLOSED, 'ปิดรอบแล้ว (รอเริ่มรอบถัดไป / เฉลย)'),
        (STATUS_REVEALED, 'เฉลยและประกาศผู้ชนะแล้ว'),
    ]

    academic_year = models.IntegerField('ปีการศึกษา', db_index=True)
    title = models.CharField('ชื่อรอบ Trophy Line', max_length=150)
    mode = models.CharField('โหมดการเล่น', max_length=12, choices=MODE_CHOICES, default=MODE_SOLO)
    group_session = models.ForeignKey(
        ActivityGroupSession, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='trophyline_games', verbose_name='ชุดกลุ่มที่ใช้',
    )
    min_number = models.IntegerField('ตัวเลขต่ำสุด', default=1)
    max_number = models.IntegerField('ตัวเลขสูงสุด', default=80)
    total_rounds = models.PositiveSmallIntegerField('จำนวนรอบทั้งหมด', default=3)
    current_round = models.PositiveSmallIntegerField('รอบปัจจุบัน', default=1)
    status = models.CharField('สถานะ', max_length=16, choices=STATUS_CHOICES, default=STATUS_WAITING, db_index=True)
    countdown_ends_at = models.DateTimeField('เวลาหมดเขตนับถอยหลัง', null=True, blank=True)
    revealed_rounds = models.JSONField('รอบที่เฉลยแล้ว', default=list, blank=True)
    show_scoreboard_to_students = models.BooleanField('แสดงตารางคะแนน (Scoreboard) ให้นักเรียนเห็น', default=False)
    revision = models.PositiveIntegerField('Revision', default=1)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='created_trophyline_games', verbose_name='สร้างโดย',
    )
    created_at = models.DateTimeField('สร้างเมื่อ', auto_now_add=True)
    updated_at = models.DateTimeField('แก้ไขเมื่อ', auto_now=True)

    class Meta:
        verbose_name = 'เกม Trophy Line'
        verbose_name_plural = 'เกม Trophy Line'
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f'{self.title} ({self.min_number}-{self.max_number})'

    def bump_revision(self):
        now = timezone.now()
        TrophyLineGame.objects.filter(pk=self.pk).update(revision=F('revision') + 1, updated_at=now)
        self.refresh_from_db(fields=['revision', 'updated_at'])
        invalidate_activity_badge_cache(self.academic_year)


class TrophyLineTable(models.Model):
    game = models.ForeignKey(
        TrophyLineGame, on_delete=models.CASCADE, related_name='tables', verbose_name='เกม',
    )
    group = models.ForeignKey(
        ActivityGroup, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='trophyline_tables', verbose_name='กลุ่ม',
    )
    participant_ids = models.JSONField('รายชื่อผู้เล่นที่เข้าสู่ระบบตั้งแต่ต้นเกม', default=list, blank=True)
    rounds_summary = models.JSONField('ผลสะสมทุกรอบ', default=list)

    class Meta:
        verbose_name = 'โต๊ะเกม Trophy Line'
        verbose_name_plural = 'โต๊ะเกม Trophy Line'
        ordering = ['group__number', 'id']

    def __str__(self):
        label = self.group.name if self.group else 'ทั้งห้อง'
        return f'{self.game.title} - {label}'


class TrophyLineSubmission(models.Model):
    table = models.ForeignKey(
        TrophyLineTable, on_delete=models.CASCADE, related_name='submissions', verbose_name='โต๊ะ',
    )
    round_number = models.PositiveSmallIntegerField('รอบที่')
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='trophyline_submissions',
        verbose_name='ผู้เล่น',
    )
    number = models.IntegerField('ตัวเลขที่ 1 (ฝั่งซ้าย)')
    number2 = models.IntegerField('ตัวเลขที่ 2 (ฝั่งขวา)', null=True, blank=True)
    submitted_at = models.DateTimeField('ส่งเมื่อ', auto_now=True)

    class Meta:
        verbose_name = 'คำตอบ Trophy Line'
        verbose_name_plural = 'คำตอบ Trophy Line'
        ordering = ['round_number', 'number', 'user__camp1_code']
        constraints = [
            models.UniqueConstraint(fields=['table', 'round_number', 'user'], name='uniq_tl_table_round_user'),
        ]

    def __str__(self):
        if self.number2 is not None:
            return f'{self.user.camp1_code} R{self.round_number}: {self.number}, {self.number2}'
        return f'{self.user.camp1_code} R{self.round_number}: {self.number}'


# =============================================================================
# 5. เกม Fruit Basket (ตะกร้าผลไม้)
# =============================================================================
class FruitBasketGame(models.Model):
    MODE_SOLO = 'solo'
    MODE_GROUP_TABLE = 'group_table'
    MODE_GROUP_TEAM = 'group_team'
    MODE_CHOICES = [
        (MODE_SOLO, 'เล่นแบบเดี่ยว (ทั้งห้อง)'),
        (MODE_GROUP_TABLE, 'เล่นแบบกลุ่ม (แข่งกันเองในแต่ละกลุ่ม)'),
        (MODE_GROUP_TEAM, 'เล่นแบบกลุ่ม (ทีมแข่งทีมทั้งห้อง · 20 ใบ ลงรอบละ 2 ใบ)'),
    ]

    STATUS_WAITING = 'waiting'
    STATUS_ROUND_OPEN = 'round_open'
    STATUS_ROUND_CLOSED = 'round_closed'
    STATUS_FINISHED = 'finished'
    STATUS_CHOICES = [
        (STATUS_WAITING, 'รอเริ่มรอบที่ 1'),
        (STATUS_ROUND_OPEN, 'กำลังเปิดรับการ์ดผลไม้'),
        (STATUS_ROUND_CLOSED, 'ปิดรอบแล้ว (แสดงผลรอเริ่มรอบถัดไป)'),
        (STATUS_FINISHED, 'จบเกมแล้ว (การ์ดหมดมือทุกคน)'),
    ]

    academic_year = models.IntegerField('ปีการศึกษา', db_index=True)
    title = models.CharField('ชื่อรอบ Fruit Basket', max_length=150)
    mode = models.CharField('โหมดการเล่น', max_length=16, choices=MODE_CHOICES, default=MODE_SOLO)
    group_session = models.ForeignKey(
        ActivityGroupSession, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='fruitbasket_games', verbose_name='ชุดกลุ่มที่ใช้',
    )
    countdown_seconds = models.PositiveSmallIntegerField('เวลานับถอยหลัง (วินาที)', default=30)
    countdown_ends_at = models.DateTimeField('เวลาหมดเขตนับถอยหลัง', null=True, blank=True)
    current_round = models.PositiveSmallIntegerField('รอบปัจจุบัน', default=1)
    status = models.CharField('สถานะ', max_length=16, choices=STATUS_CHOICES, default=STATUS_WAITING, db_index=True)
    show_scoreboard_to_students = models.BooleanField('แสดงตารางคะแนน (TOP 20) ให้นักเรียนเห็น', default=True)
    revision = models.PositiveIntegerField('Revision', default=1)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='created_fruitbasket_games', verbose_name='สร้างโดย',
    )
    created_at = models.DateTimeField('สร้างเมื่อ', auto_now_add=True)
    updated_at = models.DateTimeField('แก้ไขเมื่อ', auto_now=True)

    class Meta:
        verbose_name = 'เกม Fruit Basket'
        verbose_name_plural = 'เกม Fruit Basket'
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f'{self.title} ({self.get_mode_display()})'

    def bump_revision(self):
        now = timezone.now()
        FruitBasketGame.objects.filter(pk=self.pk).update(revision=F('revision') + 1, updated_at=now)
        self.refresh_from_db(fields=['revision', 'updated_at'])
        invalidate_activity_badge_cache(self.academic_year)


class FruitBasketTable(models.Model):
    game = models.ForeignKey(
        FruitBasketGame, on_delete=models.CASCADE, related_name='tables', verbose_name='เกม',
    )
    group = models.ForeignKey(
        ActivityGroup, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='fruitbasket_tables', verbose_name='กลุ่ม (กรณีแยกโต๊ะ)',
    )
    basket_queue = models.JSONField('ลำดับตะกร้าผลไม้ 10 ชนิด (วนรอบ)', default=list)
    rounds_history = models.JSONField('ประวัติผลการเล่นทุกรอบ', default=list)
    is_finished = models.BooleanField('จบเกมในโต๊ะนี้แล้ว', default=False)

    class Meta:
        verbose_name = 'กระดานเกม Fruit Basket'
        verbose_name_plural = 'กระดานเกม Fruit Basket'
        ordering = ['group__number', 'id']

    def __str__(self):
        label = self.group.name if self.group else 'ทั้งห้อง'
        return f'{self.game.title} - {label}'


class FruitBasketParticipant(models.Model):
    table = models.ForeignKey(
        FruitBasketTable, on_delete=models.CASCADE, related_name='participants', verbose_name='กระดาน',
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.CASCADE,
        related_name='fruitbasket_participations', verbose_name='ผู้เล่น (โหมดเดี่ยว/โต๊ะกลุ่ม)',
    )
    group = models.ForeignKey(
        ActivityGroup, null=True, blank=True, on_delete=models.CASCADE,
        related_name='fruitbasket_team_participations', verbose_name='ทีม (โหมดทีมแข่งทีม)',
    )
    allowed_member_ids = models.JSONField('รายชื่อสมาชิกทีมที่เข้าสู่ระบบตั้งแต่ต้นเกม', default=list, blank=True)
    hand = models.JSONField('การ์ดคงเหลือในมือ', default=dict)
    total_score = models.IntegerField('คะแนนรวม', default=0)
    cards_played_count = models.PositiveSmallIntegerField('จำนวนการ์ดที่ใช้ไปแล้ว', default=0)
    rounds_discarded_count = models.PositiveSmallIntegerField('จำนวนครั้งที่ต้องทิ้งการ์ดนอก 4 ตะกร้า', default=0)

    class Meta:
        verbose_name = 'ผู้เล่น/ทีม Fruit Basket'
        verbose_name_plural = 'ผู้เล่น/ทีม Fruit Basket'
        ordering = ['-total_score', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['table', 'user'],
                condition=Q(user__isnull=False),
                name='uniq_fb_table_user',
            ),
            models.UniqueConstraint(
                fields=['table', 'group'],
                condition=Q(group__isnull=False),
                name='uniq_fb_table_group',
            ),
        ]

    def __str__(self):
        if self.group:
            return f'{self.group.name} ({self.total_score} pts)'
        if self.user:
            return f'{self.user.camp1_code} ({self.total_score} pts)'
        return f'Participant#{self.pk}'


class FruitBasketPlay(models.Model):
    table = models.ForeignKey(
        FruitBasketTable, on_delete=models.CASCADE, related_name='plays', verbose_name='กระดาน',
    )
    round_number = models.PositiveSmallIntegerField('รอบที่')
    participant = models.ForeignKey(
        FruitBasketParticipant, on_delete=models.CASCADE, related_name='plays', verbose_name='ผู้เล่น/ทีม',
    )
    cards = models.JSONField('การ์ดที่ลงในรอบนี้', default=list)
    is_discard = models.BooleanField('มีใบทิ้งนอก 4 ตะกร้า', default=False)
    is_timeout_discard = models.BooleanField('สุ่มทิ้งอัตโนมัติ (หมดเวลา)', default=False)
    returned_to_hand = models.BooleanField('คืนการ์ดกลับมือ (กรณีเสมอ)', default=False)
    points_earned = models.IntegerField('คะแนนที่ได้ในรอบนี้', default=0)
    submitted_at = models.DateTimeField('ส่งเมื่อ', auto_now=True)

    class Meta:
        verbose_name = 'การลงการ์ด Fruit Basket'
        verbose_name_plural = 'การลงการ์ด Fruit Basket'
        ordering = ['round_number', 'id']
        constraints = [
            models.UniqueConstraint(fields=['table', 'round_number', 'participant'], name='uniq_fb_round_participant'),
        ]


class FruitBasketTeamVote(models.Model):
    table = models.ForeignKey(
        FruitBasketTable, on_delete=models.CASCADE, related_name='team_votes', verbose_name='กระดาน',
    )
    round_number = models.PositiveSmallIntegerField('รอบที่')
    participant = models.ForeignKey(
        FruitBasketParticipant, on_delete=models.CASCADE, related_name='team_votes', verbose_name='ทีม',
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='fruitbasket_votes', verbose_name='สมาชิก',
    )
    cards = models.JSONField('การ์ดที่โหวตเลือก', default=list)
    updated_at = models.DateTimeField('โหวตล่าสุด', auto_now=True)

    class Meta:
        verbose_name = 'โหวตของทีม Fruit Basket'
        verbose_name_plural = 'โหวตของทีม Fruit Basket'
        ordering = ['round_number', 'user__camp1_code']
        constraints = [
            models.UniqueConstraint(fields=['table', 'round_number', 'user'], name='uniq_fb_vote_round_user'),
        ]


class FruitBasketTeamMessage(models.Model):
    table = models.ForeignKey(
        FruitBasketTable, on_delete=models.CASCADE, related_name='team_messages', verbose_name='กระดาน',
    )
    participant = models.ForeignKey(
        FruitBasketParticipant, null=True, blank=True, on_delete=models.CASCADE,
        related_name='team_messages', verbose_name='ทีม (เว้นว่าง = แชททั้งกระดาน)',
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='fruitbasket_messages', verbose_name='ผู้ส่ง',
    )
    message = models.CharField('ข้อความ/สัญญาณ', max_length=120)
    is_signal = models.BooleanField('เป็นสัญญาณด่วน', default=False)
    created_at = models.DateTimeField('ส่งเมื่อ', auto_now_add=True)

    class Meta:
        verbose_name = 'แชทวางแผนทีม Fruit Basket'
        verbose_name_plural = 'แชทวางแผนทีม Fruit Basket'
        ordering = ['created_at', 'id']
        indexes = [
            models.Index(fields=['table', 'participant', 'id'], name='idx_fbmsg_tbl_part_id'),
        ]


# =============================================================================
# 6. ตั้งค่ากิจกรรม / เกมกำหนดเอง (Activity Game Studio & Custom SDK)
# =============================================================================
class ActivityGameApp(models.Model):
    ENGINE_BUILTIN = 'builtin'
    ENGINE_CUSTOM = 'custom'
    ENGINE_CHOICES = [
        (ENGINE_BUILTIN, 'ระบบหลัก (Built-in)'),
        (ENGINE_CUSTOM, 'โค้ดกำหนดเอง (Custom HTML/JS SDK)'),
    ]

    slug = models.SlugField('Slug (URL)', max_length=60, unique=True)
    title = models.CharField('ชื่อเกม / กิจกรรม', max_length=120)
    icon = models.CharField('ไอคอน Bootstrap', max_length=60, default='bi-joystick')
    color_class = models.CharField('สีไอคอน', max_length=40, default='text-primary')
    description = models.CharField('คำอธิบายสั้น', max_length=300, blank=True, default='')
    rules_html = models.TextField('กติกาและวิธีเล่น (HTML)', blank=True, default='')
    builtin_key = models.CharField('รหัสโมดูลเดิม (ถ้ามี)', max_length=30, blank=True, default='')
    engine_mode = models.CharField('รูปแบบการทำงาน', max_length=12, choices=ENGINE_CHOICES, default=ENGINE_CUSTOM)
    supports_groups = models.BooleanField('รองรับการเล่นแบบกลุ่ม', default=True)
    lock_latecomers = models.BooleanField('ล็อกเฉพาะผู้ที่ Login ตั้งแต่ต้นเกม (ผู้มาทีหลังต้องรอ)', default=True)
    enable_chat = models.BooleanField('เปิดใช้ห้องแชทปั่น/พูดคุยในโหมด Custom', default=True)
    staff_code = models.TextField('โค้ดหน้าครู (HTML/CSS/JS)', blank=True, default='')
    student_code = models.TextField('โค้ดหน้านักเรียน (HTML/CSS/JS)', blank=True, default='')
    sdk_version = models.PositiveSmallIntegerField('เวอร์ชัน SDK', default=2)
    sort_order = models.PositiveSmallIntegerField('ลำดับการแสดงผล', default=100)
    is_enabled = models.BooleanField('เปิดใช้งานในเมนู', default=True, db_index=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='created_activity_apps', verbose_name='สร้างโดย',
    )
    created_at = models.DateTimeField('สร้างเมื่อ', auto_now_add=True)
    updated_at = models.DateTimeField('แก้ไขเมื่อ', auto_now=True)

    class Meta:
        verbose_name = 'ตั้งค่าเกมกิจกรรม'
        verbose_name_plural = 'ตั้งค่าเกมกิจกรรม'
        ordering = ['sort_order', 'id']

    def __str__(self):
        return f'{self.title} ({self.slug})'


class CustomGameSession(models.Model):
    STATUS_WAITING = 'waiting'
    STATUS_PLAYING = 'playing'
    STATUS_FINISHED = 'finished'
    STATUS_CHOICES = [
        (STATUS_WAITING, 'รอเริ่มเกม'),
        (STATUS_PLAYING, 'กำลังเล่น'),
        (STATUS_FINISHED, 'จบเกมแล้ว'),
    ]

    MODE_SOLO = 'solo'
    MODE_GROUP = 'group'
    MODE_CHOICES = [
        (MODE_SOLO, 'เล่นแบบเดี่ยว (ทั้งห้อง)'),
        (MODE_GROUP, 'เล่นแบบกลุ่ม'),
    ]

    app = models.ForeignKey(
        ActivityGameApp, on_delete=models.CASCADE, related_name='sessions', verbose_name='เกม',
    )
    academic_year = models.IntegerField('ปีการศึกษา', db_index=True)
    title = models.CharField('ชื่อรอบเกม', max_length=150)
    mode = models.CharField('โหมด', max_length=12, choices=MODE_CHOICES, default=MODE_SOLO)
    group_session = models.ForeignKey(
        ActivityGroupSession, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='custom_game_sessions', verbose_name='ชุดกลุ่ม',
    )
    status = models.CharField('สถานะ', max_length=16, choices=STATUS_CHOICES, default=STATUS_WAITING, db_index=True)
    current_round = models.PositiveSmallIntegerField('รอบปัจจุบัน', default=1)
    enrolled_players = models.JSONField('รายชื่อผู้เล่นที่ลงทะเบียนต้นเกม', default=list, blank=True)
    public_state = models.JSONField('State สาธารณะ (JSON)', default=dict, blank=True)
    staff_private_state = models.JSONField('State ลับเฉพาะครู (JSON)', default=dict, blank=True)
    player_private_states = models.JSONField('State ลับรายบุคคล (JSON)', default=dict, blank=True)
    countdown_ends_at = models.DateTimeField('เวลาหมดเขตนับถอยหลัง', null=True, blank=True)
    round_locked = models.BooleanField('ล็อกการส่งคำตอบรอบนี้', default=False)
    revision = models.PositiveIntegerField('Revision', default=1)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='created_custom_sessions', verbose_name='สร้างโดย',
    )
    created_at = models.DateTimeField('สร้างเมื่อ', auto_now_add=True)
    updated_at = models.DateTimeField('แก้ไขเมื่อ', auto_now=True)

    class Meta:
        verbose_name = 'รอบเกมกำหนดเอง'
        verbose_name_plural = 'รอบเกมกำหนดเอง'
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f'{self.app.title} - {self.title}'

    def bump_revision(self):
        now = timezone.now()
        CustomGameSession.objects.filter(pk=self.pk).update(revision=F('revision') + 1, updated_at=now)
        self.refresh_from_db(fields=['revision', 'updated_at'])
        invalidate_activity_badge_cache(self.academic_year)


class CustomGameSubmission(models.Model):
    session = models.ForeignKey(
        CustomGameSession, on_delete=models.CASCADE, related_name='submissions', verbose_name='รอบเกม',
    )
    round_number = models.PositiveSmallIntegerField('รอบที่', default=1)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='custom_game_submissions', verbose_name='ผู้เล่น',
    )
    payload = models.JSONField('ข้อมูลคำตอบ', default=dict)
    submitted_at = models.DateTimeField('ส่งเมื่อ', auto_now=True)

    class Meta:
        verbose_name = 'คำตอบเกมกำหนดเอง'
        verbose_name_plural = 'คำตอบเกมกำหนดเอง'
        ordering = ['round_number', 'submitted_at', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['session', 'round_number', 'user'],
                name='uniq_cg_sub_session_round_user',
            ),
        ]


class CustomGameMessage(models.Model):
    session = models.ForeignKey(
        CustomGameSession, on_delete=models.CASCADE, related_name='messages', verbose_name='รอบเกม',
    )
    group_id_scope = models.IntegerField('ขอบเขตกลุ่ม (ว่าง = ทั้งห้อง)', null=True, blank=True, db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='custom_game_messages', verbose_name='ผู้ส่ง',
    )
    message = models.CharField('ข้อความ', max_length=120)
    created_at = models.DateTimeField('ส่งเมื่อ', auto_now_add=True)

    class Meta:
        verbose_name = 'แชทเกมกำหนดเอง'
        verbose_name_plural = 'แชทเกมกำหนดเอง'
        ordering = ['created_at', 'id']
        indexes = [models.Index(fields=['session', 'id'], name='idx_cgmsg_session_id')]


class CustomGameAction(models.Model):
    session = models.ForeignKey(
        CustomGameSession, on_delete=models.CASCADE, related_name='actions', verbose_name='รอบเกม',
    )
    round_number = models.PositiveSmallIntegerField('รอบที่', default=1)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='custom_game_actions', verbose_name='ผู้เล่น',
    )
    action_type = models.CharField('ประเภทการกระทำ', max_length=40, default='action')
    payload = models.JSONField('ข้อมูลการกระทำ', default=dict)
    created_at = models.DateTimeField('ส่งเมื่อ', auto_now_add=True)

    class Meta:
        verbose_name = 'การกระทำเกมกำหนดเอง'
        verbose_name_plural = 'การกระทำเกมกำหนดเอง'
        ordering = ['id']
        indexes = [models.Index(fields=['session', 'round_number', 'id'], name='idx_cgact_sess_rnd_id')]


class CustomGameScore(models.Model):
    session = models.ForeignKey(
        CustomGameSession, on_delete=models.CASCADE, related_name='scores', verbose_name='รอบเกม',
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='custom_game_scores', verbose_name='ผู้เล่น',
    )
    score = models.FloatField('คะแนนสะสม', default=0.0)
    meta = models.JSONField('ข้อมูลเสริม (JSON)', default=dict, blank=True)
    updated_at = models.DateTimeField('อัปเดตเมื่อ', auto_now=True)

    class Meta:
        verbose_name = 'คะแนนสะสมเกมกำหนดเอง'
        verbose_name_plural = 'คะแนนสะสมเกมกำหนดเอง'
        ordering = ['-score', 'user_id']
        constraints = [
            models.UniqueConstraint(
                fields=['session', 'user'],
                name='uniq_cg_score_session_user',
            ),
        ]
