"""
Business logic สำหรับเกม Fruit Basket (ตะกร้าผลไม้):
- 10 การ์ดผลไม้รูปการ์ตูน (แอปเปิล, กล้วย, ส้ม, องุ่น, แตงโม, สตรอว์เบอร์รี, มะม่วง, สับปะรด, เชอร์รี, กีวี)
- รองรับ 3 โหมด:
  1) solo: เล่นแบบเดี่ยวทั้งห้อง (คนละ 10 ใบ ลงรอบละ 1 ใบ)
  2) group_table: เล่นแบบกลุ่ม แข่งกันเองในแต่ละกลุ่ม (คนละ 10 ใบ ลงรอบละ 1 ใบ)
  3) group_team: เล่นแบบกลุ่ม ทีมแข่งทีมทั้งห้อง (ทีมละ 20 ใบ ชนิดละ 2 ใบ ลงรอบละ 2 ใบ อนุญาตให้ลงซ้ำได้)
     - สมาชิกในทีมโหวตเลือกการ์ดได้แบบเรียลไทม์ พร้อมสัญญาณด่วนและแชทสั้นเฉพาะทีม
     - ปิดรอบ/หมดเวลา ระบบส่ง 2 ใบที่ได้คะแนนโหวตเสียงข้างมากของทีมให้อัตโนมัติ
- ตะกร้า 10 ชนิดเรียงสุ่มแบบวนรอบ เปิดใช้ 4 ตะกร้าหน้าสุด (คะแนนตำแหน่ง 1, 2, 3, 4)
  เมื่อจบรอบ (ทั้งปกติและกรณีเสมอ) เลื่อน 2 ตะกร้าหน้าสุดไปต่อท้ายแถวทันที
- ผู้เล่นเลือกการ์ดจาก 4 ตะกร้าที่เปิด หากไม่มีผลไม้ใน 4 ตะกร้าบนมือ ให้เลือกทิ้งการ์ดอื่นในมือ (0 คะแนน ไม่นับรวมแข่งยอดสูงสุด)
- ตะกร้าใน 4 ตะกร้าที่มีจำนวนใบลงมากที่สุด (เดี่ยวตัวเดียว) จะถูกคัดออก (0 คะแนน)
- หาก "มากที่สุด" มีจำนวนเท่ากันตั้งแต่ 2 ตะกร้าขึ้นไป: คืนการ์ดรอบนั้นกลับเข้ามือทุกคน ไม่มีใครได้คะแนน แล้วเลื่อน 2 ตะกร้าไปต่อท้ายทันที
- ตะกร้าที่เหลือคำนวณ (จำนวนใบในตะกร้า × คะแนนตำแหน่ง 1–4) มอบให้ทุกคนที่ลงผลไม้นั้น (ลง 2 ใบในทีมได้คะแนนทั้ง 2 ใบ)
- มี Countdown เสริม (ค่าเริ่มต้น 30 วินาที) หากหมดเวลา/ไม่ส่ง ระบบสุ่มทิ้งการ์ดจากมือ (0 คะแนน ไม่นับรวมยอดตะกร้า)
- แสดงผลคะแนน + ตาราง TOP 20 แบบ 4 คอลัมน์ × 5 คน ทันทีทุกจบรอบ จนกว่าการ์ดหมดมือทุกคน
"""
from collections import Counter
from datetime import timedelta
import random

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
    FruitBasketGame,
    FruitBasketParticipant,
    FruitBasketPlay,
    FruitBasketTable,
    FruitBasketTeamMessage,
    FruitBasketTeamVote,
    invalidate_activity_badge_cache,
)
from .services_groups import ActivityError


FRUIT_CATALOG = [
    {
        'key': 'apple',
        'name': 'แอปเปิล',
        'emoji': '🍎',
        'color': '#dc2626',
        'bg': '#fef2f2',
        'border': '#fca5a5',
        'image_url': '/static/activities/fruitbasket/apple.svg',
        'basket_image_url': '/static/activities/fruitbasket/basket_apple.svg',
    },
    {
        'key': 'banana',
        'name': 'กล้วย',
        'emoji': '🍌',
        'color': '#ca8a04',
        'bg': '#fefce8',
        'border': '#fde047',
        'image_url': '/static/activities/fruitbasket/banana.svg',
        'basket_image_url': '/static/activities/fruitbasket/basket_banana.svg',
    },
    {
        'key': 'orange',
        'name': 'ส้ม',
        'emoji': '🍊',
        'color': '#ea580c',
        'bg': '#fff7ed',
        'border': '#fdba74',
        'image_url': '/static/activities/fruitbasket/orange.svg',
        'basket_image_url': '/static/activities/fruitbasket/basket_orange.svg',
    },
    {
        'key': 'grape',
        'name': 'องุ่น',
        'emoji': '🍇',
        'color': '#7e22ce',
        'bg': '#faf5ff',
        'border': '#d8b4fe',
        'image_url': '/static/activities/fruitbasket/grape.svg',
        'basket_image_url': '/static/activities/fruitbasket/basket_grape.svg',
    },
    {
        'key': 'watermelon',
        'name': 'แตงโม',
        'emoji': '🍉',
        'color': '#16a34a',
        'bg': '#f0fdf4',
        'border': '#86efac',
        'image_url': '/static/activities/fruitbasket/watermelon.svg',
        'basket_image_url': '/static/activities/fruitbasket/basket_watermelon.svg',
    },
    {
        'key': 'strawberry',
        'name': 'สตรอว์เบอร์รี',
        'emoji': '🍓',
        'color': '#e11d48',
        'bg': '#fff1f2',
        'border': '#fda4af',
        'image_url': '/static/activities/fruitbasket/strawberry.svg',
        'basket_image_url': '/static/activities/fruitbasket/basket_strawberry.svg',
    },
    {
        'key': 'mango',
        'name': 'มะม่วง',
        'emoji': '🥭',
        'color': '#d97706',
        'bg': '#fffbeb',
        'border': '#fcd34d',
        'image_url': '/static/activities/fruitbasket/mango.svg',
        'basket_image_url': '/static/activities/fruitbasket/basket_mango.svg',
    },
    {
        'key': 'pineapple',
        'name': 'สับปะรด',
        'emoji': '🍍',
        'color': '#b45309',
        'bg': '#fefce8',
        'border': '#facc15',
        'image_url': '/static/activities/fruitbasket/pineapple.svg',
        'basket_image_url': '/static/activities/fruitbasket/basket_pineapple.svg',
    },
    {
        'key': 'cherry',
        'name': 'เชอร์รี',
        'emoji': '🍒',
        'color': '#be123c',
        'bg': '#fff1f2',
        'border': '#fb7185',
        'image_url': '/static/activities/fruitbasket/cherry.svg',
        'basket_image_url': '/static/activities/fruitbasket/basket_cherry.svg',
    },
    {
        'key': 'kiwi',
        'name': 'กีวี',
        'emoji': '🥝',
        'color': '#4d7c0f',
        'bg': '#f7fee7',
        'border': '#bef264',
        'image_url': '/static/activities/fruitbasket/kiwi.svg',
        'basket_image_url': '/static/activities/fruitbasket/basket_kiwi.svg',
    },
]

FRUIT_MAP = {f['key']: f for f in FRUIT_CATALOG}
FRUIT_KEYS = [f['key'] for f in FRUIT_CATALOG]

TEAM_QUICK_SIGNALS = [
    '🎯 ดันใบนี้เลย!',
    '⚠️ ระวังโดนคัดออก!',
    '🔀 แยก 2 ตะกร้า',
    '💣 อัดซ้ำ 2 ใบวัดใจ!',
]

CHAT_QUICK_BANTER = [
    '😎 ลงตะกร้า 4 คะแนนกันเถอะ!',
    '🤫 ผมไม่ได้ลงใบนี้แน่นอน~',
    '🔥 ระวังตะกร้านี้แตกนะ!',
    '😂 อย่าตามผมมานะ!',
]

FRUITBASKET_DEFAULT_COUNTDOWN_SECONDS = 30
FRUITBASKET_OPEN_COUNT = 4
FRUITBASKET_ROTATE_COUNT = 2


def _initial_hand(cards_per_fruit=1):
    qty = int(cards_per_fruit)
    return {k: qty for k in FRUIT_KEYS}


def _hand_total(hand):
    return sum(max(0, int((hand or {}).get(k, 0) or 0)) for k in FRUIT_KEYS)


def _cards_per_round_for_mode(mode):
    return 2 if mode == FruitBasketGame.MODE_GROUP_TEAM else 1


def _fruit_label(key):
    info = FRUIT_MAP.get(key)
    return info['name'] if info else str(key)


def compute_hand_requirements(hand, open_baskets, cards_per_round=1):
    """คำนวณจำนวนการ์ดที่ต้องลงในรอบนี้ โดยแยกจำนวนใบที่ต้องลงจาก 4 ตะกร้า vs ทิ้งนอก 4 ตะกร้า"""
    remaining = _hand_total(hand)
    needed = min(int(cards_per_round), remaining)
    open_list = list(open_baskets or [])[:FRUITBASKET_OPEN_COUNT]
    open_set = set(open_list)
    avail_open_count = sum(max(0, int((hand or {}).get(k, 0) or 0)) for k in open_set)
    available_open_fruits = [k for k in open_list if max(0, int((hand or {}).get(k, 0) or 0)) > 0]
    req_open = min(needed, avail_open_count)
    req_discard = needed - req_open
    return {
        'remaining_total': remaining,
        'needed': needed,
        'req_open': req_open,
        'req_discard': req_discard,
        'avail_open_count': avail_open_count,
        'available_open_fruits': available_open_fruits,
        'must_discard': req_discard > 0,
        'is_pure_discard': (needed > 0 and req_open == 0),
    }


def validate_chosen_cards(hand, open_baskets, raw_cards, cards_per_round=1):
    """ตรวจสอบความถูกต้องและการมีอยู่จริงของการ์ดบนมือก่อนบันทึก"""
    reqs = compute_hand_requirements(hand, open_baskets, cards_per_round=cards_per_round)
    needed = reqs['needed']
    if needed <= 0:
        raise ActivityError('การ์ดในมือหมดแล้ว ไม่มีสิทธิ์ลงในรอบนี้')

    if isinstance(raw_cards, str):
        cards = [raw_cards]
    elif isinstance(raw_cards, (list, tuple)):
        cards = [str(c).strip() for c in raw_cards if str(c).strip()]
    else:
        cards = []

    if len(cards) != needed:
        raise ActivityError(f'กรุณาเลือกการ์ดให้ครบ {needed} ใบ')

    for k in cards:
        if k not in FRUIT_MAP:
            raise ActivityError(f'ไม่พบผลไม้ "{k}" ในระบบ')

    counts = Counter(cards)
    for k, cnt in counts.items():
        owned = max(0, int((hand or {}).get(k, 0) or 0))
        if cnt > owned:
            raise ActivityError(f'การ์ด "{_fruit_label(k)}" ในมือไม่เพียงพอ (เหลือ {owned} ใบ)')

    open_set = set(list(open_baskets or [])[:FRUITBASKET_OPEN_COUNT])
    chosen_open = sum(1 for k in cards if k in open_set)
    chosen_discard = needed - chosen_open

    if chosen_open < reqs['req_open']:
        raise ActivityError(
            f'ยังมีผลไม้ใน 4 ตะกร้าอยู่บนมือ ต้องเลือกจาก 4 ตะกร้าอย่างน้อย {reqs["req_open"]} ใบ'
        )
    if chosen_discard < reqs['req_discard']:
        raise ActivityError('ต้องเลือกการ์ดนอก 4 ตะกร้าเพื่อทิ้งให้ครบจำนวน')

    return cards, (chosen_discard > 0)


def _cards_to_canonical_slots(cards):
    """แปลงลิสต์การ์ดเป็น slot canonical [(fruit, 1), (fruit, 2), ...]"""
    seen = {}
    slots = []
    for k in (cards or []):
        idx = seen.get(k, 0) + 1
        seen[k] = idx
        slots.append((k, idx))
    return slots


def compute_team_majority(participant, open_baskets, votes, deterministic=True, seed_key=None):
    """คำนวณผลโหวตเสียงข้างมากของทีมจากโหวตสมาชิกทุกคน
    - แยก slot ใน 4 ตะกร้า กับนอก 4 ตะกร้าตามสิทธิ์บังคับของมือทีม
    - deterministic=True สำหรับแสดงผล preview บนหน้าจอ, False สำหรับสุ่มตัดสินเมื่อเสมอตอนปิดรอบจริง
    """
    hand = participant.hand or {}
    open_list = list(open_baskets or [])[:FRUITBASKET_OPEN_COUNT]
    open_set = set(open_list)
    reqs = compute_hand_requirements(hand, open_list, cards_per_round=2)
    needed = reqs['needed']

    owned_slots = []
    for k in FRUIT_KEYS:
        qty = max(0, int(hand.get(k, 0) or 0))
        for idx in range(1, qty + 1):
            owned_slots.append((k, idx))

    slot_voters = {slot: [] for slot in owned_slots}
    vote_rows = list(votes or [])
    for v in vote_rows:
        u = getattr(v, 'user', None)
        u_code = u.camp1_code if u else f'#{getattr(v, "user_id", "")}'
        u_id = getattr(v, 'user_id', None)
        for slot in _cards_to_canonical_slots(getattr(v, 'cards', []) or []):
            if slot in slot_voters:
                slot_voters[slot].append({'user_id': u_id, 'code': u_code})

    slot_counts = {slot: len(voters) for slot, voters in slot_voters.items()}
    fruit_vote_summary = {}
    for k in FRUIT_KEYS:
        qty = max(0, int(hand.get(k, 0) or 0))
        slots_k = [(k, i) for i in range(1, qty + 1)]
        total_v = sum(slot_counts.get(s, 0) for s in slots_k)
        s1_voters = slot_voters.get((k, 1), [])
        s2_voters = slot_voters.get((k, 2), [])
        fruit_vote_summary[k] = {
            'total_votes': total_v,
            'slot1_votes': len(s1_voters),
            'slot2_votes': len(s2_voters),
            'slot1_voters': [x['code'] for x in s1_voters],
            'slot2_voters': [x['code'] for x in s2_voters],
        }

    if needed <= 0 or not vote_rows:
        return {
            'selected_cards': [],
            'selected_slots': [],
            'has_vote_tie': False,
            'voted_count': len(vote_rows),
            'fruit_votes': fruit_vote_summary,
        }

    open_order_idx = {k: i for i, k in enumerate(open_list)}
    cat_order_idx = {k: i for i, k in enumerate(FRUIT_KEYS)}

    rng = random.Random(seed_key) if not deterministic else None

    def _pick_top(pool_slots, pick_n):
        if pick_n <= 0 or not pool_slots:
            return [], False
        # ตรวจสอบว่ามีเสมอกันตรงเส้นตัดอันดับหรือไม่
        sorted_desc = sorted(
            pool_slots,
            key=lambda s: (
                -slot_counts[s],
                open_order_idx.get(s[0], 99),
                cat_order_idx.get(s[0], 99),
                s[1],
            ),
        )
        cutoff_cnt = slot_counts[sorted_desc[min(pick_n, len(sorted_desc)) - 1]]
        above = [s for s in sorted_desc if slot_counts[s] > cutoff_cnt]
        at_cut = [s for s in sorted_desc if slot_counts[s] == cutoff_cnt]
        need_from_cut = pick_n - len(above)
        has_tie = len(at_cut) > need_from_cut and cutoff_cnt > 0
        if not deterministic:
            rng.shuffle(at_cut)
        picked = above + at_cut[:need_from_cut]
        return picked, has_tie

    open_pool = [s for s in owned_slots if s[0] in open_set]
    discard_pool = [s for s in owned_slots if s[0] not in open_set]

    picked_open, tie_open = _pick_top(open_pool, reqs['req_open'])
    picked_discard, tie_disc = _pick_top(discard_pool, reqs['req_discard'])
    picked_slots = picked_open + picked_discard

    return {
        'selected_cards': [s[0] for s in picked_slots],
        'selected_slots': [{'fruit': s[0], 'copy': s[1]} for s in picked_slots],
        'has_vote_tie': bool(tie_open or tie_disc),
        'voted_count': len(vote_rows),
        'fruit_votes': fruit_vote_summary,
    }


@transaction.atomic
def create_fruitbasket_game(
    title,
    mode,
    group_session=None,
    countdown_seconds=FRUITBASKET_DEFAULT_COUNTDOWN_SECONDS,
    show_scoreboard_to_students=True,
    created_by=None,
    year=None,
):
    yr = int(year or get_current_year())
    if mode not in (FruitBasketGame.MODE_SOLO, FruitBasketGame.MODE_GROUP_TABLE, FruitBasketGame.MODE_GROUP_TEAM):
        raise ActivityError('โหมดการเล่นไม่ถูกต้อง')

    try:
        cd_sec = int(countdown_seconds)
    except (TypeError, ValueError):
        cd_sec = FRUITBASKET_DEFAULT_COUNTDOWN_SECONDS
    cd_sec = max(10, min(180, cd_sec))

    clean_title = (title or '').strip() or next_series_title(FruitBasketGame, 'FB', yr)

    if mode in (FruitBasketGame.MODE_GROUP_TABLE, FruitBasketGame.MODE_GROUP_TEAM):
        if group_session is None:
            raise ActivityError('กรุณาเลือกชุดจับกลุ่มสำหรับโหมดกลุ่ม')
        groups = list(group_session.groups.prefetch_related('members__user').order_by('number'))
        non_empty_groups = [
            g for g in groups
            if any(is_current_student(m.user, yr) for m in g.members.all())
        ]
        if not non_empty_groups:
            raise ActivityError('ชุดกลุ่มที่เลือกยังไม่มีสมาชิกที่เป็นนักเรียนปัจจุบัน')
        if mode == FruitBasketGame.MODE_GROUP_TEAM and len(non_empty_groups) < 2:
            raise ActivityError('โหมดทีมแข่งทีมต้องมีกลุ่มที่มีสมาชิกอย่างน้อย 2 กลุ่ม')
    else:
        if not get_current_students_qs(yr).exists():
            raise ActivityError('ไม่พบนักเรียนปัจจุบันในปีการศึกษานี้')

    game = FruitBasketGame.objects.create(
        academic_year=yr,
        title=clean_title,
        mode=mode,
        group_session=group_session if mode != FruitBasketGame.MODE_SOLO else None,
        countdown_seconds=cd_sec,
        status=FruitBasketGame.STATUS_WAITING,
        current_round=1,
        show_scoreboard_to_students=bool(show_scoreboard_to_students),
        created_by=created_by,
    )

    invalidate_activity_badge_cache(yr)
    return game


def _find_participant_for_user(game, user):
    if not user or not getattr(user, 'is_authenticated', False):
        return None, None
    if game.mode == FruitBasketGame.MODE_GROUP_TEAM:
        if not game.group_session_id:
            return None, None
        m = (
            ActivityGroupMember.objects.select_related('group')
            .filter(group__session_id=game.group_session_id, user=user)
            .first()
        )
        if not m:
            return None, None
        tbl = game.tables.filter(group__isnull=True).first()
        if not tbl:
            return None, None
        p = tbl.participants.filter(group=m.group).select_related('group').first()
        if p and p.allowed_member_ids and user.pk not in p.allowed_member_ids:
            return None, None
        return tbl, p
    p = (
        FruitBasketParticipant.objects.select_related('table', 'table__group', 'user')
        .filter(table__game=game, user=user)
        .first()
    )
    return (p.table, p) if p else (None, None)


def start_fruitbasket_round(game):
    with transaction.atomic():
        g = FruitBasketGame.objects.select_for_update().get(pk=game.pk)
        if g.status == FruitBasketGame.STATUS_FINISHED:
            raise ActivityError('เกมจบแล้ว การ์ดหมดมือทุกคน')
        if g.status == FruitBasketGame.STATUS_ROUND_OPEN:
            raise ActivityError(f'กำลังเปิดรับการ์ดในรอบที่ {g.current_round} อยู่แล้ว')
        if g.status == FruitBasketGame.STATUS_WAITING:
            g.tables.all().delete()
            if g.mode == FruitBasketGame.MODE_SOLO:
                students = list(get_logged_in_today_students_qs(g.academic_year))
                if not students:
                    raise ActivityError('ยังไม่มีนักเรียนที่เข้าสู่ระบบอยู่ในขณะนี้ กรุณาให้นักเรียน Login เข้ามาก่อนเริ่มเกม')
                tbl = FruitBasketTable.objects.create(
                    game=g,
                    group=None,
                    basket_queue=random.sample(FRUIT_KEYS, len(FRUIT_KEYS)),
                    rounds_history=[],
                )
                FruitBasketParticipant.objects.bulk_create([
                    FruitBasketParticipant(table=tbl, user=stu, hand=_initial_hand(1))
                    for stu in students
                ])
            else:
                if not g.group_session_id:
                    raise ActivityError('ไม่พบชุดจับกลุ่มสำหรับเกมนี้')
                bounds = get_today_login_bounds()
                active_keys = get_active_session_keys()
                groups_with_members = []
                for grp in g.group_session.groups.prefetch_related('members__user').order_by('number'):
                    members = [
                        m.user
                        for m in grp.members.all()
                        if is_current_student(m.user, g.academic_year) and is_student_logged_in_today(m.user, bounds=bounds, active_keys=active_keys)
                    ]
                    if members:
                        groups_with_members.append((grp, members))
                if not groups_with_members:
                    raise ActivityError('ยังไม่มีสมาชิกในชุดกลุ่มที่เข้าสู่ระบบอยู่ในขณะนี้')
                if g.mode == FruitBasketGame.MODE_GROUP_TEAM:
                    if len(groups_with_members) < 2:
                        raise ActivityError('โหมดทีมแข่งทีมต้องมีกลุ่มที่มีผู้เข้าสู่ระบบอย่างน้อย 2 กลุ่ม')
                    tbl = FruitBasketTable.objects.create(
                        game=g,
                        group=None,
                        basket_queue=random.sample(FRUIT_KEYS, len(FRUIT_KEYS)),
                        rounds_history=[],
                    )
                    FruitBasketParticipant.objects.bulk_create([
                        FruitBasketParticipant(
                            table=tbl,
                            group=grp,
                            allowed_member_ids=[u.pk for u in members],
                            hand=_initial_hand(2),
                        )
                        for grp, members in groups_with_members
                    ])
                else:
                    for grp, members in groups_with_members:
                        tbl = FruitBasketTable.objects.create(
                            game=g,
                            group=grp,
                            basket_queue=random.sample(FRUIT_KEYS, len(FRUIT_KEYS)),
                            rounds_history=[],
                        )
                        FruitBasketParticipant.objects.bulk_create([
                            FruitBasketParticipant(table=tbl, user=stu, hand=_initial_hand(1))
                            for stu in members
                        ])
            g.current_round = 1
        elif g.status == FruitBasketGame.STATUS_ROUND_CLOSED:
            if not g.tables.filter(is_finished=False).exists():
                g.status = FruitBasketGame.STATUS_FINISHED
                g.countdown_ends_at = None
                g.save(update_fields=['status', 'countdown_ends_at'])
                raise ActivityError('การ์ดหมดมือทุกคนแล้ว')
            g.current_round = int(g.current_round) + 1
        g.status = FruitBasketGame.STATUS_ROUND_OPEN
        g.countdown_ends_at = None
        g.save(update_fields=['current_round', 'status', 'countdown_ends_at'])
        g.bump_revision()
    game.refresh_from_db()
    return game


def start_fruitbasket_countdown(game):
    with transaction.atomic():
        g = FruitBasketGame.objects.select_for_update().get(pk=game.pk)
        if g.status != FruitBasketGame.STATUS_ROUND_OPEN:
            raise ActivityError('เริ่มนับถอยหลังได้เฉพาะช่วงที่กำลังเปิดรับการ์ดเท่านั้น')
        secs = max(5, int(g.countdown_seconds or FRUITBASKET_DEFAULT_COUNTDOWN_SECONDS))
        g.countdown_ends_at = timezone.now() + timedelta(seconds=secs)
        g.save(update_fields=['countdown_ends_at'])
        g.bump_revision()
    game.refresh_from_db()
    return game


def cancel_fruitbasket_countdown(game):
    with transaction.atomic():
        g = FruitBasketGame.objects.select_for_update().get(pk=game.pk)
        if g.countdown_ends_at is not None:
            g.countdown_ends_at = None
            g.save(update_fields=['countdown_ends_at'])
            g.bump_revision()
    game.refresh_from_db()
    return game


def enforce_fruitbasket_countdown(game):
    """หากเปิดจับเวลานับถอยหลังไว้และหมดเวลาแล้ว ให้ปิดรอบและสุ่มทิ้งการ์ดให้ผู้ที่ไม่ส่งอัตโนมัติ (atomic claim)"""
    now = timezone.now()
    if (
        game.status == FruitBasketGame.STATUS_ROUND_OPEN
        and game.countdown_ends_at is not None
        and now >= game.countdown_ends_at
    ):
        updated = FruitBasketGame.objects.filter(
            pk=game.pk,
            status=FruitBasketGame.STATUS_ROUND_OPEN,
            countdown_ends_at__lte=now,
        ).update(countdown_ends_at=None)
        if updated != 1:
            game.refresh_from_db()
            return game
        try:
            close_fruitbasket_round(game)
        except ActivityError:
            pass
        game.refresh_from_db()
    return game


def reset_fruitbasket_round(game):
    with transaction.atomic():
        g = FruitBasketGame.objects.select_for_update().get(pk=game.pk)
        if g.status != FruitBasketGame.STATUS_ROUND_OPEN:
            raise ActivityError('รีเซ็ตรอบได้เฉพาะขณะที่กำลังเปิดรับการ์ดเท่านั้น')
        FruitBasketPlay.objects.filter(table__game=g, round_number=g.current_round).delete()
        FruitBasketTeamVote.objects.filter(table__game=g, round_number=g.current_round).delete()
        g.countdown_ends_at = None
        g.save(update_fields=['countdown_ends_at'])
        g.bump_revision()
    game.refresh_from_db()
    return game


def submit_fruitbasket_play(game, user, raw_cards):
    if not is_current_student(user, game.academic_year):
        raise ActivityError('อนุญาตเฉพาะนักเรียนปัจจุบันของปีการศึกษานี้เท่านั้น')

    expired = False
    with transaction.atomic():
        g = FruitBasketGame.objects.select_for_update().get(pk=game.pk)
        if (
            g.status == FruitBasketGame.STATUS_ROUND_OPEN
            and g.countdown_ends_at is not None
            and timezone.now() >= g.countdown_ends_at
        ):
            _resolve_all_tables_locked(g)
            expired = True
        else:
            if g.status != FruitBasketGame.STATUS_ROUND_OPEN:
                raise ActivityError('ขณะนี้ไม่ได้เปิดรับการ์ด')

            tbl, participant = _find_participant_for_user(g, user)
            if tbl is None or participant is None:
                raise ActivityError('เกมนี้เริ่มไปแล้ว กรุณารอเกมรอบถัดไป (เฉพาะผู้ที่เข้าสู่ระบบตั้งแต่ต้นเกมเท่านั้น)')
            if tbl.is_finished or _hand_total(participant.hand) <= 0:
                raise ActivityError('การ์ดในมือหมดแล้ว รอสรุปผลเมื่อผู้เล่นคนอื่นเล่นครบ')

            open_baskets = list(tbl.basket_queue or [])[:FRUITBASKET_OPEN_COUNT]
            cards_per_round = _cards_per_round_for_mode(g.mode)
            cards, is_discard = validate_chosen_cards(
                participant.hand, open_baskets, raw_cards, cards_per_round=cards_per_round,
            )

            if g.mode == FruitBasketGame.MODE_GROUP_TEAM:
                FruitBasketTeamVote.objects.update_or_create(
                    table=tbl,
                    round_number=g.current_round,
                    user=user,
                    defaults={
                        'participant': participant,
                        'cards': cards,
                    },
                )
            else:
                FruitBasketPlay.objects.update_or_create(
                    table=tbl,
                    round_number=g.current_round,
                    participant=participant,
                    defaults={
                        'cards': cards,
                        'is_discard': is_discard,
                        'is_timeout_discard': False,
                        'returned_to_hand': False,
                        'points_earned': 0,
                    },
                )
            g.bump_revision()

    if expired:
        game.refresh_from_db()
        raise ActivityError('หมดเวลานับถอยหลังแล้ว ระบบปิดรอบและสุ่มทิ้งการ์ดอัตโนมัติเรียบร้อย')

    game.refresh_from_db()
    return game


def send_fruitbasket_team_message(game, user, message, is_signal=False):
    if not is_current_student(user, game.academic_year):
        raise ActivityError('อนุญาตเฉพาะนักเรียนปัจจุบันเท่านั้น')

    text = (message or '').strip()
    if not text:
        raise ActivityError('กรุณาพิมพ์ข้อความหรือเลือกสัญญาณ')
    if len(text) > 100:
        text = text[:100]

    with transaction.atomic():
        g = FruitBasketGame.objects.select_for_update().get(pk=game.pk)
        if g.status not in (FruitBasketGame.STATUS_ROUND_OPEN, FruitBasketGame.STATUS_ROUND_CLOSED):
            raise ActivityError('สามารถแชทได้ระหว่างเกมเริ่มเปิดรอบแล้วเท่านั้น')
        tbl, participant = _find_participant_for_user(g, user)
        if tbl is None or participant is None:
            raise ActivityError('เกมนี้เริ่มไปแล้ว กรุณารอเกมรอบถัดไป (เฉพาะผู้ที่เข้าสู่ระบบตั้งแต่ต้นเกมเท่านั้น)')
        FruitBasketTeamMessage.objects.create(
            table=tbl,
            participant=participant if g.mode == FruitBasketGame.MODE_GROUP_TEAM else None,
            user=user,
            message=text,
            is_signal=bool(is_signal),
        )
        g.bump_revision()

    game.refresh_from_db()
    return game


def clear_fruitbasket_chat(game, table_id=None):
    with transaction.atomic():
        g = FruitBasketGame.objects.select_for_update().get(pk=game.pk)
        qs = FruitBasketTeamMessage.objects.filter(table__game=g, participant__isnull=True)
        if table_id:
            qs = qs.filter(table_id=int(table_id))
        qs.delete()
        g.bump_revision()
    game.refresh_from_db()
    return game


def set_fruitbasket_scoreboard_visibility(game, show):
    with transaction.atomic():
        g = FruitBasketGame.objects.select_for_update().get(pk=game.pk)
        g.show_scoreboard_to_students = bool(show)
        g.save(update_fields=['show_scoreboard_to_students'])
        g.bump_revision()
    game.refresh_from_db()
    return game


def _participant_meta(participant, mode):
    if mode == FruitBasketGame.MODE_GROUP_TEAM and participant.group:
        return {
            'participant_id': participant.pk,
            'group_id': participant.group_id,
            'user_id': None,
            'code': f'ทีม {participant.group.number}',
            'full_name': participant.group.name,
            'color': participant.group.color,
        }
    u = participant.user
    return {
        'participant_id': participant.pk,
        'group_id': participant.group_id,
        'user_id': participant.user_id,
        'code': u.camp1_code if u else f'#{participant.pk}',
        'full_name': (u.get_full_name() or u.camp1_code) if u else f'Participant #{participant.pk}',
        'color': '#0f172a',
    }


def _random_valid_cards(hand, open_baskets, cards_per_round):
    """สุ่มเลือกการ์ดที่ถูกต้องตามกติกาจากมือผู้เล่น (ใช้การ์ดใน 4 ตะกร้าก่อน หากไม่มีค่อยสุ่มทิ้ง)"""
    reqs = compute_hand_requirements(hand, open_baskets, cards_per_round=cards_per_round)
    open_list = list(open_baskets or [])[:FRUITBASKET_OPEN_COUNT]
    open_set = set(open_list)
    open_pool = []
    non_open_pool = []
    for k in FRUIT_KEYS:
        qty = max(0, int((hand or {}).get(k, 0) or 0))
        if qty <= 0:
            continue
        if k in open_set:
            open_pool.extend([k] * qty)
        else:
            non_open_pool.extend([k] * qty)
    picked_open = random.sample(open_pool, reqs['req_open']) if reqs['req_open'] > 0 else []
    picked_discard = random.sample(non_open_pool, reqs['req_discard']) if reqs['req_discard'] > 0 else []
    return picked_open + picked_discard


def _resolve_table_round(table, game):
    """ปิดและคำนวณคะแนนรอบปัจจุบันของ 1 กระดาน (อยู่ภายใต้ lock)"""
    if table.is_finished:
        return

    rnd = int(game.current_round)
    queue = list(table.basket_queue or FRUIT_KEYS)
    open_baskets = queue[:FRUITBASKET_OPEN_COUNT]
    pos_scores = {fruit: idx + 1 for idx, fruit in enumerate(open_baskets)}
    open_set = set(open_baskets)
    cards_per_round = _cards_per_round_for_mode(game.mode)

    participants = list(table.participants.select_related('user', 'group').order_by('id'))
    active_participants = [p for p in participants if _hand_total(p.hand) > 0]

    existing_plays = {
        pl.participant_id: pl
        for pl in FruitBasketPlay.objects.filter(table=table, round_number=rnd)
    }

    votes_by_participant = {}
    if game.mode == FruitBasketGame.MODE_GROUP_TEAM:
        all_votes = list(
            FruitBasketTeamVote.objects.filter(table=table, round_number=rnd)
            .select_related('user')
            .order_by('id')
        )
        for v in all_votes:
            votes_by_participant.setdefault(v.participant_id, []).append(v)

    resolved_entries = []  # list of (participant, play_obj, final_cards, is_discard, is_timeout_discard)
    for p in active_participants:
        hand = dict(p.hand or {})
        reqs = compute_hand_requirements(hand, open_baskets, cards_per_round=cards_per_round)
        needed = reqs['needed']

        if game.mode == FruitBasketGame.MODE_GROUP_TEAM:
            team_votes = votes_by_participant.get(p.pk, [])
            if team_votes:
                maj = compute_team_majority(
                    p, open_baskets, team_votes,
                    deterministic=False,
                    seed_key=f'{game.pk}:{rnd}:{p.pk}:{len(team_votes)}',
                )
                chosen = maj['selected_cards']
                is_timeout = False
            else:
                chosen = _random_valid_cards(hand, open_baskets, needed)
                is_timeout = True
            play_obj, _ = FruitBasketPlay.objects.update_or_create(
                table=table,
                round_number=rnd,
                participant=p,
                defaults={
                    'cards': chosen,
                    'is_discard': any(c not in open_set for c in chosen),
                    'is_timeout_discard': is_timeout,
                    'returned_to_hand': False,
                    'points_earned': 0,
                },
            )
            final_cards = list(chosen)
            is_discard = play_obj.is_discard
        else:
            play_obj = existing_plays.get(p.pk)
            if play_obj is None:
                chosen = _random_valid_cards(hand, open_baskets, needed)
                is_timeout = True
                is_discard = any(c not in open_set for c in chosen)
                play_obj = FruitBasketPlay.objects.create(
                    table=table,
                    round_number=rnd,
                    participant=p,
                    cards=chosen,
                    is_discard=is_discard,
                    is_timeout_discard=True,
                    returned_to_hand=False,
                    points_earned=0,
                )
                final_cards = chosen
            else:
                # ตรวจสอบการ์ดบนมืออีกครั้งเผื่อมีการ์ดที่ไม่ตรงกับมือจริง
                is_timeout = False
                raw_cards = list(play_obj.cards or [])
                try:
                    valid_cards, is_disc_flag = validate_chosen_cards(
                        hand, open_baskets, raw_cards, cards_per_round=cards_per_round,
                    )
                    final_cards = valid_cards
                    is_discard = is_disc_flag
                except ActivityError:
                    temp_hand = dict(hand)
                    owned_valid = []
                    for c in raw_cards:
                        if c in FRUIT_MAP and int(temp_hand.get(c, 0) or 0) > 0:
                            temp_hand[c] -= 1
                            owned_valid.append(c)
                    if len(owned_valid) == needed:
                        final_cards = owned_valid
                        is_discard = any(c not in open_set for c in final_cards)
                    else:
                        final_cards = _random_valid_cards(hand, open_baskets, needed)
                        is_timeout = True
                        is_discard = any(c not in open_set for c in final_cards)
                    play_obj.cards = final_cards
                    play_obj.is_discard = is_discard
                    play_obj.is_timeout_discard = is_timeout

        resolved_entries.append((p, play_obj, final_cards, is_discard, is_timeout))

    # นับจำนวนใบที่ลงใน 4 ตะกร้า (รวมใบที่ระบบสุ่มลงให้เมื่อหมดเวลา แต่ไม่นับใบทิ้งนอก 4 ตะกร้า)
    basket_counts = {f: 0 for f in open_baskets}
    for _, _, cards, is_disc, is_timeout in resolved_entries:
        for c in cards:
            if c in basket_counts:
                basket_counts[c] += 1

    max_count = max(basket_counts.values()) if basket_counts else 0
    top_baskets = [f for f in open_baskets if max_count > 0 and basket_counts[f] == max_count]
    is_tie = len(top_baskets) >= 2
    eliminated_fruit = top_baskets[0] if len(top_baskets) == 1 else None

    basket_score_per_card = {}
    for f in open_baskets:
        cnt = basket_counts[f]
        if is_tie or f == eliminated_fruit or cnt <= 0:
            basket_score_per_card[f] = 0
        else:
            basket_score_per_card[f] = cnt * pos_scores[f]

    # อัปเดตคะแนนและมือผู้เล่น
    players_by_basket = {f: [] for f in open_baskets}
    discard_players = []
    timeout_players = []

    for p, play_obj, cards, is_disc, is_timeout in resolved_entries:
        meta = _participant_meta(p, game.mode)
        if is_tie:
            # เสมอที่ยอดสูงสุด -> คืนการ์ดรอบนี้กลับเข้ามือทุกคน ไม่มีใครได้คะแนน
            play_obj.returned_to_hand = True
            play_obj.points_earned = 0
            play_obj.save(update_fields=['cards', 'is_discard', 'is_timeout_discard', 'returned_to_hand', 'points_earned'])
        else:
            # หักการ์ดออกจากมือ
            new_hand = dict(p.hand or {})
            for c in cards:
                cur_qty = max(0, int(new_hand.get(c, 0) or 0))
                if cur_qty > 0:
                    new_hand[c] = cur_qty - 1
            pts = 0
            for c in cards:
                if c in basket_score_per_card:
                    pts += basket_score_per_card[c]
            p.hand = new_hand
            p.total_score = int(p.total_score) + pts
            p.cards_played_count = int(p.cards_played_count) + len(cards)
            if is_disc:
                p.rounds_discarded_count = int(p.rounds_discarded_count) + 1
            p.save(update_fields=['hand', 'total_score', 'cards_played_count', 'rounds_discarded_count'])

            play_obj.returned_to_hand = False
            play_obj.points_earned = pts
            play_obj.save(update_fields=['cards', 'is_discard', 'is_timeout_discard', 'returned_to_hand', 'points_earned'])

        entry_summary = {
            **meta,
            'cards': cards,
            'points_earned': play_obj.points_earned,
            'is_timeout_discard': is_timeout,
            'returned_to_hand': play_obj.returned_to_hand,
        }
        if is_timeout:
            timeout_players.append(entry_summary)
        disc_cards = [c for c in cards if c not in open_set]
        for c in set(cards):
            if c in players_by_basket:
                cnt_in_c = sum(1 for x in cards if x == c)
                players_by_basket[c].append({
                    **meta,
                    'card_count': cnt_in_c,
                    'points_earned': cnt_in_c * basket_score_per_card[c] if not is_tie else 0,
                    'is_auto': is_timeout,
                })
        if disc_cards and not is_timeout:
            discard_players.append({**entry_summary, 'discard_cards': disc_cards})

    # สรุปรายละเอียด 4 ตะกร้าในรอบนี้
    basket_results = []
    for idx, f in enumerate(open_baskets):
        f_info = FRUIT_MAP[f]
        cnt = basket_counts[f]
        pos_pt = idx + 1
        status_kind = 'empty'
        if is_tie and f in top_baskets:
            status_kind = 'tied_max'
        elif f == eliminated_fruit:
            status_kind = 'eliminated'
        elif cnt > 0 and not is_tie:
            status_kind = 'scored'
        elif cnt > 0 and is_tie:
            status_kind = 'returned'

        basket_results.append({
            'fruit': f,
            'name': f_info['name'],
            'emoji': f_info['emoji'],
            'image_url': f_info['image_url'],
            'basket_image_url': f_info['basket_image_url'],
            'position': pos_pt,
            'position_score': pos_pt,
            'count': cnt,
            'per_card_score': basket_score_per_card[f],
            'status': status_kind,
            'players': players_by_basket[f],
        })

    # เลื่อน 2 ตะกร้าหน้าสุดไปต่อท้ายแถวเสมอเมื่อจบรอบ (รวมกรณีเสมอ)
    rotated_queue = queue[FRUITBASKET_ROTATE_COUNT:] + queue[:FRUITBASKET_ROTATE_COUNT]
    table.basket_queue = rotated_queue

    round_record = {
        'round': rnd,
        'open_baskets': open_baskets,
        'rotated_queue_after': rotated_queue,
        'is_tie': is_tie,
        'tied_baskets': top_baskets if is_tie else [],
        'eliminated_fruit': eliminated_fruit,
        'max_count': max_count,
        'baskets': basket_results,
        'discard_players': discard_players,
        'timeout_players': timeout_players,
        'active_count': len(active_participants),
    }

    history = list(table.rounds_history or [])
    history = [h for h in history if h.get('round') != rnd]
    history.append(round_record)
    history.sort(key=lambda h: h.get('round', 0))
    table.rounds_history = history

    # ตรวจสอบว่าการ์ดหมดมือทุกคนบนกระดานนี้หรือยัง
    all_empty = all(_hand_total(p.hand) == 0 for p in participants)
    table.is_finished = all_empty
    table.save(update_fields=['basket_queue', 'rounds_history', 'is_finished'])


def _resolve_all_tables_locked(game):
    for tbl in game.tables.all().order_by('group__number', 'id'):
        _resolve_table_round(tbl, game)
    all_done = not game.tables.filter(is_finished=False).exists()
    game.status = FruitBasketGame.STATUS_FINISHED if all_done else FruitBasketGame.STATUS_ROUND_CLOSED
    game.countdown_ends_at = None
    game.save(update_fields=['status', 'countdown_ends_at'])
    game.bump_revision()


def close_fruitbasket_round(game):
    with transaction.atomic():
        g = FruitBasketGame.objects.select_for_update().get(pk=game.pk)
        if g.status != FruitBasketGame.STATUS_ROUND_OPEN:
            raise ActivityError('ปิดรอบได้เฉพาะขณะที่กำลังเปิดรับการ์ดเท่านั้น')
        _resolve_all_tables_locked(g)
    game.refresh_from_db()
    return game


def _split_top20_columns(leaderboard):
    """แบ่ง TOP 20 ออกเป็น 4 คอลัมน์ คอลัมน์ละ 5 คน (1–5, 6–10, 11–15, 16–20)"""
    top20 = list(leaderboard[:20])
    cols = []
    for idx in range(4):
        start = idx * 5
        end = start + 5
        cols.append({
            'col_index': idx + 1,
            'range_label': f'อันดับ {start + 1}–{end}',
            'rows': top20[start:end],
        })
    return cols


def _serialize_fruitbasket_table(table, game, viewer_user=None, viewer_participant=None, is_teacher=False, show_scoreboard=True):
    queue = list(table.basket_queue or FRUIT_KEYS)
    open_keys = queue[:FRUITBASKET_OPEN_COUNT]
    waiting_keys = queue[FRUITBASKET_OPEN_COUNT:]

    open_baskets = []
    for idx, k in enumerate(open_keys):
        info = FRUIT_MAP[k]
        open_baskets.append({
            **info,
            'position': idx + 1,
            'position_score': idx + 1,
            'will_rotate_back': idx < FRUITBASKET_ROTATE_COUNT,
        })

    waiting_baskets = []
    for idx, k in enumerate(waiting_keys):
        info = FRUIT_MAP[k]
        waiting_baskets.append({
            **info,
            'queue_pos': FRUITBASKET_OPEN_COUNT + idx + 1,
        })

    participants = list(table.participants.select_related('user', 'group').order_by('id'))
    rounds_history = list(table.rounds_history or [])
    has_completed_round = len(rounds_history) > 0
    latest_round = rounds_history[-1] if rounds_history else None
    rnd = int(game.current_round)

    # คะแนนรอบล่าสุดของแต่ละผู้เล่น
    last_pts_map = {}
    if latest_round:
        prev_plays = FruitBasketPlay.objects.filter(table=table, round_number=latest_round.get('round'))
        for pl in prev_plays:
            last_pts_map[pl.participant_id] = {
                'points': pl.points_earned,
                'cards': pl.cards,
                'returned': pl.returned_to_hand,
                'is_timeout': pl.is_timeout_discard,
            }

    # สถานะการลงการ์ดในรอบปัจจุบัน
    active_participants = [p for p in participants if _hand_total(p.hand) > 0]
    submitted_ids = set()
    cur_plays_map = {}
    if game.status == FruitBasketGame.STATUS_ROUND_OPEN:
        if game.mode == FruitBasketGame.MODE_GROUP_TEAM:
            team_votes = list(FruitBasketTeamVote.objects.filter(table=table, round_number=rnd))
            voted_team_ids = {v.participant_id for v in team_votes}
            submitted_ids = voted_team_ids
        else:
            cur_plays = list(FruitBasketPlay.objects.filter(table=table, round_number=rnd))
            cur_plays_map = {pl.participant_id: pl for pl in cur_plays}
            submitted_ids = set(cur_plays_map.keys())

    # รายชื่อทั้งหมด (สำหรับติดตามผู้ค้างส่งและข้อมูลส่วนตัวของ viewer)
    all_entries = []
    for p in participants:
        meta = _participant_meta(p, game.mode)
        rem = _hand_total(p.hand)
        lp = last_pts_map.get(p.pk)
        is_me = bool(viewer_participant and viewer_participant.pk == p.pk)
        all_entries.append({
            **meta,
            'total_score': int(p.total_score),
            'remaining_cards': rem,
            'cards_played_count': int(p.cards_played_count),
            'last_round_points': lp['points'] if lp else 0,
            'last_round_cards': lp['cards'] if lp else [],
            'last_round_returned': lp['returned'] if lp else False,
            'last_round_timeout': lp['is_timeout'] if lp else False,
            'has_submitted_current': (p.pk in submitted_ids) if rem > 0 else True,
            'is_me': is_me,
        })

    # สร้าง Leaderboard เฉพาะเมื่อผ่านรอบที่ 1 ไปแล้ว และแสดงเฉพาะผู้ที่มีคะแนน > 0
    scored_entries = [e for e in all_entries if e['total_score'] > 0] if has_completed_round else []
    scored_entries.sort(key=lambda e: (-e['total_score'], -e['last_round_points'], e['code']))
    full_leaderboard = []
    prev_score = None
    cur_rank = 0
    for idx, e in enumerate(scored_entries, start=1):
        if prev_score is None or e['total_score'] < prev_score:
            cur_rank = idx
            prev_score = e['total_score']
        full_leaderboard.append({**e, 'rank': cur_rank})

    vis_leaderboard = full_leaderboard if (show_scoreboard or is_teacher) else [e for e in full_leaderboard if e['is_me']]
    top20_columns = _split_top20_columns(vis_leaderboard) if has_completed_round else []
    winners = [e for e in vis_leaderboard if e['rank'] == 1] if vis_leaderboard else []

    # ข้อมูลเฉพาะผู้เล่น/ทีมของ viewer
    my_data = None
    if viewer_participant and viewer_participant.table_id == table.pk:
        vp = viewer_participant
        v_hand = dict(vp.hand or {})
        cards_per_round = _cards_per_round_for_mode(game.mode)
        reqs = compute_hand_requirements(v_hand, open_keys, cards_per_round=cards_per_round)
        my_ranked_entry = next((e for e in full_leaderboard if e['participant_id'] == vp.pk), None)
        my_raw_entry = next((e for e in all_entries if e['participant_id'] == vp.pk), None)

        hand_cards = []
        open_set = set(open_keys)
        for k in FRUIT_KEYS:
            info = FRUIT_MAP[k]
            qty = max(0, int(v_hand.get(k, 0) or 0))
            in_open = k in open_set
            pos_idx = (open_keys.index(k) + 1) if in_open else None
            hand_cards.append({
                **info,
                'qty': qty,
                'in_open_baskets': in_open,
                'position_score': pos_idx,
            })

        my_play_cards = []
        my_has_submitted = False
        team_payload = None

        if game.mode == FruitBasketGame.MODE_GROUP_TEAM:
            t_votes = list(
                FruitBasketTeamVote.objects.filter(table=table, round_number=rnd, participant=vp)
                .select_related('user')
                .order_by('id')
            )
            my_vote_obj = next((v for v in t_votes if viewer_user and v.user_id == viewer_user.pk), None)
            if my_vote_obj:
                my_play_cards = list(my_vote_obj.cards or [])
                my_has_submitted = True

            maj = compute_team_majority(vp, open_keys, t_votes, deterministic=True)
            members_qs = ActivityGroupMember.objects.filter(group=vp.group).select_related('user').order_by('user__camp1_code')
            if vp.allowed_member_ids:
                members_qs = members_qs.filter(user_id__in=vp.allowed_member_ids)
            voted_uids = {v.user_id for v in t_votes}
            team_members = [
                {
                    'user_id': m.user_id,
                    'code': m.user.camp1_code,
                    'full_name': m.user.get_full_name() or m.user.camp1_code,
                    'voted': m.user_id in voted_uids,
                    'is_me': bool(viewer_user and m.user_id == viewer_user.pk),
                }
                for m in members_qs
            ]
            recent_msgs = list(
                FruitBasketTeamMessage.objects.filter(table=table, participant=vp)
                .select_related('user')
                .order_by('-id')[:25]
            )
            recent_msgs.reverse()
            team_messages = [
                {
                    'id': msg.pk,
                    'user_id': msg.user_id,
                    'code': msg.user.camp1_code,
                    'message': msg.message,
                    'is_signal': msg.is_signal,
                    'is_me': bool(viewer_user and msg.user_id == viewer_user.pk),
                    'time': timezone.localtime(msg.created_at).strftime('%H:%M:%S'),
                }
                for msg in recent_msgs
            ]
            team_payload = {
                'group_name': vp.group.name if vp.group else '',
                'group_color': vp.group.color if vp.group else '#0f172a',
                'members': team_members,
                'voted_members_count': len(voted_uids),
                'total_members_count': len(team_members),
                'majority_cards': maj['selected_cards'],
                'has_vote_tie': maj['has_vote_tie'],
                'fruit_votes': maj['fruit_votes'],
                'messages': team_messages,
                'quick_signals': TEAM_QUICK_SIGNALS,
            }
        else:
            my_pl = cur_plays_map.get(vp.pk) if game.status == FruitBasketGame.STATUS_ROUND_OPEN else None
            if my_pl:
                my_play_cards = list(my_pl.cards or [])
                my_has_submitted = True

        my_data = {
            **_participant_meta(vp, game.mode),
            'total_score': int(vp.total_score),
            'rank': my_ranked_entry['rank'] if my_ranked_entry else None,
            'total_competitors': len(full_leaderboard),
            'remaining_total': reqs['remaining_total'],
            'cards_per_round': cards_per_round,
            'requirements': reqs,
            'hand_cards': hand_cards,
            'my_play_cards': my_play_cards,
            'has_submitted': my_has_submitted,
            'last_round_points': my_raw_entry['last_round_points'] if my_raw_entry else 0,
            'last_round_returned': my_raw_entry['last_round_returned'] if my_raw_entry else False,
            'team': team_payload,
        }

    # จำนวนคนที่ยังไม่ลงในรอบนี้ (ตรวจจากผู้เล่นทั้งหมด รวมถึงผู้ที่ยังได้ 0 คะแนน)
    pending_participants = [
        e for e in all_entries if e['remaining_cards'] > 0 and not e['has_submitted_current']
    ]

    # สำหรับครู: สรุปเฉพาะความคืบหน้าจำนวนคนโหวตแต่ละทีมขณะเปิดรับการ์ด (ยังไม่เปิดเผยชื่อผลไม้จนกว่าจะปิดรอบ)
    teacher_team_progress = []
    if is_teacher and game.mode == FruitBasketGame.MODE_GROUP_TEAM and game.status == FruitBasketGame.STATUS_ROUND_OPEN:
        all_t_votes = list(FruitBasketTeamVote.objects.filter(table=table, round_number=rnd).select_related('user'))
        v_map = {}
        for v in all_t_votes:
            v_map.setdefault(v.participant_id, []).append(v)
        for p in active_participants:
            meta = _participant_meta(p, game.mode)
            tv = v_map.get(p.pk, [])
            total_m = (
                len(p.allowed_member_ids)
                if p.allowed_member_ids
                else ActivityGroupMember.objects.filter(group=p.group).count()
            )
            teacher_team_progress.append({
                **meta,
                'voted_count': len(tv),
                'total_members': total_m,
            })

    show_latest = (
        game.status in (FruitBasketGame.STATUS_ROUND_CLOSED, FruitBasketGame.STATUS_FINISHED)
        and (show_scoreboard or is_teacher)
    )
    if is_teacher or show_scoreboard:
        visible_rounds_history = rounds_history
    elif viewer_participant:
        # ซ่อนผลผู้เล่นอื่นเมื่อปิดตารางคะแนน ให้เห็นเฉพาะสรุปคะแนนของตนเองในรอบที่จบแล้ว
        visible_rounds_history = []
        for rh in rounds_history:
            my_round_pts = 0
            baskets_list = rh.get('baskets') or []
            if baskets_list:
                for b in baskets_list:
                    for pl in (b.get('players') or []):
                        if pl.get('participant_id') == viewer_participant.pk:
                            my_round_pts += int(pl.get('points_earned', 0) or 0)
            else:
                for res in (rh.get('results') or []):
                    if res.get('participant_id') == viewer_participant.pk:
                        my_round_pts = int(res.get('points', 0) or 0)
                        break
            visible_rounds_history.append({
                'round_number': rh.get('round') if rh.get('round') is not None else rh.get('round_number'),
                'open_baskets': rh.get('open_baskets', []),
                'my_points': my_round_pts,
            })
    else:
        visible_rounds_history = []

    room_chat = None
    if game.mode in (FruitBasketGame.MODE_SOLO, FruitBasketGame.MODE_GROUP_TABLE):
        recent_room_msgs = list(
            FruitBasketTeamMessage.objects.filter(table=table, participant__isnull=True)
            .select_related('user')
            .order_by('-id')[:35]
        )
        recent_room_msgs.reverse()
        chat_title = (
            f'ห้องแชทปั่นเฉพาะกลุ่ม: {table.group.name}'
            if game.mode == FruitBasketGame.MODE_GROUP_TABLE and table.group
            else 'ห้องแชทปั่น / พูดคุยทั้งห้อง'
        )
        room_chat = {
            'title': chat_title,
            'quick_signals': CHAT_QUICK_BANTER,
            'can_send': bool(
                not is_teacher
                and viewer_participant
                and game.status in (FruitBasketGame.STATUS_ROUND_OPEN, FruitBasketGame.STATUS_ROUND_CLOSED)
            ),
            'messages': [
                {
                    'id': msg.pk,
                    'user_id': msg.user_id,
                    'code': msg.user.camp1_code,
                    'nickname': msg.user.nickname or '',
                    'message': msg.message,
                    'is_signal': msg.is_signal,
                    'is_me': bool(viewer_user and msg.user_id == viewer_user.pk),
                    'time': timezone.localtime(msg.created_at).strftime('%H:%M:%S'),
                }
                for msg in recent_room_msgs
            ],
        }

    return {
        'id': table.pk,
        'label': table.group.name if table.group else (
            'ทั้งห้อง (ทีมแข่งทีม)' if game.mode == FruitBasketGame.MODE_GROUP_TEAM else 'ทั้งห้อง (เล่นเดี่ยวพร้อมกัน)'
        ),
        'group_color': table.group.color if table.group else '#0f172a',
        'is_finished': table.is_finished,
        'has_completed_round': has_completed_round,
        'total_participants': len(participants),
        'active_participants_count': len(active_participants),
        'submitted_count': len(submitted_ids),
        'pending_codes': [e['code'] for e in pending_participants[:15]] if (is_teacher or show_scoreboard) else [],
        'open_baskets': open_baskets,
        'waiting_baskets': waiting_baskets,
        'rounds_history': visible_rounds_history,
        'latest_round': latest_round if show_latest else None,
        'leaderboard': vis_leaderboard,
        'top20_columns': top20_columns,
        'winners': winners,
        'my_participant': my_data,
        'teacher_team_progress': teacher_team_progress,
        'room_chat': room_chat,
    }


def serialize_fruitbasket_state(game, viewer_user=None, is_teacher=False, table_id=None):
    tables = list(game.tables.select_related('group').order_by('group__number', 'id'))
    show_scoreboard = bool(is_teacher or game.show_scoreboard_to_students)

    if is_teacher:
        waiting_next_game = False
        tables_data = [
            _serialize_fruitbasket_table(t, game, is_teacher=True, show_scoreboard=True)
            for t in tables
        ]
        active_table = None
        if table_id:
            active_table = next((td for td in tables_data if td['id'] == int(table_id)), None)
        if active_table is None and tables_data:
            active_table = tables_data[0]
    else:
        tables_data = []
        waiting_next_game = False
        my_tbl, my_p = _find_participant_for_user(game, viewer_user) if viewer_user else (None, None)
        if game.status != FruitBasketGame.STATUS_WAITING and my_p is None:
            my_tbl = None
            waiting_next_game = True
        active_table = (
            _serialize_fruitbasket_table(
                my_tbl, game,
                viewer_user=viewer_user,
                viewer_participant=my_p,
                is_teacher=False,
                show_scoreboard=show_scoreboard,
            )
            if my_tbl else None
        )

    now = timezone.now()
    countdown_active = bool(game.status == FruitBasketGame.STATUS_ROUND_OPEN and game.countdown_ends_at is not None)
    countdown_remaining_ms = (
        max(0, int((game.countdown_ends_at - now).total_seconds() * 1000))
        if countdown_active else None
    )
    logged_in_ready_count = (
        get_logged_in_today_students_qs(game.academic_year).count()
        if game.status == FruitBasketGame.STATUS_WAITING else None
    )

    return {
        'ok': True,
        'revision': game.revision,
        'scoreboard_hidden': not show_scoreboard,
        'waiting_next_game': waiting_next_game,
        'fruits': FRUIT_CATALOG,
        'game': {
            'id': game.pk,
            'title': game.title,
            'mode': game.mode,
            'mode_label': game.get_mode_display(),
            'cards_per_round': _cards_per_round_for_mode(game.mode),
            'cards_per_fruit': 2 if game.mode == FruitBasketGame.MODE_GROUP_TEAM else 1,
            'current_round': game.current_round,
            'status': game.status,
            'status_label': game.get_status_display(),
            'countdown_seconds': int(game.countdown_seconds or FRUITBASKET_DEFAULT_COUNTDOWN_SECONDS),
            'countdown_active': countdown_active,
            'countdown_ends_at': game.countdown_ends_at.isoformat() if countdown_active else None,
            'countdown_remaining_ms': countdown_remaining_ms,
            'logged_in_ready_count': logged_in_ready_count,
            'show_scoreboard_to_students': game.show_scoreboard_to_students,
            'group_session_title': game.group_session.title if game.group_session else '',
        },
        'active_table': active_table,
        'tables': tables_data,
    }
