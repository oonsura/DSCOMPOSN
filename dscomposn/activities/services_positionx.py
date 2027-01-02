"""
Business logic สำหรับเกม Position X (ดัดแปลงจากเกม 6 nimmt!)
- เล่นเดี่ยวพร้อมกัน (~50 คน) หรือเล่นเป็นกลุ่ม (แต่ละกลุ่มเล่นกันเองเพื่อหาผู้ชนะแต่ละกลุ่ม)
- การ์ดพื้นเรียบเหมือนกันทุกแผ่น มีตัวเลข 1..total_cards
- นับคะแนน 1 คะแนนต่อใบ: คะแนนมากที่สุดแพ้ (น้อยที่สุดชนะ)
- มีฟังก์ชันคำนวณค่าเริ่มต้นที่เหมาะสมให้ครูอัตโนมัติในแต่ละรอบ
"""
import random

from django.db import transaction
from django.utils import timezone

from .helpers import (
    get_active_session_keys,
    get_current_students_qs,
    get_logged_in_today_students_qs,
    get_today_login_bounds,
    is_current_student,
    is_student_logged_in_today,
    student_display_dict,
)
from .models import (
    ActivityGroupMember,
    ActivityGroupSession,
    PositionXGame,
    PositionXPlayer,
    PositionXTable,
    invalidate_activity_badge_cache,
)
from .services_groups import ActivityError


def _get_last_used_settings(mode, year):
    if not year:
        return None
    last_game = (
        PositionXGame.objects.filter(academic_year=int(year), mode=mode)
        .order_by('-created_at', '-id')
        .first()
    )
    if not last_game:
        return None
    return {
        'id': last_game.pk,
        'title': last_game.title,
        'total_cards': last_game.total_cards,
        'position_x': last_game.position_x,
        'num_rows': last_game.num_rows,
        'hand_size': last_game.hand_size,
        'auto_pick_min_row': last_game.auto_pick_min_row,
        'show_scoreboard_to_students': last_game.show_scoreboard_to_students,
    }


def recommended_positionx_defaults(mode, player_count=None, group_session=None, year=None):
    """
    คำนวณค่าเริ่มต้นที่เหมาะสมสำหรับแต่ละรอบ พร้อมคืน last_used จากรอบที่เคยตั้งค่าล่าสุดในโหมดเดียวกัน
    """
    from .helpers import get_current_year

    yr = int(year or get_current_year())
    if player_count is None:
        player_count = get_current_students_qs(yr).count()
    player_count = max(1, int(player_count))
    last_used = _get_last_used_settings(mode, yr)

    if mode == PositionXGame.MODE_GROUP:
        max_g = 10
        if group_session is not None:
            counts = []
            for grp in group_session.groups.all():
                c = ActivityGroupMember.objects.filter(session=group_session, group=grp).count()
                if c > 0:
                    counts.append(c)
            if counts:
                max_g = max(counts)
        num_rows = 4
        hand_size = 10
        position_x = 6 if max_g <= 12 else max(6, min(12, max_g // 2 + 2))
        total_cards = max(104, max_g * hand_size + num_rows)
        if total_cards > 104:
            total_cards = ((total_cards + 9) // 10) * 10
        return {
            'mode': PositionXGame.MODE_GROUP,
            'player_count': max_g,
            'total_cards': total_cards,
            'position_x': position_x,
            'num_rows': num_rows,
            'hand_size': hand_size,
            'auto_pick_min_row': False,
            'last_used': last_used,
            'hint': f'ค่าแนะนำสำหรับเล่นในกลุ่ม (สูงสุด {max_g} คน/โต๊ะ): การ์ด {total_cards} ใบ, ตำแหน่งที่ X = {position_x}, 4 แถว, คนละ {hand_size} ใบ',
        }

    num_rows = 4
    hand_size = 10
    position_x = max(6, min(18, (player_count + 3) // 4))
    min_needed = player_count * hand_size + num_rows
    total_cards = max(104, ((min_needed + 19) // 20) * 20)
    return {
        'mode': PositionXGame.MODE_SOLO,
        'player_count': player_count,
        'total_cards': total_cards,
        'position_x': position_x,
        'num_rows': num_rows,
        'hand_size': hand_size,
        'auto_pick_min_row': True,
        'last_used': last_used,
        'hint': f'ค่าแนะนำสำหรับเล่นเดี่ยวพร้อมกัน {player_count} คน: การ์ด {total_cards} ใบ, ตำแหน่งที่ X = {position_x}, 4 แถว, คนละ {hand_size} ใบ',
    }


def create_positionx_game(
    title,
    mode,
    total_cards,
    position_x,
    num_rows=4,
    hand_size=10,
    auto_pick_min_row=False,
    show_scoreboard_to_students=False,
    group_session=None,
    created_by=None,
    year=None,
):
    from .helpers import get_current_year, next_series_title

    yr = int(year or get_current_year())
    title = (title or '').strip() or next_series_title(PositionXGame, 'PX', yr)
    if mode not in (PositionXGame.MODE_SOLO, PositionXGame.MODE_GROUP):
        raise ActivityError('โหมดการเล่นไม่ถูกต้อง')
    try:
        total_cards = int(total_cards)
        position_x = int(position_x)
        num_rows = int(num_rows)
        hand_size = int(hand_size)
    except (TypeError, ValueError):
        raise ActivityError('ค่าตัวเลขของการตั้งค่าเกมไม่ถูกต้อง')

    if not (2 <= num_rows <= 8):
        raise ActivityError('จำนวนแถวต้องอยู่ระหว่าง 2 ถึง 8 แถว')
    if not (2 <= position_x <= 30):
        raise ActivityError('ตำแหน่งที่ X ต้องอยู่ระหว่าง 2 ถึง 30')
    if not (1 <= hand_size <= 20):
        raise ActivityError('จำนวนการ์ดต่อคน (จำนวนรอบ) ต้องอยู่ระหว่าง 1 ถึง 20 ใบ')

    if mode == PositionXGame.MODE_GROUP:
        if not group_session or not isinstance(group_session, ActivityGroupSession):
            raise ActivityError('โหมดเล่นแบบกลุ่มต้องเลือกชุดจับกลุ่มก่อน')
        group_counts = [
            ActivityGroupMember.objects.filter(session=group_session, group=g).count()
            for g in group_session.groups.all()
        ]
        non_empty = [c for c in group_counts if c > 0]
        if not non_empty:
            raise ActivityError('ชุดจับกลุ่มที่เลือกยังไม่มีสมาชิก')
        max_table_players = max(non_empty)
    else:
        group_session = None
        max_table_players = get_current_students_qs(yr).count()
        if max_table_players <= 0:
            raise ActivityError('ไม่พบนักเรียนปัจจุบันในปีการศึกษานี้')

    min_required = max_table_players * hand_size + num_rows
    if total_cards < min_required:
        raise ActivityError(
            f'จำนวนการ์ดทั้งหมด ({total_cards} ใบ) ไม่เพียงพอสำหรับ {max_table_players} คน × {hand_size} ใบ + {num_rows} ใบตั้งต้น (ต้องมีอย่างน้อย {min_required} ใบ)'
        )

    game = PositionXGame.objects.create(
        academic_year=yr,
        title=title[:150],
        mode=mode,
        group_session=group_session,
        total_cards=total_cards,
        position_x=position_x,
        num_rows=num_rows,
        hand_size=hand_size,
        auto_pick_min_row=bool(auto_pick_min_row),
        show_scoreboard_to_students=bool(show_scoreboard_to_students),
        status=PositionXGame.STATUS_WAITING,
        created_by=created_by,
    )
    invalidate_activity_badge_cache(yr)
    return game


def _deal_table(table, players_users, game):
    deck = list(range(1, game.total_cards + 1))
    random.shuffle(deck)
    starters = sorted(deck[:game.num_rows])
    table.rows_state = [[c] for c in starters]
    table.current_round = 1
    table.phase = PositionXTable.PHASE_SELECTING
    table.pending_resolution = []
    table.choosing_user = None
    table.choosing_card = None
    table.last_round_log = []
    table.history_logs = []
    table.save()

    offset = game.num_rows
    to_create = []
    for stu in players_users:
        hand = sorted(deck[offset:offset + game.hand_size])
        offset += game.hand_size
        to_create.append(PositionXPlayer(table=table, user=stu, hand=hand))
    if to_create:
        PositionXPlayer.objects.bulk_create(to_create)


def start_positionx_game(game):
    with transaction.atomic():
        game = PositionXGame.objects.select_for_update().get(pk=game.pk)
        if game.status != PositionXGame.STATUS_WAITING:
            raise ActivityError('เกมนี้เริ่มไปแล้วหรือจบไปแล้ว')

        game.tables.all().delete()
        if game.mode == PositionXGame.MODE_SOLO:
            students = list(get_logged_in_today_students_qs(game.academic_year))
            if not students:
                raise ActivityError('ยังไม่มีนักเรียนที่เข้าสู่ระบบอยู่ในขณะนี้ กรุณาให้นักเรียน Login เข้ามาก่อนเริ่มเกม')
            min_req = len(students) * game.hand_size + game.num_rows
            if game.total_cards < min_req:
                raise ActivityError(f'การ์ดไม่พอสำหรับ {len(students)} คน (ต้องมีอย่างน้อย {min_req} ใบ)')
            table = PositionXTable.objects.create(game=game, group=None)
            _deal_table(table, students, game)
        else:
            if not game.group_session_id:
                raise ActivityError('ไม่พบชุดจับกลุ่มสำหรับเกมนี้')
            bounds = get_today_login_bounds()
            active_keys = get_active_session_keys()
            created = 0
            for grp in game.group_session.groups.order_by('number', 'id'):
                members = [
                    m.user
                    for m in ActivityGroupMember.objects.filter(session=game.group_session, group=grp)
                    .select_related('user')
                    .order_by('user__camp1_code')
                    if is_current_student(m.user, game.academic_year) and is_student_logged_in_today(m.user, bounds=bounds, active_keys=active_keys)
                ]
                if not members:
                    continue
                min_req = len(members) * game.hand_size + game.num_rows
                if game.total_cards < min_req:
                    raise ActivityError(f'การ์ดไม่พอสำหรับ {grp.name} ({len(members)} คน ต้องมีอย่างน้อย {min_req} ใบ)')
                table = PositionXTable.objects.create(game=game, group=grp)
                _deal_table(table, members, game)
                created += 1
            if created == 0:
                raise ActivityError('ยังไม่มีสมาชิกในชุดกลุ่มที่เข้าสู่ระบบอยู่ในขณะนี้')

        game.status = PositionXGame.STATUS_PLAYING
        game.started_at = timezone.now()
        game.finished_at = None
        game.save(update_fields=['status', 'started_at', 'finished_at'])
        game.bump_revision()
    return game


def _apply_row_take(player, rows_state, row_idx, card, round_num):
    taken = list(rows_state[row_idx])
    rows_state[row_idx] = [card]
    player.penalty_cards = list(player.penalty_cards) + taken
    player.penalty_score = len(player.penalty_cards)
    player.bust_count += 1
    player.save(update_fields=['penalty_cards', 'penalty_score', 'bust_count'])
    return {
        'round': round_num,
        'user_id': player.user_id,
        'code': player.user.camp1_code,
        'name': player.user.get_full_name() or player.user.camp1_code,
        'card': card,
        'row_index': row_idx,
        'row_number': row_idx + 1,
        'busted': True,
        'taken_cards': taken,
        'points_added': len(taken),
        'total_score': player.penalty_score,
    }


def _continue_resolution(table):
    """ประมวลผลการลงการ์ดใน pending_resolution ทีละใบจนหมด หรือหยุดเมื่อรอผู้เล่นเลือกแถว"""
    game = table.game
    rows_state = [list(r) for r in table.rows_state]
    players_by_uid = {
        p.user_id: p
        for p in PositionXPlayer.objects.select_for_update().filter(table=table).select_related('user')
    }
    pending = list(table.pending_resolution or [])
    round_log = list(table.last_round_log or [])

    while pending:
        item = pending.pop(0)
        uid = item['user_id']
        card = int(item['card'])
        player = players_by_uid[uid]

        # หาแถวที่การ์ดใบสุดท้าย < card และมีค่ามากที่สุด
        best_idx = None
        best_tail = -1
        for idx, r in enumerate(rows_state):
            tail = r[-1]
            if tail < card and tail > best_tail:
                best_tail = tail
                best_idx = idx

        if best_idx is not None:
            if len(rows_state[best_idx]) >= game.position_x - 1:
                # ลงในตำแหน่งที่ X -> เก็บทั้งแถว!
                ev = _apply_row_take(player, rows_state, best_idx, card, table.current_round)
                ev['reason'] = f'ลงในตำแหน่งที่ {game.position_x}'
                round_log.append(ev)
            else:
                rows_state[best_idx].append(card)
                round_log.append({
                    'round': table.current_round,
                    'user_id': player.user_id,
                    'code': player.user.camp1_code,
                    'name': player.user.get_full_name() or player.user.camp1_code,
                    'card': card,
                    'row_index': best_idx,
                    'row_number': best_idx + 1,
                    'busted': False,
                    'taken_cards': [],
                    'points_added': 0,
                    'total_score': player.penalty_score,
                    'reason': 'วางต่อท้ายแถว',
                })
        else:
            # การ์ดต่ำกว่าทุกแถว
            if game.auto_pick_min_row:
                min_idx = min(range(len(rows_state)), key=lambda i: (len(rows_state[i]), i))
                ev = _apply_row_take(player, rows_state, min_idx, card, table.current_round)
                ev['reason'] = 'การ์ดต่ำกว่าทุกแถว (เก็บแถวน้อยสุดอัตโนมัติ)'
                round_log.append(ev)
            else:
                table.rows_state = rows_state
                table.pending_resolution = pending
                table.last_round_log = round_log
                table.phase = PositionXTable.PHASE_CHOOSING_ROW
                table.choosing_user_id = uid
                table.choosing_card = card
                table.revision += 1
                table.save()
                return table

    # จบรอบการลงการ์ดแล้ว
    history = list(table.history_logs or [])
    history.append({'round': table.current_round, 'events': round_log})
    table.rows_state = rows_state
    table.pending_resolution = []
    table.choosing_user = None
    table.choosing_card = None
    table.last_round_log = round_log
    table.history_logs = history

    any_cards_left = any(len(p.hand) > 0 for p in players_by_uid.values())
    if table.current_round >= game.hand_size or not any_cards_left:
        table.phase = PositionXTable.PHASE_FINISHED
    else:
        table.current_round += 1
        table.phase = PositionXTable.PHASE_SELECTING
    table.revision += 1
    table.save()

    # ตรวจสอบว่าทุกโต๊ะในเกมจบแล้วหรือไม่
    if not game.tables.exclude(phase=PositionXTable.PHASE_FINISHED).exists():
        game.status = PositionXGame.STATUS_FINISHED
        game.finished_at = timezone.now()
        game.save(update_fields=['status', 'finished_at'])

    return table


def _begin_round_resolution(table):
    players = list(PositionXPlayer.objects.select_for_update().filter(table=table).select_related('user'))
    chosen = []
    for p in players:
        card = p.selected_card
        if card is None:
            continue
        hand = list(p.hand)
        if card in hand:
            hand.remove(card)
        p.hand = hand
        p.selected_card = None
        p.save(update_fields=['hand', 'selected_card'])
        chosen.append({'user_id': p.user_id, 'card': int(card)})

    chosen.sort(key=lambda item: item['card'])
    table.pending_resolution = chosen
    table.last_round_log = []
    table.save(update_fields=['pending_resolution', 'last_round_log'])
    return _continue_resolution(table)


def _find_table_for_user(game, user):
    if game.mode == PositionXGame.MODE_SOLO:
        return game.tables.first()
    if not game.group_session_id:
        return None
    mem = ActivityGroupMember.objects.filter(session=game.group_session, user=user).first()
    if not mem:
        return None
    return game.tables.filter(group=mem.group).first()


def submit_positionx_card(game, user, card_num):
    if not is_current_student(user, game.academic_year):
        raise ActivityError('เฉพาะนักเรียนปัจจุบันเท่านั้นที่สามารถเล่นเกมได้')
    try:
        card_num = int(card_num)
    except (TypeError, ValueError):
        raise ActivityError('หมายเลขการ์ดไม่ถูกต้อง')

    with transaction.atomic():
        game = PositionXGame.objects.select_for_update().get(pk=game.pk)
        if game.status != PositionXGame.STATUS_PLAYING:
            raise ActivityError('เกมไม่ได้อยู่ในสถานะกำลังเล่น')

        table = _find_table_for_user(game, user)
        if not table:
            raise ActivityError('เกมนี้เริ่มไปแล้ว กรุณารอเกมรอบถัดไป (เฉพาะผู้ที่เข้าสู่ระบบตั้งแต่ต้นเกมเท่านั้น)')
        table = PositionXTable.objects.select_for_update().get(pk=table.pk)
        if table.phase != PositionXTable.PHASE_SELECTING:
            raise ActivityError('ขณะนี้ไม่ได้อยู่ในช่วงเลือกการ์ด')

        player = PositionXPlayer.objects.select_for_update().filter(table=table, user=user).first()
        if not player:
            raise ActivityError('เกมนี้เริ่มไปแล้ว กรุณารอเกมรอบถัดไป (เฉพาะผู้ที่เข้าสู่ระบบตั้งแต่ต้นเกมเท่านั้น)')
        if card_num not in (player.hand or []):
            raise ActivityError('การ์ดที่เลือกไม่อยู่ในมือของคุณ')

        player.selected_card = card_num
        player.save(update_fields=['selected_card'])

        if not PositionXPlayer.objects.filter(table=table, selected_card__isnull=True).exists():
            _begin_round_resolution(table)
        else:
            table.revision += 1
            table.save(update_fields=['revision'])

        game.bump_revision()
        return table


def choose_positionx_row(game, user, row_index, is_teacher_override=False):
    try:
        row_index = int(row_index)
    except (TypeError, ValueError):
        raise ActivityError('หมายเลขแถวไม่ถูกต้อง')

    with transaction.atomic():
        game = PositionXGame.objects.select_for_update().get(pk=game.pk)
        if is_teacher_override:
            # กรณีครูระบุ table หรือหาโต๊ะที่กำลัง choosing_row อยู่
            table = game.tables.filter(phase=PositionXTable.PHASE_CHOOSING_ROW).first()
        else:
            table = _find_table_for_user(game, user)
        if not table:
            raise ActivityError('ไม่พบโต๊ะที่รอเลือกแถว')
        return choose_positionx_row_on_table(game, table.pk, user, row_index, is_teacher_override=is_teacher_override)


def choose_positionx_row_on_table(game, table_id, user, row_index, is_teacher_override=False):
    try:
        row_index = int(row_index)
    except (TypeError, ValueError):
        raise ActivityError('หมายเลขแถวไม่ถูกต้อง')

    with transaction.atomic():
        game = PositionXGame.objects.select_for_update().get(pk=game.pk)
        table = PositionXTable.objects.select_for_update().filter(game=game, pk=table_id).first()
        if not table or table.phase != PositionXTable.PHASE_CHOOSING_ROW:
            raise ActivityError('โต๊ะนี้ไม่ได้รอการเลือกแถว')
        if not is_teacher_override and (not user or table.choosing_user_id != user.pk):
            raise ActivityError('ขณะนี้รอผู้เล่นคนอื่นเลือกแถว')
        rows_state = [list(r) for r in table.rows_state]
        if not (0 <= row_index < len(rows_state)):
            raise ActivityError('หมายเลขแถวไม่ถูกต้อง')

        player = PositionXPlayer.objects.select_for_update().get(table=table, user_id=table.choosing_user_id)
        ev = _apply_row_take(player, rows_state, row_index, int(table.choosing_card), table.current_round)
        ev['reason'] = 'การ์ดต่ำกว่าทุกแถว (เลือกเก็บแถว)'
        round_log = list(table.last_round_log or [])
        round_log.append(ev)
        table.rows_state = rows_state
        table.last_round_log = round_log
        table.choosing_user = None
        table.choosing_card = None
        table.save(update_fields=['rows_state', 'last_round_log', 'choosing_user', 'choosing_card'])

        _continue_resolution(table)
        game.bump_revision()
        return table


def force_resolve_positionx_round(game, table_id):
    """ครูสั่งสุ่มการ์ดให้คนที่ยังไม่เลือก แล้วดำเนินการจบรอบทันที"""
    with transaction.atomic():
        game = PositionXGame.objects.select_for_update().get(pk=game.pk)
        table = PositionXTable.objects.select_for_update().filter(game=game, pk=table_id).first()
        if not table:
            raise ActivityError('ไม่พบโต๊ะที่ระบุ')
        if table.phase == PositionXTable.PHASE_CHOOSING_ROW:
            rows_state = table.rows_state or []
            min_idx = min(range(len(rows_state)), key=lambda i: (len(rows_state[i]), i))
            return choose_positionx_row_on_table(game, table.pk, None, min_idx, is_teacher_override=True)
        if table.phase != PositionXTable.PHASE_SELECTING:
            raise ActivityError('โต๊ะนี้ไม่ได้อยู่ในช่วงเลือกการ์ด')

        for p in PositionXPlayer.objects.select_for_update().filter(table=table, selected_card__isnull=True):
            if p.hand:
                p.selected_card = random.choice(p.hand)
                p.save(update_fields=['selected_card'])
        _begin_round_resolution(table)
        game.bump_revision()
        return table


def set_positionx_scoreboard_visibility(game, show_scoreboard):
    with transaction.atomic():
        game = PositionXGame.objects.select_for_update().get(pk=game.pk)
        game.show_scoreboard_to_students = bool(show_scoreboard)
        game.save(update_fields=['show_scoreboard_to_students'])
        game.bump_revision()
    return game


def finish_positionx_game(game):
    with transaction.atomic():
        game = PositionXGame.objects.select_for_update().get(pk=game.pk)
        game.tables.update(phase=PositionXTable.PHASE_FINISHED)
        game.status = PositionXGame.STATUS_FINISHED
        game.finished_at = timezone.now()
        game.save(update_fields=['status', 'finished_at'])
        game.bump_revision()
    return game


def get_positionx_play_history(academic_year, viewer_user=None, is_teacher=False):
    """รวบรวมประวัติการเล่นเกม Position X และคะแนนสะสมหลายรอบในปีการศึกษา"""
    games = list(
        PositionXGame.objects.filter(
            academic_year=int(academic_year),
            status__in=(PositionXGame.STATUS_PLAYING, PositionXGame.STATUS_FINISHED),
        ).order_by('-created_at', '-id')
    )
    cumulative = {}
    game_records = []

    for g in games:
        tables = list(g.tables.select_related('group').prefetch_related('players__user'))
        if is_teacher:
            tables_summary = []
            for t in tables:
                players = list(t.players.all())
                for p in players:
                    u = p.user
                    entry = cumulative.setdefault(u.pk, {
                        'user_id': u.pk,
                        'code': u.camp1_code,
                        'full_name': u.get_full_name() or u.camp1_code,
                        'games_played': 0,
                        'total_score': 0,
                        'total_busts': 0,
                        'wins': 0,
                    })
                    entry['games_played'] += 1
                    entry['total_score'] += p.penalty_score
                    entry['total_busts'] += p.bust_count
                min_s = min((p.penalty_score for p in players), default=0)
                max_s = max((p.penalty_score for p in players), default=0)
                winners = [p for p in players if t.phase == PositionXTable.PHASE_FINISHED and p.penalty_score == min_s]
                for w in winners:
                    cumulative[w.user_id]['wins'] += 1
                losers = [p for p in players if t.phase == PositionXTable.PHASE_FINISHED and p.penalty_score == max_s and max_s > min_s]
                tables_summary.append({
                    'label': t.group.name if t.group else 'ทั้งห้อง',
                    'phase': t.phase,
                    'winners': [f'{w.user.camp1_code} ({w.penalty_score})' for w in winners],
                    'losers': [f'{l.user.camp1_code} ({l.penalty_score})' for l in losers],
                })
            game_records.append({
                'id': g.pk,
                'title': g.title,
                'mode_label': g.get_mode_display(),
                'status': g.status,
                'status_label': g.get_status_display(),
                'total_cards': g.total_cards,
                'position_x': g.position_x,
                'hand_size': g.hand_size,
                'tables': tables_summary,
            })
        elif viewer_user:
            my_table = next(
                (t for t in tables if any(p.user_id == viewer_user.pk for p in t.players.all())),
                None,
            )
            if not my_table:
                continue
            players = list(my_table.players.all())
            my_p = next(p for p in players if p.user_id == viewer_user.pk)
            entry = cumulative.setdefault(viewer_user.pk, {
                'user_id': viewer_user.pk,
                'code': viewer_user.camp1_code,
                'full_name': viewer_user.get_full_name() or viewer_user.camp1_code,
                'games_played': 0,
                'total_score': 0,
                'total_busts': 0,
                'wins': 0,
            })
            entry['games_played'] += 1
            entry['total_score'] += my_p.penalty_score
            entry['total_busts'] += my_p.bust_count

            winners_list = []
            my_rank = None
            if g.show_scoreboard_to_students:
                ordered = sorted(players, key=lambda x: (x.penalty_score, x.user.camp1_code))
                my_rank = next((i for i, x in enumerate(ordered, start=1) if x.user_id == viewer_user.pk), None)
                min_s = min((p.penalty_score for p in players), default=0)
                if my_table.phase == PositionXTable.PHASE_FINISHED:
                    winners_list = [f'{p.user.camp1_code} {p.user.get_full_name()} ({p.penalty_score})'.strip()
                                    for p in ordered if p.penalty_score == min_s]
                    if my_p.penalty_score == min_s:
                        entry['wins'] += 1
            game_records.append({
                'id': g.pk,
                'title': g.title,
                'mode_label': g.get_mode_display(),
                'table_label': my_table.group.name if my_table.group else 'ทั้งห้อง',
                'status': g.status,
                'status_label': g.get_status_display(),
                'position_x': g.position_x,
                'my_score': my_p.penalty_score,
                'my_busts': my_p.bust_count,
                'my_rank': my_rank,
                'total_players': len(players),
                'scoreboard_visible': g.show_scoreboard_to_students,
                'winners': winners_list,
            })

    cum_rows = sorted(cumulative.values(), key=lambda r: (r['total_score'], -r['wins'], r['code']))
    return {
        'games': game_records,
        'cumulative': cum_rows,
    }


def _serialize_single_table(table, game, viewer_user=None, show_scoreboard=True, bounds=None, active_keys=None):
    players = list(table.players.select_related('user').order_by('penalty_score', 'user__camp1_code'))
    # คะแนนน้อยที่สุดชนะ คะแนนมากที่สุดแพ้
    max_score = max((p.penalty_score for p in players), default=0)
    min_score = min((p.penalty_score for p in players), default=0)

    players_data = []
    my_player = None
    selected_count = 0
    for idx, p in enumerate(players, start=1):
        if p.selected_card is not None:
            selected_count += 1
        d = student_display_dict(p.user, bounds=bounds, active_keys=active_keys)
        is_me = bool(viewer_user and p.user_id == viewer_user.pk)
        if is_me:
            my_player = p
        if show_scoreboard or is_me:
            players_data.append({
                'rank': idx if show_scoreboard else None,
                'user_id': p.user_id,
                'code': d['code'],
                'full_name': d['full_name'],
                'penalty_score': p.penalty_score,
                'penalty_count': len(p.penalty_cards or []),
                'bust_count': p.bust_count,
                'has_selected': p.selected_card is not None,
                'cards_left': len(p.hand or []),
                'is_me': is_me,
                'is_winner': bool(show_scoreboard and table.phase == PositionXTable.PHASE_FINISHED and players and p.penalty_score == min_score),
                'is_loser': bool(show_scoreboard and table.phase == PositionXTable.PHASE_FINISHED and players and p.penalty_score == max_score and max_score > min_score),
            })

    choosing_u_data = student_display_dict(table.choosing_user, bounds=bounds, active_keys=active_keys) if table.choosing_user else None

    def _filter_log_rows(entries):
        if show_scoreboard or not viewer_user:
            return list(entries or []) if show_scoreboard else []
        filtered = []
        for entry in (entries or []):
            if not isinstance(entry, dict):
                continue
            if entry.get('user_id') == viewer_user.pk:
                filtered.append(entry)
        return filtered

    return {
        'id': table.pk,
        'label': table.group.name if table.group else 'ทั้งห้อง (เล่นเดี่ยวพร้อมกัน)',
        'group_color': table.group.color if table.group else '#1a73e8',
        'current_round': table.current_round,
        'phase': table.phase,
        'phase_label': table.get_phase_display(),
        'rows_state': table.rows_state or [],
        'choosing_user': choosing_u_data,
        'choosing_card': table.choosing_card,
        'is_my_turn_to_choose_row': bool(
            viewer_user
            and table.phase == PositionXTable.PHASE_CHOOSING_ROW
            and table.choosing_user_id == viewer_user.pk
        ),
        'selected_count': selected_count,
        'total_players': len(players),
        'players': players_data,
        'last_round_log': _filter_log_rows(table.last_round_log),
        'history_logs': _filter_log_rows(table.history_logs),
        'my_hand': sorted(my_player.hand) if my_player else [],
        'my_selected_card': my_player.selected_card if my_player else None,
        'my_penalty_score': my_player.penalty_score if my_player else 0,
        'my_penalty_cards': my_player.penalty_cards if my_player else [],
        'winners': [p for p in players_data if p['is_winner']] if show_scoreboard else [],
        'losers': [p for p in players_data if p['is_loser']] if show_scoreboard else [],
    }


def serialize_positionx_state(game, viewer_user=None, is_teacher=False, table_id=None):
    tables = list(game.tables.select_related('group', 'choosing_user').order_by('group__number', 'id'))
    show_scoreboard = bool(is_teacher or game.show_scoreboard_to_students)
    my_table = None
    waiting_next_game = False
    if viewer_user and not is_teacher:
        if game.status != PositionXGame.STATUS_WAITING:
            enrolled = (
                PositionXPlayer.objects.filter(table__game=game, user=viewer_user)
                .select_related('table', 'table__group', 'table__choosing_user')
                .first()
            )
            if enrolled:
                my_table = enrolled.table
            else:
                my_table = None
                waiting_next_game = True

    bounds = get_today_login_bounds()
    active_keys = get_active_session_keys()
    if is_teacher:
        tables_data = [_serialize_single_table(t, game, viewer_user=None, show_scoreboard=True, bounds=bounds, active_keys=active_keys) for t in tables]
        active_table = None
        if table_id:
            active_table = next((td for td in tables_data if td['id'] == int(table_id)), None)
        if active_table is None and tables_data:
            active_table = tables_data[0]
        all_tables_summary = []
    else:
        tables_data = []
        active_table = (
            _serialize_single_table(my_table, game, viewer_user=viewer_user, show_scoreboard=show_scoreboard, bounds=bounds, active_keys=active_keys)
            if my_table else None
        )
        all_tables_summary = []
        if not waiting_next_game and show_scoreboard and game.mode == PositionXGame.MODE_GROUP and game.status == PositionXGame.STATUS_FINISHED:
            for t in tables:
                st = _serialize_single_table(t, game, viewer_user=viewer_user, show_scoreboard=True, bounds=bounds, active_keys=active_keys)
                all_tables_summary.append({
                    'id': st['id'],
                    'label': st['label'],
                    'winners': st['winners'],
                    'losers': st['losers'],
                })

    logged_in_ready_count = (
        get_logged_in_today_students_qs(game.academic_year).count()
        if game.status == PositionXGame.STATUS_WAITING else None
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
            'total_cards': game.total_cards,
            'position_x': game.position_x,
            'num_rows': game.num_rows,
            'hand_size': game.hand_size,
            'auto_pick_min_row': game.auto_pick_min_row,
            'show_scoreboard_to_students': game.show_scoreboard_to_students,
            'status': game.status,
            'status_label': game.get_status_display(),
            'group_session_title': game.group_session.title if game.group_session else '',
            'logged_in_ready_count': logged_in_ready_count,
        },
        'active_table': active_table,
        'tables': tables_data,
        'all_tables_summary': all_tables_summary,
    }
