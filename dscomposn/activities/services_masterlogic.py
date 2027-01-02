"""
Business logic สำหรับเกม MasterLogic (ดัดแปลงจาก Mastermind)
- ครูกำหนดโจทย์: 8 สี (แดง น้ำเงิน เหลือง เขียว ม่วง ชมพู ขาว ส้ม)
- เลือกเล่นได้ 4 - 6 ช่อง, วางสีซ้ำได้ (หรือห้ามซ้ำได้)
- เล่นแบบเดี่ยว หรือ แบบกลุ่ม (ผลัดกันลงคนละ Turn)
- สะสมนับจำนวนรอบ + นับเวลาเล่น เพื่อคำนวณคะแนนอย่างยุติธรรม
"""
from collections import Counter
import random

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from .helpers import (
    get_active_session_keys,
    get_current_students_qs,
    get_today_login_bounds,
    is_current_student,
    student_display_dict,
)
from .models import (
    ActivityGroupMember,
    ActivityGroupSession,
    MASTERLOGIC_ALL_KEYS,
    MASTERLOGIC_COLORS,
    MASTERLOGIC_COLOR_MAP,
    MasterLogicBoard,
    MasterLogicGame,
    MasterLogicGuess,
    invalidate_activity_badge_cache,
)
from .services_groups import ActivityError


def evaluate_guess(secret, guess):
    """คืนค่า (exact_matches หมุดดำ, color_matches หมุดขาว) รองรับสีซ้ำอย่างถูกต้อง"""
    exact = 0
    s_rem = Counter()
    g_rem = Counter()
    for s_c, g_c in zip(secret, guess):
        if s_c == g_c:
            exact += 1
        else:
            s_rem[s_c] += 1
            g_rem[g_c] += 1
    color_only = sum(min(s_rem[c], g_rem[c]) for c in g_rem)
    return exact, color_only


def compute_fair_score(is_solved, attempts, elapsed_seconds, max_attempts, best_exact=0, best_color=0):
    """
    สูตรคิดคะแนนอย่างยุติธรรม:
    - หากทายถูก: เริ่ม 1,000 คะแนน หักตามจำนวนรอบที่ใช้เกินรอบแรก (รอบละ 70) และหักตามเวลา (ไม่เกิน 250 คะแนน)
      เพื่อให้ทายถูกในรอบน้อยกว่าได้คะแนนนำเสมอ และหากรอบเท่ากัน คนที่คิดเร็วกว่าจะได้คะแนนสูงกว่า
    - หากยังทายไม่ถูก / หมดรอบ: ได้คะแนนปลอบใจตามความใกล้เคียงสูงสุด (0 - 95 คะแนน)
    """
    if is_solved:
        attempt_penalty = max(0, int(attempts) - 1) * 70
        time_penalty = min(250, max(0, int(elapsed_seconds)) // 2)
        return max(100, 1000 - attempt_penalty - time_penalty)
    return min(95, int(best_exact) * 15 + int(best_color) * 5)


def generate_random_secret(slots, available_colors, allow_duplicates=True):
    colors = [c for c in available_colors if c in MASTERLOGIC_COLOR_MAP]
    if not colors:
        colors = list(MASTERLOGIC_ALL_KEYS)
    if allow_duplicates:
        return [random.choice(colors) for _ in range(slots)]
    if len(colors) < slots:
        raise ActivityError('จำนวนสีที่เลือกน้อยกว่าจำนวนช่อง ไม่สามารถสุ่มแบบไม่ซ้ำสีได้')
    return random.sample(colors, slots)


def create_masterlogic_game(
    title,
    mode,
    slots,
    available_colors,
    allow_duplicates=True,
    secret_code=None,
    max_attempts=12,
    show_scoreboard_to_students=False,
    group_session=None,
    created_by=None,
    year=None,
):
    from .helpers import get_current_year, next_series_title

    yr = int(year or get_current_year())
    title = (title or '').strip() or next_series_title(MasterLogicGame, 'MG', yr)
    if mode not in (MasterLogicGame.MODE_SOLO, MasterLogicGame.MODE_GROUP):
        raise ActivityError('โหมดการเล่นไม่ถูกต้อง')
    try:
        slots = int(slots)
        max_attempts = int(max_attempts)
    except (TypeError, ValueError):
        raise ActivityError('จำนวนช่องและจำนวนรอบต้องเป็นตัวเลข')
    if slots not in (4, 5, 6):
        raise ActivityError('จำนวนช่องต้องอยู่ระหว่าง 4 ถึง 6 ช่อง')
    if not (4 <= max_attempts <= 20):
        raise ActivityError('จำนวนรอบสูงสุดต้องอยู่ระหว่าง 4 ถึง 20 รอบ')

    clean_colors = []
    for c in (available_colors or MASTERLOGIC_ALL_KEYS):
        if c in MASTERLOGIC_COLOR_MAP and c not in clean_colors:
            clean_colors.append(c)
    if len(clean_colors) < 4:
        raise ActivityError('กรุณาเลือกสีอย่างน้อย 4 สี')
    if not allow_duplicates and len(clean_colors) < slots:
        raise ActivityError(f'หากไม่ให้สีซ้ำ ต้องเลือกสีอย่างน้อย {slots} สี')

    if not secret_code:
        secret = generate_random_secret(slots, clean_colors, allow_duplicates=bool(allow_duplicates))
    else:
        secret = list(secret_code)
        if len(secret) != slots:
            raise ActivityError(f'รหัสโจทย์ต้องมีครบ {slots} ช่อง')
        if any(c not in clean_colors for c in secret):
            raise ActivityError('รหัสโจทย์มีสีที่ไม่ได้เปิดใช้งาน')
        if not allow_duplicates and len(set(secret)) != len(secret):
            raise ActivityError('ไม่อนุญาตให้วางสีซ้ำในโจทย์ตามการตั้งค่าปัจจุบัน')

    if mode == MasterLogicGame.MODE_GROUP:
        if not group_session or not isinstance(group_session, ActivityGroupSession):
            raise ActivityError('โหมดเล่นแบบกลุ่มต้องเลือกชุดจับกลุ่มก่อน')
        if not ActivityGroupMember.objects.filter(session=group_session).exists():
            raise ActivityError('ชุดจับกลุ่มที่เลือกยังไม่มีสมาชิก กรุณาจับกลุ่มให้เรียบร้อยก่อน')
    else:
        group_session = None

    game = MasterLogicGame.objects.create(
        academic_year=yr,
        title=title[:150],
        mode=mode,
        group_session=group_session,
        slots=slots,
        available_colors=clean_colors,
        allow_duplicates=bool(allow_duplicates),
        secret_code=secret,
        max_attempts=max_attempts,
        show_scoreboard_to_students=bool(show_scoreboard_to_students),
        status=MasterLogicGame.STATUS_WAITING,
        created_by=created_by,
    )
    invalidate_activity_badge_cache(yr)
    return game


def start_masterlogic_game(game):
    with transaction.atomic():
        game = MasterLogicGame.objects.select_for_update().get(pk=game.pk)
        if game.status != MasterLogicGame.STATUS_WAITING:
            raise ActivityError('เกมนี้เริ่มไปแล้วหรือจบไปแล้ว')

        game.boards.all().delete()
        if game.mode == MasterLogicGame.MODE_SOLO:
            students = list(get_current_students_qs(game.academic_year))
            if not students:
                raise ActivityError('ไม่พบนักเรียนปัจจุบันในปีการศึกษานี้')
            MasterLogicBoard.objects.bulk_create([
                MasterLogicBoard(game=game, user=stu, turn_order=[stu.pk])
                for stu in students
            ])
        else:
            if not game.group_session_id:
                raise ActivityError('ไม่พบชุดจับกลุ่มสำหรับเกมนี้')
            groups = list(game.group_session.groups.order_by('number', 'id'))
            to_create = []
            for grp in groups:
                member_ids = list(
                    ActivityGroupMember.objects.filter(session=game.group_session, group=grp)
                    .order_by('user__camp1_code')
                    .values_list('user_id', flat=True)
                )
                if not member_ids:
                    continue
                to_create.append(
                    MasterLogicBoard(game=game, group=grp, turn_order=member_ids)
                )
            if not to_create:
                raise ActivityError('ยังไม่มีกลุ่มที่มีสมาชิกในชุดจับกลุ่มนี้')
            MasterLogicBoard.objects.bulk_create(to_create)

        game.status = MasterLogicGame.STATUS_PLAYING
        game.started_at = timezone.now()
        game.finished_at = None
        game.save(update_fields=['status', 'started_at', 'finished_at'])
        game.bump_revision()
    return game


def _find_board_for_user(game, user):
    if game.mode == MasterLogicGame.MODE_SOLO:
        return MasterLogicBoard.objects.filter(game=game, user=user).first()
    if not game.group_session_id:
        return None
    membership = ActivityGroupMember.objects.filter(session=game.group_session, user=user).first()
    if not membership:
        return None
    return MasterLogicBoard.objects.filter(game=game, group=membership.group).first()


def submit_masterlogic_guess(game, user, colors):
    if not is_current_student(user, game.academic_year):
        raise ActivityError('เฉพาะนักเรียนปัจจุบันเท่านั้นที่สามารถเล่นเกมได้')
    if not isinstance(colors, (list, tuple)) or len(colors) != game.slots:
        raise ActivityError(f'กรุณาเลือกสีให้ครบ {game.slots} ช่อง')
    if any(c not in game.available_colors for c in colors):
        raise ActivityError('มีสีที่ไม่ได้เปิดใช้ในรอบนี้')
    if not game.allow_duplicates and len(set(colors)) != len(colors):
        raise ActivityError('รอบนี้ไม่อนุญาตให้เลือกสีซ้ำ')

    with transaction.atomic():
        game = MasterLogicGame.objects.select_for_update().get(pk=game.pk)
        if game.status != MasterLogicGame.STATUS_PLAYING:
            raise ActivityError('เกมไม่ได้อยู่ในสถานะกำลังเล่น')

        board = _find_board_for_user(game, user)
        if not board:
            raise ActivityError('ไม่พบกระดานของคุณในเกมนี้ (หากเป็นโหมดกลุ่ม กรุณาตรวจสอบว่าเข้ากลุ่มแล้ว)')
        board = MasterLogicBoard.objects.select_for_update().get(pk=board.pk)

        if board.is_solved or board.is_failed:
            raise ActivityError('กระดานของคุณจบการเล่นในรอบนี้แล้ว')

        if game.mode == MasterLogicGame.MODE_GROUP:
            if not board.turn_order:
                raise ActivityError('กลุ่มนี้ไม่มีคิวสมาชิก')
            active_uid = board.turn_order[board.current_turn_index % len(board.turn_order)]
            if active_uid != user.pk:
                raise ActivityError('ยังไม่ถึงตาของคุณ กรุณารอเพื่อนในกลุ่มลงก่อน')

        exact, color_only = evaluate_guess(game.secret_code, list(colors))
        next_turn_num = board.attempts_count + 1
        MasterLogicGuess.objects.create(
            board=board,
            turn_number=next_turn_num,
            guessed_by=user,
            colors=list(colors),
            exact_matches=exact,
            color_matches=color_only,
        )

        now = timezone.now()
        elapsed = max(0, int((now - (game.started_at or now)).total_seconds()))
        board.attempts_count = next_turn_num
        board.current_turn_index += 1
        board.elapsed_seconds = elapsed

        if exact == game.slots:
            board.is_solved = True
            board.finished_at = now
            board.score = compute_fair_score(True, board.attempts_count, elapsed, game.max_attempts)
        elif board.attempts_count >= game.max_attempts:
            board.is_failed = True
            board.finished_at = now
            guesses = list(board.guesses.all())
            best_g = max(guesses, key=lambda g: (g.exact_matches, g.color_matches), default=None)
            best_ex = best_g.exact_matches if best_g else 0
            best_co = best_g.color_matches if best_g else 0
            board.score = compute_fair_score(False, board.attempts_count, elapsed, game.max_attempts, best_ex, best_co)
        else:
            guesses = list(board.guesses.all())
            best_g = max(guesses, key=lambda g: (g.exact_matches, g.color_matches), default=None)
            best_ex = best_g.exact_matches if best_g else 0
            best_co = best_g.color_matches if best_g else 0
            board.score = compute_fair_score(False, board.attempts_count, elapsed, game.max_attempts, best_ex, best_co)

        board.revision = board.revision + 1
        board.save(update_fields=[
            'attempts_count', 'current_turn_index', 'elapsed_seconds',
            'is_solved', 'is_failed', 'finished_at', 'score', 'revision',
        ])

        # หากทุกกระดานในเกมจบหมดแล้ว ปิดเกมอัตโนมัติ
        if not game.boards.filter(is_solved=False, is_failed=False).exists():
            game.status = MasterLogicGame.STATUS_FINISHED
            game.finished_at = now
            game.save(update_fields=['status', 'finished_at'])

        game.bump_revision()
        return board, exact, color_only


def skip_masterlogic_turn(game, board_id):
    """ให้ครูข้ามตาสมาชิกในโหมดกลุ่มกรณีไม่อยู่หน้าจอ"""
    with transaction.atomic():
        game = MasterLogicGame.objects.select_for_update().get(pk=game.pk)
        board = MasterLogicBoard.objects.select_for_update().filter(game=game, pk=board_id).first()
        if not board:
            raise ActivityError('ไม่พบกระดานที่ระบุ')
        if game.mode != MasterLogicGame.MODE_GROUP or not board.turn_order:
            raise ActivityError('การข้ามตาใช้ได้เฉพาะโหมดเล่นแบบกลุ่ม')
        if board.is_solved or board.is_failed:
            raise ActivityError('กระดานนี้จบแล้ว')
        board.current_turn_index += 1
        board.revision += 1
        board.save(update_fields=['current_turn_index', 'revision'])
        game.bump_revision()
    return board


def set_masterlogic_scoreboard_visibility(game, show_scoreboard):
    with transaction.atomic():
        game = MasterLogicGame.objects.select_for_update().get(pk=game.pk)
        game.show_scoreboard_to_students = bool(show_scoreboard)
        game.save(update_fields=['show_scoreboard_to_students'])
        game.bump_revision()
    return game


def finish_masterlogic_game(game):
    with transaction.atomic():
        game = MasterLogicGame.objects.select_for_update().get(pk=game.pk)
        now = timezone.now()
        elapsed = max(0, int((now - (game.started_at or now)).total_seconds())) if game.started_at else 0
        for board in game.boards.filter(is_solved=False, is_failed=False):
            guesses = list(board.guesses.all())
            best_g = max(guesses, key=lambda g: (g.exact_matches, g.color_matches), default=None)
            best_ex = best_g.exact_matches if best_g else 0
            best_co = best_g.color_matches if best_g else 0
            board.elapsed_seconds = elapsed
            board.is_failed = True
            board.finished_at = now
            board.score = compute_fair_score(False, board.attempts_count, elapsed, game.max_attempts, best_ex, best_co)
            board.revision += 1
            board.save(update_fields=['elapsed_seconds', 'is_failed', 'finished_at', 'score', 'revision'])
        game.status = MasterLogicGame.STATUS_FINISHED
        game.finished_at = now
        game.save(update_fields=['status', 'finished_at'])
        game.bump_revision()
    return game


def serialize_masterlogic_state(game, viewer_user=None, is_teacher=False):
    from composn.models import User

    boards = list(
        game.boards.select_related('user', 'group').prefetch_related('guesses__guessed_by')
    )
    all_turn_uids = set()
    for b in boards:
        all_turn_uids.update(b.turn_order or [])
    users_by_id = {u.pk: u for u in User.objects.filter(pk__in=all_turn_uids)}

    my_board = None
    if viewer_user and not is_teacher:
        if game.mode == MasterLogicGame.MODE_SOLO:
            my_board = next((b for b in boards if b.user_id == viewer_user.pk), None)
        elif game.group_session_id:
            mem = ActivityGroupMember.objects.filter(session=game.group_session, user=viewer_user).first()
            if mem:
                my_board = next((b for b in boards if b.group_id == mem.group_id), None)

    def _board_label(b):
        if b.group:
            return b.group.name
        if b.user:
            return f'{b.user.camp1_code} {b.user.get_full_name()}'.strip()
        return '-'

    def _active_turn_user(b):
        if not b.turn_order or b.is_solved or b.is_failed:
            return None
        uid = b.turn_order[b.current_turn_index % len(b.turn_order)]
        return users_by_id.get(uid)

    # จัดอันดับ Leaderboard: ชนะก่อน -> คะแนนมากก่อน -> รอบน้อยก่อน -> เวลาน้อยก่อน
    sorted_boards = sorted(
        boards,
        key=lambda b: (
            0 if b.is_solved else 1,
            -b.score,
            b.attempts_count if b.attempts_count > 0 else 999,
            b.elapsed_seconds if b.finished_at else 999999,
            _board_label(b),
        ),
    )

    leaderboard = []
    for idx, b in enumerate(sorted_boards, start=1):
        guesses = list(b.guesses.all())
        last_g = guesses[-1] if guesses else None
        active_u = _active_turn_user(b)
        leaderboard.append({
            'rank': idx,
            'board_id': b.pk,
            'label': _board_label(b),
            'group_color': b.group.color if b.group else '#1a73e8',
            'attempts_count': b.attempts_count,
            'is_solved': b.is_solved,
            'is_failed': b.is_failed,
            'elapsed_seconds': b.elapsed_seconds,
            'score': b.score,
            'last_exact': last_g.exact_matches if last_g else 0,
            'last_color': last_g.color_matches if last_g else 0,
            'active_turn_name': f'{active_u.camp1_code} {active_u.get_full_name()}'.strip() if active_u else '',
            'is_mine': bool(my_board and b.pk == my_board.pk),
        })

    my_board_data = None
    if my_board:
        bounds = get_today_login_bounds()
        active_keys = get_active_session_keys()
        active_u = _active_turn_user(my_board)
        turn_members = []
        active_uid = active_u.pk if active_u else None
        for uid in (my_board.turn_order or []):
            u = users_by_id.get(uid)
            if u:
                d = student_display_dict(u, bounds=bounds, active_keys=active_keys)
                d['is_current_turn'] = (uid == active_uid)
                d['is_me'] = bool(viewer_user and uid == viewer_user.pk)
                turn_members.append(d)

        my_board_data = {
            'id': my_board.pk,
            'label': _board_label(my_board),
            'attempts_count': my_board.attempts_count,
            'is_solved': my_board.is_solved,
            'is_failed': my_board.is_failed,
            'elapsed_seconds': my_board.elapsed_seconds,
            'score': my_board.score,
            'is_my_turn': bool(
                game.status == MasterLogicGame.STATUS_PLAYING
                and not my_board.is_solved
                and not my_board.is_failed
                and (game.mode == MasterLogicGame.MODE_SOLO or (viewer_user and active_uid == viewer_user.pk))
            ),
            'active_turn_user': student_display_dict(active_u) if active_u else None,
            'turn_members': turn_members,
            'guesses': [
                {
                    'turn_number': g.turn_number,
                    'colors': g.colors,
                    'exact_matches': g.exact_matches,
                    'color_matches': g.color_matches,
                    'guessed_by_name': (
                        f'{g.guessed_by.camp1_code} {g.guessed_by.get_full_name()}'.strip()
                        if g.guessed_by else ''
                    ),
                }
                for g in my_board.guesses.all()
            ],
        }

    # รหัสลับเปิดเผยเฉพาะครู หรือเมื่อทั้งเกมจบ หรือเมื่อกระดานของผู้เล่นไขปริศนาสำเร็จแล้ว (ไม่เฉลยตอนแพ้กลางเกมเพื่อป้องกันนำเฉลยไปบอกเพื่อน)
    reveal_secret = bool(
        is_teacher
        or game.status == MasterLogicGame.STATUS_FINISHED
        or (my_board and my_board.is_solved)
    )
    now = timezone.now()
    if game.started_at:
        end_ref = game.finished_at or now
        live_elapsed = max(0, int((end_ref - game.started_at).total_seconds()))
    else:
        live_elapsed = 0

    show_scoreboard = bool(is_teacher or game.show_scoreboard_to_students)
    return {
        'ok': True,
        'revision': game.revision,
        'scoreboard_hidden': not show_scoreboard,
        'game': {
            'id': game.pk,
            'title': game.title,
            'mode': game.mode,
            'mode_label': game.get_mode_display(),
            'slots': game.slots,
            'available_colors': [MASTERLOGIC_COLOR_MAP[k] for k in game.available_colors if k in MASTERLOGIC_COLOR_MAP],
            'allow_duplicates': game.allow_duplicates,
            'max_attempts': game.max_attempts,
            'show_scoreboard_to_students': game.show_scoreboard_to_students,
            'status': game.status,
            'status_label': game.get_status_display(),
            'live_elapsed_seconds': live_elapsed,
            'secret_code': game.secret_code if reveal_secret else None,
            'group_session_title': game.group_session.title if game.group_session else '',
        },
        'palette_all': MASTERLOGIC_COLORS,
        'my_board': my_board_data,
        'leaderboard': leaderboard if show_scoreboard else [],
    }
