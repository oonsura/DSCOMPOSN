"""
Business logic สำหรับระบบจับกลุ่มกิจกรรม (เฉพาะนักเรียนปัจจุบัน)
"""
from collections import Counter
import random
import re

from django.db import transaction
from django.utils import timezone

from .helpers import (
    gender_label, get_current_students_qs, get_today_login_bounds,
    get_active_session_keys, infer_gender, is_current_student, is_student_logged_in_today, student_display_dict,
)
from .models import ActivityGroup, ActivityGroupMember, ActivityGroupSession, GROUP_COLORS, invalidate_activity_badge_cache

_HEX_COLOR_RE = re.compile(r'^#[0-9a-fA-F]{6}$')


class ActivityError(Exception):
    pass


def compute_group_capacities(total_students, group_count):
    """คำนวณความจุแต่ละกลุ่มให้เท่าๆ กัน (ต่างกันไม่เกิน 1 คน)"""
    if group_count <= 0:
        return []
    base, rem = divmod(max(0, int(total_students)), int(group_count))
    return [base + (1 if i < rem else 0) for i in range(int(group_count))]


def _sync_group_capacities(session, total_students):
    groups = list(session.groups.order_by('number', 'id'))
    caps = compute_group_capacities(total_students, len(groups))
    for g, cap in zip(groups, caps):
        if g.max_members != cap:
            g.max_members = cap
            g.save(update_fields=['max_members'])
    return groups


def _build_attr_extractors(use_school, use_level, use_gender):
    extractors = []
    if use_school:
        extractors.append(lambda u: (u.school_name or 'ไม่ระบุโรงเรียน').strip())
    if use_level:
        extractors.append(lambda u: (u.active_level or u.current_level or 'ไม่ระบุชั้น').strip())
    if use_gender:
        extractors.append(lambda u: infer_gender(u))
    return extractors


def _assign_with_filters(students, capacities, use_school, use_level, use_gender, existing_groups_users=None):
    """
    กระจายนักเรียนให้ครบทุกกลุ่มแบบสมดุลตาม filter ที่เลือก (โรงเรียน / ระดับชั้น / เพศ)
    ถ้าไม่ได้เลือก filter ใดเลย -> สุ่มมั่ว
    """
    g_count = len(capacities)
    if g_count == 0:
        return []

    buckets = [[] for _ in range(g_count)]
    fixed_counts = [len(existing_groups_users[i]) if existing_groups_users else 0 for i in range(g_count)]

    if not (use_school or use_level or use_gender):
        pool = list(students)
        random.shuffle(pool)
        idx = 0
        for g_idx in range(g_count):
            need = max(0, capacities[g_idx] - fixed_counts[g_idx])
            while need > 0 and idx < len(pool):
                buckets[g_idx].append(pool[idx])
                idx += 1
                need -= 1
        # เผื่อกรณีจำนวนคนเกิน capacity รวม
        while idx < len(pool):
            smallest = min(range(g_count), key=lambda i: fixed_counts[i] + len(buckets[i]))
            buckets[smallest].append(pool[idx])
            idx += 1
        return buckets

    extractors = _build_attr_extractors(use_school, use_level, use_gender)
    attr_counters = [
        [Counter(ext(u) for u in (existing_groups_users[g] if existing_groups_users else [])) for g in range(g_count)]
        for ext in extractors
    ]

    # นับความถี่ของแต่ละค่า เพื่อจัดคนในหมวดที่ใหญ่กว่าก่อน (ช่วยให้กระจายลงกลุ่มได้ทั่วถึง)
    total_freq = [Counter(ext(u) for u in students) for ext in extractors]
    shuffled = list(students)
    random.shuffle(shuffled)
    ordered = sorted(
        shuffled,
        key=lambda u: tuple(-total_freq[a][ext(u)] for a, ext in enumerate(extractors)),
    )

    # Phase 1: Randomized constrained greedy assignment
    for u in ordered:
        keys = [ext(u) for ext in extractors]
        eligible = [g for g in range(g_count) if (fixed_counts[g] + len(buckets[g])) < capacities[g]]
        if not eligible:
            eligible = list(range(g_count))

        def _score(g):
            # ให้ความสำคัญกับความซ้ำในกลุ่ม (ผลรวมความถี่เดิม + กำลังสองเพื่อเกลี่ยให้สม่ำเสมอ)
            overlap = sum(attr_counters[a][g][keys[a]] for a in range(len(extractors)))
            cur_fill = fixed_counts[g] + len(buckets[g])
            return (overlap, cur_fill, random.random())

        best_g = min(eligible, key=_score)
        buckets[best_g].append(u)
        for a in range(len(extractors)):
            attr_counters[a][best_g][keys[a]] += 1

    # Phase 2: Variance-minimizing 2-swap refinement (เฉพาะเมื่อมี buckets ที่มีสมาชิก > 0 อย่างน้อย 2 กลุ่ม)
    non_empty_groups = [g for g in range(g_count) if len(buckets[g]) > 0]
    if len(non_empty_groups) >= 2:
        def _total_variance():
            var = 0.0
            for a in range(len(extractors)):
                all_vals = set()
                for g in range(g_count):
                    all_vals.update(attr_counters[a][g].keys())
                for v in all_vals:
                    counts_v = [attr_counters[a][g][v] for g in range(g_count)]
                    mean_v = sum(counts_v) / g_count
                    var += sum((c - mean_v) ** 2 for c in counts_v)
            return var

        cur_var = _total_variance()
        max_iters = min(400, max(60, len(students) * 8))
        for _ in range(max_iters):
            if cur_var <= 1e-9:
                break
            g1, g2 = random.sample(non_empty_groups, 2)
            i1 = random.randrange(len(buckets[g1]))
            i2 = random.randrange(len(buckets[g2]))
            u1, u2 = buckets[g1][i1], buckets[g2][i2]
            k1 = [ext(u1) for ext in extractors]
            k2 = [ext(u2) for ext in extractors]
            if k1 == k2:
                continue

            # ลองสลับ
            for a in range(len(extractors)):
                attr_counters[a][g1][k1[a]] -= 1
                attr_counters[a][g1][k2[a]] += 1
                attr_counters[a][g2][k2[a]] -= 1
                attr_counters[a][g2][k1[a]] += 1
            new_var = _total_variance()
            if new_var < cur_var - 1e-9:
                buckets[g1][i1], buckets[g2][i2] = u2, u1
                cur_var = new_var
            else:
                # คืนค่าเดิม
                for a in range(len(extractors)):
                    attr_counters[a][g1][k1[a]] += 1
                    attr_counters[a][g1][k2[a]] -= 1
                    attr_counters[a][g2][k2[a]] += 1
                    attr_counters[a][g2][k1[a]] -= 1

    return buckets


def _normalize_selected_ids(raw_ids, valid_ids_set):
    cleaned = []
    seen = set()
    for val in (raw_ids or []):
        try:
            uid = int(val)
        except (TypeError, ValueError):
            continue
        if uid in valid_ids_set and uid not in seen:
            seen.add(uid)
            cleaned.append(uid)
    return cleaned


def get_session_eligible_students(session, all_students=None, bounds=None):
    """คืนรายชื่อนักเรียนที่มีสิทธิ์เข้าร่วมชุดจับกลุ่มนี้ตามเงื่อนไข (เลือกเอง / เฉพาะคน login / ทั้งหมด)"""
    if all_students is None:
        all_students = list(get_current_students_qs(session.academic_year))
    if session.has_custom_participants:
        sel = set(session.selected_student_ids or [])
        return [u for u in all_students if u.pk in sel]
    if session.only_logged_in_students:
        bounds = bounds or get_today_login_bounds()
        active_keys = get_active_session_keys()
        return [u for u in all_students if is_student_logged_in_today(u, bounds=bounds, active_keys=active_keys)]
    return all_students


def create_group_session(
    title,
    mode,
    group_count,
    distribute_school=False,
    distribute_level=False,
    distribute_gender=False,
    show_all_members_to_students=False,
    only_logged_in_students=False,
    has_custom_participants=False,
    selected_student_ids=None,
    created_by=None,
    year=None,
):
    from .helpers import get_current_year, next_series_title

    yr = int(year or get_current_year())
    title = (title or '').strip() or next_series_title(ActivityGroupSession, 'จับกลุ่ม', yr)
    if mode not in (ActivityGroupSession.MODE_TEACHER, ActivityGroupSession.MODE_SELF):
        raise ActivityError('รูปแบบการจับกลุ่มไม่ถูกต้อง')
    try:
        group_count = int(group_count)
    except (TypeError, ValueError):
        raise ActivityError('จำนวนกลุ่มต้องเป็นตัวเลข')
    if not (2 <= group_count <= 50):
        raise ActivityError('จำนวนกลุ่มต้องอยู่ระหว่าง 2 ถึง 50 กลุ่ม')

    all_students = list(get_current_students_qs(yr))
    valid_ids = {u.pk for u in all_students}
    cleaned_ids = _normalize_selected_ids(selected_student_ids, valid_ids) if has_custom_participants else []
    initial_status = (
        ActivityGroupSession.STATUS_OPEN
        if mode == ActivityGroupSession.MODE_SELF
        else ActivityGroupSession.STATUS_DRAFT
    )

    with transaction.atomic():
        session = ActivityGroupSession.objects.create(
            academic_year=yr,
            title=title[:150],
            mode=mode,
            group_count=group_count,
            distribute_school=bool(distribute_school),
            distribute_level=bool(distribute_level),
            distribute_gender=bool(distribute_gender),
            show_all_members_to_students=bool(show_all_members_to_students),
            only_logged_in_students=bool(only_logged_in_students),
            has_custom_participants=bool(has_custom_participants),
            selected_student_ids=cleaned_ids,
            status=initial_status,
            created_by=created_by,
        )
        eligible = get_session_eligible_students(session, all_students=all_students)
        caps = compute_group_capacities(len(eligible), group_count)
        for idx in range(group_count):
            ActivityGroup.objects.create(
                session=session,
                number=idx + 1,
                name=f'กลุ่มที่ {idx + 1}',
                color=GROUP_COLORS[idx % len(GROUP_COLORS)],
                max_members=caps[idx],
            )
        if mode == ActivityGroupSession.MODE_TEACHER and eligible:
            randomize_session_groups(
                session,
                distribute_school=bool(distribute_school),
                distribute_level=bool(distribute_level),
                distribute_gender=bool(distribute_gender),
                only_unassigned=False,
                actor=created_by,
            )
    invalidate_activity_badge_cache(yr)
    return session


def edit_group_session(
    session,
    title=None,
    mode=None,
    group_count=None,
    distribute_school=None,
    distribute_level=None,
    distribute_gender=None,
    show_all_members_to_students=None,
    only_logged_in_students=None,
    has_custom_participants=None,
    selected_student_ids=None,
):
    """ให้ครูแก้ไขการตั้งค่าและรายชื่อนักเรียนที่เข้าร่วมในชุดจับกลุ่มได้ (จนกว่าจะสรุป)"""
    with transaction.atomic():
        session = ActivityGroupSession.objects.select_for_update().get(pk=session.pk)
        if session.status == ActivityGroupSession.STATUS_FINALIZED:
            raise ActivityError('ชุดจับกลุ่มนี้สรุปแล้ว กรุณาปลดล็อกก่อนแก้ไข')

        if title is not None:
            t = str(title).strip()[:150]
            if not t:
                raise ActivityError('กรุณาระบุชื่อชุดจับกลุ่ม')
            session.title = t

        if mode is not None:
            if mode not in (ActivityGroupSession.MODE_TEACHER, ActivityGroupSession.MODE_SELF):
                raise ActivityError('รูปแบบการจับกลุ่มไม่ถูกต้อง')
            session.mode = mode
            if mode == ActivityGroupSession.MODE_SELF and session.status == ActivityGroupSession.STATUS_DRAFT:
                session.status = ActivityGroupSession.STATUS_OPEN

        if distribute_school is not None:
            session.distribute_school = bool(distribute_school)
        if distribute_level is not None:
            session.distribute_level = bool(distribute_level)
        if distribute_gender is not None:
            session.distribute_gender = bool(distribute_gender)
        if show_all_members_to_students is not None:
            session.show_all_members_to_students = bool(show_all_members_to_students)
        if only_logged_in_students is not None:
            session.only_logged_in_students = bool(only_logged_in_students)

        all_students = list(get_current_students_qs(session.academic_year))
        valid_ids = {u.pk for u in all_students}

        if has_custom_participants is not None:
            session.has_custom_participants = bool(has_custom_participants)
            if not session.has_custom_participants:
                session.selected_student_ids = []
        if selected_student_ids is not None and session.has_custom_participants:
            session.selected_student_ids = _normalize_selected_ids(selected_student_ids, valid_ids)

        if group_count is not None:
            try:
                new_gc = int(group_count)
            except (TypeError, ValueError):
                raise ActivityError('จำนวนกลุ่มต้องเป็นตัวเลข')
            if not (2 <= new_gc <= 50):
                raise ActivityError('จำนวนกลุ่มต้องอยู่ระหว่าง 2 ถึง 50 กลุ่ม')
            existing = {g.number: g for g in session.groups.all()}
            for num in range(1, new_gc + 1):
                if num not in existing:
                    ActivityGroup.objects.create(
                        session=session,
                        number=num,
                        name=f'กลุ่มที่ {num}',
                        color=GROUP_COLORS[(num - 1) % len(GROUP_COLORS)],
                        max_members=10,
                    )
            session.groups.filter(number__gt=new_gc).delete()
            session.group_count = new_gc

        session.save()

        # ลบสมาชิกที่ไม่อยู่ในรายชื่อผู้เข้าร่วมชุดปัจจุบันออก และปรับความจุกลุ่มให้เท่ากันใหม่
        eligible = get_session_eligible_students(session, all_students=all_students)
        eligible_ids = {u.pk for u in eligible}
        ActivityGroupMember.objects.filter(session=session).exclude(user_id__in=eligible_ids).delete()
        _sync_group_capacities(session, len(eligible))
        session.bump_revision()
    return session


def randomize_session_groups(
    session,
    distribute_school=None,
    distribute_level=None,
    distribute_gender=None,
    only_unassigned=False,
    actor=None,
):
    """สุ่มจับกลุ่ม (แบบมั่ว หรือแบบกระจายตาม filter โรงเรียน / ระดับชั้น / เพศ)"""
    with transaction.atomic():
        session = ActivityGroupSession.objects.select_for_update().get(pk=session.pk)
        if session.status == ActivityGroupSession.STATUS_FINALIZED:
            raise ActivityError('ชุดจับกลุ่มนี้ถูกสรุปและล็อกแล้ว กรุณาปลดล็อกก่อนแก้ไข')

        use_school = session.distribute_school if distribute_school is None else bool(distribute_school)
        use_level = session.distribute_level if distribute_level is None else bool(distribute_level)
        use_gender = session.distribute_gender if distribute_gender is None else bool(distribute_gender)

        session.distribute_school = use_school
        session.distribute_level = use_level
        session.distribute_gender = use_gender
        session.save(update_fields=['distribute_school', 'distribute_level', 'distribute_gender'])

        students = get_session_eligible_students(session)
        groups = _sync_group_capacities(session, len(students))
        if not groups:
            raise ActivityError('ไม่พบกลุ่มในกิจกรรมนี้')

        if only_unassigned:
            existing_memberships = list(
                ActivityGroupMember.objects.filter(session=session).select_related('user', 'group')
            )
            assigned_ids = {m.user_id for m in existing_memberships}
            target_students = [s for s in students if s.pk not in assigned_ids]
            existing_by_group = {g.pk: [] for g in groups}
            for m in existing_memberships:
                if m.group_id in existing_by_group:
                    existing_by_group[m.group_id].append(m.user)
            existing_list = [existing_by_group[g.pk] for g in groups]
            caps = [max(g.max_members, len(existing_by_group[g.pk])) for g in groups]
            # ขยาย cap ให้พอสำหรับคนที่เหลือกรณีมีกลุ่มเกินโควตา
            total_cap = sum(caps)
            needed = len(assigned_ids) + len(target_students)
            idx_c = 0
            while total_cap < needed and groups:
                caps[idx_c % len(caps)] += 1
                total_cap += 1
                idx_c += 1
        else:
            ActivityGroupMember.objects.filter(session=session).delete()
            target_students = students
            existing_list = [[] for _ in groups]
            caps = [g.max_members for g in groups]

        buckets = _assign_with_filters(
            target_students,
            caps,
            use_school,
            use_level,
            use_gender,
            existing_groups_users=existing_list,
        )
        to_create = []
        for g, members in zip(groups, buckets):
            for stu in members:
                to_create.append(
                    ActivityGroupMember(session=session, group=g, user=stu, assigned_by=actor)
                )
        if to_create:
            ActivityGroupMember.objects.bulk_create(to_create)

        session.bump_revision()
    return session


def student_move_self(session, user, target_group_id=None):
    """ให้นักเรียนปัจจุบันลากชื่อตัวเองไปยังกลุ่มที่ต้องการ (หรือถอดออก) จนกว่าครูจะสรุป"""
    if not is_current_student(user, session.academic_year):
        raise ActivityError('เฉพาะนักเรียนปัจจุบันเท่านั้นที่สามารถเข้าร่วมจับกลุ่มได้')

    with transaction.atomic():
        session = ActivityGroupSession.objects.select_for_update().get(pk=session.pk)
        if session.mode != ActivityGroupSession.MODE_SELF:
            raise ActivityError('ชุดจับกลุ่มนี้ครูเป็นผู้จัดกลุ่ม ไม่เปิดให้นักเรียนย้ายเอง')
        if session.status == ActivityGroupSession.STATUS_FINALIZED:
            raise ActivityError('ครูสรุปกลุ่มเรียบร้อยแล้ว ไม่สามารถย้ายกลุ่มได้อีก')
        if session.status != ActivityGroupSession.STATUS_OPEN:
            raise ActivityError('ยังไม่เปิดให้นักเรียนจับกลุ่มในขณะนี้')

        eligible = get_session_eligible_students(session)
        eligible_ids = {u.pk for u in eligible}
        if user.pk not in eligible_ids:
            raise ActivityError('รายชื่อของคุณไม่ได้อยู่ในรายชื่อผู้เข้าร่วมกิจกรรมจับกลุ่มรอบนี้')

        if target_group_id in (None, '', 0, '0'):
            ActivityGroupMember.objects.filter(session=session, user=user).delete()
            session.bump_revision()
            return None

        group = ActivityGroup.objects.filter(session=session, pk=target_group_id).first()
        if not group:
            raise ActivityError('ไม่พบกลุ่มที่เลือก')

        # ซิงก์ความจุตามจำนวนนักเรียนที่มีสิทธิ์เข้าร่วม
        _sync_group_capacities(session, len(eligible))
        group.refresh_from_db()

        current_other_count = (
            ActivityGroupMember.objects.filter(session=session, group=group)
            .exclude(user=user)
            .count()
        )
        if current_other_count >= group.max_members:
            raise ActivityError(f'{group.name} เต็มแล้ว ({group.max_members}/{group.max_members} คน)')

        ActivityGroupMember.objects.update_or_create(
            session=session,
            user=user,
            defaults={'group': group, 'assigned_by': user},
        )
        session.bump_revision()
        return group


def teacher_move_member(session, student_id, target_group_id=None, actor=None):
    """ครูย้ายนักเรียนคนใดก็ได้เข้ากลุ่มหรือนำออกจากกลุ่ม"""
    with transaction.atomic():
        session = ActivityGroupSession.objects.select_for_update().get(pk=session.pk)
        if session.status == ActivityGroupSession.STATUS_FINALIZED:
            raise ActivityError('ชุดจับกลุ่มนี้สรุปแล้ว กรุณาปลดล็อกก่อนแก้ไข')

        eligible = get_session_eligible_students(session)
        student = next((s for s in eligible if s.pk == student_id), None)
        if not student:
            raise ActivityError('ไม่พบข้อมูลนักเรียนในรายชื่อผู้เข้าร่วมกิจกรรมนี้')

        if target_group_id in (None, '', 0, '0'):
            ActivityGroupMember.objects.filter(session=session, user=student).delete()
            session.bump_revision()
            return None

        group = ActivityGroup.objects.filter(session=session, pk=target_group_id).first()
        if not group:
            raise ActivityError('ไม่พบกลุ่มปลายทาง')

        ActivityGroupMember.objects.update_or_create(
            session=session,
            user=student,
            defaults={'group': group, 'assigned_by': actor},
        )
        session.bump_revision()
        return group


def resize_session_groups(session, new_group_count, actor=None):
    try:
        new_group_count = int(new_group_count)
    except (TypeError, ValueError):
        raise ActivityError('จำนวนกลุ่มต้องเป็นตัวเลข')
    if not (2 <= new_group_count <= 50):
        raise ActivityError('จำนวนกลุ่มต้องอยู่ระหว่าง 2 ถึง 50 กลุ่ม')

    with transaction.atomic():
        session = ActivityGroupSession.objects.select_for_update().get(pk=session.pk)
        if session.status == ActivityGroupSession.STATUS_FINALIZED:
            raise ActivityError('ชุดจับกลุ่มนี้สรุปแล้ว กรุณาปลดล็อกก่อนเปลี่ยนจำนวนกลุ่ม')

        existing = {g.number: g for g in session.groups.all()}
        for num in range(1, new_group_count + 1):
            if num not in existing:
                ActivityGroup.objects.create(
                    session=session,
                    number=num,
                    name=f'กลุ่มที่ {num}',
                    color=GROUP_COLORS[(num - 1) % len(GROUP_COLORS)],
                    max_members=10,
                )
        session.groups.filter(number__gt=new_group_count).delete()
        session.group_count = new_group_count
        session.save(update_fields=['group_count'])
        eligible = get_session_eligible_students(session)
        _sync_group_capacities(session, len(eligible))
        session.bump_revision()
    return session


def set_session_status(session, new_status):
    if new_status not in (
        ActivityGroupSession.STATUS_DRAFT,
        ActivityGroupSession.STATUS_OPEN,
        ActivityGroupSession.STATUS_FINALIZED,
    ):
        raise ActivityError('สถานะไม่ถูกต้อง')
    with transaction.atomic():
        session = ActivityGroupSession.objects.select_for_update().get(pk=session.pk)
        session.status = new_status
        session.finalized_at = timezone.now() if new_status == ActivityGroupSession.STATUS_FINALIZED else None
        session.save(update_fields=['status', 'finalized_at'])
        session.bump_revision()
    return session


def set_session_visibility(session, show_all):
    with transaction.atomic():
        session = ActivityGroupSession.objects.select_for_update().get(pk=session.pk)
        session.show_all_members_to_students = bool(show_all)
        session.save(update_fields=['show_all_members_to_students'])
        session.bump_revision()
    return session


def recolor_group(session, group_id, color):
    color = (color or '').strip()
    if not _HEX_COLOR_RE.match(color):
        raise ActivityError('รหัสสีไม่ถูกต้อง (ต้องเป็น HEX เช่น #0ea5e9)')
    with transaction.atomic():
        session = ActivityGroupSession.objects.select_for_update().get(pk=session.pk)
        grp = session.groups.filter(pk=group_id).first()
        if not grp:
            raise ActivityError('ไม่พบกลุ่มที่ระบุ')
        grp.color = color.lower()
        grp.save(update_fields=['color'])
        session.bump_revision()
    return grp


def serialize_group_session_state(session, viewer_user=None, is_teacher=False):
    """สร้าง JSON snapshot ของชุดจับกลุ่ม (บังคับสิทธิ์การมองเห็นสมาชิกกลุ่มฝั่งเซิร์ฟเวอร์)"""
    bounds = get_today_login_bounds()
    active_keys = get_active_session_keys()
    all_students = list(get_current_students_qs(session.academic_year))
    students = get_session_eligible_students(session, all_students=all_students, bounds=bounds)
    student_map = {s.pk: s for s in students}
    groups = list(session.groups.order_by('number', 'id'))
    memberships = list(
        ActivityGroupMember.objects.filter(session=session)
        .select_related('user', 'group')
        .order_by('group__number', 'user__camp1_code')
    )

    members_by_group = {g.pk: [] for g in groups}
    assigned_user_ids = set()
    my_group_id = None
    for m in memberships:
        if m.user_id not in student_map:
            continue
        assigned_user_ids.add(m.user_id)
        if m.group_id in members_by_group:
            members_by_group[m.group_id].append(m.user)
        if viewer_user and m.user_id == viewer_user.pk:
            my_group_id = m.group_id

    can_see_all = bool(is_teacher or session.show_all_members_to_students)

    groups_data = []
    for g in groups:
        m_users = members_by_group.get(g.pk, [])
        is_mine = (my_group_id is not None and g.pk == my_group_id)
        show_members = bool(can_see_all or is_mine)
        if show_members:
            genders = Counter(infer_gender(u) for u in m_users)
            levels = Counter((u.active_level or u.current_level or 'ไม่ระบุ') for u in m_users)
            schools = len({(u.school_name or 'ไม่ระบุ').strip() for u in m_users})
            summary = {
                'male': genders.get('M', 0),
                'female': genders.get('F', 0),
                'unknown_gender': genders.get('U', 0),
                'school_count': schools,
                'levels': dict(sorted(levels.items())),
            }
            members_list = [student_display_dict(u, bounds=bounds, active_keys=active_keys) for u in m_users]
        else:
            summary = None
            members_list = []

        groups_data.append({
            'id': g.pk,
            'number': g.number,
            'name': g.name,
            'color': g.color,
            'max_members': g.max_members,
            'member_count': len(m_users),
            'is_full': len(m_users) >= g.max_members,
            'members_hidden': not show_members,
            'members': members_list,
            'summary': summary,
        })

    unassigned = (
        [student_display_dict(s, bounds=bounds, active_keys=active_keys) for s in students if s.pk not in assigned_user_ids]
        if can_see_all else []
    )
    unassigned_count = max(0, len(students) - len(assigned_user_ids))

    logged_in_today_count = sum(1 for u in all_students if is_student_logged_in_today(u, bounds=bounds, active_keys=active_keys))
    all_students_data = []
    if is_teacher:
        for u in all_students:
            d = student_display_dict(u, bounds=bounds, active_keys=active_keys)
            d['is_eligible'] = (u.pk in student_map)
            all_students_data.append(d)

    return {
        'ok': True,
        'revision': session.revision,
        'session': {
            'id': session.pk,
            'title': session.title,
            'academic_year': session.academic_year,
            'mode': session.mode,
            'mode_label': session.get_mode_display(),
            'group_count': session.group_count,
            'distribute_school': session.distribute_school,
            'distribute_level': session.distribute_level,
            'distribute_gender': session.distribute_gender,
            'show_all_members_to_students': session.show_all_members_to_students,
            'only_logged_in_students': session.only_logged_in_students,
            'has_custom_participants': session.has_custom_participants,
            'selected_student_ids': list(session.selected_student_ids or []),
            'status': session.status,
            'status_label': session.get_status_display(),
        },
        'stats': {
            'total_students': len(students),
            'assigned_count': len(assigned_user_ids),
            'unassigned_count': unassigned_count,
            'group_count': len(groups_data),
            'all_current_students_count': len(all_students),
            'logged_in_today_count': logged_in_today_count,
        },
        'groups': groups_data,
        'unassigned': unassigned,
        'all_students': all_students_data,
        'my_group_id': my_group_id,
        'viewer_is_eligible': bool(viewer_user and viewer_user.pk in student_map),
        'viewer_gender': gender_label(infer_gender(viewer_user)) if viewer_user else '',
    }
