"""
Business logic สำหรับเกม Trophy Line:
- เล่นทั้งหมด 3 รอบ โดยครูเปิด/ปิดทีละรอบให้ครบ 3 รอบก่อนจึงกดเฉลยทีละรอบได้
- ครูสามารถกดจับเวลานับถอยหลัง 30 วินาทีในแต่ละรอบ (หรือไม่กดก็ได้) เมื่อหมดเวลาจะปิดรอบอัตโนมัติทันที โดยไม่สุ่มตัวเลขให้ผู้ที่ไม่ส่ง (ถือว่าสละสิทธิ์อดลุ้นรอบนั้น)
- ผู้เล่นเลือก 2 ตัวเลขต่อรอบ แบ่งเป็น 2 ฝั่งชัดเจน (ฝั่งซ้าย 1..a/2 และ ฝั่งขวา a/2+1..a, ค่าเริ่มต้น a=80)
- เลขที่ซ้ำกันในรอบนั้นไม่นำมาจัดเรียงเพื่อรับถ้วย แต่ไม่ตัดออกจากกระดาน (ยังคงเลือกได้ในรอบถัดไป)
- ไม่ตัดหัว-ท้ายทั้ง 3 รอบ, หมุดตรงกลาง (1-2 ตัว) ไม่มีคะแนนและไม่ถูกตัดออกจากกระดาน
- ตัดเฉพาะหมุดบนเส้นที่ไม่ได้ถ้วยและไม่ใช่ตำแหน่งตรงกลางออกจากกระดานหลังปิดรอบ (หากเจ้าของพลาดส่งเลขที่ถูกตัดหรือเลขเดิมของตน จะถูกลบทิ้งตอนปิดรอบ)
- แสดงผลเป็นเส้นตรงสีดำ พร้อมหมุดสีฟ้าสว่าง และแจกถ้วยรางวัลเว้นทุก 1 หมุดทั้ง 3 รอบ (รอบ 1 ทองแดง=2, รอบ 2 เงิน=4, รอบ 3 ทอง=5 คะแนน)
- หากได้ถ้วยชนิดเดียวกัน 2 ใบในรอบเดียวกัน นำคะแนนถ้วยนั้น ×2 (ทองแดง 8, เงิน 16, ทอง 20) และหากสะสมครบ ≥ 3 ถ้วย รับโบนัสเพิ่ม +10 คะแนน
"""
from collections import Counter
from datetime import timedelta
import random

TROPHYLINE_ROUND_POINTS = {1: 2, 2: 4, 3: 5}
TROPHYLINE_DOUBLE_MULTIPLIER = 2
TROPHYLINE_DOUBLE_BONUS = {1: 4, 2: 8, 3: 10}
TROPHYLINE_THREE_TROPHY_BONUS = 10
TROPHYLINE_ROUND_TROPHY_GAPS = {1: 1, 2: 1, 3: 1}
TROPHYLINE_COUNTDOWN_SECONDS = 30

from django.db import transaction
from django.utils import timezone

from .helpers import (
    get_active_session_keys,
    get_current_students_qs,
    get_current_year,
    get_logged_in_today_students_qs,
    get_today_login_bounds,
    is_current_student,
    is_student_logged_in_today,
    next_series_title,
    student_display_dict,
)
from .models import (
    ActivityGroupMember,
    ActivityGroupSession,
    TrophyLineGame,
    TrophyLineSubmission,
    TrophyLineTable,
    invalidate_activity_badge_cache,
)
from .services_groups import ActivityError


def compute_trophy_positions(count, round_number=None):
    """คืนตำแหน่งจุดกลางและตำแหน่งวางถ้วยรางวัล (0-indexed; ตรงกลางไม่มีคะแนนในทุกรอบ)
    - ถ้าไม่ระบุ round_number: คืนเฉพาะถ้วยฐาน 2 ใบขนาบตรงกลาง
    - ทุกรอบ (1, 2, 3): เว้นทุก 1 หมุด (step=2) จากถ้วยฐานออกไปซ้าย-ขวาจนสุดเส้น
    """
    n = int(count)
    if n < 3:
        return {
            'center_indices': list(range(n)),
            'trophy_indices': [],
            'has_winners': False,
        }
    if n % 2 == 1:
        mid = n // 2
        center = [mid]
        base_l, base_r = mid - 1, mid + 1
    else:
        ml = (n // 2) - 1
        mr = n // 2
        center = [ml, mr]
        base_l, base_r = ml - 1, mr + 1

    if round_number is None:
        trophies = [base_l, base_r]
    else:
        gap = TROPHYLINE_ROUND_TROPHY_GAPS.get(int(round_number), 1)
        step = gap + 1
        trophies = []
        i = base_l
        while i >= 0:
            trophies.append(i)
            i -= step
        i = base_r
        while i < n:
            trophies.append(i)
            i += step
        trophies.sort()

    return {
        'center_indices': center,
        'trophy_indices': trophies,
        'has_winners': len(trophies) > 0,
    }


def get_trophyline_split(min_number, max_number):
    """แบ่งช่วงตัวเลขออกเป็น 2 ฝั่งชัดเจน: ฝั่งซ้าย [min..mid] และ ฝั่งขวา [mid+1..max]"""
    lo = int(min_number)
    hi = int(max_number)
    mid_split = (lo + hi) // 2
    return {
        'left_min': lo,
        'left_max': mid_split,
        'right_min': mid_split + 1,
        'right_max': hi,
    }


def analyze_trophyline_range(player_count, min_number, max_number):
    """
    คำนวณและคาดการณ์ความเป็นไปได้ในการเล่น 3 รอบแบบลงรอบละ 2 ตัวเลขแยก 2 ฝั่ง (1..a/2 และ a/2+1..a):
    - ตัดเฉพาะตัวเลขที่ซ้ำกันออกข้ามรอบ
    - รอบที่ 1 และ 2 ตัดเลขลำดับแรกและลำดับสุดท้ายออกหลังเรียงลำดับ
    - รอบที่ 3 ไม่ตัดหัว-ท้าย และต้องเหลืออย่างน้อย 3 เข็มจึงจะได้ผู้ชนะ 2 คน
    """
    n = max(1, int(player_count))
    lo = int(min_number)
    hi = int(max_number)
    rec_min = 1
    rec_max = max(20, int(round(n * 1.6)))

    if hi <= lo:
        return {
            'valid': False,
            'player_count': n,
            'range_size': 0,
            'expected_unique': 0.0,
            'expected_duplicates': float(n),
            'collision_rate_pct': 100.0,
            'win_prob_pct': 0.0,
            'round3_expected_available': 0.0,
            'round3_expected_pins': 0.0,
            'recommended_min': rec_min,
            'recommended_max': rec_max,
            'level': 'danger',
            'headline': 'ช่วงตัวเลขไม่ถูกต้อง (ตัวเลขสูงสุดต้องมากกว่าตัวเลขต่ำสุด)',
            'detail': f'แนะนำให้ตั้งช่วงเป็น {rec_min} – {rec_max} สำหรับผู้เล่น {n} คน (ฝั่งละ ~{rec_max // 2} ตัว)',
        }

    r_size = hi - lo + 1
    split = get_trophyline_split(lo, hi)
    h_left = max(1, split['left_max'] - split['left_min'] + 1)
    h_right = max(1, split['right_max'] - split['right_min'] + 1)

    if n < 2:
        return {
            'valid': True,
            'player_count': n,
            'range_size': r_size,
            'expected_unique': float(n * 2),
            'expected_duplicates': 0.0,
            'collision_rate_pct': 0.0,
            'win_prob_pct': 0.0,
            'round3_expected_available': float(r_size),
            'round3_expected_pins': float(n * 2),
            'recommended_min': rec_min,
            'recommended_max': rec_max,
            'level': 'danger',
            'headline': f'ผู้เล่นมีเพียง {n} คน — ไม่สามารถแข่งขันวางถ้วยได้',
            'detail': 'เกม Trophy Line ต้องมีตัวเลขที่ไม่ซ้ำกันอย่างน้อย 3 ตัวในรอบที่ 3 จึงจะเกิดผู้ชนะ 2 คน',
        }

    p_u_left = ((h_left - 1) / h_left) ** (n - 1) if h_left > 1 else 0.0
    p_u_right = ((h_right - 1) / h_right) ** (n - 1) if h_right > 1 else 0.0
    exp_unique = round(n * p_u_left + n * p_u_right, 1)
    exp_dup = round((n * 2) - exp_unique, 1)
    collision_pct = round((1.0 - (p_u_left + p_u_right) / 2.0) * 100.0, 1)

    # จำลองการเล่น 3 รอบ (ตัวซ้ำไม่ตัดออก, ทุกรอบเว้น 1 หมุด, ตัดเฉพาะหมุดที่ไม่ได้ถ้วยและไม่ใช่ตรงกลาง)
    rng = random.Random(42)
    trials = 200
    r3_wins = 0
    sum_pins = {1: 0, 2: 0, 3: 0}
    sum_avail = {1: 0, 2: 0, 3: 0}
    for _ in range(trials):
        removed_l = set()
        removed_r = set()
        own = [set() for _ in range(n)]
        for rnd in (1, 2, 3):
            av_l = [x for x in range(h_left) if x not in removed_l]
            av_r = [x for x in range(h_left, h_left + h_right) if x not in removed_r]
            sum_avail[rnd] += (len(av_l) + len(av_r))
            picks = []
            for u in range(n):
                cl = [x for x in av_l if x not in own[u]] or av_l
                cr = [x for x in av_r if x not in own[u]] or av_r
                if not cl or not cr:
                    continue
                n1, n2 = rng.choice(cl), rng.choice(cr)
                picks.append((u, n1))
                picks.append((u, n2))
            freq = Counter(num for _, num in picks)
            surv = sorted(
                [(u, num) for u, num in picks if freq[num] == 1 and num not in own[u]],
                key=lambda item: item[1],
            )
            for u, num in picks:
                own[u].add(num)
            pos = compute_trophy_positions(len(surv), round_number=rnd)
            t_set = set(pos['trophy_indices'])
            c_set = set(pos['center_indices'])
            sum_pins[rnd] += len(surv)
            for idx, (_, num) in enumerate(surv):
                if idx not in t_set and idx not in c_set:
                    if num < h_left:
                        removed_l.add(num)
                    else:
                        removed_r.add(num)
            if rnd == 3 and pos['has_winners']:
                r3_wins += 1

    exp_r1_pins = round(sum_pins[1] / trials, 1)
    exp_r2_pins = round(sum_pins[2] / trials, 1)
    exp_r3_pins = round(sum_pins[3] / trials, 1)
    exp_r2_avail = round(sum_avail[2] / trials, 1)
    exp_r3_avail = round(sum_avail[3] / trials, 1)
    win_prob = round((r3_wins / trials) * 100.0, 1)

    sim_note = (
        f'แบ่ง 2 ฝั่ง ({split["left_min"]}–{split["left_max"]} และ {split["right_min"]}–{split["right_max"]}) · '
        f'รอบ 1 เหลือ ~{exp_r1_pins} หมุด · '
        f'รอบ 2 เหลือเลือกได้ ~{exp_r2_avail} ตัว (~{exp_r2_pins} หมุด) · '
        f'รอบ 3 เหลือเลือกได้ ~{exp_r3_avail} ตัว (~{exp_r3_pins} หมุด)'
    )

    if r_size < 2 or exp_r3_pins < 3.0 or win_prob < 75.0:
        level = 'danger'
        headline = f'ช่วงตัวเลขแคบเกินไป! (โอกาสได้ผู้ชนะรอบ 3 เพียง {win_prob}%)'
        detail = (
            f'ช่วง {lo}–{hi} มีตัวเลขรวม {r_size} ตัว สำหรับ {n} คน (คนละ 2 ตัวเลข/รอบ) อาจชนซ้ำหมดก่อนจบรอบ 3 '
            f'({sim_note}) แนะนำขยายช่วงเป็น {rec_min}–{rec_max}'
        )
    elif win_prob < 95.0 or exp_r3_avail < n * 0.6:
        level = 'warning'
        headline = f'ช่วงตัวเลขตึงตัวในรอบ 3 — โอกาสมีผู้ชนะ {win_prob}% (ชนซ้ำสูง)'
        detail = (
            f'มี {r_size} ตัวเลขสำหรับ {n} คน (คนละ 2 ตัวเลข/รอบ) รอบ 3 อาจเหลือตัวเลือกน้อยลงมาก '
            f'({sim_note}) แนะนำช่วง {rec_min}–{rec_max}'
        )
    elif r_size > max(240, n * 10):
        level = 'warning'
        headline = f'ช่วงตัวเลขกว้างมาก — โอกาสเลขซ้ำต่ำ ({collision_pct}%)'
        detail = (
            f'มี {r_size} ตัวเลขสำหรับ {n} คน แทบไม่มีเลขชนซ้ำถูกคัดออก ({sim_note}) '
            f'หากอยากให้ลุ้นตัดเลขซ้ำมากขึ้น แนะนำช่วง {rec_min}–{rec_max}'
        )
    else:
        level = 'success'
        headline = f'ช่วงตัวเลขเหมาะสมและสนุกสำหรับเล่น 3 รอบ (โอกาสมีผู้ชนะรอบ 3: {win_prob}%)'
        detail = (
            f'มี {r_size} ตัวเลขสำหรับ {n} คน (ลงคนละ 2 ตัวเลขแยก 2 ฝั่ง) '
            f'{sim_note} ลุ้นสนุกและยุติธรรมครบทั้ง 3 รอบ'
        )

    return {
        'valid': True,
        'player_count': n,
        'range_size': r_size,
        'expected_unique': exp_unique,
        'expected_duplicates': exp_dup,
        'collision_rate_pct': collision_pct,
        'win_prob_pct': win_prob,
        'round3_expected_available': exp_r3_avail,
        'round3_expected_pins': exp_r3_pins,
        'recommended_min': rec_min,
        'recommended_max': rec_max,
        'level': level,
        'headline': headline,
        'detail': detail,
    }


def recommended_trophyline_defaults(mode, player_count=None, group_session=None, year=None, min_number=None, max_number=None):
    yr = int(year or get_current_year())
    if player_count is None:
        if mode == TrophyLineGame.MODE_GROUP and group_session is not None:
            counts = [
                ActivityGroupMember.objects.filter(session=group_session, group=g).count()
                for g in group_session.groups.all()
            ]
            non_empty = [c for c in counts if c > 0]
            player_count = max(non_empty) if non_empty else 10
        else:
            player_count = get_current_students_qs(yr).count()
    player_count = max(1, int(player_count))

    rec_min = 1
    rec_max = max(20, int(round(player_count * 1.6)))
    eff_min = rec_min if min_number is None else int(min_number)
    eff_max = rec_max if max_number is None else int(max_number)
    analysis = analyze_trophyline_range(player_count, eff_min, eff_max)
    return {
        'mode': mode,
        'player_count': player_count,
        'min_number': rec_min,
        'max_number': rec_max,
        'analysis': analysis,
    }


def create_trophyline_game(
    title,
    mode,
    min_number=1,
    max_number=80,
    show_scoreboard_to_students=False,
    group_session=None,
    created_by=None,
    year=None,
):
    yr = int(year or get_current_year())
    title = (title or '').strip() or next_series_title(TrophyLineGame, 'TL', yr)
    if mode not in (TrophyLineGame.MODE_SOLO, TrophyLineGame.MODE_GROUP):
        raise ActivityError('โหมดการเล่นไม่ถูกต้อง')
    try:
        min_number = int(min_number)
        max_number = int(max_number)
    except (TypeError, ValueError):
        raise ActivityError('ช่วงตัวเลขต้องเป็นจำนวนเต็ม')
    if max_number <= min_number:
        raise ActivityError('ตัวเลขสูงสุดต้องมากกว่าตัวเลขต่ำสุด')

    if mode == TrophyLineGame.MODE_GROUP:
        if not group_session or not isinstance(group_session, ActivityGroupSession):
            raise ActivityError('โหมดเล่นแบบกลุ่มต้องเลือกชุดจับกลุ่มก่อน')
        if not ActivityGroupMember.objects.filter(session=group_session).exists():
            raise ActivityError('ชุดจับกลุ่มที่เลือกยังไม่มีสมาชิก กรุณาจับกลุ่มก่อน')
    else:
        group_session = None

    game = TrophyLineGame.objects.create(
        academic_year=yr,
        title=title[:150],
        mode=mode,
        group_session=group_session,
        min_number=min_number,
        max_number=max_number,
        total_rounds=3,
        current_round=1,
        status=TrophyLineGame.STATUS_WAITING,
        show_scoreboard_to_students=bool(show_scoreboard_to_students),
        created_by=created_by,
    )
    invalidate_activity_badge_cache(yr)
    return game


def _get_revealed_rounds(game):
    """คืนรายการหมายเลขรอบที่ครูเฉลยแล้ว (เรียงน้อยไปมาก)"""
    rr = sorted({
        int(x)
        for x in (getattr(game, 'revealed_rounds', None) or [])
        if str(x).isdigit() and 1 <= int(x) <= int(game.total_rounds or 3)
    })
    if not rr and game.status == TrophyLineGame.STATUS_REVEALED:
        return list(range(1, int(game.total_rounds or 3) + 1))
    return rr


def start_trophyline_round(game):
    """ครูเริ่มเปิดรับตัวเลขของรอบที่ 1 (จาก waiting) หรือรอบถัดไป (จาก round_closed)"""
    with transaction.atomic():
        game = TrophyLineGame.objects.select_for_update().get(pk=game.pk)
        if game.status == TrophyLineGame.STATUS_WAITING:
            game.tables.all().delete()
            if game.mode == TrophyLineGame.MODE_SOLO:
                logged_in = list(get_logged_in_today_students_qs(game.academic_year))
                if not logged_in:
                    raise ActivityError('ยังไม่มีนักเรียนที่เข้าสู่ระบบอยู่ในขณะนี้ กรุณาให้นักเรียน Login เข้ามาก่อนเริ่มเกม')
                TrophyLineTable.objects.create(
                    game=game, group=None, rounds_summary=[], participant_ids=[u.pk for u in logged_in],
                )
            else:
                if not game.group_session_id:
                    raise ActivityError('ไม่พบชุดจับกลุ่มสำหรับเกมนี้')
                bounds = get_today_login_bounds()
                active_keys = get_active_session_keys()
                created = 0
                for grp in game.group_session.groups.order_by('number', 'id'):
                    logged_ids = [
                        m.user_id
                        for m in ActivityGroupMember.objects.filter(session=game.group_session, group=grp)
                        .select_related('user')
                        if is_current_student(m.user, game.academic_year) and is_student_logged_in_today(m.user, bounds=bounds, active_keys=active_keys)
                    ]
                    if logged_ids:
                        TrophyLineTable.objects.create(
                            game=game, group=grp, rounds_summary=[], participant_ids=logged_ids,
                        )
                        created += 1
                if created == 0:
                    raise ActivityError('ยังไม่มีสมาชิกในชุดกลุ่มที่เข้าสู่ระบบอยู่ในขณะนี้')
            game.current_round = 1
            game.revealed_rounds = []
            game.countdown_ends_at = None
            game.status = TrophyLineGame.STATUS_ROUND_OPEN
            game.save(update_fields=['current_round', 'revealed_rounds', 'countdown_ends_at', 'status'])
        elif game.status == TrophyLineGame.STATUS_ROUND_CLOSED:
            if game.current_round >= game.total_rounds:
                raise ActivityError('ครบทั้ง 3 รอบแล้ว กรุณากดปุ่มแสดงค่าตัวเลขและคิดคะแนนผู้ชนะ')
            game.current_round += 1
            game.countdown_ends_at = None
            game.status = TrophyLineGame.STATUS_ROUND_OPEN
            game.save(update_fields=['current_round', 'countdown_ends_at', 'status'])
        else:
            raise ActivityError('ไม่สามารถเปิดรอบใหม่ในสถานะปัจจุบันได้')
        game.bump_revision()
    return game


def _find_table_for_user(game, user):
    if game.mode == TrophyLineGame.MODE_SOLO:
        return game.tables.first()
    if not game.group_session_id:
        return None
    mem = ActivityGroupMember.objects.filter(session=game.group_session, user=user).first()
    if not mem:
        return None
    return game.tables.filter(group=mem.group).first()


def _get_prior_eliminated_numbers(table, round_number):
    """รวบรวมตัวเลขที่ถูกตัดออกจากกระดานไปแล้วจากรอบก่อนหน้า (เฉพาะหมุดที่ไม่ได้ถ้วยและไม่ใช่ตรงกลาง)"""
    blocked = set()
    for r in (table.rounds_summary or []):
        if int(r.get('round') or 0) < int(round_number):
            nums = r['removed_numbers'] if 'removed_numbers' in r else (r.get('eliminated_numbers') or [])
            for n in nums:
                try:
                    blocked.add(int(n))
                except (TypeError, ValueError):
                    pass
    return blocked


def _get_own_prior_numbers_map(table, round_number):
    """ดึงเลขทั้งหมดที่ผู้เล่นแต่ละคนเคยลงไว้ในรอบก่อนหน้า (ถ้าพลาดลงซ้ำจะถูกลบออกตอนปิดรอบ)"""
    prior_map = {}
    for s in TrophyLineSubmission.objects.filter(table=table, round_number__lt=round_number):
        st = prior_map.setdefault(s.user_id, set())
        st.add(s.number)
        if s.number2 is not None:
            st.add(s.number2)
    return prior_map


def _get_blocked_numbers_for_round(table, round_number):
    """สำหรับแสดงตัวเลขที่ถูกคัดออกไปแล้ว (เฉพาะเลขซ้ำรอบก่อนหน้า)"""
    return _get_prior_eliminated_numbers(table, round_number)


def submit_trophyline_number(game, user, number1, number2=None):
    if not is_current_student(user, game.academic_year):
        raise ActivityError('เฉพาะนักเรียนปัจจุบันเท่านั้นที่สามารถเล่นเกมได้')
    split = get_trophyline_split(game.min_number, game.max_number)
    try:
        num1 = int(number1)
    except (TypeError, ValueError):
        raise ActivityError(f'กรุณากรอกตัวเลขที่ 1 (ฝั่งซ้าย {split["left_min"]}–{split["left_max"]}) ให้เป็นจำนวนเต็ม')
    try:
        num2 = int(number2)
    except (TypeError, ValueError):
        raise ActivityError(f'กรุณากรอกตัวเลขที่ 2 (ฝั่งขวา {split["right_min"]}–{split["right_max"]}) ให้เป็นจำนวนเต็ม')

    if num1 < split['left_min'] or num1 > split['left_max']:
        raise ActivityError(f'ตัวเลขที่ 1 ต้องอยู่ฝั่งซ้ายระหว่าง {split["left_min"]} ถึง {split["left_max"]}')
    if num2 < split['right_min'] or num2 > split['right_max']:
        raise ActivityError(f'ตัวเลขที่ 2 ต้องอยู่ฝั่งขวาระหว่าง {split["right_min"]} ถึง {split["right_max"]}')

    expired = False
    with transaction.atomic():
        game = TrophyLineGame.objects.select_for_update().get(pk=game.pk)
        if game.status == TrophyLineGame.STATUS_ROUND_OPEN and game.countdown_ends_at and timezone.now() >= game.countdown_ends_at:
            _close_trophyline_round_locked(game)
            expired = True
        elif game.status != TrophyLineGame.STATUS_ROUND_OPEN:
            raise ActivityError('ขณะนี้ยังไม่ได้เปิดรับตัวเลข')
        else:
            table = _find_table_for_user(game, user)
            if not table or (table.participant_ids and user.pk not in table.participant_ids):
                raise ActivityError('เกมนี้เริ่มไปแล้ว กรุณารอเกมรอบถัดไป (เฉพาะผู้ที่เข้าสู่ระบบตั้งแต่ต้นเกมเท่านั้น)')
            # ไม่บล็อกตอนส่ง: หากเจ้าของพลาดส่งเลขที่ซ้ำ/คัดออกแล้ว จะถูกลบเลขนั้นออกตอนปิดรอบ
            TrophyLineSubmission.objects.update_or_create(
                table=table,
                round_number=game.current_round,
                user=user,
                defaults={'number': num1, 'number2': num2},
            )
            game.bump_revision()
            return table
    if expired:
        raise ActivityError('หมดเวลาส่งตัวเลกรอบนี้แล้ว (ปิดรอบอัตโนมัติ — ถือว่าสละสิทธิ์รอบนี้)')


def _build_round_snapshot(table, round_number):
    subs = list(
        TrophyLineSubmission.objects.filter(table=table, round_number=round_number)
        .select_related('user')
        .order_by('user__camp1_code')
    )
    all_picks = []
    for s in subs:
        all_picks.append((s.user, s.number))
        if s.number2 is not None:
            all_picks.append((s.user, s.number2))

    freq = Counter(num for _, num in all_picks)
    eliminated_nums = sorted([num for num, cnt in freq.items() if cnt > 1])
    prior_eliminated = _get_prior_eliminated_numbers(table, round_number)
    own_prior_map = _get_own_prior_numbers_map(table, round_number)

    surviving_picks = []
    forfeited_user_ids = set()
    for u, num in all_picks:
        is_current_dup = (freq[num] > 1)
        is_owner_mistake = (num in prior_eliminated) or (num in own_prior_map.get(u.pk, ()))
        if is_current_dup or is_owner_mistake:
            forfeited_user_ids.add(u.pk)
        else:
            surviving_picks.append((u, num))

    surviving_picks.sort(key=lambda item: item[1])

    # ไม่ตัดหัว-ท้ายทั้ง 3 รอบ (ตัดเฉพาะเลขซ้ำ และตรงกลางไม่มีคะแนนทุกรอบ)
    trimmed_edge_numbers = []
    line_picks = surviving_picks

    pos_info = compute_trophy_positions(len(line_picks), round_number=round_number)
    trophy_set = set(pos_info['trophy_indices'])
    center_set = set(pos_info['center_indices'])

    pins = []
    for idx, (u, num) in enumerate(line_picks):
        pins.append({
            'order': idx + 1,
            'number': num,
            'user_id': u.pk,
            'code': u.camp1_code,
            'full_name': u.get_full_name() or u.camp1_code,
            'is_center': idx in center_set,
            'has_trophy': idx in trophy_set,
        })

    # ตัดเฉพาะหมุดบนเส้นที่ไม่ได้ถ้วยและไม่ใช่ตำแหน่งตรงกลาง (เลขซ้ำ, เลขที่ได้ถ้วย, และตรงกลางยังอยู่บนกระดาน)
    removed_nums = sorted(p['number'] for p in pins if not p['has_trophy'] and not p['is_center'])

    return {
        'round': round_number,
        'submitted_count': len(subs),
        'total_picks_count': len(all_picks),
        'pin_count': len(pins),
        'eliminated_count': len(forfeited_user_ids),
        'eliminated_number_count': len(eliminated_nums),
        'eliminated_numbers': eliminated_nums,
        'removed_number_count': len(removed_nums),
        'removed_numbers': removed_nums,
        'trimmed_edge_count': len(trimmed_edge_numbers),
        'trimmed_edge_numbers': trimmed_edge_numbers,
        'used_numbers': sorted(freq.keys()),
        'center_indices': pos_info['center_indices'],
        'trophy_indices': pos_info['trophy_indices'],
        'has_winners': pos_info['has_winners'],
        'pins': pins,
    }


def _close_trophyline_round_locked(game):
    """ปิดรอบปัจจุบันภายใน select_for_update() (ใช้เฉพาะผู้ที่ส่งทัน ใครไม่ส่งถือว่าสละสิทธิ์รอบนั้น)"""
    for tbl in game.tables.select_for_update():
        snap = _build_round_snapshot(tbl, game.current_round)
        summaries = [r for r in (tbl.rounds_summary or []) if r.get('round') != game.current_round]
        summaries.append(snap)
        summaries.sort(key=lambda r: r['round'])
        tbl.rounds_summary = summaries
        tbl.save(update_fields=['rounds_summary'])

    game.status = TrophyLineGame.STATUS_ROUND_CLOSED
    game.countdown_ends_at = None
    game.save(update_fields=['status', 'countdown_ends_at'])
    game.bump_revision()


def close_trophyline_round(game):
    """ครูปิดรอบปัจจุบัน ตัดเลขซ้ำ และสร้างผลเส้นตรงสะสมของรอบนั้น"""
    with transaction.atomic():
        game = TrophyLineGame.objects.select_for_update().get(pk=game.pk)
        if game.status != TrophyLineGame.STATUS_ROUND_OPEN:
            raise ActivityError('รอบปัจจุบันไม่ได้อยู่ในสถานะเปิดรับตัวเลข')
        _close_trophyline_round_locked(game)
    return game


def start_trophyline_countdown(game, seconds=TROPHYLINE_COUNTDOWN_SECONDS):
    """ครูเริ่มนับถอยหลัง 30 วินาทีในรอบที่เปิดรับอยู่ (หมดเวลาแล้วปิดรอบอัตโนมัติ)"""
    with transaction.atomic():
        game = TrophyLineGame.objects.select_for_update().get(pk=game.pk)
        if game.status != TrophyLineGame.STATUS_ROUND_OPEN:
            raise ActivityError('สามารถเริ่มนับถอยหลังได้เฉพาะตอนที่กำลังเปิดรับตัวเลขเท่านั้น')
        secs = max(5, int(seconds or TROPHYLINE_COUNTDOWN_SECONDS))
        game.countdown_ends_at = timezone.now() + timedelta(seconds=secs)
        game.save(update_fields=['countdown_ends_at'])
        game.bump_revision()
    return game


def cancel_trophyline_countdown(game):
    """ครูยกเลิกการนับถอยหลังในรอบที่กำลังเปิดอยู่"""
    with transaction.atomic():
        game = TrophyLineGame.objects.select_for_update().get(pk=game.pk)
        if game.status != TrophyLineGame.STATUS_ROUND_OPEN:
            raise ActivityError('รอบปัจจุบันไม่ได้อยู่ในสถานะเปิดรับตัวเลข')
        game.countdown_ends_at = None
        game.save(update_fields=['countdown_ends_at'])
        game.bump_revision()
    return game


def enforce_trophyline_countdown(game):
    """ตรวจจับเวลาหมดเขตและปิดรอบอัตโนมัติ (race-safe ด้วย atomic conditional claim เมื่อหลายเครื่อง poll พร้อมกัน)"""
    now = timezone.now()
    if game.status != TrophyLineGame.STATUS_ROUND_OPEN or not game.countdown_ends_at or now < game.countdown_ends_at:
        return game
    updated = TrophyLineGame.objects.filter(
        pk=game.pk, status=TrophyLineGame.STATUS_ROUND_OPEN, countdown_ends_at__lte=now,
    ).update(countdown_ends_at=None)
    if updated != 1:
        game.refresh_from_db()
        return game
    with transaction.atomic():
        game = TrophyLineGame.objects.select_for_update().get(pk=game.pk)
        if game.status == TrophyLineGame.STATUS_ROUND_OPEN:
            _close_trophyline_round_locked(game)
    return game


def reset_trophyline_round(game):
    """รีเซ็ตรอบปัจจุบันให้ส่งเลขใหม่ (เช่น กรณีไม่มีผู้ชนะ)"""
    with transaction.atomic():
        game = TrophyLineGame.objects.select_for_update().get(pk=game.pk)
        if game.status not in (TrophyLineGame.STATUS_ROUND_OPEN, TrophyLineGame.STATUS_ROUND_CLOSED):
            raise ActivityError('ไม่สามารถรีเซ็ตรอบในสถานะนี้ได้')
        for tbl in game.tables.select_for_update():
            TrophyLineSubmission.objects.filter(table=tbl, round_number=game.current_round).delete()
            tbl.rounds_summary = [r for r in (tbl.rounds_summary or []) if r.get('round') != game.current_round]
            tbl.save(update_fields=['rounds_summary'])
        game.revealed_rounds = [r for r in _get_revealed_rounds(game) if r != game.current_round]
        game.countdown_ends_at = None
        game.status = TrophyLineGame.STATUS_ROUND_OPEN
        game.save(update_fields=['status', 'revealed_rounds', 'countdown_ends_at'])
        game.bump_revision()
    return game


def reveal_trophyline_round(game, round_number):
    """ครูเปิดเฉลยตัวเลขทีละรอบได้เมื่อเล่นครบทั้ง 3 รอบแล้ว พร้อมสะสมคะแนนผู้ที่ได้ถ้วย (รอบ 1=2, รอบ 2=4, รอบ 3=5)"""
    try:
        r_num = int(round_number)
    except (TypeError, ValueError):
        raise ActivityError('หมายเลขรอบไม่ถูกต้อง')
    with transaction.atomic():
        game = TrophyLineGame.objects.select_for_update().get(pk=game.pk)
        total_rounds = int(game.total_rounds or 3)
        if r_num < 1 or r_num > total_rounds:
            raise ActivityError('หมายเลขรอบไม่ถูกต้อง')
        if game.current_round < total_rounds or game.status not in (
            TrophyLineGame.STATUS_ROUND_CLOSED,
            TrophyLineGame.STATUS_REVEALED,
        ):
            raise ActivityError(f'ต้องเล่นและปิดรอบให้ครบทั้ง {total_rounds} รอบก่อนจึงจะกดเฉลยได้')

        has_summary = any(
            any(int(s.get('round') or 0) == r_num for s in (tbl.rounds_summary or []))
            for tbl in game.tables.all()
        )
        if not has_summary:
            raise ActivityError(f'ยังไม่มีผลลัพธ์ของรอบที่ {r_num} ที่ปิดแล้ว')

        rr = _get_revealed_rounds(game)
        if r_num not in rr:
            rr.append(r_num)
            rr.sort()
        game.revealed_rounds = rr
        if r_num == int(game.total_rounds or 3):
            game.status = TrophyLineGame.STATUS_REVEALED
        game.save(update_fields=['revealed_rounds', 'status'])
        game.bump_revision()
    return game


def reveal_and_score_trophyline(game):
    """ในรอบที่ 3 ครูกดแสดงค่าตัวเลขทั้งหมดและคิดคะแนนผู้ชนะ (เฉพาะ 2 คนที่ได้ถ้วยรอบที่ 3)"""
    return reveal_trophyline_round(game, game.total_rounds)


def set_trophyline_scoreboard_visibility(game, show_scoreboard):
    with transaction.atomic():
        game = TrophyLineGame.objects.select_for_update().get(pk=game.pk)
        game.show_scoreboard_to_students = bool(show_scoreboard)
        game.save(update_fields=['show_scoreboard_to_students'])
        game.bump_revision()
    return game


def _table_players_count(table, game):
    if table.participant_ids:
        return len(table.participant_ids)
    if game.mode == TrophyLineGame.MODE_GROUP and table.group_id and game.group_session_id:
        return ActivityGroupMember.objects.filter(session=game.group_session, group=table.group).count()
    return get_current_students_qs(game.academic_year).count()


def _serialize_trophyline_table(table, game, viewer_user=None, is_teacher=False, show_scoreboard=True):
    revealed_rounds = _get_revealed_rounds(game)
    revealed_set = set(revealed_rounds)
    is_final_revealed = (int(game.total_rounds or 3) in revealed_set)
    total_players = _table_players_count(table, game)
    cur_subs_count = TrophyLineSubmission.objects.filter(table=table, round_number=game.current_round).count()

    # ไม่เปิดเผยเลขที่ส่งในรอบที่ปิดไปแล้ว (ส่งเฉพาะรอบที่กำลังเปิดรับตัวเลขอยู่เท่านั้น)
    my_submissions = {}
    if viewer_user and game.status == TrophyLineGame.STATUS_ROUND_OPEN:
        cur_sub = TrophyLineSubmission.objects.filter(
            table=table, round_number=game.current_round, user=viewer_user,
        ).first()
        if cur_sub:
            my_submissions[str(game.current_round)] = {
                'number1': cur_sub.number,
                'number2': cur_sub.number2,
            }

    rounds_data = []
    eliminated_first_round = {}
    for r in (table.rounds_summary or []):
        r_num = int(r.get('round') or 0)
        pins_raw = r.get('pins') or []
        elim_list = sorted(r.get('eliminated_numbers') or [])
        removed_list = sorted(r['removed_numbers'] if 'removed_numbers' in r else elim_list)
        for n in removed_list:
            if n not in eliminated_first_round:
                eliminated_first_round[n] = r_num

        round_revealed = (r_num in revealed_set)
        if round_revealed:
            # เฉลยตัวเลขทุกรายการ แต่แสดงรหัสประจำตัวและระบุตัวตนเฉพาะผู้ที่ได้ถ้วยรางวัลเท่านั้น
            pins_out = [
                {
                    'order': p['order'],
                    'number': p['number'],
                    'is_center': bool(p.get('is_center')),
                    'has_trophy': bool(p.get('has_trophy')),
                    'code': p['code'] if p.get('has_trophy') else '',
                    'is_mine': bool(viewer_user and p.get('has_trophy') and p.get('user_id') == viewer_user.pk),
                }
                for p in pins_raw
            ]
        else:
            # ก่อนกดเฉลย: ห้ามส่งค่าตัวเลข รหัสผู้เล่น หรือสถานะว่าเป็นหมุดของตนเองเด็ดขาด
            pins_out = [
                {
                    'order': p['order'],
                    'is_center': bool(p.get('is_center')),
                    'has_trophy': bool(p.get('has_trophy')),
                }
                for p in pins_raw
            ]

        rounds_data.append({
            'round': r_num,
            'points': TROPHYLINE_ROUND_POINTS.get(r_num, 0),
            'is_revealed': round_revealed,
            'submitted_count': r.get('submitted_count', 0),
            'pin_count': r.get('pin_count', len(pins_raw)),
            'eliminated_count': r.get('eliminated_count', 0),
            'eliminated_number_count': len(elim_list),
            'eliminated_numbers': elim_list,
            'removed_number_count': len(removed_list),
            'removed_numbers': removed_list,
            'trimmed_edge_count': int(r.get('trimmed_edge_count') or 0),
            'center_indices': r.get('center_indices') or [],
            'trophy_indices': r.get('trophy_indices') or [],
            'has_winners': bool(r.get('has_winners')),
            'pins': pins_out,
        })

    eliminated_timeline = [
        {'number': n, 'round': eliminated_first_round[n]}
        for n in sorted(eliminated_first_round.keys())
    ]
    blocked_numbers = sorted(_get_blocked_numbers_for_round(table, game.current_round))
    elim_set = set(eliminated_first_round.keys())
    split = get_trophyline_split(game.min_number, game.max_number)
    total_left_count = max(0, split['left_max'] - split['left_min'] + 1)
    total_right_count = max(0, split['right_max'] - split['right_min'] + 1)
    range_size = total_left_count + total_right_count

    all_left = [n for n in range(split['left_min'], split['left_max'] + 1) if n not in elim_set]
    all_right = [n for n in range(split['right_min'], split['right_max'] + 1) if n not in elim_set]
    available_left_count = len(all_left)
    available_right_count = len(all_right)
    available_left = all_left[:300]
    available_right = all_right[:300]

    available_count = available_left_count + available_right_count
    available_numbers = (all_left + all_right)[:500]
    available_truncated = (
        available_count > len(available_numbers)
        or available_left_count > len(available_left)
        or available_right_count > len(available_right)
    )

    def _fmt_round_nums(nums):
        if not nums:
            return None
        if len(nums) == 1:
            return nums[0]
        return ', '.join(str(x) for x in nums)

    def _build_cumulative_leaderboard(allowed_rounds_set):
        """คำนวณอันดับคะแนนสะสมต่อเนื่องสำหรับชุดรอบที่ระบุ (ถ้วยซ้ำ ×2: ทองแดง 8 / เงิน 16 / ทอง 20, สะสม ≥3 ถ้วย +10)"""
        s_map = {}
        for r in (table.rounds_summary or []):
            r_num = int(r.get('round') or 0)
            if r_num not in allowed_rounds_set:
                continue
            for p in (r.get('pins') or []):
                if not p.get('has_trophy'):
                    continue
                uid = p.get('user_id')
                if uid not in s_map:
                    s_map[uid] = {
                        'user_id': uid,
                        'code': p.get('code') or '',
                        'full_name': p.get('full_name') or p.get('code') or '',
                        'round_numbers': {1: [], 2: [], 3: []},
                        'is_me': bool(viewer_user and uid == viewer_user.pk),
                    }
                s_map[uid]['round_numbers'][r_num].append(p.get('number'))

        for entry in s_map.values():
            r_scores = {}
            r_bonuses = {}
            t_list = []
            tot_cnt = 0
            for rn in (1, 2, 3):
                nums = entry['round_numbers'][rn]
                cnt = len(nums)
                tot_cnt += cnt
                base_pts = cnt * TROPHYLINE_ROUND_POINTS.get(rn, 0)
                if cnt >= 2:
                    r_scores[rn] = base_pts * TROPHYLINE_DOUBLE_MULTIPLIER
                    r_bonuses[rn] = base_pts
                else:
                    r_scores[rn] = base_pts
                    r_bonuses[rn] = 0
                for num in nums:
                    t_list.append({'round': rn, 'number': num, 'points': TROPHYLINE_ROUND_POINTS.get(rn, 0)})
            three_bonus = TROPHYLINE_THREE_TROPHY_BONUS if tot_cnt >= 3 else 0
            entry['round_scores'] = r_scores
            entry['round_bonuses'] = r_bonuses
            entry['three_trophy_bonus'] = three_bonus
            entry['bonus_score'] = sum(r_bonuses.values()) + three_bonus
            entry['total_score'] = sum(r_scores.values()) + three_bonus
            entry['trophies_count'] = tot_cnt
            entry['trophies'] = t_list

        sorted_entries = sorted(
            s_map.values(),
            key=lambda e: (-e['total_score'], -e['trophies_count'], e['code']),
        )
        full_lb = []
        prev_sc = None
        cur_rk = 0
        for idx, e in enumerate(sorted_entries, start=1):
            if prev_sc is None or e['total_score'] < prev_sc:
                cur_rk = idx
                prev_sc = e['total_score']
            full_lb.append({
                'rank': cur_rk,
                'user_id': e['user_id'],
                'code': e['code'],
                'full_name': e['full_name'],
                'total_score': e['total_score'],
                'score': e['total_score'],
                'bonus_score': e['bonus_score'],
                'three_trophy_bonus': e['three_trophy_bonus'],
                'trophies_count': e['trophies_count'],
                'r1_score': e['round_scores'][1],
                'r2_score': e['round_scores'][2],
                'r3_score': e['round_scores'][3],
                'r1_bonus': e['round_bonuses'][1],
                'r2_bonus': e['round_bonuses'][2],
                'r3_bonus': e['round_bonuses'][3],
                'r1_number': _fmt_round_nums(e['round_numbers'][1]),
                'r2_number': _fmt_round_nums(e['round_numbers'][2]),
                'r3_number': _fmt_round_nums(e['round_numbers'][3]),
                'r1_count': len(e['round_numbers'][1]),
                'r2_count': len(e['round_numbers'][2]),
                'r3_count': len(e['round_numbers'][3]),
                'trophies': e['trophies'],
                'is_me': e['is_me'],
            })
        vis_lb = full_lb if (show_scoreboard or is_teacher) else [row for row in full_lb if row['is_me']]
        return full_lb, vis_lb

    full_leaderboard, leaderboard = _build_cumulative_leaderboard(revealed_set)
    my_entry = next((row for row in full_leaderboard if row['is_me']), None)
    my_score = my_entry['total_score'] if my_entry else 0
    my_rank = my_entry['rank'] if my_entry else None
    my_is_winner = bool(my_score > 0)
    winners = (
        [row for row in full_leaderboard if row['rank'] == 1]
        if (show_scoreboard or is_teacher)
        else ([my_entry] if (my_entry and my_entry['rank'] == 1) else [])
    )

    # dropdown แต่ละรอบแสดงผลสะสมถ้วยและคะแนนต่อเนื่องจนถึงรอบนั้น
    round_leaderboards = {}
    for r_num in revealed_rounds:
        cum_set = {x for x in revealed_rounds if x <= r_num}
        _, r_vis = _build_cumulative_leaderboard(cum_set)
        round_leaderboards[str(r_num)] = r_vis

    final_round_snap = next((r for r in (table.rounds_summary or []) if r.get('round') == game.total_rounds), None)

    return {
        'id': table.pk,
        'label': table.group.name if table.group else 'ทั้งห้อง (เล่นเดี่ยวพร้อมกัน)',
        'group_color': table.group.color if table.group else '#0f172a',
        'total_players': total_players,
        'current_round_submitted_count': cur_subs_count,
        'rounds': rounds_data,
        'eliminated_timeline': eliminated_timeline,
        'blocked_numbers': blocked_numbers,
        'available_numbers': available_numbers,
        'available_count': available_count,
        'available_left': available_left,
        'available_left_count': available_left_count,
        'total_left_count': total_left_count,
        'available_right': available_right,
        'available_right_count': available_right_count,
        'total_right_count': total_right_count,
        'available_truncated': available_truncated,
        'total_range_count': range_size,
        'my_submissions': my_submissions,
        'winners': winners,
        'leaderboard': leaderboard,
        'round_leaderboards': round_leaderboards,
        'my_score': my_score,
        'my_rank': my_rank,
        'round_points': TROPHYLINE_ROUND_POINTS,
        'double_bonus': TROPHYLINE_DOUBLE_BONUS,
        'three_trophy_bonus': TROPHYLINE_THREE_TROPHY_BONUS,
        'final_has_winners': bool(final_round_snap and final_round_snap.get('has_winners')),
        'my_is_winner': my_is_winner,
    }


def serialize_trophyline_state(game, viewer_user=None, is_teacher=False, table_id=None):
    tables = list(game.tables.select_related('group').order_by('group__number', 'id'))
    show_scoreboard = bool(is_teacher or game.show_scoreboard_to_students)
    revealed_rounds = _get_revealed_rounds(game)
    total_rounds = int(game.total_rounds or 3)
    is_final_revealed = (total_rounds in revealed_rounds)
    can_reveal = bool(
        game.current_round >= total_rounds
        and game.status in (TrophyLineGame.STATUS_ROUND_CLOSED, TrophyLineGame.STATUS_REVEALED)
    )

    if is_teacher:
        tables_data = [
            _serialize_trophyline_table(t, game, viewer_user=None, is_teacher=True, show_scoreboard=True)
            for t in tables
        ]
        active_table = None
        if table_id:
            active_table = next((td for td in tables_data if td['id'] == int(table_id)), None)
        if active_table is None and tables_data:
            active_table = tables_data[0]
        all_tables_winners = [
            {
                'id': td['id'],
                'label': td['label'],
                'winners': td['winners'],
                'leaderboard': td['leaderboard'],
                'round_leaderboards': td['round_leaderboards'],
                'has_winners': td['final_has_winners'],
            }
            for td in tables_data
        ] if revealed_rounds else []
    else:
        tables_data = []
        waiting_next_game = False
        my_table = _find_table_for_user(game, viewer_user) if viewer_user else None
        if game.status != TrophyLineGame.STATUS_WAITING:
            is_enrolled = bool(
                my_table and (
                    not my_table.participant_ids
                    or (viewer_user and viewer_user.pk in my_table.participant_ids)
                )
            )
            if not is_enrolled:
                my_table = None
                waiting_next_game = True
        active_table = (
            _serialize_trophyline_table(
                my_table, game, viewer_user=viewer_user, is_teacher=False, show_scoreboard=show_scoreboard,
            )
            if my_table else None
        )
        all_tables_winners = []
        if not waiting_next_game and show_scoreboard and game.mode == TrophyLineGame.MODE_GROUP and revealed_rounds:
            for t in tables:
                st = _serialize_trophyline_table(t, game, viewer_user=viewer_user, is_teacher=False, show_scoreboard=True)
                all_tables_winners.append({
                    'id': st['id'],
                    'label': st['label'],
                    'winners': st['winners'],
                    'leaderboard': st['leaderboard'],
                    'round_leaderboards': st['round_leaderboards'],
                    'has_winners': st['final_has_winners'],
                })

    if is_teacher:
        waiting_next_game = False

    split = get_trophyline_split(game.min_number, game.max_number)
    now = timezone.now()
    countdown_active = bool(game.status == TrophyLineGame.STATUS_ROUND_OPEN and game.countdown_ends_at is not None)
    countdown_remaining_ms = (
        max(0, int((game.countdown_ends_at - now).total_seconds() * 1000))
        if countdown_active else None
    )
    return {
        'ok': True,
        'revision': game.revision,
        'scoreboard_hidden': not show_scoreboard,
        'waiting_next_game': waiting_next_game,
        'game': {
            'id': game.pk,
            'title': game.title,
            'mode': game.mode,
            'mode_label': game.get_mode_display(),
            'min_number': game.min_number,
            'max_number': game.max_number,
            'left_min': split['left_min'],
            'left_max': split['left_max'],
            'right_min': split['right_min'],
            'right_max': split['right_max'],
            'total_rounds': game.total_rounds,
            'current_round': game.current_round,
            'status': game.status,
            'status_label': game.get_status_display(),
            'countdown_seconds': TROPHYLINE_COUNTDOWN_SECONDS,
            'countdown_active': countdown_active,
            'countdown_ends_at': game.countdown_ends_at.isoformat() if countdown_active else None,
            'countdown_remaining_ms': countdown_remaining_ms,
            'revealed_rounds': revealed_rounds,
            'is_final_revealed': is_final_revealed,
            'can_reveal': can_reveal,
            'round_points': TROPHYLINE_ROUND_POINTS,
            'double_bonus': TROPHYLINE_DOUBLE_BONUS,
            'three_trophy_bonus': TROPHYLINE_THREE_TROPHY_BONUS,
            'show_scoreboard_to_students': game.show_scoreboard_to_students,
            'group_session_title': game.group_session.title if game.group_session else '',
        },
        'active_table': active_table,
        'tables': tables_data,
        'all_tables_winners': all_tables_winners,
    }
