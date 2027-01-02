from collections import Counter
from datetime import timedelta
import json

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from composn.models import SystemSetting, UseRecord, User

from .helpers import infer_gender, is_current_student, next_series_title
from .models import (
    ActivityGameApp,
    ActivityGroupMember,
    ActivityGroupSession,
    CustomGameSession,
    FruitBasketGame,
    MASTERLOGIC_ALL_KEYS,
    MasterLogicGame,
    PositionXGame,
    PositionXTable,
    TrophyLineGame,
)
from .services_groups import (
    ActivityError,
    compute_group_capacities,
    create_group_session,
    randomize_session_groups,
    student_move_self,
)
from .services_masterlogic import (
    compute_fair_score,
    create_masterlogic_game,
    evaluate_guess,
    skip_masterlogic_turn,
    start_masterlogic_game,
    submit_masterlogic_guess,
)
from .services_positionx import (
    choose_positionx_row,
    create_positionx_game,
    force_resolve_positionx_round,
    recommended_positionx_defaults,
    start_positionx_game,
    submit_positionx_card,
)
from .services_trophyline import (
    analyze_trophyline_range,
    close_trophyline_round,
    compute_trophy_positions,
    create_trophyline_game,
    reset_trophyline_round,
    reveal_and_score_trophyline,
    reveal_trophyline_round,
    start_trophyline_round,
    submit_trophyline_number,
)
from .services_fruitbasket import (
    FRUIT_KEYS,
    close_fruitbasket_round,
    create_fruitbasket_game,
    send_fruitbasket_team_message,
    start_fruitbasket_countdown,
    start_fruitbasket_round,
    submit_fruitbasket_play,
)


def make_admin():
    u = User.objects.filter(camp1_code='admin').first()
    if u is None:
        u = User.objects.create_superuser('admin', '1234', is_first_login=False)
    else:
        u.is_first_login = False
        u.set_password('1234')
        u.save()
    return u


def make_student(code, first_name='นายทดสอบ', last_name='นักเรียน', school='โรงเรียนเอ', level='ม.4', year=2569):
    u = User.objects.create_user(
        camp1_code=code,
        password=code,
        role=User.ROLE_MEMBER,
        first_name=first_name,
        last_name=last_name,
        school_name=school,
        current_level=level,
        academic_year=year,
        is_first_login=False,
        is_active=True,
    )
    return u


def _mark_logged_in(users):
    now = timezone.now()
    for u in users:
        u.last_login = now
        u.save(update_fields=['last_login'])


class ActivitiesAccessAndContextTest(TestCase):
    def setUp(self):
        self.setting = SystemSetting.get()
        self.setting.current_academic_year = 2569
        self.setting.save()

        self.admin = make_admin()
        self.staff_ok = User.objects.create_user(
            'staff_act', 'Pass1234!', role=User.ROLE_STAFF, is_first_login=False,
            staff_can_activities=True,
        )
        self.staff_no = User.objects.create_user(
            'staff_no', 'Pass1234!', role=User.ROLE_STAFF, is_first_login=False,
            staff_can_activities=False,
        )
        self.cur_stu = make_student('69DS01', year=2569)
        self.old_stu = make_student('68DS01', year=2568)
        self.rights_stu = make_student('68DS02', year=2568)
        UseRecord.objects.create(
            user=self.rights_stu, academic_year=2569, camp_level=2,
            rights_code='68DS02', is_used=True,
        )

    def test_current_student_only_access(self):
        self.assertTrue(is_current_student(self.cur_stu, 2569))
        self.assertFalse(is_current_student(self.old_stu, 2569))
        self.assertFalse(is_current_student(self.rights_stu, 2569))

        c = Client()
        # นักเรียนปัจจุบันเข้าหน้ากิจกรรมได้ และเห็นเมนูกิจกรรมใน Sidebar
        c.force_login(self.cur_stu)
        resp = c.get(reverse('activities:student_groups'))
        self.assertEqual(resp.status_code, 200)
        self.assertIn(reverse('activities:student_masterlogic'), resp.content.decode('utf-8'))

        # นักเรียนรุ่นเก่า และนักเรียนใช้สิทธิ์ ต้องได้ 403 และไม่เห็นเมนูกิจกรรมในโปรไฟล์
        for u in (self.old_stu, self.rights_stu):
            c.force_login(u)
            self.assertEqual(c.get(reverse('activities:student_groups')).status_code, 403)
            self.assertEqual(c.get(reverse('activities:student_masterlogic')).status_code, 403)
            self.assertEqual(c.get(reverse('activities:student_positionx')).status_code, 403)
            prof = c.get(reverse('composn:profile')).content.decode('utf-8')
            self.assertNotIn('/activities/groups/', prof)

        # Admin และ Staff ที่มีสิทธิ์เข้าได้ ส่วน Staff ไม่มีสิทธิ์ได้ 403
        c.force_login(self.admin)
        self.assertEqual(c.get(reverse('activities:staff_groups')).status_code, 200)
        c.force_login(self.staff_ok)
        self.assertEqual(c.get(reverse('activities:staff_groups')).status_code, 200)
        c.force_login(self.staff_no)
        self.assertEqual(c.get(reverse('activities:staff_groups')).status_code, 403)


class GroupingActivityTest(TestCase):
    def setUp(self):
        self.setting = SystemSetting.get()
        self.setting.current_academic_year = 2569
        self.setting.save()
        self.admin = make_admin()

        schools = ['โรงเรียนก', 'โรงเรียนข', 'โรงเรียนค', 'โรงเรียนง', 'โรงเรียนจ']
        levels = ['ม.1', 'ม.2', 'ม.3', 'ม.4', 'ม.5']
        self.students = []
        for i in range(1, 51):
            is_female = (i % 5 == 0)  # 10 หญิง, 40 ชาย
            prefix = 'เด็กหญิง' if (is_female and i % 2 == 0) else ('นางสาว' if is_female else ('เด็กชาย' if i % 3 == 0 else 'นาย'))
            stu = make_student(
                f'69DS{i:02d}',
                first_name=f'{prefix}คน{i}',
                last_name='ทดสอบ',
                school=schools[(i - 1) % len(schools)],
                level=levels[(i - 1) % len(levels)],
                year=2569,
            )
            self.students.append(stu)

    def test_infer_gender_all_prefixes(self):
        cases = [
            ('เด็กชายสมชาย', 'M'),
            ('ด.ช.สมปอง', 'M'),
            ('นายธนากร', 'M'),
            ('เด็กหญิงสมหญิง', 'F'),
            ('ด.ญ.ปิ่น', 'F'),
            ('นางสาวเชาวพัชร์', 'F'),
            ('น.ส.อรุณี', 'F'),
            ('นางสมศรี', 'F'),
            ('คุณทดสอบ', 'U'),
        ]
        for fn, expected in cases:
            u = User(camp1_code='69DS99', first_name=fn)
            self.assertEqual(infer_gender(u), expected, msg=f'prefix={fn}')

    def test_equal_group_capacities_50_students(self):
        self.assertEqual(compute_group_capacities(50, 5), [10, 10, 10, 10, 10])
        self.assertEqual(compute_group_capacities(50, 6), [9, 9, 8, 8, 8, 8])
        self.assertEqual(compute_group_capacities(50, 7), [8, 7, 7, 7, 7, 7, 7])

    def test_conditional_random_distributes_across_groups(self):
        session = create_group_session(
            'จับกลุ่มกระจายครบทุกเงื่อนไข',
            ActivityGroupSession.MODE_TEACHER,
            5,
            distribute_school=True,
            distribute_level=True,
            distribute_gender=True,
            created_by=self.admin,
            year=2569,
        )
        self.assertEqual(ActivityGroupMember.objects.filter(session=session).count(), 50)
        for grp in session.groups.all():
            members = [m.user for m in grp.members.select_related('user')]
            self.assertEqual(len(members), 10)
            # 10 หญิงใน 5 กลุ่ม -> ต้องได้กลุ่มละ 2 คนพอดี!
            genders = Counter(infer_gender(u) for u in members)
            self.assertEqual(genders['F'], 2)
            self.assertEqual(genders['M'], 8)
            # 5 โรงเรียน / 5 ระดับชั้น -> ต้องมีครบทุกกลุ่ม!
            self.assertEqual(len({u.school_name for u in members}), 5)
            self.assertEqual(len({u.current_level for u in members}), 5)

        # สุ่มมั่ว (ไม่เลือก filter) ก็ต้องแบ่งกลุ่มละ 10 คนเท่ากัน
        randomize_session_groups(session, distribute_school=False, distribute_level=False, distribute_gender=False)
        for grp in session.groups.all():
            self.assertEqual(grp.members.count(), 10)

    def test_student_self_drag_and_finalize_lock(self):
        session = create_group_session(
            'นักเรียนจับกลุ่มเอง',
            ActivityGroupSession.MODE_SELF,
            10,  # 50 คน -> กลุ่มละ 5 คน
            created_by=self.admin,
            year=2569,
        )
        self.assertEqual(session.status, ActivityGroupSession.STATUS_OPEN)
        groups = list(session.groups.order_by('number'))
        g1, g2 = groups[0], groups[1]

        # ย้าย 5 คนเข้า g1 -> สำเร็จ, คนที่ 6 ต้องไม่ได้
        for s in self.students[:5]:
            student_move_self(session, s, g1.pk)
        with self.assertRaises(ActivityError):
            student_move_self(session, self.students[5], g1.pk)

        # คนที่ 1 ย้ายจาก g1 ไป g2 ได้ และออกจากกลุ่มได้
        student_move_self(session, self.students[0], g2.pk)
        self.assertEqual(ActivityGroupMember.objects.filter(session=session, group=g1).count(), 4)
        self.assertEqual(ActivityGroupMember.objects.filter(session=session, group=g2).count(), 1)

        # ครูสรุปกลุ่ม -> ล็อก ห้ามนักเรียนย้ายอีก
        c = Client()
        c.force_login(self.admin)
        r = c.post(
            reverse('activities:api_groups_teacher_action', args=[session.pk]),
            data=json.dumps({'action': 'finalize'}),
            content_type='application/json',
        )
        self.assertEqual(r.status_code, 200)

        c.force_login(self.students[0])
        r2 = c.post(
            reverse('activities:api_groups_student_move', args=[session.pk]),
            data=json.dumps({'group_id': g1.pk}),
            content_type='application/json',
        )
        self.assertEqual(r2.status_code, 400)


class MasterLogicActivityTest(TestCase):
    def setUp(self):
        self.setting = SystemSetting.get()
        self.setting.current_academic_year = 2569
        self.setting.save()
        self.admin = make_admin()
        self.s1 = make_student('69DS01', first_name='นายหนึ่ง')
        self.s2 = make_student('69DS02', first_name='นายสอง')
        self.s3 = make_student('69DS03', first_name='นางสาวสาม')

    def test_evaluate_guess_with_duplicates(self):
        self.assertEqual(evaluate_guess(['red', 'red', 'blue', 'green'], ['red', 'blue', 'red', 'yellow']), (1, 2))
        self.assertEqual(evaluate_guess(['red', 'red', 'blue', 'green'], ['red', 'red', 'red', 'red']), (2, 0))
        self.assertEqual(evaluate_guess(['orange', 'white', 'pink', 'purple', 'red', 'blue'],
                                        ['orange', 'white', 'pink', 'purple', 'red', 'blue']), (6, 0))

    def test_fair_scoring_order(self):
        # ทายถูกน้อยรอบชนะมากรอบ; รอบเท่ากันใช้เวลาน้อยกว่าชนะ
        s_fast_2 = compute_fair_score(True, 2, 20, 12)
        s_slow_2 = compute_fair_score(True, 2, 60, 12)
        s_fast_3 = compute_fair_score(True, 3, 5, 12)
        s_fail = compute_fair_score(False, 12, 10, 12, best_exact=3, best_color=1)
        self.assertGreater(s_fast_2, s_slow_2)
        self.assertGreater(s_slow_2, s_fast_3)
        self.assertGreater(s_fast_3, s_fail)

    def test_solo_6_slots_secret_hidden_until_solved(self):
        secret = ['red', 'red', 'orange', 'white', 'pink', 'purple']
        game = create_masterlogic_game(
            'MasterLogic 6 ช่อง',
            MasterLogicGame.MODE_SOLO,
            6,
            MASTERLOGIC_ALL_KEYS,
            allow_duplicates=True,
            secret_code=secret,
            created_by=self.admin,
            year=2569,
        )
        start_masterlogic_game(game)

        c = Client()
        c.force_login(self.s1)
        st1 = c.get(reverse('activities:api_masterlogic_state', args=[game.pk])).json()
        self.assertIsNone(st1['game']['secret_code'])

        # ทายผิดรอบ 1
        board, ex, co = submit_masterlogic_guess(game, self.s1, ['blue', 'blue', 'blue', 'blue', 'blue', 'blue'])
        self.assertEqual((ex, co), (0, 0))

        # ทายถูกรอบ 2
        board, ex, co = submit_masterlogic_guess(game, self.s1, secret)
        self.assertEqual(ex, 6)
        self.assertTrue(board.is_solved)

        st2 = c.get(reverse('activities:api_masterlogic_state', args=[game.pk])).json()
        self.assertEqual(st2['game']['secret_code'], secret)

    def test_group_turn_enforcement_and_skip(self):
        gs = create_group_session('กลุ่ม ML', ActivityGroupSession.MODE_SELF, 2, created_by=self.admin, year=2569)
        g1 = gs.groups.order_by('number').first()
        student_move_self(gs, self.s1, g1.pk)
        student_move_self(gs, self.s2, g1.pk)

        game = create_masterlogic_game(
            'ML Group',
            MasterLogicGame.MODE_GROUP,
            4,
            ['red', 'blue', 'yellow', 'green'],
            allow_duplicates=True,
            secret_code=['red', 'red', 'blue', 'green'],
            group_session=gs,
            created_by=self.admin,
            year=2569,
        )
        start_masterlogic_game(game)

        # ตาแรกเป็นของ s1 -> s2 ทายไม่ได้
        with self.assertRaises(ActivityError):
            submit_masterlogic_guess(game, self.s2, ['red', 'blue', 'yellow', 'green'])

        board, _, _ = submit_masterlogic_guess(game, self.s1, ['yellow', 'yellow', 'yellow', 'yellow'])
        # ตาต่อไปเป็นของ s2 -> s1 ทายซ้ำไม่ได้
        with self.assertRaises(ActivityError):
            submit_masterlogic_guess(game, self.s1, ['red', 'red', 'blue', 'green'])

        # ครูข้ามตา s2 -> กลับมาตา s1
        skip_masterlogic_turn(game, board.pk)
        board, ex, _ = submit_masterlogic_guess(game, self.s1, ['red', 'red', 'blue', 'green'])
        self.assertEqual(ex, 4)
        self.assertTrue(board.is_solved)


class PositionXActivityTest(TestCase):
    def setUp(self):
        self.setting = SystemSetting.get()
        self.setting.current_academic_year = 2569
        self.setting.save()
        self.admin = make_admin()
        self.students = [make_student(f'69DS{i:02d}') for i in range(1, 51)]
        _mark_logged_in(self.students)

    def test_recommended_defaults_for_50_solo_and_group(self):
        solo_def = recommended_positionx_defaults(PositionXGame.MODE_SOLO, player_count=50)
        self.assertGreaterEqual(solo_def['total_cards'], 50 * 10 + 4)
        self.assertTrue(solo_def['auto_pick_min_row'])
        self.assertEqual(solo_def['num_rows'], 4)

        gs = create_group_session('กลุ่ม PX', ActivityGroupSession.MODE_TEACHER, 5, created_by=self.admin, year=2569)
        grp_def = recommended_positionx_defaults(PositionXGame.MODE_GROUP, group_session=gs)
        self.assertEqual(grp_def['total_cards'], 104)
        self.assertEqual(grp_def['position_x'], 6)
        self.assertFalse(grp_def['auto_pick_min_row'])

    def test_position_x_rule_and_choose_row(self):
        # กลุ่มเล็ก 2 คน เพื่อทดสอบกฎตำแหน่ง X และการ์ดต่ำกว่าทุกแถวแบบ deterministic
        gs = create_group_session('กลุ่มทดสอบกฎ', ActivityGroupSession.MODE_SELF, 2, created_by=self.admin, year=2569)
        g1 = gs.groups.order_by('number').first()
        s1, s2 = self.students[0], self.students[1]
        student_move_self(gs, s1, g1.pk)
        student_move_self(gs, s2, g1.pk)

        game = create_positionx_game(
            'PX Rules',
            PositionXGame.MODE_GROUP,
            total_cards=40,
            position_x=3,   # ใบที่ 3 ต้องเก็บแถว!
            num_rows=2,
            hand_size=2,
            auto_pick_min_row=False,
            group_session=gs,
            created_by=self.admin,
            year=2569,
        )
        start_positionx_game(game)
        tbl = game.tables.get(group=g1)
        # กำหนดกระดานและมือเองเพื่อทดสอบกฎเป๊ะๆ
        tbl.rows_state = [[10, 15], [20]]
        tbl.save(update_fields=['rows_state'])
        p1 = tbl.players.get(user=s1)
        p2 = tbl.players.get(user=s2)
        p1.hand = [5, 30]
        p2.hand = [18, 31]
        p1.save(update_fields=['hand'])
        p2.save(update_fields=['hand'])

        # รอบ 1: s1 ลง 5 (ต่ำกว่าทุกแถว), s2 ลง 18 (ต่อท้าย [10, 15] -> ตำแหน่งที่ X=3!)
        submit_positionx_card(game, s1, 5)
        submit_positionx_card(game, s2, 18)
        tbl.refresh_from_db()
        self.assertEqual(tbl.phase, PositionXTable.PHASE_CHOOSING_ROW)
        self.assertEqual(tbl.choosing_user_id, s1.pk)
        self.assertEqual(tbl.choosing_card, 5)

        # s1 เลือกเก็บแถวที่ 1 ([10, 15] -> ได้ 2 คะแนน) แล้ว 5 กลายเป็น [5]
        # จากนั้นระบบวาง 18 ต่ออัตโนมัติ: แถว 1 =[5], แถว 2=[20] -> 18 ต่อ [5] ไม่โดน X
        choose_positionx_row(game, s1, 0)
        tbl.refresh_from_db()
        p1.refresh_from_db()
        p2.refresh_from_db()
        self.assertEqual(p1.penalty_score, 2)
        self.assertEqual(p2.penalty_score, 0)
        self.assertEqual(tbl.rows_state, [[5, 18], [20]])
        self.assertEqual(tbl.current_round, 2)

        # รอบ 2: s1 ลง 30 (ต่อท้าย [20] -> [20, 30]), s2 ลง 31 (ลงตำแหน่งที่ X=3 ของ [20, 30] -> เก็บ 2 คะแนน!)
        submit_positionx_card(game, s1, 30)
        submit_positionx_card(game, s2, 31)
        tbl.refresh_from_db()
        game.refresh_from_db()
        p2.refresh_from_db()
        self.assertEqual(p2.penalty_score, 2)
        self.assertEqual(tbl.phase, PositionXTable.PHASE_FINISHED)
        self.assertEqual(game.status, PositionXGame.STATUS_FINISHED)

    def test_solo_50_players_full_round(self):
        defaults = recommended_positionx_defaults(PositionXGame.MODE_SOLO, player_count=50)
        game = create_positionx_game(
            'PX 50 Solo',
            PositionXGame.MODE_SOLO,
            total_cards=defaults['total_cards'],
            position_x=defaults['position_x'],
            num_rows=defaults['num_rows'],
            hand_size=2,
            auto_pick_min_row=True,
            created_by=self.admin,
            year=2569,
        )
        start_positionx_game(game)
        tbl = game.tables.first()
        self.assertEqual(tbl.players.count(), 50)
        # ครูบังคับจบรอบ 1 และ 2 สำหรับ 50 คน
        force_resolve_positionx_round(game, tbl.pk)
        force_resolve_positionx_round(game, tbl.pk)
        game.refresh_from_db()
        self.assertEqual(game.status, PositionXGame.STATUS_FINISHED)


class VisibilityAndMemoryFeaturesTest(TestCase):
    def setUp(self):
        self.setting = SystemSetting.get()
        self.setting.current_academic_year = 2569
        self.setting.save()
        self.admin = make_admin()
        self.s1 = make_student('69DS01', first_name='นายหนึ่ง')
        self.s2 = make_student('69DS02', first_name='นางสาวสอง')

    def test_group_visibility_default_own_group_and_admin_toggle(self):
        gs = create_group_session('Visibility Test', ActivityGroupSession.MODE_SELF, 2, created_by=self.admin, year=2569)
        self.assertFalse(gs.show_all_members_to_students)
        g1, g2 = list(gs.groups.order_by('number'))
        student_move_self(gs, self.s1, g1.pk)
        student_move_self(gs, self.s2, g2.pk)

        c = Client()
        c.force_login(self.s1)
        d1 = c.get(reverse('activities:api_groups_state', args=[gs.pk])).json()
        g1_data = next(g for g in d1['groups'] if g['id'] == g1.pk)
        g2_data = next(g for g in d1['groups'] if g['id'] == g2.pk)
        self.assertFalse(g1_data['members_hidden'])
        self.assertEqual(len(g1_data['members']), 1)
        self.assertTrue(g2_data['members_hidden'])
        self.assertEqual(g2_data['members'], [])
        self.assertEqual(g2_data['member_count'], 1)

        # Admin เปิดให้เห็นสมาชิกทุกกลุ่ม
        ac = Client()
        ac.force_login(self.admin)
        ac.post(
            reverse('activities:api_groups_teacher_action', args=[gs.pk]),
            data=json.dumps({'action': 'toggle_visibility', 'show_all_members_to_students': True}),
            content_type='application/json',
        )
        d2 = c.get(reverse('activities:api_groups_state', args=[gs.pk])).json()
        g2_data2 = next(g for g in d2['groups'] if g['id'] == g2.pk)
        self.assertFalse(g2_data2['members_hidden'])
        self.assertEqual(len(g2_data2['members']), 1)

    def test_group_recolor_and_non_dashboard_palette(self):
        gs = create_group_session('Color Test', ActivityGroupSession.MODE_TEACHER, 3, created_by=self.admin, year=2569)
        g1 = gs.groups.order_by('number').first()
        ac = Client()
        ac.force_login(self.admin)
        resp = ac.post(
            reverse('activities:api_groups_teacher_action', args=[gs.pk]),
            data=json.dumps({'action': 'recolor_group', 'group_id': g1.pk, 'color': '#0ea5e9'}),
            content_type='application/json',
        )
        self.assertEqual(resp.status_code, 200)
        g1.refresh_from_db()
        self.assertEqual(g1.color, '#0ea5e9')

        html = ac.get(reverse('activities:staff_groups') + f'?session={gs.pk}').content.decode('utf-8')
        self.assertIn('grp-summary-ribbon', html)
        self.assertNotIn('class="stat-card"', html)

    def test_masterlogic_scoreboard_visibility_default_hidden_and_toggle(self):
        game = create_masterlogic_game(
            'ML Vis', MasterLogicGame.MODE_SOLO, 4, MASTERLOGIC_ALL_KEYS,
            secret_code=['red', 'blue', 'yellow', 'green'], created_by=self.admin, year=2569,
        )
        self.assertFalse(game.show_scoreboard_to_students)
        start_masterlogic_game(game)

        c = Client()
        c.force_login(self.s1)
        d1 = c.get(reverse('activities:api_masterlogic_state', args=[game.pk])).json()
        self.assertTrue(d1['scoreboard_hidden'])
        self.assertEqual(d1['leaderboard'], [])

        ac = Client()
        ac.force_login(self.admin)
        ac.post(
            reverse('activities:api_masterlogic_teacher_action', args=[game.pk]),
            data=json.dumps({'action': 'toggle_scoreboard', 'show_scoreboard_to_students': True}),
            content_type='application/json',
        )
        d2 = c.get(reverse('activities:api_masterlogic_state', args=[game.pk])).json()
        self.assertFalse(d2['scoreboard_hidden'])
        self.assertEqual(len(d2['leaderboard']), 2)

    def test_positionx_scoreboard_visibility_and_play_history_memory(self):
        game = create_positionx_game(
            'PX History', PositionXGame.MODE_SOLO, total_cards=60, position_x=6,
            num_rows=4, hand_size=2, auto_pick_min_row=True, created_by=self.admin, year=2569,
        )
        self.assertFalse(game.show_scoreboard_to_students)
        _mark_logged_in([self.s1, self.s2])
        start_positionx_game(game)
        tbl = game.tables.first()

        c = Client()
        c.force_login(self.s1)
        d1 = c.get(reverse('activities:api_positionx_state', args=[game.pk])).json()
        self.assertTrue(d1['scoreboard_hidden'])
        self.assertEqual(len(d1['active_table']['players']), 1)  # เห็นเฉพาะตนเอง

        force_resolve_positionx_round(game, tbl.pk)
        force_resolve_positionx_round(game, tbl.pk)

        # เปิด scoreboard และตรวจประวัติการเล่นที่จดจำ + last_used ใน defaults
        ac = Client()
        ac.force_login(self.admin)
        ac.post(
            reverse('activities:api_positionx_teacher_action', args=[game.pk]),
            data=json.dumps({'action': 'toggle_scoreboard', 'show_scoreboard_to_students': True}),
            content_type='application/json',
        )
        d2 = c.get(reverse('activities:api_positionx_state', args=[game.pk])).json()
        self.assertFalse(d2['scoreboard_hidden'])
        self.assertEqual(len(d2['active_table']['players']), 2)
        self.assertEqual(len(d2['active_table']['history_logs']), 2)

        defs = recommended_positionx_defaults(PositionXGame.MODE_SOLO, year=2569)
        self.assertIsNotNone(defs['last_used'])
        self.assertEqual(defs['last_used']['total_cards'], 60)

    def test_group_only_logged_in_students_filter(self):
        from django.utils import timezone
        s3 = make_student('69DS03', first_name='นายสาม')
        s4 = make_student('69DS04', first_name='นางสาวสี่')
        now = timezone.now()
        # s1 และ s3 มาอบรมวันนี้ (s1 มี last_login วันนี้, s3 มี current_session_key), ส่วน s2 และ s4 ไม่ได้ login วันนี้
        self.s1.last_login = now
        self.s1.save(update_fields=['last_login'])
        s3.current_session_key = 'active-session-key'
        s3.save(update_fields=['current_session_key'])
        self.s2.last_login = now - timezone.timedelta(days=2)
        self.s2.save(update_fields=['last_login'])

        gs = create_group_session(
            'เฉพาะคนมาอบรม',
            ActivityGroupSession.MODE_TEACHER,
            2,
            only_logged_in_students=True,
            created_by=self.admin,
            year=2569,
        )
        self.assertTrue(gs.only_logged_in_students)
        members = list(ActivityGroupMember.objects.filter(session=gs).values_list('user_id', flat=True))
        self.assertEqual(set(members), {self.s1.pk, s3.pk})
        for grp in gs.groups.all():
            self.assertEqual(grp.max_members, 1)

    def test_group_teacher_select_participants_and_edit_session(self):
        s3 = make_student('69DS03', first_name='นายสาม')
        gs = create_group_session(
            'เลือกผู้เข้าร่วม',
            ActivityGroupSession.MODE_SELF,
            2,
            has_custom_participants=True,
            selected_student_ids=[self.s1.pk, s3.pk],
            created_by=self.admin,
            year=2569,
        )
        g1 = gs.groups.order_by('number').first()
        # s1 ย้ายเข้าได้ แต่ s2 ไม่ได้รับเลือก -> ต้องย้ายเข้าไม่ได้
        student_move_self(gs, self.s1, g1.pk)
        with self.assertRaises(ActivityError):
            student_move_self(gs, self.s2, g1.pk)

        # ครูแก้ไขชุดจับกลุ่ม: เปลี่ยนชื่อ, จำนวนกลุ่มเป็น 3, และเปลี่ยนผู้เข้าร่วมเป็นเฉพาะ s2 กับ s3 (s1 ต้องถูกคัดออก)
        ac = Client()
        ac.force_login(self.admin)
        r_edit = ac.post(
            reverse('activities:api_groups_teacher_action', args=[gs.pk]),
            data=json.dumps({
                'action': 'edit_session',
                'title': 'ชื่อใหม่หลังแก้ไข',
                'mode': 'self',
                'group_count': 3,
                'distribute_school': True,
                'show_all_members_to_students': True,
            }),
            content_type='application/json',
        )
        self.assertEqual(r_edit.status_code, 200)
        gs.refresh_from_db()
        self.assertEqual(gs.title, 'ชื่อใหม่หลังแก้ไข')
        self.assertEqual(gs.group_count, 3)
        self.assertEqual(gs.groups.count(), 3)
        self.assertTrue(gs.show_all_members_to_students)

        r_part = ac.post(
            reverse('activities:api_groups_teacher_action', args=[gs.pk]),
            data=json.dumps({
                'action': 'update_participants',
                'has_custom_participants': True,
                'only_logged_in_students': False,
                'selected_student_ids': [self.s2.pk, s3.pk],
            }),
            content_type='application/json',
        )
        self.assertEqual(r_part.status_code, 200)
        self.assertFalse(ActivityGroupMember.objects.filter(session=gs, user=self.s1).exists())
        d = r_part.json()
        self.assertEqual(d['stats']['total_students'], 2)

        # เปลี่ยนชื่อกลุ่ม
        r_ren = ac.post(
            reverse('activities:api_groups_teacher_action', args=[gs.pk]),
            data=json.dumps({'action': 'rename_group', 'group_id': g1.pk, 'name': 'ทีมอัลฟา'}),
            content_type='application/json',
        )
        self.assertEqual(r_ren.status_code, 200)
        g1.refresh_from_db()
        self.assertEqual(g1.name, 'ทีมอัลฟา')


class TrophyLineAndSeriesTest(TestCase):
    def setUp(self):
        self.setting = SystemSetting.get()
        self.setting.current_academic_year = 2569
        self.setting.save()
        self.admin = make_admin()
        self.students = [make_student(f'69DS{i:02d}', first_name=f'นายคนที่{i}') for i in range(1, 8)]
        _mark_logged_in(self.students)

    def test_auto_series_default_titles(self):
        self.assertEqual(next_series_title(ActivityGroupSession, 'จับกลุ่ม', 2569), 'จับกลุ่ม 1')
        gs1 = create_group_session('', ActivityGroupSession.MODE_SELF, 2, created_by=self.admin, year=2569)
        self.assertEqual(gs1.title, 'จับกลุ่ม 1')
        gs2 = create_group_session('', ActivityGroupSession.MODE_SELF, 2, created_by=self.admin, year=2569)
        self.assertEqual(gs2.title, 'จับกลุ่ม 2')

        ml1 = create_masterlogic_game('', MasterLogicGame.MODE_SOLO, 4, MASTERLOGIC_ALL_KEYS, created_by=self.admin, year=2569)
        ml2 = create_masterlogic_game('', MasterLogicGame.MODE_SOLO, 4, MASTERLOGIC_ALL_KEYS, created_by=self.admin, year=2569)
        self.assertEqual(ml1.title, 'MG 1')
        self.assertEqual(ml2.title, 'MG 2')

        px1 = create_positionx_game('', PositionXGame.MODE_SOLO, 104, 6, 4, 5, created_by=self.admin, year=2569)
        px2 = create_positionx_game('', PositionXGame.MODE_SOLO, 104, 6, 4, 5, created_by=self.admin, year=2569)
        self.assertEqual(px1.title, 'PX 1')
        self.assertEqual(px2.title, 'PX 2')

        tl1 = create_trophyline_game('', TrophyLineGame.MODE_SOLO, 1, 50, created_by=self.admin, year=2569)
        tl2 = create_trophyline_game('', TrophyLineGame.MODE_SOLO, 1, 50, created_by=self.admin, year=2569)
        self.assertEqual(tl1.title, 'TL 1')
        self.assertEqual(tl2.title, 'TL 2')

    def test_trophyline_positions_odd_even_and_edge_cases(self):
        self.assertEqual(compute_trophy_positions(0)['has_winners'], False)
        self.assertEqual(compute_trophy_positions(1)['trophy_indices'], [])
        self.assertEqual(compute_trophy_positions(2)['trophy_indices'], [])
        # เลขคี่ 3: กลาง=1, ถ้วย=[0, 2]
        p3 = compute_trophy_positions(3)
        self.assertEqual(p3['center_indices'], [1])
        self.assertEqual(p3['trophy_indices'], [0, 2])
        # เลขคู่ 4: คู่กลาง=[1, 2], ถ้วย=[0, 3]
        p4 = compute_trophy_positions(4)
        self.assertEqual(p4['center_indices'], [1, 2])
        self.assertEqual(p4['trophy_indices'], [0, 3])
        # เลขคี่ 5: กลาง=2, ถ้วย=[1, 3]
        p5 = compute_trophy_positions(5)
        self.assertEqual(p5['center_indices'], [2])
        self.assertEqual(p5['trophy_indices'], [1, 3])
        # เลขคู่ 6: คู่กลาง=[2, 3], ถ้วย=[1, 4]
        p6 = compute_trophy_positions(6)
        self.assertEqual(p6['center_indices'], [2, 3])
        self.assertEqual(p6['trophy_indices'], [1, 4])
        # ทุกรอบเว้น 1 หมุด (ตรงกลางไม่มีคะแนนทุกรอบ)
        self.assertEqual(compute_trophy_positions(7, round_number=1)['trophy_indices'], [0, 2, 4, 6])
        self.assertEqual(compute_trophy_positions(8, round_number=2)['trophy_indices'], [0, 2, 5, 7])
        self.assertEqual(compute_trophy_positions(7, round_number=3)['trophy_indices'], [0, 2, 4, 6])
        self.assertEqual(compute_trophy_positions(2, round_number=3)['has_winners'], False)

    def test_trophyline_range_forecast_analysis(self):
        narrow = analyze_trophyline_range(50, 1, 10)
        self.assertEqual(narrow['level'], 'danger')
        balanced = analyze_trophyline_range(50, 1, 80)
        self.assertEqual(balanced['level'], 'success')
        self.assertGreaterEqual(balanced['win_prob_pct'], 95.0)
        self.assertEqual(balanced['recommended_max'], 80)
        wide = analyze_trophyline_range(10, 1, 1000)
        self.assertEqual(wide['level'], 'warning')

    def test_trophyline_full_3_rounds_hidden_until_reveal_and_reset(self):
        game = create_trophyline_game('', TrophyLineGame.MODE_SOLO, 1, 120, created_by=self.admin, year=2569)
        self.assertEqual(game.title, 'TL 1')
        s = self.students

        # รอบที่ 1 (ซ้าย 1-60, ขวา 61-120): s[0]=(10,70), s[1]=(10,80), s[2]=(20,90), s[3]=(30,100)
        # ซ้ำ 10 ตัดออก (ไม่ตัดหัว-ท้าย) -> เรียง [20(s[2]), 30(s[3]), 70(s[0]), 80(s[1]), 90(s[2]), 100(s[3])]
        # ตรงกลาง [70, 80] ไม่มีคะแนน, ถ้วยรอบ 1 = idx [1, 4] -> s[3](30) และ s[2](90) (+2 คะแนน)
        c = Client()
        c.force_login(s[2])
        start_trophyline_round(game)
        submit_trophyline_number(game, s[0], 10, 70)
        submit_trophyline_number(game, s[1], 10, 80)
        submit_trophyline_number(game, s[2], 20, 90)
        st_open = c.get(reverse('activities:api_trophyline_state', args=[game.pk])).json()
        self.assertEqual(st_open['active_table']['my_submissions'], {'1': {'number1': 20, 'number2': 90}})

        submit_trophyline_number(game, s[3], 30, 100)
        close_trophyline_round(game)

        # นักเรียนต้องไม่เห็นเลข, รหัส, สถานะ is_mine บนเข็ม หรือเลขที่เคยส่งในรอบที่ปิดแล้ว และห้ามเฉลยก่อนครบ 3 รอบ
        st1 = c.get(reverse('activities:api_trophyline_state', args=[game.pk])).json()
        self.assertFalse(st1['game']['can_reveal'])
        r1 = st1['active_table']['rounds'][0]
        self.assertFalse(r1['is_revealed'])
        self.assertEqual(r1['pin_count'], 6)
        self.assertEqual(r1['eliminated_number_count'], 1)
        self.assertEqual(r1['trimmed_edge_count'], 0)
        self.assertNotIn('number', r1['pins'][0])
        self.assertNotIn('is_mine', r1['pins'][0])
        self.assertEqual(st1['active_table']['my_submissions'], {})

        ac = Client()
        ac.force_login(self.admin)
        rev1_early = ac.post(
            reverse('activities:api_trophyline_teacher_action', args=[game.pk]),
            data=json.dumps({'action': 'reveal_round', 'round_number': 1}),
            content_type='application/json',
        )
        self.assertEqual(rev1_early.status_code, 400)
        self.assertFalse(rev1_early.json()['ok'])

        # รอบที่ 2: ทดสอบรีเซ็ตรอบ
        start_trophyline_round(game)
        submit_trophyline_number(game, s[0], 5, 65)
        submit_trophyline_number(game, s[1], 5, 65)
        close_trophyline_round(game)
        # รีเซ็ตรอบ 2 -> ส่งใหม่ได้เลข [15(s[0]), 25(s[1]), 35(s[2]), 45(s[3]), 75(s[3]), 85(s[1]), 95(s[2]), 105(s[0])]
        # ตรงกลาง [45, 75] ไม่มีคะแนน, ถ้วยรอบ 2 = idx [2, 5] -> s[2](35) และ s[1](85) (+4 คะแนน)
        reset_trophyline_round(game)
        submit_trophyline_number(game, s[0], 15, 105)
        submit_trophyline_number(game, s[1], 25, 85)
        submit_trophyline_number(game, s[2], 35, 95)
        submit_trophyline_number(game, s[3], 45, 75)
        close_trophyline_round(game)
        with self.assertRaises(ActivityError):
            reveal_trophyline_round(game, 2)

        # รอบที่ 3: ยังไม่เฉลยก่อนปิดรอบ 3
        with self.assertRaises(ActivityError):
            reveal_and_score_trophyline(game)

        start_trophyline_round(game)
        # ส่ง 4 คน: s[0]=(50,110), s[1]=(50,115), s[2]=(12,65), s[3]=(22,72) -> ซ้ำ 50 ตัดออก
        # เหลือ [12(s[2]), 22(s[3]), 65(s[2]), 72(s[3]), 110(s[0]), 115(s[1])] -> ตรงกลาง [65, 72] ไม่มีคะแนน, ถ้วยรอบ 3 = idx [1, 4] -> s[3](22) และ s[0](110) (+5 คะแนน)
        submit_trophyline_number(game, s[0], 50, 110)
        submit_trophyline_number(game, s[1], 50, 115)
        submit_trophyline_number(game, s[2], 12, 65)
        submit_trophyline_number(game, s[3], 22, 72)
        close_trophyline_round(game)

        # ครบ 3 รอบแล้ว -> เฉลยทีละรอบ (รอบ 1=+2, รอบ 2=+4, รอบ 3=+5)
        rev1 = ac.post(
            reverse('activities:api_trophyline_teacher_action', args=[game.pk]),
            data=json.dumps({'action': 'reveal_round', 'round_number': 1}),
            content_type='application/json',
        ).json()
        self.assertTrue(rev1['ok'])
        self.assertTrue(rev1['game']['can_reveal'])
        self.assertFalse(rev1['game']['is_final_revealed'])
        self.assertEqual(len(rev1['active_table']['leaderboard']), 2)
        self.assertEqual(list(rev1['active_table']['round_leaderboards'].keys()), ['1'])
        self.assertEqual(len(rev1['active_table']['round_leaderboards']['1']), 2)
        self.assertTrue(all(row['total_score'] == 2 and row['r1_score'] == 2 and row['rank'] == 1 for row in rev1['active_table']['leaderboard']))
        r1_rev = rev1['active_table']['rounds'][0]
        self.assertTrue(r1_rev['is_revealed'])
        self.assertEqual([p['number'] for p in r1_rev['pins']], [20, 30, 70, 80, 90, 100])
        self.assertEqual(r1_rev['pins'][1]['code'], s[3].camp1_code)  # trophy
        self.assertEqual(r1_rev['pins'][2]['code'], '')               # center non-trophy
        self.assertEqual(r1_rev['pins'][3]['code'], '')               # center non-trophy
        self.assertEqual(r1_rev['pins'][4]['code'], s[2].camp1_code)  # trophy

        reveal_trophyline_round(game, 2)
        st2 = ac.get(reverse('activities:api_trophyline_state', args=[game.pk])).json()
        self.assertTrue(st2['active_table']['rounds'][1]['is_revealed'])
        self.assertEqual([p['number'] for p in st2['active_table']['rounds'][1]['pins']], [15, 25, 35, 45, 75, 85, 95, 105])

        # ครูเปิดเผยรอบที่ 3 (ทุกรอบเว้น 1 หมุด ตรงกลางไม่มีคะแนน) และสรุปอันดับคะแนนสะสมทั้ง 3 รอบ
        # R1 (เว้น 1 หมุด idx [1,4]): s[3](+2), s[2](+2)
        # R2 (8 หมุด [15(s[0]),25(s[1]),35(s[2]),45,75,85(s[1]),95(s[2]),105(s[0])] -> idx [0,2,5,7]):
        #     s[0] ได้เงิน 2 ใบ (15,105) = (4+4)*2 = 16, s[2](35)=+4, s[1](85)=+4
        # R3 (เว้น 1 หมุด idx [1,4]): s[3](+5), s[0](+5)
        # รวม: s[0]: R2(16)+R3(5) + >=3ถ้วย(+10) = 31 (rank 1), s[3]: 2+5=7 (rank 2), s[2]: 2+4=6 (rank 3), s[1]: 4 (rank 4)
        reveal_and_score_trophyline(game)
        st_final = ac.get(reverse('activities:api_trophyline_state', args=[game.pk])).json()
        self.assertTrue(st_final['game']['is_final_revealed'])
        self.assertEqual(len(st_final['active_table']['rounds']), 3)
        r3_pins = st_final['active_table']['rounds'][2]['pins']
        self.assertEqual([p['number'] for p in r3_pins], [12, 22, 65, 72, 110, 115])
        self.assertEqual(r3_pins[1]['code'], s[3].camp1_code)
        self.assertEqual(r3_pins[2]['code'], '')  # ตรงกลางไม่มีคะแนน
        self.assertEqual(r3_pins[3]['code'], '')  # ตรงกลางไม่มีคะแนน
        self.assertEqual(r3_pins[4]['code'], s[0].camp1_code)

        lb = st_final['active_table']['leaderboard']
        self.assertEqual(sorted(st_final['active_table']['round_leaderboards'].keys()), ['1', '2', '3'])
        self.assertEqual([(r['user_id'], r['total_score'], r['rank']) for r in lb], [
            (s[0].pk, 31, 1),
            (s[3].pk, 7, 2),
            (s[2].pk, 6, 3),
            (s[1].pk, 4, 4),
        ])
        self.assertEqual([(t['round'], t['points']) for t in lb[0]['trophies']], [(2, 4), (2, 4), (3, 5)])
        self.assertEqual([w['user_id'] for w in st_final['active_table']['winners']], [s[0].pk])

        # นักเรียนเมื่อ scoreboard ซ่อนไว้ เห็นเฉพาะคะแนนและอันดับของตนเอง
        c.force_login(s[3])
        st_stu_hidden = c.get(reverse('activities:api_trophyline_state', args=[game.pk])).json()
        self.assertTrue(st_stu_hidden['scoreboard_hidden'])
        self.assertEqual(st_stu_hidden['active_table']['my_score'], 7)
        self.assertEqual(st_stu_hidden['active_table']['my_rank'], 2)
        self.assertEqual(len(st_stu_hidden['active_table']['leaderboard']), 1)

    def test_trophyline_masked_input_and_blocked_duplicates_timeline(self):
        game = create_trophyline_game('', TrophyLineGame.MODE_SOLO, 1, 120, created_by=self.admin, year=2569)
        s = self.students

        # รอบ 1: ตรวจสอบการแบ่ง 2 ฝั่ง (1-60 และ 61-120) — ตัวซ้ำ (40) ไม่ตัดออก แต่ตัดหมุดไม่ได้ถ้วยและไม่ใช่ตรงกลาง (15, 110)
        start_trophyline_round(game)
        c = Client()
        c.force_login(s[0])
        bad_left = c.post(
            reverse('activities:api_trophyline_submit', args=[game.pk]),
            data=json.dumps({'number1': 65, 'number2': 80}),
            content_type='application/json',
        )
        self.assertEqual(bad_left.status_code, 400)
        bad_right = c.post(
            reverse('activities:api_trophyline_submit', args=[game.pk]),
            data=json.dumps({'number1': 10, 'number2': 50}),
            content_type='application/json',
        )
        self.assertEqual(bad_right.status_code, 400)

        submit_trophyline_number(game, s[0], 40, 80)
        submit_trophyline_number(game, s[1], 40, 90)
        submit_trophyline_number(game, s[2], 15, 100)
        submit_trophyline_number(game, s[3], 25, 110)
        close_trophyline_round(game)

        # เส้นรอบ 1 = [15(cut), 25(trophy), 80(center), 90(center), 100(trophy), 110(cut)]
        st1 = c.get(reverse('activities:api_trophyline_state', args=[game.pk])).json()
        self.assertEqual(st1['active_table']['available_left_count'], 59)   # ตัดเฉพาะ 15 (40 ซ้ำยังคงอยู่, 25 ได้ถ้วยยังคงอยู่)
        self.assertEqual(st1['active_table']['available_right_count'], 59)  # ตัดเฉพาะ 110 (80,90 ตรงกลางคงอยู่, 100 ได้ถ้วยคงอยู่)
        self.assertIn(40, st1['active_table']['available_left'])
        self.assertNotIn(15, st1['active_table']['available_left'])
        self.assertIn(25, st1['active_table']['available_left'])
        self.assertIn(80, st1['active_table']['available_right'])
        self.assertIn(90, st1['active_table']['available_right'])
        self.assertIn(100, st1['active_table']['available_right'])
        self.assertNotIn(110, st1['active_table']['available_right'])

        # รอบ 2: ระบบไม่บล็อกตอนส่ง — s[0] พลาดส่ง (15, 80) [15 ถูกตัดแล้ว, 80 ซ้ำรอบ 1] -> ลบออกตอนปิดรอบ; 40/75 ซ้ำไม่ถูกตัด; 22/105 เป็นตรงกลางไม่ถูกตัด
        start_trophyline_round(game)
        r_mistake = c.post(
            reverse('activities:api_trophyline_submit', args=[game.pk]),
            data=json.dumps({'number1': 15, 'number2': 80}),
            content_type='application/json',
        )
        self.assertEqual(r_mistake.status_code, 200)

        submit_trophyline_number(game, s[1], 40, 75)
        submit_trophyline_number(game, s[2], 40, 75)
        submit_trophyline_number(game, s[3], 22, 105)
        close_trophyline_round(game)

        st2 = c.get(reverse('activities:api_trophyline_state', args=[game.pk])).json()
        tl = st2['active_table']['eliminated_timeline']
        self.assertEqual(tl, [
            {'number': 15, 'round': 1},
            {'number': 110, 'round': 1},
        ])
        self.assertEqual(st2['active_table']['available_left_count'], 59)
        self.assertEqual(st2['active_table']['available_right_count'], 59)
        self.assertEqual(st2['active_table']['rounds'][1]['pin_count'], 2)  # s[3] (22, 105) อยู่ตรงกลาง (ไม่ถูกตัดออกและไม่มีผู้ชนะ)
        self.assertFalse(st2['active_table']['rounds'][1]['has_winners'])

        # รอบ 3: ตรวจ UI ช่องซ่อน 2 ช่อง + ปุ่มกดค้างดูแยก 2 ปุ่ม + แบ่ง 2 ฝั่ง
        start_trophyline_round(game)
        html = c.get(reverse('activities:student_trophyline') + f'?game={game.pk}').content.decode('utf-8')
        self.assertIn('btnStuTlHoldEye1', html)
        self.assertIn('btnStuTlHoldEye2', html)
        self.assertIn('stuTlNum1Input', html)
        self.assertIn('stuTlNum2Input', html)
        self.assertIn('ฝั่งซ้าย', html)
        self.assertIn('ฝั่งขวา', html)
        self.assertIn('tl-pin-icon', html)
        self.assertIn('bi-geo-alt-fill', html)
        self.assertNotIn('📍', html)
        self.assertIn('tl-trophy-r1', html)
        self.assertIn('tl-trophy-r2', html)
        self.assertIn('tl-trophy-r3', html)
        self.assertIn('tlRulesCollapse', html)
        self.assertIn('เลขซ้ำ', html)
        self.assertIn('คงเหลือในไลน์', html)
        self.assertIn('</strong> ตัว คงเหลือในไลน์', html)
        self.assertNotIn('</strong> คน คงเหลือในไลน์', html)
        self.assertIn('tl-lb-grid', html)
        self.assertIn('tl-lb-trophies', html)
        self.assertIn('tl-lb-dd-toggle', html)
        self.assertIn('#9a2a14', html)
        self.assertNotIn('tlBounce', html)
        self.assertNotIn("renderStuScoreDropdown(\n            'all'", html)
        self.assertNotIn('tl-center-tag', html)
        self.assertNotIn('เหลือบนเส้น', html)
        self.assertNotIn('เลขของคุณ:', html)

        ac = Client()
        ac.force_login(self.admin)
        staff_html = ac.get(reverse('activities:staff_trophyline') + f'?game={game.pk}').content.decode('utf-8')
        self.assertIn('tl-pin-icon', staff_html)
        self.assertIn('bi-geo-alt-fill', staff_html)
        self.assertNotIn('📍', staff_html)
        self.assertIn('tl-trophy-r1', staff_html)
        self.assertIn('tl-trophy-r2', staff_html)
        self.assertIn('tl-trophy-r3', staff_html)
        self.assertIn('tlRulesCollapse', staff_html)
        self.assertIn('tl-avail-bar', staff_html)
        self.assertIn('ตัวเลขที่ยังเลือกได้', staff_html)
        self.assertIn('btn-tl-reveal-round', staff_html)
        self.assertIn('เลขซ้ำ', staff_html)
        self.assertIn('คงเหลือในไลน์', staff_html)
        self.assertIn('</strong> ตัว คงเหลือในไลน์', staff_html)
        self.assertNotIn('</strong> คน คงเหลือในไลน์', staff_html)
        self.assertIn('tl-lb-grid', staff_html)
        self.assertIn('tl-lb-col', staff_html)
        self.assertIn('tl-lb-trophies', staff_html)
        self.assertIn('tl-lb-dd-toggle', staff_html)
        self.assertIn('#9a2a14', staff_html)
        self.assertNotIn('tlBounce', staff_html)
        self.assertNotIn("renderScoreDropdown(\n          'all'", staff_html)
        self.assertNotIn('tl-center-tag', staff_html)
        self.assertNotIn('เหลือบนเส้น', staff_html)
        self.assertNotIn('ยืนยันเปิดเผยตัวเลขรอบที่', staff_html)
        self.assertNotIn('ล้างคำตอบรอบนี้และเปิดให้นักเรียนส่งตัวเลขใหม่', staff_html)

        # ตรวจว่าหน้ากติกา dropdown แสดงครบทุกเกมทั้งหน้าครูและหน้านักเรียน
        for stu_url, marker in (
            ('activities:student_groups', 'grpRulesCollapse'),
            ('activities:student_masterlogic', 'mlRulesCollapse'),
            ('activities:student_positionx', 'pxRulesCollapse'),
        ):
            self.assertIn(marker, c.get(reverse(stu_url)).content.decode('utf-8'))
        for staff_url, marker in (
            ('activities:staff_groups', 'grpRulesCollapse'),
            ('activities:staff_masterlogic', 'mlRulesCollapse'),
            ('activities:staff_positionx', 'pxRulesCollapse'),
        ):
            self.assertIn(marker, ac.get(reverse(staff_url)).content.decode('utf-8'))

    def test_trophyline_optional_countdown_and_timeout_forfeit(self):
        game = create_trophyline_game('', TrophyLineGame.MODE_SOLO, created_by=self.admin, year=2569)
        self.assertEqual(game.min_number, 1)
        self.assertEqual(game.max_number, 80)
        s = self.students

        c = Client()
        c.force_login(s[3])
        ac = Client()
        ac.force_login(self.admin)

        # รอบที่ 1: ครูไม่กด countdown -> ปิดรอบได้ตามปกติ
        start_trophyline_round(game)
        st_r1 = c.get(reverse('activities:api_trophyline_state', args=[game.pk])).json()
        self.assertEqual(st_r1['game']['left_min'], 1)
        self.assertEqual(st_r1['game']['left_max'], 40)
        self.assertEqual(st_r1['game']['right_min'], 41)
        self.assertEqual(st_r1['game']['right_max'], 80)
        self.assertFalse(st_r1['game']['countdown_active'])
        submit_trophyline_number(game, s[0], 10, 65)
        submit_trophyline_number(game, s[1], 20, 70)
        submit_trophyline_number(game, s[2], 30, 80)
        close_trophyline_round(game)

        # ตรวจ HTML ว่ามีปุ่มและกล่อง countdown ทั้งฝั่งครูและนักเรียน
        staff_html = ac.get(reverse('activities:staff_trophyline') + f'?game={game.pk}').content.decode('utf-8')
        stu_html = c.get(reverse('activities:student_trophyline') + f'?game={game.pk}').content.decode('utf-8')
        self.assertIn('btnTlCountdown', staff_html)
        self.assertIn('btnTlCancelCountdown', staff_html)
        self.assertIn('tlStaffCountdownBox', staff_html)
        self.assertIn('stuTlCountdownBox', stu_html)

        # รอบที่ 2: ครูกดเริ่ม countdown 30 วิ แล้วทดลองยกเลิก จากนั้นกดใหม่อีกครั้ง
        start_trophyline_round(game)
        r_cd = ac.post(
            reverse('activities:api_trophyline_teacher_action', args=[game.pk]),
            data=json.dumps({'action': 'start_countdown'}),
            content_type='application/json',
        ).json()
        self.assertTrue(r_cd['ok'])
        self.assertTrue(r_cd['game']['countdown_active'])
        self.assertGreater(r_cd['game']['countdown_remaining_ms'], 0)

        r_cancel = ac.post(
            reverse('activities:api_trophyline_teacher_action', args=[game.pk]),
            data=json.dumps({'action': 'cancel_countdown'}),
            content_type='application/json',
        ).json()
        self.assertTrue(r_cancel['ok'])
        self.assertFalse(r_cancel['game']['countdown_active'])

        ac.post(
            reverse('activities:api_trophyline_teacher_action', args=[game.pk]),
            data=json.dumps({'action': 'start_countdown'}),
            content_type='application/json',
        )
        submit_trophyline_number(game, s[0], 12, 62)
        submit_trophyline_number(game, s[1], 22, 72)
        submit_trophyline_number(game, s[2], 32, 76)

        # จำลองหมดเวลา 30 วิ -> เมื่อ s[3] พยายามส่งจะถูกปฏิเสธและปิดรอบอัตโนมัติ (ไม่สุ่มเลขให้ s[3])
        TrophyLineGame.objects.filter(pk=game.pk).update(countdown_ends_at=timezone.now() - timedelta(seconds=1))
        late_res = c.post(
            reverse('activities:api_trophyline_submit', args=[game.pk]),
            data=json.dumps({'number1': 38, 'number2': 78}),
            content_type='application/json',
        )
        self.assertEqual(late_res.status_code, 400)
        self.assertFalse(late_res.json()['ok'])

        game.refresh_from_db()
        self.assertEqual(game.status, TrophyLineGame.STATUS_ROUND_CLOSED)
        self.assertIsNone(game.countdown_ends_at)
        tbl = game.tables.first()
        r2_snap = next(r for r in tbl.rounds_summary if r['round'] == 2)
        self.assertEqual(r2_snap['submitted_count'], 3)
        self.assertFalse(tbl.submissions.filter(round_number=2, user=s[3]).exists())
        self.assertNotIn(s[3].pk, [p['user_id'] for p in r2_snap['pins']])

        # รอบที่ 3: s[3] ที่เคยสละสิทธิ์รอบ 2 ยังเล่นรอบถัดไปได้ปกติ และ auto-close ทำงานเมื่อ client poll state
        start_trophyline_round(game)
        ac.post(
            reverse('activities:api_trophyline_teacher_action', args=[game.pk]),
            data=json.dumps({'action': 'start_countdown'}),
            content_type='application/json',
        )
        submit_trophyline_number(game, s[0], 15, 65)
        submit_trophyline_number(game, s[1], 25, 75)
        submit_trophyline_number(game, s[3], 35, 79)

        game.refresh_from_db()
        old_rev = game.revision
        TrophyLineGame.objects.filter(pk=game.pk).update(countdown_ends_at=timezone.now() - timedelta(seconds=1))
        st_poll = c.get(reverse('activities:api_trophyline_state', args=[game.pk]) + f'?rev={old_rev}').json()
        self.assertFalse(st_poll.get('unchanged'))
        self.assertEqual(st_poll['game']['status'], TrophyLineGame.STATUS_ROUND_CLOSED)
        self.assertFalse(st_poll['game']['countdown_active'])
        self.assertGreater(st_poll['revision'], old_rev)

    def test_trophyline_double_same_trophy_bonus_and_cumulative_dropdowns(self):
        game = create_trophyline_game('', TrophyLineGame.MODE_SOLO, 1, 120, created_by=self.admin, year=2569)
        s = self.students
        ac = Client()
        ac.force_login(self.admin)

        # รอบ 1 (ไม่ตัดหัว-ท้าย): เรียง [10(s[2]), 20(s[0]), 30(s[3]), 70(s[2]), 80(s[0]), 90(s[3])] -> s[0] ได้ทองแดง 2 ใบ = (2+2)*2 = 8
        start_trophyline_round(game)
        submit_trophyline_number(game, s[2], 10, 70)
        submit_trophyline_number(game, s[0], 20, 80)
        submit_trophyline_number(game, s[3], 30, 90)
        close_trophyline_round(game)

        # รอบ 2: s[0] ได้เงิน 2 ใบ = (4+4)*2 = 16 และรวม 4 ถ้วย (>=3 ถ้วย +10) -> สะสม 8+16+10 = 34 (bonus=22)
        start_trophyline_round(game)
        submit_trophyline_number(game, s[2], 11, 71)
        submit_trophyline_number(game, s[0], 21, 81)
        submit_trophyline_number(game, s[3], 31, 91)
        close_trophyline_round(game)

        # รอบ 3: s[0] ได้ทอง 2 ใบ = (5+5)*2 = 20 -> สะสมครบ 3 รอบ = 8+16+20+10 = 54 (bonus=32, 3+ bonus=10)
        start_trophyline_round(game)
        submit_trophyline_number(game, s[2], 12, 72)
        submit_trophyline_number(game, s[0], 22, 82)
        submit_trophyline_number(game, s[3], 32, 92)
        close_trophyline_round(game)

        reveal_trophyline_round(game, 1)
        st1 = ac.get(reverse('activities:api_trophyline_state', args=[game.pk])).json()
        self.assertEqual(list(st1['active_table']['round_leaderboards'].keys()), ['1'])
        r1_row0 = st1['active_table']['round_leaderboards']['1'][0]
        self.assertEqual(r1_row0['user_id'], s[0].pk)
        self.assertEqual(r1_row0['total_score'], 8)
        self.assertEqual(r1_row0['bonus_score'], 4)
        self.assertEqual(r1_row0['three_trophy_bonus'], 0)
        self.assertEqual(r1_row0['trophies_count'], 2)

        reveal_trophyline_round(game, 2)
        st2 = ac.get(reverse('activities:api_trophyline_state', args=[game.pk])).json()
        self.assertEqual(sorted(st2['active_table']['round_leaderboards'].keys()), ['1', '2'])
        self.assertEqual(st2['active_table']['round_leaderboards']['1'][0]['total_score'], 8)
        r2_row0 = st2['active_table']['round_leaderboards']['2'][0]
        self.assertEqual(r2_row0['user_id'], s[0].pk)
        self.assertEqual(r2_row0['total_score'], 34)
        self.assertEqual(r2_row0['bonus_score'], 22)
        self.assertEqual(r2_row0['three_trophy_bonus'], 10)
        self.assertEqual(r2_row0['trophies_count'], 4)

        reveal_trophyline_round(game, 3)
        st3 = ac.get(reverse('activities:api_trophyline_state', args=[game.pk])).json()
        self.assertEqual(sorted(st3['active_table']['round_leaderboards'].keys()), ['1', '2', '3'])
        r3_row0 = st3['active_table']['round_leaderboards']['3'][0]
        self.assertEqual(r3_row0['user_id'], s[0].pk)
        self.assertEqual(r3_row0['total_score'], 54)
        self.assertEqual(r3_row0['bonus_score'], 32)
        self.assertEqual(r3_row0['three_trophy_bonus'], 10)
        self.assertEqual(r3_row0['trophies_count'], 6)
        self.assertEqual(st3['active_table']['leaderboard'][0]['total_score'], 54)


class FruitBasketTestCase(TestCase):
    def setUp(self):
        self.setting = SystemSetting.get()
        self.setting.current_academic_year = 2569
        self.setting.save()
        self.admin = make_admin()
        self.students = [make_student(f'69DS{i:02d}', year=2569) for i in range(1, 23)]
        _mark_logged_in(self.students)

    def test_fruit_svg_assets_exist(self):
        from pathlib import Path
        from django.conf import settings
        base_dir = Path(settings.BASE_DIR) / 'static' / 'activities' / 'fruitbasket'
        for k in FRUIT_KEYS:
            p = base_dir / f'{k}.svg'
            self.assertTrue(p.exists(), f'Missing card SVG asset: {p}')
            self.assertIn('<svg', p.read_text(encoding='utf-8'))
            bp = base_dir / f'basket_{k}.svg'
            self.assertTrue(bp.exists(), f'Missing basket SVG asset: {bp}')
            self.assertIn('<svg', bp.read_text(encoding='utf-8'))

    def test_solo_elimination_tie_discard_timeout_top20_and_finish(self):
        game = create_fruitbasket_game('', FruitBasketGame.MODE_SOLO, created_by=self.admin, year=2569)
        self.assertEqual(game.title, 'FB 1')

        s = self.students
        c0 = Client()
        c0.force_login(s[0])
        ac = Client()
        ac.force_login(self.admin)

        # หน้าเว็บทั้งครูและนักเรียนเข้าถึงได้ และก่อนเปิดรอบที่ 1 ต้องยังไม่สร้างกระดานและไม่แสดงคะแนน
        self.assertEqual(ac.get(reverse('activities:staff_fruitbasket') + f'?game={game.pk}').status_code, 200)
        self.assertEqual(c0.get(reverse('activities:student_fruitbasket') + f'?game={game.pk}').status_code, 200)
        st_wait = c0.get(reverse('activities:api_fruitbasket_state', args=[game.pk])).json()
        self.assertEqual(st_wait['game']['status'], FruitBasketGame.STATUS_WAITING)
        self.assertIsNone(st_wait['active_table'])
        self.assertFalse(st_wait['waiting_next_game'])

        # รอบที่ 1: เปิดรอบ -> สร้างกระดานเฉพาะผู้ที่ Login เข้ามาแล้ว พร้อมตั้งคิวคงที่เพื่อทดสอบ
        start_fruitbasket_round(game)
        tbl = game.tables.first()
        tbl.basket_queue = list(FRUIT_KEYS)
        tbl.save(update_fields=['basket_queue'])

        st_r1_open = c0.get(reverse('activities:api_fruitbasket_state', args=[game.pk])).json()
        self.assertFalse(st_r1_open['active_table']['has_completed_round'])
        self.assertIsNone(st_r1_open['active_table']['latest_round'])
        self.assertEqual(st_r1_open['active_table']['leaderboard'], [])
        self.assertEqual(st_r1_open['active_table']['top20_columns'], [])
        # รูปตะกร้าแยกจากรูปการ์ดบนมือ
        b0 = st_r1_open['active_table']['open_baskets'][0]
        h0 = st_r1_open['active_table']['my_participant']['hand_cards'][0]
        self.assertIn('/basket_', b0['basket_image_url'])
        self.assertNotIn('/basket_', h0['image_url'])

        # ทดสอบปฏิเสธการ์ดนอก 4 ตะกร้าเมื่อยังมีใบใน 4 ตะกร้าบนมือ
        with self.assertRaises(ActivityError):
            submit_fruitbasket_play(game, s[0], ['watermelon'])
        # ทดสอบปฏิเสธเมื่อการ์ดบนมือหมด
        p1 = tbl.participants.get(user=s[1])
        p1_orig_hand = dict(p1.hand)
        p1.hand['apple'] = 0
        p1.save(update_fields=['hand'])
        with self.assertRaises(ActivityError):
            submit_fruitbasket_play(game, s[1], ['apple'])
        p1.hand = p1_orig_hand
        p1.save(update_fields=['hand'])

        # ตั้ง s[6..20] ไม่มี 4 ผลไม้แรกบนมือ เพื่อทดสอบ out-of-4 discard ไม่ถูกนับรวมแข่งยอดมากสุด
        for stu in s[6:21]:
            part = tbl.participants.get(user=stu)
            part.hand = {k: (0 if k in FRUIT_KEYS[:4] else 1) for k in FRUIT_KEYS}
            part.save(update_fields=['hand'])
            submit_fruitbasket_play(game, stu, ['watermelon'])

        # ให้ s[0..2] ลง banana (= 3 ใบ), s[3..4] ลง orange (= 2 ใบ), s[5] ลง grape (= 1 ใบ)
        # s[21] ไม่ส่ง -> หมดเวลา countdown ระบบสุ่มลงการ์ด 1 ใบจาก 4 ตะกร้า (ต่อให้สุ่มลง orange จะกลายเป็น 3-3 เสมอ!
        # ดังนั้นให้ s[0..2] + s[5]? ไม่ ใช้ s[0..2] เป็น banana (3) และ s[3], s[4] เป็น grape (2)? เหมือนกัน!
        # เพื่อกัน s[21] สุ่มมาเสมอ 3-3 ให้ s[0..2] ลง banana (3) ส่วน s[3..5] ลง apple (1), orange (1), grape (1) หรือให้ banana = 4 (s[0..3]?)
        # ใช้ s[0..2] = banana, เพิ่มอีก 1 คนจาก s[20] ให้มี banana? ดีกว่า: s[20] ลง banana (4 ใบ), s[6..19] ทิ้ง watermelon (14 คน), s[3..4] ลง orange (2), s[5] ลง grape (1)!
        part20 = tbl.participants.get(user=s[20])
        part20.hand = {k: 1 for k in FRUIT_KEYS}
        part20.save(update_fields=['hand'])
        submit_fruitbasket_play(game, s[20], ['banana'])

        for stu in s[0:3]:
            submit_fruitbasket_play(game, stu, ['banana'])  # รวม s[20] = 4 ใบ (สูงสุดแน่นอน)
        for stu in s[3:5]:
            submit_fruitbasket_play(game, stu, ['orange'])  # 2 ใบ (หรือ 3 ถ้า s[21] สุ่มได้ orange)
        submit_fruitbasket_play(game, s[5], ['grape'])       # 1 ใบ (หรือ 2 ถ้า s[21] สุ่มได้ grape)

        # s[21] ยังไม่ส่ง -> จำลองนับถอยหลัง 30 วิ แล้วหมดเวลา
        start_fruitbasket_countdown(game)
        FruitBasketGame.objects.filter(pk=game.pk).update(countdown_ends_at=timezone.now() - timedelta(seconds=1))
        late_res = c0.post(
            reverse('activities:api_fruitbasket_play', args=[game.pk]),
            data=json.dumps({'cards': ['apple']}),
            content_type='application/json',
        )
        self.assertEqual(late_res.status_code, 400)
        game.refresh_from_db()
        self.assertEqual(game.status, FruitBasketGame.STATUS_ROUND_CLOSED)

        tbl.refresh_from_db()
        r1 = tbl.rounds_history[-1]
        self.assertFalse(r1['is_tie'])
        self.assertEqual(r1['eliminated_fruit'], 'banana')
        self.assertEqual(len(r1['timeout_players']), 1)
        self.assertEqual(r1['timeout_players'][0]['user_id'], s[21].pk)
        auto_card = r1['timeout_players'][0]['cards'][0]
        self.assertIn(auto_card, FRUIT_KEYS[:4])
        # การ์ดที่ระบบสุ่มลงให้ s[21] เมื่อหมดเวลาต้องถูกนับรวมในตะกร้าและคิดคะแนนตามตำแหน่งจริง
        auto_basket_res = next(b for b in r1['baskets'] if b['fruit'] == auto_card)
        self.assertIn(s[21].pk, [p['user_id'] for p in auto_basket_res['players']])
        if auto_card != 'banana':
            self.assertGreater(tbl.participants.get(user=s[21]).total_score, 0)
        self.assertEqual(sum(tbl.participants.get(user=s[21]).hand.values()), 9)
        self.assertEqual(tbl.basket_queue, FRUIT_KEYS[2:] + FRUIT_KEYS[:2])

        # หลังจบรอบที่ 1: เฉพาะผู้ที่มีคะแนน > 0 เท่านั้นที่ปรากฏในตาราง (คน 0 คะแนนไม่แสดง)
        st_r1 = c0.get(reverse('activities:api_fruitbasket_state', args=[game.pk])).json()
        self.assertTrue(st_r1['active_table']['has_completed_round'])
        self.assertIsNotNone(st_r1['active_table']['latest_round'])
        r1_lb = st_r1['active_table']['leaderboard']
        self.assertTrue(all(row['total_score'] > 0 for row in r1_lb))
        self.assertNotIn(s[0].pk, [row['user_id'] for row in r1_lb])
        self.assertIsNone(st_r1['active_table']['my_participant']['rank'])  # s[0] ได้ 0 คะแนน

        # คืนมือให้ทุกคนครบ 9 ใบเพื่อทดสอบรอบ 2-3 ให้ครบ 22 คนมีคะแนน > 0 และเช็ก TOP 20 (4×5)
        for stu in s:
            part = tbl.participants.get(user=stu)
            part.hand = {k: 1 for k in FRUIT_KEYS if k != 'apple'}
            part.save(update_fields=['hand'])

        # รอบที่ 2: open = ['orange', 'grape', 'watermelon', 'strawberry']
        start_fruitbasket_round(game)
        # ขณะเปิดรอบ ต้องยังไม่สรุป latest_round ของรอบก่อน? ตรวจว่ามี flag round_open และ latest_round = None
        st_r2_open = c0.get(reverse('activities:api_fruitbasket_state', args=[game.pk])).json()
        self.assertIsNone(st_r2_open['active_table']['latest_round'])

        for stu in s[3:10]:
            submit_fruitbasket_play(game, stu, ['strawberry'])  # 7 คน คัดออก
        for stu in list(s[0:3]) + list(s[10:13]):
            submit_fruitbasket_play(game, stu, ['orange'])
        for stu in s[13:18]:
            submit_fruitbasket_play(game, stu, ['grape'])
        for stu in s[18:22]:
            submit_fruitbasket_play(game, stu, ['watermelon'])
        close_fruitbasket_round(game)

        # รอบที่ 3: open = ['watermelon', 'strawberry', 'mango', 'pineapple']
        start_fruitbasket_round(game)
        for stu in list(s[0:5]) + list(s[15:20]):
            submit_fruitbasket_play(game, stu, ['mango'])       # 10 คน คัดออก
        for stu in s[6:10]:
            submit_fruitbasket_play(game, stu, ['pineapple'])
        for stu in list(s[10:15]) + list(s[20:22]):
            avail_f = next((f for f in ['watermelon', 'strawberry'] if tbl.participants.get(user=stu).hand.get(f, 0) > 0), 'pineapple')
            submit_fruitbasket_play(game, stu, [avail_f])
        submit_fruitbasket_play(game, s[5], ['pineapple'])
        close_fruitbasket_round(game)

        st = c0.get(reverse('activities:api_fruitbasket_state', args=[game.pk])).json()
        cols = st['active_table']['top20_columns']
        self.assertEqual(len(cols), 4)
        self.assertEqual([len(col['rows']) for col in cols], [5, 5, 5, 5])
        self.assertEqual(len(st['active_table']['leaderboard']), 22)
        self.assertTrue(all(row['total_score'] > 0 for row in st['active_table']['leaderboard']))

        rev = st['revision']
        st_same = c0.get(reverse('activities:api_fruitbasket_state', args=[game.pk]) + f'?rev={rev}').json()
        self.assertTrue(st_same.get('unchanged'))

    def test_tie_return_and_play_until_hands_empty(self):
        for stu in self.students[3:]:
            stu.is_active = False
            stu.save(update_fields=['is_active'])

        game = create_fruitbasket_game('', FruitBasketGame.MODE_SOLO, created_by=self.admin, year=2569)
        s = self.students[:3]

        start_fruitbasket_round(game)
        tbl = game.tables.first()
        tbl.basket_queue = list(FRUIT_KEYS)
        tbl.save(update_fields=['basket_queue'])

        submit_fruitbasket_play(game, s[0], ['apple'])
        submit_fruitbasket_play(game, s[1], ['banana'])
        submit_fruitbasket_play(game, s[2], ['orange'])
        close_fruitbasket_round(game)

        tbl.refresh_from_db()
        r1 = tbl.rounds_history[-1]
        self.assertTrue(r1['is_tie'])
        for stu in s:
            p = tbl.participants.get(user=stu)
            self.assertEqual(sum(p.hand.values()), 10)
            self.assertEqual(p.total_score, 0)
        self.assertEqual(tbl.basket_queue, FRUIT_KEYS[2:] + FRUIT_KEYS[:2])

        for _ in range(10):
            start_fruitbasket_round(game)
            open_4 = tbl.basket_queue[:4]
            for idx, stu in enumerate(s):
                p = tbl.participants.get(user=stu)
                if idx in (0, 1) and p.hand.get(open_4[0], 0) > 0:
                    submit_fruitbasket_play(game, stu, [open_4[0]])
                else:
                    pick = next((f for f in open_4 if p.hand.get(f, 0) > 0), None)
                    if pick is None:
                        pick = next(f for f, q in p.hand.items() if q > 0)
                    submit_fruitbasket_play(game, stu, [pick])
            close_fruitbasket_round(game)
            tbl.refresh_from_db()
            game.refresh_from_db()
            if game.status == FruitBasketGame.STATUS_FINISHED:
                break

        self.assertEqual(game.status, FruitBasketGame.STATUS_FINISHED)
        self.assertTrue(tbl.is_finished)
        for stu in s:
            self.assertEqual(sum(tbl.participants.get(user=stu).hand.values()), 0)
        with self.assertRaises(ActivityError):
            start_fruitbasket_round(game)

    def test_group_table_and_group_team_modes(self):
        gs = create_group_session('FB Groups', ActivityGroupSession.MODE_TEACHER, group_count=4, created_by=self.admin, year=2569)
        randomize_session_groups(gs)

        # โหมดกลุ่ม แบบ ก (แยกโต๊ะตามกลุ่ม)
        g_tbl = create_fruitbasket_game('', FruitBasketGame.MODE_GROUP_TABLE, group_session=gs, created_by=self.admin, year=2569)
        start_fruitbasket_round(g_tbl)
        self.assertEqual(g_tbl.tables.count(), 4)
        close_fruitbasket_round(g_tbl)
        self.assertEqual(g_tbl.status, FruitBasketGame.STATUS_ROUND_CLOSED)

        # โหมดกลุ่ม แบบ ข (ทีมแข่งทีม: มือร่วม 20 ใบ ลงรอบละ 2 ใบ ซ้ำชนิดได้ + โหวตเสียงข้างมาก + แชททีม)
        g_team = create_fruitbasket_game('', FruitBasketGame.MODE_GROUP_TEAM, group_session=gs, created_by=self.admin, year=2569)
        start_fruitbasket_round(g_team)
        self.assertEqual(g_team.tables.count(), 1)
        tbl = g_team.tables.first()
        tbl.basket_queue = list(FRUIT_KEYS)
        tbl.save(update_fields=['basket_queue'])
        self.assertEqual(tbl.participants.count(), 4)

        members_by_group = {}
        for m in ActivityGroupMember.objects.filter(group__session=gs).select_related('user', 'group').order_by('user__camp1_code'):
            members_by_group.setdefault(m.group_id, []).append(m.user)

        g_ids = list(members_by_group.keys())
        t0_users = members_by_group[g_ids[0]]
        t1_users = members_by_group[g_ids[1]]
        t3_users = members_by_group[g_ids[3]]
        # ทีม 2 ไม่มีใครโหวต -> สุ่มลงอัตโนมัติจาก 4 ตะกร้า 2 ใบ และนับรวมในตะกร้า!

        for u in t0_users:
            submit_fruitbasket_play(g_team, u, ['banana', 'banana'])
        for u in t3_users:
            submit_fruitbasket_play(g_team, u, ['banana', 'banana'])  # banana รวม 4 ใบ -> คัดออกแน่นอน
        submit_fruitbasket_play(g_team, t1_users[0], ['apple', 'orange'])
        if len(t1_users) > 1:
            submit_fruitbasket_play(g_team, t1_users[1], ['apple', 'orange'])
        if len(t1_users) > 2:
            submit_fruitbasket_play(g_team, t1_users[2], ['grape', 'orange'])

        # ฝั่งครูขณะ round_open ต้องยังไม่เปิดเผย majority_cards
        ac = Client()
        ac.force_login(self.admin)
        st_admin_open = ac.get(reverse('activities:api_fruitbasket_state', args=[g_team.pk])).json()
        self.assertIsNone(st_admin_open['active_table']['latest_round'])
        for tp in st_admin_open['active_table']['teacher_team_progress']:
            self.assertNotIn('majority_cards', tp)

        send_fruitbasket_team_message(g_team, t0_users[0], '💣 อัดซ้ำ 2 ใบวัดใจ!', is_signal=True)
        c_t0 = Client()
        c_t0.force_login(t0_users[0])
        c_t1 = Client()
        c_t1.force_login(t1_users[0])
        st_t0 = c_t0.get(reverse('activities:api_fruitbasket_state', args=[g_team.pk])).json()
        st_t1 = c_t1.get(reverse('activities:api_fruitbasket_state', args=[g_team.pk])).json()
        self.assertEqual(len(st_t0['active_table']['my_participant']['team']['messages']), 1)
        self.assertEqual(len(st_t1['active_table']['my_participant']['team']['messages']), 0)

        close_fruitbasket_round(g_team)
        tbl.refresh_from_db()
        r1 = tbl.rounds_history[-1]
        self.assertEqual(sum(b['count'] for b in r1['baskets']), 8)  # 4 ทีม × 2 ใบ (รวมทีม 2 ที่ระบบสุ่มลงอัตโนมัติ)

        p_t0 = tbl.participants.get(group_id=g_ids[0])
        p_t1 = tbl.participants.get(group_id=g_ids[1])
        p_t2 = tbl.participants.get(group_id=g_ids[2])
        p_t3 = tbl.participants.get(group_id=g_ids[3])
        self.assertEqual(p_t0.total_score, 0)
        self.assertGreaterEqual(p_t1.total_score, 4)
        self.assertEqual(sum(p_t2.hand.values()), 18)

        # รอบ 2: ทดสอบทีม 0 อัดซ้ำ 2 ใบใน grape และรอดเพราะทีมอื่นลง watermelon มากกว่า
        start_fruitbasket_round(g_team)
        for u in t0_users:
            submit_fruitbasket_play(g_team, u, ['grape', 'grape'])
        for u in t1_users:
            submit_fruitbasket_play(g_team, u, ['watermelon', 'watermelon'])
        for u in members_by_group[g_ids[2]]:
            submit_fruitbasket_play(g_team, u, ['watermelon', 'strawberry'])
        for u in t3_users:
            submit_fruitbasket_play(g_team, u, ['watermelon', 'watermelon'])
        close_fruitbasket_round(g_team)

        p_t0.refresh_from_db()
        # grape = 2 ใบ (ทีม 0 ลง 2 ใบ ตำแหน่ง 2 (+2) -> ได้ 2 * (2×2) = +8 คะแนน!)
        self.assertEqual(p_t0.total_score, 8)

        del_res = ac.post(
            reverse('activities:api_fruitbasket_teacher_action', args=[g_team.pk]),
            data=json.dumps({'action': 'delete'}),
            content_type='application/json',
        ).json()
        self.assertTrue(del_res['ok'])
        self.assertTrue(del_res['deleted'])
        self.assertFalse(FruitBasketGame.objects.filter(pk=g_team.pk).exists())

    def test_latecomer_locked_out_except_masterlogic(self):
        # เหลือนักเรียน 3 คน: s[0], s[1] login ตั้งแต่ต้นเกม; s[2] ไม่ได้ login ตอนเริ่มเกม (มาทีหลัง)
        for stu in self.students[3:]:
            stu.is_active = False
            stu.save(update_fields=['is_active'])
        s0, s1, s2 = self.students[:3]
        s2.last_login = None
        s2.current_session_key = ''
        s2.save(update_fields=['last_login', 'current_session_key'])

        # 1) MasterLogic: คนมาทีหลังยังเข้าเล่นได้ตามปกติ
        ml = create_masterlogic_game('', MasterLogicGame.MODE_SOLO, 4, MASTERLOGIC_ALL_KEYS[:4], created_by=self.admin, year=2569)
        start_masterlogic_game(ml)
        c_late = Client()
        c_late.force_login(s2)  # login ทีหลัง
        ml_st = c_late.get(reverse('activities:api_masterlogic_state', args=[ml.pk])).json()
        self.assertTrue(ml_st['ok'])
        self.assertFalse(ml_st.get('waiting_next_game', False))
        submit_masterlogic_guess(ml, s2, MASTERLOGIC_ALL_KEYS[:4])

        # รีเซ็ต s2 ให้กลับมาเป็นสถานะยังไม่ login ตอนเริ่ม 3 เกมถัดไป
        s2.last_login = None
        s2.current_session_key = ''
        s2.save(update_fields=['last_login', 'current_session_key'])

        # 2) Position X: s2 ไม่ได้ login ตอนเริ่มเกม -> แม้ login ทีหลังก็ต้องรอ (waiting_next_game=True)
        px = create_positionx_game('PX Lock', PositionXGame.MODE_SOLO, total_cards=40, position_x=6, num_rows=4, hand_size=3, created_by=self.admin, year=2569)
        start_positionx_game(px)
        self.assertEqual(px.tables.first().players.count(), 2)  # เฉพาะ s0, s1

        # 3) Trophy Line: s2 ไม่ได้ login ตอนเริ่มเกม -> แม้ login ทีหลังก็ถูกกันออก
        tl = create_trophyline_game('TL Lock', TrophyLineGame.MODE_SOLO, 1, 40, created_by=self.admin, year=2569)
        start_trophyline_round(tl)
        self.assertEqual(set(tl.tables.first().participant_ids), {s0.pk, s1.pk})

        # 4) Fruit Basket: s2 ไม่ได้ login ตอนเริ่มเกม -> ไม่อยู่ในโต๊ะ และตอนหมดเวลา countdown ไม่สุ่มลงให้ s2
        fb = create_fruitbasket_game('FB Lock', FruitBasketGame.MODE_SOLO, created_by=self.admin, year=2569)
        start_fruitbasket_round(fb)
        fb_tbl = fb.tables.first()
        self.assertEqual(set(fb_tbl.participants.values_list('user_id', flat=True)), {s0.pk, s1.pk})

        # ตอนนี้ s2 เพิ่ง login เข้ามาทีหลัง
        c_late.force_login(s2)

        px_st = c_late.get(reverse('activities:api_positionx_state', args=[px.pk])).json()
        self.assertTrue(px_st['waiting_next_game'])
        self.assertIsNone(px_st['active_table'])
        with self.assertRaises(ActivityError):
            submit_positionx_card(px, s2, 1)

        tl_st = c_late.get(reverse('activities:api_trophyline_state', args=[tl.pk])).json()
        self.assertTrue(tl_st['waiting_next_game'])
        self.assertIsNone(tl_st['active_table'])
        with self.assertRaises(ActivityError):
            submit_trophyline_number(tl, s2, 5, 25)

        fb_st = c_late.get(reverse('activities:api_fruitbasket_state', args=[fb.pk])).json()
        self.assertTrue(fb_st['waiting_next_game'])
        self.assertIsNone(fb_st['active_table'])
        with self.assertRaises(ActivityError):
            submit_fruitbasket_play(fb, s2, [fb_tbl.basket_queue[0]])

        # หมดเวลา countdown ใน Fruit Basket -> สุ่มลงเฉพาะ s0 และ s1 ที่ login ต้นเกม (ไม่รวม s2)
        submit_fruitbasket_play(fb, s0, [fb_tbl.basket_queue[0]])
        start_fruitbasket_countdown(fb)
        FruitBasketGame.objects.filter(pk=fb.pk).update(countdown_ends_at=timezone.now() - timedelta(seconds=1))
        enforce_res = c_late.get(reverse('activities:api_fruitbasket_state', args=[fb.pk])).json()
        self.assertTrue(enforce_res['waiting_next_game'])
        fb_tbl.refresh_from_db()
        r1 = fb_tbl.rounds_history[-1]
        self.assertEqual(len(r1['timeout_players']), 1)
        self.assertEqual(r1['timeout_players'][0]['user_id'], s1.pk)  # สุ่มลงเฉพาะ s1, ไม่รวม s2!

    def test_scoped_banter_chat_room_all_modes(self):
        # 1) โหมดเดี่ยว: คุยทั้งห้อง ผู้มาทีหลังส่งไม่ได้ และครูล้างแชทได้
        s0, s1, s2 = self.students[:3]
        s2.last_login = None
        s2.current_session_key = ''
        s2.save(update_fields=['last_login', 'current_session_key'])

        g_solo = create_fruitbasket_game('Solo Chat', FruitBasketGame.MODE_SOLO, created_by=self.admin, year=2569)
        start_fruitbasket_round(g_solo)

        c0 = Client()
        c0.force_login(s0)
        c1 = Client()
        c1.force_login(s1)
        c2 = Client()
        c2.force_login(s2)
        ac = Client()
        ac.force_login(self.admin)

        res0 = c0.post(
            reverse('activities:api_fruitbasket_team_chat', args=[g_solo.pk]),
            data=json.dumps({'message': 'ลงตะกร้า 4 กันเถอะ', 'is_signal': False}),
            content_type='application/json',
        )
        self.assertEqual(res0.status_code, 200)
        st1 = c1.get(reverse('activities:api_fruitbasket_state', args=[g_solo.pk])).json()
        self.assertEqual(len(st1['active_table']['room_chat']['messages']), 1)
        self.assertEqual(st1['active_table']['room_chat']['messages'][0]['user_id'], s0.pk)

        # s2 ไม่ได้ login ต้นเกม -> ส่งแชทเข้าห้องนี้ไม่ได้
        res_late = c2.post(
            reverse('activities:api_fruitbasket_team_chat', args=[g_solo.pk]),
            data=json.dumps({'message': 'ขอคุยด้วยคน'}),
            content_type='application/json',
        )
        self.assertEqual(res_late.status_code, 400)

        # ครูล้างแชท
        clr = ac.post(
            reverse('activities:api_fruitbasket_teacher_action', args=[g_solo.pk]),
            data=json.dumps({'action': 'clear_chat'}),
            content_type='application/json',
        ).json()
        self.assertEqual(len(clr['active_table']['room_chat']['messages']), 0)

        # 2) โหมดกลุ่ม แบบ ก (group_table): คุยเฉพาะกลุ่มเท่านั้น!
        _mark_logged_in(self.students)
        gs = create_group_session('Chat Groups', ActivityGroupSession.MODE_TEACHER, group_count=2, created_by=self.admin, year=2569)
        randomize_session_groups(gs)
        by_grp = {}
        for m in ActivityGroupMember.objects.filter(group__session=gs).select_related('user').order_by('group__number', 'user__camp1_code'):
            by_grp.setdefault(m.group_id, []).append(m.user)
        grp_ids = list(by_grp.keys())
        g1_u0, g1_u1 = by_grp[grp_ids[0]][0], by_grp[grp_ids[0]][1]
        g2_u0 = by_grp[grp_ids[1]][0]

        g_tbl = create_fruitbasket_game('Table Chat', FruitBasketGame.MODE_GROUP_TABLE, group_session=gs, created_by=self.admin, year=2569)
        start_fruitbasket_round(g_tbl)
        send_fruitbasket_team_message(g_tbl, g1_u0, 'แผนเฉพาะกลุ่ม 1 เท่านั้น!', is_signal=True)

        cg1 = Client()
        cg1.force_login(g1_u1)
        cg2 = Client()
        cg2.force_login(g2_u0)
        st_g1 = cg1.get(reverse('activities:api_fruitbasket_state', args=[g_tbl.pk])).json()
        st_g2 = cg2.get(reverse('activities:api_fruitbasket_state', args=[g_tbl.pk])).json()
        self.assertEqual(len(st_g1['active_table']['room_chat']['messages']), 1)
        self.assertEqual(st_g1['active_table']['room_chat']['messages'][0]['message'], 'แผนเฉพาะกลุ่ม 1 เท่านั้น!')
        self.assertEqual(len(st_g2['active_table']['room_chat']['messages']), 0)

        # 3) โหมดกลุ่ม แบบ ข (group_team): ใช้แชทส่วนตัวเฉพาะทีม room_chat ต้องเป็น None (ไม่รั่วไปจอครูหรือทีมอื่น)
        g_tm = create_fruitbasket_game('Team Chat Guard', FruitBasketGame.MODE_GROUP_TEAM, group_session=gs, created_by=self.admin, year=2569)
        start_fruitbasket_round(g_tm)
        send_fruitbasket_team_message(g_tm, g1_u0, 'ลับเฉพาะทีม 1')
        st_adm = ac.get(reverse('activities:api_fruitbasket_state', args=[g_tm.pk])).json()
        self.assertIsNone(st_adm['active_table']['room_chat'])


class ActivityGameStudioTestCase(TestCase):
    def setUp(self):
        self.setting = SystemSetting.get()
        self.setting.current_academic_year = 2569
        self.setting.save()
        self.admin = make_admin()
        self.s0 = make_student('69DS01', year=2569)
        self.s1 = make_student('69DS02', year=2569)
        self.s2 = make_student('69DS03', year=2569)
        _mark_logged_in([self.s0, self.s1])  # s2 ไม่ได้ login ต้นเกม

    def test_seeded_four_games_have_code_and_dynamic_menus(self):
        apps = {a.slug: a for a in ActivityGameApp.objects.all()}
        self.assertEqual(set(apps.keys()), {'masterlogic', 'positionx', 'trophyline', 'fruitbasket'})
        for slug, app in apps.items():
            self.assertEqual(app.engine_mode, ActivityGameApp.ENGINE_BUILTIN)
            self.assertIn('DSGame', app.staff_code)
            self.assertIn('DSGame', app.student_code)
            self.assertTrue(app.is_enabled)

        # ตรวจว่าโค้ดจำลองของทั้ง 4 เกมมีคลาส UI จริงครบถ้วน
        self.assertIn('ml-peg-btn', apps['masterlogic'].student_code)
        self.assertIn('hint-dot', apps['masterlogic'].student_code)
        self.assertIn('px-card', apps['positionx'].student_code)
        self.assertIn('px-slot-x', apps['positionx'].student_code)
        self.assertIn('tl-black-line', apps['trophyline'].student_code)
        self.assertIn('tl-trophy-badge', apps['trophyline'].student_code)
        self.assertIn('fb-open-basket', apps['fruitbasket'].student_code)
        self.assertIn('fb-hand-card', apps['fruitbasket'].student_code)

        ac = Client()
        ac.force_login(self.admin)
        settings_res = ac.get(reverse('activities:staff_game_settings'))
        self.assertEqual(settings_res.status_code, 200)
        html = settings_res.content.decode('utf-8')
        self.assertIn('MasterLogic', html)
        self.assertIn('Position X', html)
        self.assertIn('Trophy Line', html)
        self.assertIn('Fruit Basket', html)

        # หน้าตั้งค่าเกมหลักทั้ง 4 เกม (เช่น masterlogic) ต้องแสดงโครงสร้างเกมครบเหมือนหน้าเพิ่มเกมใหม่
        ml = apps['masterlogic']
        edit_res = ac.get(reverse('activities:staff_game_settings_edit', args=[ml.pk]))
        self.assertEqual(edit_res.status_code, 200)
        edit_html = edit_res.content.decode('utf-8')
        self.assertIn('id="customCodeCard"', edit_html)
        self.assertIn('id="txtStaffCode"', edit_html)
        self.assertIn('id="txtStudentCode"', edit_html)
        self.assertIn('id="simStaffFrame"', edit_html)
        self.assertIn('DSGame.onUpdate', edit_html)
        self.assertNotIn('js-custom-only', edit_html)

        # สลับ fruitbasket ไปใช้โค้ด Custom SDK แล้วเปิดดูต้องชี้ไป /play/fruitbasket/ และเปิดหน้าได้
        fb = apps['fruitbasket']
        fb.engine_mode = ActivityGameApp.ENGINE_CUSTOM
        fb.save(update_fields=['engine_mode'])
        from .models import invalidate_activity_badge_cache
        invalidate_activity_badge_cache(2569)

        c0 = Client()
        c0.force_login(self.s0)
        stu_res = c0.get(reverse('activities:student_groups'))
        self.assertIn('/activities/play/fruitbasket/', stu_res.content.decode('utf-8'))
        self.assertEqual(ac.get(reverse('activities:staff_custom_game', args=['fruitbasket'])).status_code, 200)
        self.assertEqual(c0.get(reverse('activities:student_custom_game', args=['fruitbasket'])).status_code, 200)

    def test_create_toggle_delete_restore_and_export_import(self):
        ac = Client()
        ac.force_login(self.admin)

        # 1) เพิ่มเกมใหม่ผ่านหน้า Edit / New
        create_res = ac.post(reverse('activities:staff_game_settings_new'), {
            'title': 'ทายเลขเด็ด',
            'slug': 'lucky-guess',
            'icon': 'bi-dice-5-fill',
            'color_class': 'text-success',
            'description': 'เกมใหม่จากช่องวางโค้ด',
            'rules_html': '<p>ทายเลข 1-10</p>',
            'engine_mode': 'custom',
            'supports_groups': 'on',
            'lock_latecomers': 'on',
            'enable_chat': 'on',
            'staff_code': '<div>Staff Lucky</div><script>DSGame.onUpdate(function(){});</script>',
            'student_code': '<div>Student Lucky</div><script>DSGame.onUpdate(function(){});</script>',
            'sort_order': '15',
            'is_enabled': 'on',
        })
        self.assertEqual(create_res.status_code, 302)
        new_app = ActivityGameApp.objects.get(slug='lucky-guess')

        c0 = Client()
        c0.force_login(self.s0)
        self.assertIn('/activities/play/lucky-guess/', c0.get(reverse('activities:student_groups')).content.decode('utf-8'))

        # 2) ปิดการใช้งานจากเมนู -> หายจากเมนูนักเรียนทันที
        ac.post(reverse('activities:staff_game_settings'), {'action': 'toggle', 'app_id': new_app.pk})
        self.assertNotIn('/activities/play/lucky-guess/', c0.get(reverse('activities:student_groups')).content.decode('utf-8'))

        # 3) Export JSON -> ลบเกม -> Import กลับมา
        exp_res = ac.get(reverse('activities:staff_game_settings_export', args=[new_app.pk]))
        self.assertEqual(exp_res.status_code, 200)
        exp_json = exp_res.content.decode('utf-8')
        ac.post(reverse('activities:staff_game_settings'), {'action': 'delete', 'app_id': new_app.pk})
        self.assertFalse(ActivityGameApp.objects.filter(slug='lucky-guess').exists())

        ac.post(reverse('activities:staff_game_settings'), {'action': 'import_json', 'json_text': exp_json})
        self.assertTrue(ActivityGameApp.objects.filter(slug='lucky-guess').exists())

        # 4) ลบเกม Built-in (trophyline) แล้วกด Restore คืนค่ากลับมา
        tl_app = ActivityGameApp.objects.get(slug='trophyline')
        ac.post(reverse('activities:staff_game_settings'), {'action': 'delete', 'app_id': tl_app.pk})
        self.assertFalse(ActivityGameApp.objects.filter(slug='trophyline').exists())
        ac.post(reverse('activities:staff_game_settings'), {'action': 'restore_builtins'})
        self.assertTrue(ActivityGameApp.objects.filter(slug='trophyline').exists())

    def test_custom_game_runtime_lock_secret_submissions_and_scoped_chat(self):
        ac = Client()
        ac.force_login(self.admin)
        c0 = Client()
        c0.force_login(self.s0)
        c1 = Client()
        c1.force_login(self.s1)
        c2 = Client()

        # สร้างเกม Custom แบบกลุ่มเพื่อทดสอบครบทั้งล็อกต้นเกม + secret state + blind submit + chat แยกกลุ่ม
        from .services_customgame import create_custom_game_session, save_activity_game_app
        app = save_activity_game_app(None, {
            'title': 'Custom SDK Test',
            'slug': 'custom-sdk-test',
            'engine_mode': ActivityGameApp.ENGINE_CUSTOM,
            'supports_groups': True,
            'lock_latecomers': True,
            'enable_chat': True,
            'staff_code': '<div>Staff</div>',
            'student_code': '<div>Stu</div>',
        }, user=self.admin)

        _mark_logged_in([self.s0, self.s1])
        gs = create_group_session('SDK Groups', ActivityGroupSession.MODE_TEACHER, group_count=2, created_by=self.admin, year=2569)
        g1, g2 = list(gs.groups.order_by('number'))
        ActivityGroupMember.objects.filter(session=gs, user=self.s0).update(group=g1)
        ActivityGroupMember.objects.filter(session=gs, user__in=[self.s1, self.s2]).update(group=g2)

        sess = create_custom_game_session(app, 'SDK Run 1', CustomGameSession.MODE_GROUP, group_session=gs, created_by=self.admin, year=2569)

        # เริ่มเกม -> ล็อกเฉพาะ s0, s1 (s2 ยังไม่ login ต้องถูกกันออก)
        st_start = ac.post(
            reverse('activities:api_custom_game_staff_action', args=[sess.pk]),
            data=json.dumps({'action': 'start_session'}),
            content_type='application/json',
        ).json()
        self.assertTrue(st_start['ok'])
        self.assertEqual({p['id'] for p in st_start['players']}, {self.s0.pk, self.s1.pk})

        # ครูตั้ง state สาธารณะ + state ลับเฉพาะครู
        ac.post(
            reverse('activities:api_custom_game_staff_action', args=[sess.pk]),
            data=json.dumps({
                'action': 'set_state',
                'publicState': {'phase': 'open'},
                'secretState': {'answer': 42},
            }),
            content_type='application/json',
        )

        # s2 เพิ่ง login ทีหลัง -> ต้องรอ และส่งคำตอบ/แชทไม่ได้
        c2.force_login(self.s2)
        st2 = c2.get(reverse('activities:api_custom_game_state', args=[sess.pk])).json()
        self.assertTrue(st2['waiting_next_game'])
        self.assertIsNone(st2['secret'])
        self.assertEqual(c2.post(
            reverse('activities:api_custom_game_submit', args=[sess.pk]),
            data=json.dumps({'payload': {'guess': 42}}),
            content_type='application/json',
        ).status_code, 400)

        # s0 ส่งคำตอบ & แชทเฉพาะกลุ่ม g1 -> s1 (กลุ่ม g2) ต้องไม่เห็น secret, ไม่เห็นคำตอบ s0, และไม่เห็นแชทกลุ่ม g1
        sub0 = c0.post(
            reverse('activities:api_custom_game_submit', args=[sess.pk]),
            data=json.dumps({'payload': {'guess': 77}}),
            content_type='application/json',
        ).json()
        self.assertTrue(sub0['ok'])
        self.assertIsNone(sub0['secret'])
        c0.post(
            reverse('activities:api_custom_game_chat', args=[sess.pk]),
            data=json.dumps({'message': 'คุยเฉพาะกลุ่ม 1'}),
            content_type='application/json',
        )

        st1 = c1.get(reverse('activities:api_custom_game_state', args=[sess.pk])).json()
        self.assertIsNone(st1['secret'])
        self.assertEqual(st1['submissions'], [])
        self.assertEqual(len(st1['chat']['messages']), 0)

        # หน้าครูเห็น secret และดึงคำตอบทั้งหมดได้
        st_adm = ac.post(
            reverse('activities:api_custom_game_staff_action', args=[sess.pk]),
            data=json.dumps({'action': 'get_submissions'}),
            content_type='application/json',
        ).json()
        self.assertEqual(len(st_adm['submissions']), 1)
        self.assertEqual(st_adm['submissions'][0]['payload']['guess'], 77)
        adm_state = ac.get(reverse('activities:api_custom_game_state', args=[sess.pk])).json()
        self.assertEqual(adm_state['secret'], {'answer': 42})



class Track2ActivitiesRegressionTests(TestCase):
    def setUp(self):
        setting = SystemSetting.get()
        setting.current_academic_year = 2569
        setting.save()
        self.admin = make_admin()
        self.stu = make_student('69DS21', year=2569)
        self.alumni = make_student('68DS21', year=2568)

    def test_student_lobby_access_and_rendering(self):
        gs = create_group_session(
            title='กลุ่ม Lobby', mode=ActivityGroupSession.MODE_SELF, group_count=3,
            created_by=self.admin, year=2569,
        )
        gs.status = ActivityGroupSession.STATUS_OPEN
        gs.save(update_fields=['status'])
        ml = create_masterlogic_game(
            title='MG Lobby', mode=MasterLogicGame.MODE_SOLO, slots=4,
            available_colors=list(MASTERLOGIC_ALL_KEYS[:6]), created_by=self.admin, year=2569,
        )
        ml.status = MasterLogicGame.STATUS_PLAYING
        ml.save(update_fields=['status'])

        mc = Client()
        mc.force_login(self.stu)
        resp = mc.get(reverse('activities:student_lobby'))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode('utf-8')
        self.assertIn('ศูนย์รวมกิจกรรม', html)
        self.assertIn('กลุ่ม Lobby', html)
        self.assertIn('MG Lobby', html)

        # นักเรียนรุ่นเก่าต้องถูกปฏิเสธ (403)
        ac_old = Client()
        ac_old.force_login(self.alumni)
        self.assertEqual(ac_old.get(reverse('activities:student_lobby')).status_code, 403)

    def test_logged_in_today_and_disabled_builtin_excluded_from_badge(self):
        from django.core.cache import cache
        from .helpers import get_logged_in_today_students_qs, is_student_logged_in_today

        self.stu.last_login = timezone.now()
        self.stu.save(update_fields=['last_login'])
        old_stu = make_student('69DS22', year=2569)
        old_stu.last_login = timezone.now() - timedelta(days=2)
        old_stu.save(update_fields=['last_login'])

        self.assertTrue(is_student_logged_in_today(self.stu))
        self.assertFalse(is_student_logged_in_today(old_stu))
        today_ids = set(get_logged_in_today_students_qs(2569).values_list('pk', flat=True))
        self.assertIn(self.stu.pk, today_ids)
        self.assertNotIn(old_stu.pk, today_ids)

        create_masterlogic_game(
            title='MG Active', mode=MasterLogicGame.MODE_SOLO, slots=4,
            available_colors=list(MASTERLOGIC_ALL_KEYS[:6]), created_by=self.admin, year=2569,
        )
        app, _ = ActivityGameApp.objects.get_or_create(
            slug='masterlogic',
            defaults={
                'title': 'MasterLogic',
                'builtin_key': 'masterlogic',
                'engine_mode': ActivityGameApp.ENGINE_BUILTIN,
                'is_enabled': True,
            },
        )
        app.is_enabled = True
        app.save(update_fields=['is_enabled'])
        cache.clear()

        mc = Client()
        mc.force_login(self.stu)
        resp_on = mc.get(reverse('activities:student_lobby'))
        self.assertEqual(resp_on.context['active_activities_count'], 1)

        app.is_enabled = False
        app.save(update_fields=['is_enabled'])
        cache.clear()
        resp_off = mc.get(reverse('activities:student_lobby'))
        self.assertEqual(resp_off.context['active_activities_count'], 0)

    def test_teacher_year_and_group_session_preselection(self):
        gs68 = create_group_session(
            title='กลุ่ม 2568', mode=ActivityGroupSession.MODE_TEACHER, group_count=3,
            created_by=self.admin, year=2568,
        )
        create_masterlogic_game(
            title='MG 2568', mode=MasterLogicGame.MODE_GROUP, slots=4,
            available_colors=list(MASTERLOGIC_ALL_KEYS[:6]), group_session=gs68, created_by=self.admin, year=2568,
        )
        gs69 = create_group_session(
            title='กลุ่ม 2569', mode=ActivityGroupSession.MODE_TEACHER, group_count=3,
            created_by=self.admin, year=2569,
        )
        create_masterlogic_game(
            title='MG 2569', mode=MasterLogicGame.MODE_SOLO, slots=4,
            available_colors=list(MASTERLOGIC_ALL_KEYS[:6]), created_by=self.admin, year=2569,
        )

        ac = Client()
        ac.force_login(self.admin)

        r68 = ac.get(reverse('activities:staff_masterlogic') + '?year=2568')
        self.assertEqual(r68.status_code, 200)
        self.assertEqual(r68.context['academic_year'], 2568)
        self.assertIn('MG 2568', r68.content.decode('utf-8'))
        self.assertNotIn('MG 2569', r68.content.decode('utf-8'))

        r_pre = ac.get(reverse('activities:staff_masterlogic') + f'?group_session={gs69.pk}')
        self.assertEqual(r_pre.status_code, 200)
        self.assertEqual(r_pre.context['preselected_group_session_id'], gs69.pk)


class PackageAAndSDKv2Tests(TestCase):
    def setUp(self):
        self.setting = SystemSetting.get()
        self.setting.current_academic_year = 2569
        self.setting.save()
        self.admin = make_admin()
        self.s0 = make_student('69DS01', year=2569)
        self.s1 = make_student('69DS02', year=2569)
        self.s2 = make_student('69DS03', year=2569)
        self.old_stu = make_student('68DS09', year=2568)
        _mark_logged_in([self.s0, self.s1])

    def test_package_a_import_guards_limits_access_and_cache_invalidation(self):
        from .helpers import get_logged_in_today_students_qs
        from .services_customgame import create_custom_game_session, save_activity_game_app, start_custom_game_session
        from .views import _is_builtin_enabled

        ac = Client()
        ac.force_login(self.admin)

        # 1) Non-UTF-8 .dsgame.json must NOT crash with HTTP 500
        bad_bytes = SimpleUploadedFile('bad.dsgame.json', b'\xff\xfe\xfa\x80', content_type='application/json')
        r_bad = ac.post(reverse('activities:staff_game_settings'), {'action': 'import_json', 'json_file': bad_bytes}, follow=True)
        self.assertEqual(r_bad.status_code, 200)
        self.assertIn('UTF-8', r_bad.content.decode('utf-8'))

        # Oversized .dsgame.json (> 1 MB) must be rejected cleanly
        big_bytes = SimpleUploadedFile('big.dsgame.json', b'a' * (1024 * 1024 + 5), content_type='application/json')
        r_big = ac.post(reverse('activities:staff_game_settings'), {'action': 'import_json', 'json_file': big_bytes}, follow=True)
        self.assertEqual(r_big.status_code, 200)
        self.assertIn('ใหญ่เกินกำหนด', r_big.content.decode('utf-8'))

        # Oversized staff_code (> 512 KB) must raise ActivityError
        with self.assertRaises(ActivityError):
            save_activity_game_app(None, {
                'title': 'Too Big Code',
                'slug': 'too-big-code',
                'staff_code': 'x' * (512 * 1024 + 1),
            }, user=self.admin)

        # 2) Subquery get_logged_in_today_students_qs returns only current year logged-in students
        logged_ids = set(get_logged_in_today_students_qs(2569).values_list('pk', flat=True))
        self.assertEqual(logged_ids, {self.s0.pk, self.s1.pk})

        # 3) _check_teacher_or_current_student_api denies non-current student with 403
        app = save_activity_game_app(None, {
            'title': 'Guard App',
            'slug': 'guard-app',
            'engine_mode': ActivityGameApp.ENGINE_CUSTOM,
            'staff_code': '<div>S</div>',
            'student_code': '<div>U</div>',
        }, user=self.admin)
        sess = create_custom_game_session(app, 'Guard Run', CustomGameSession.MODE_SOLO, created_by=self.admin, year=2569)
        start_custom_game_session(sess)

        old_c = Client()
        old_c.force_login(self.old_stu)
        r_denied = old_c.get(reverse('activities:api_custom_game_state', args=[sess.pk]))
        self.assertEqual(r_denied.status_code, 403)

        # 4) Oversized publicState (> 256 KB) rejected with 400
        r_big_state = ac.post(
            reverse('activities:api_custom_game_staff_action', args=[sess.pk]),
            data=json.dumps({'action': 'set_state', 'publicState': {'blob': 'z' * (260 * 1024)}}),
            content_type='application/json',
        )
        self.assertEqual(r_big_state.status_code, 400)

        # 5) LocMemCache: throttle on submit/chat & immediate cache invalidation on toggle
        with override_settings(CACHES={
            'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'act-pkg-a-test'},
        }):
            cache.clear()
            c0 = Client()
            c0.force_login(self.s0)
            self.assertEqual(c0.post(
                reverse('activities:api_custom_game_submit', args=[sess.pk]),
                data=json.dumps({'payload': {'v': 1}}),
                content_type='application/json',
            ).status_code, 200)
            r_fast_sub = c0.post(
                reverse('activities:api_custom_game_submit', args=[sess.pk]),
                data=json.dumps({'payload': {'v': 2}}),
                content_type='application/json',
            )
            self.assertEqual(r_fast_sub.status_code, 400)
            self.assertIn('ถี่เกินไป', r_fast_sub.json()['error'])

            self.assertEqual(c0.post(
                reverse('activities:api_custom_game_chat', args=[sess.pk]),
                data=json.dumps({'message': 'hi'}),
                content_type='application/json',
            ).status_code, 200)
            r_fast_chat = c0.post(
                reverse('activities:api_custom_game_chat', args=[sess.pk]),
                data=json.dumps({'message': 'hi again'}),
                content_type='application/json',
            )
            self.assertEqual(r_fast_chat.status_code, 400)

            ml_app = ActivityGameApp.objects.get(builtin_key='masterlogic')
            self.assertTrue(_is_builtin_enabled('masterlogic'))
            ac.post(reverse('activities:staff_game_settings'), {'action': 'toggle', 'app_id': ml_app.pk})
            self.assertFalse(_is_builtin_enabled('masterlogic'))
            ac.post(reverse('activities:staff_game_settings'), {'action': 'toggle', 'app_id': ml_app.pk})
            self.assertTrue(_is_builtin_enabled('masterlogic'))
            cache.clear()

    def test_sdk_v2_private_states_actions_scores_auto_close_and_export(self):
        from .models import CustomGameScore
        from .services_customgame import create_custom_game_session, save_activity_game_app

        ac = Client()
        ac.force_login(self.admin)
        c0 = Client()
        c0.force_login(self.s0)
        c1 = Client()
        c1.force_login(self.s1)
        c2 = Client()

        app = save_activity_game_app(None, {
            'title': 'SDK v2 Card Game',
            'slug': 'sdk-v2-cards',
            'engine_mode': ActivityGameApp.ENGINE_CUSTOM,
            'supports_groups': True,
            'lock_latecomers': True,
            'enable_chat': True,
            'staff_code': '<div>Staff v2</div>',
            'student_code': '<div>Student v2</div>',
        }, user=self.admin)
        self.assertEqual(app.sdk_version, 2)

        # Export includes sdk_version
        exp_data = json.loads(ac.get(reverse('activities:staff_game_settings_export', args=[app.pk])).content.decode('utf-8'))
        self.assertEqual(exp_data['sdk_version'], 2)

        sess = create_custom_game_session(app, 'V2 Match 1', CustomGameSession.MODE_SOLO, created_by=self.admin, year=2569)
        ac.post(
            reverse('activities:api_custom_game_staff_action', args=[sess.pk]),
            data=json.dumps({'action': 'start_session'}),
            content_type='application/json',
        )

        # 1) Per-player private states (s0 & s1 isolated; latecomer s2 gets None; teacher sees all)
        r_ps = ac.post(
            reverse('activities:api_custom_game_staff_action', args=[sess.pk]),
            data=json.dumps({
                'action': 'set_players_state',
                'states': {str(self.s0.pk): {'hand': ['A', 'K']}, str(self.s1.pk): {'hand': ['2', '3']}},
            }),
            content_type='application/json',
        ).json()
        self.assertTrue(r_ps['ok'])
        self.assertEqual(r_ps['sdk_version'], 2)
        self.assertIn(str(self.s0.pk), r_ps['playerStates'])

        st0 = c0.get(reverse('activities:api_custom_game_state', args=[sess.pk])).json()
        self.assertEqual(st0['myPrivate'], {'hand': ['A', 'K']})
        self.assertIsNone(st0['playerStates'])

        st1 = c1.get(reverse('activities:api_custom_game_state', args=[sess.pk])).json()
        self.assertEqual(st1['myPrivate'], {'hand': ['2', '3']})
        self.assertIsNone(st1['playerStates'])

        c2.force_login(self.s2)
        st2 = c2.get(reverse('activities:api_custom_game_state', args=[sess.pk])).json()
        self.assertTrue(st2['waiting_next_game'])
        self.assertIsNone(st2['myPrivate'])

        # 2) Multi-action per round (append-only, isolated per student, sinceId filtering, clear)
        a1 = c0.post(
            reverse('activities:api_custom_game_action', args=[sess.pk]),
            data=json.dumps({'actionType': 'play_card', 'payload': {'card': 'A'}}),
            content_type='application/json',
        ).json()
        self.assertTrue(a1['ok'])
        a2 = c0.post(
            reverse('activities:api_custom_game_action', args=[sess.pk]),
            data=json.dumps({'actionType': 'play_card', 'payload': {'card': 'K'}}),
            content_type='application/json',
        ).json()
        self.assertTrue(a2['ok'])
        self.assertEqual(len(a2['myActions']), 2)
        self.assertEqual(a2['actionCount'], 2)

        # s1 does not see s0's actions
        st1_after = c1.get(reverse('activities:api_custom_game_state', args=[sess.pk])).json()
        self.assertEqual(st1_after['myActions'], [])
        self.assertEqual(st1_after['actions'], [])

        # Teacher get_actions + sinceId
        all_acts = ac.post(
            reverse('activities:api_custom_game_staff_action', args=[sess.pk]),
            data=json.dumps({'action': 'get_actions'}),
            content_type='application/json',
        ).json()['actions']
        self.assertEqual([x['payload']['card'] for x in all_acts], ['A', 'K'])
        first_id = all_acts[0]['id']
        inc_acts = ac.post(
            reverse('activities:api_custom_game_staff_action', args=[sess.pk]),
            data=json.dumps({'action': 'get_actions', 'sinceId': first_id}),
            content_type='application/json',
        ).json()['actions']
        self.assertEqual([x['payload']['card'] for x in inc_acts], ['K'])

        # Clear actions
        ac.post(
            reverse('activities:api_custom_game_staff_action', args=[sess.pk]),
            data=json.dumps({'action': 'clear_actions'}),
            content_type='application/json',
        )
        self.assertEqual(ac.post(
            reverse('activities:api_custom_game_staff_action', args=[sess.pk]),
            data=json.dumps({'action': 'get_actions'}),
            content_type='application/json',
        ).json()['actions'], [])

        # 3) Persistent scores & leaderboard
        ac.post(
            reverse('activities:api_custom_game_staff_action', args=[sess.pk]),
            data=json.dumps({'action': 'add_scores', 'updates': {str(self.s0.pk): 10, str(self.s1.pk): 25}}),
            content_type='application/json',
        )
        ac.post(
            reverse('activities:api_custom_game_staff_action', args=[sess.pk]),
            data=json.dumps({'action': 'add_scores', 'updates': [{'user_id': self.s0.pk, 'delta': 5}]}),
            content_type='application/json',
        )
        self.assertEqual(CustomGameScore.objects.get(session=sess, user=self.s0).score, 15.0)
        st0_lb = c0.get(reverse('activities:api_custom_game_state', args=[sess.pk])).json()['leaderboard']
        self.assertEqual([r['user_id'] for r in st0_lb], [self.s1.pk, self.s0.pk])
        self.assertFalse(st0_lb[0]['is_me'])
        self.assertTrue(st0_lb[1]['is_me'])

        ac.post(
            reverse('activities:api_custom_game_staff_action', args=[sess.pk]),
            data=json.dumps({'action': 'reset_scores'}),
            content_type='application/json',
        )
        self.assertEqual(CustomGameScore.objects.filter(session=sess).count(), 0)

        # 4) Server-side countdown auto-close + automatic unlock on round advance
        CustomGameSession.objects.filter(pk=sess.pk).update(
            countdown_ends_at=timezone.now() - timedelta(seconds=2),
            round_locked=False,
        )
        polled = c0.get(reverse('activities:api_custom_game_state', args=[sess.pk])).json()
        self.assertTrue(polled['session']['round_locked'])
        self.assertFalse(polled['session']['countdown_active'])

        # Locked round rejects both submit and send_action
        self.assertEqual(c0.post(
            reverse('activities:api_custom_game_submit', args=[sess.pk]),
            data=json.dumps({'payload': {'ans': 1}}),
            content_type='application/json',
        ).status_code, 400)
        self.assertEqual(c0.post(
            reverse('activities:api_custom_game_action', args=[sess.pk]),
            data=json.dumps({'actionType': 'play', 'payload': {}}),
            content_type='application/json',
        ).status_code, 400)

        # Advancing currentRound unlocks round_locked automatically
        r_next = ac.post(
            reverse('activities:api_custom_game_staff_action', args=[sess.pk]),
            data=json.dumps({'action': 'set_state', 'currentRound': 2}),
            content_type='application/json',
        ).json()
        self.assertEqual(r_next['session']['current_round'], 2)
        self.assertFalse(r_next['session']['round_locked'])
        self.assertEqual(c0.post(
            reverse('activities:api_custom_game_action', args=[sess.pk]),
            data=json.dumps({'actionType': 'play', 'payload': {'round2': True}}),
            content_type='application/json',
        ).status_code, 200)

    def test_fruitbasket_hidden_scoreboard_rounds_history(self):
        from .models import FruitBasketGame, FruitBasketParticipant, FruitBasketTable
        from .services_fruitbasket import _serialize_fruitbasket_table

        setting = SystemSetting.get()
        yr = setting.current_academic_year
        yy = f'{yr % 100:02d}'
        u1 = User.objects.create_user(f'{yy}DS91', 'pw1234', role=User.ROLE_MEMBER, academic_year=yr, is_first_login=False)
        game = FruitBasketGame.objects.create(
            title='FB Hidden History', academic_year=yr, mode=FruitBasketGame.MODE_SOLO,
            show_scoreboard_to_students=False,
        )
        tbl = FruitBasketTable.objects.create(game=game)
        p1 = FruitBasketParticipant.objects.create(table=tbl, user=u1)
        tbl.rounds_history = [{
            'round': 1,
            'open_baskets': ['apple'],
            'baskets': [{'fruit': 'apple', 'players': [{'participant_id': p1.pk, 'points_earned': 7}]}],
        }]
        tbl.save(update_fields=['rounds_history'])

        data = _serialize_fruitbasket_table(
            tbl, game, viewer_user=u1, viewer_participant=p1, is_teacher=False, show_scoreboard=False,
        )
        self.assertEqual(len(data['rounds_history']), 1)
        self.assertEqual(data['rounds_history'][0]['round_number'], 1)
        self.assertEqual(data['rounds_history'][0]['my_points'], 7)
