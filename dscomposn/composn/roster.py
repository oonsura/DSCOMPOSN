"""
Canonical student-roster & cohort classification helpers for DS-COMPOSN.

Single source of truth for distinguishing:
- Current cohort students for an academic year (excluding rights users for that year)
- Rights users for an academic year (with optional camp_level filter)
- Combined camp members (current students ordered before rights users)
"""
from django.db.models import Case, IntegerField, Q, Value, When

from .models import UseRecord, User


def rights_user_ids_for_year(year, *, camp_level=None):
    """Return a set of user IDs who confirmed rights for `year` (optionally filtered by `camp_level`)."""
    yr = int(year)
    qs = UseRecord.objects.filter(academic_year=yr, is_used=True)
    if camp_level is not None:
        qs = qs.filter(camp_level=int(camp_level))
    return set(qs.values_list('user_id', flat=True))


def current_cohort_q(year):
    """Query Q matching members belonging to `year` cohort by camp1_code prefix or explicit academic_year."""
    yr = int(year)
    yy = f'{yr % 100:02d}'
    return Q(camp1_code__istartswith=yy) | Q(academic_year=yr)


def is_current_cohort_user(user, year, *, require_active=False, exclude_rights=True, is_rights_user=None):
    """Canonical check whether `user` is a current cohort student in `year`."""
    if not user or getattr(user, 'role', '') != User.ROLE_MEMBER:
        return False
    if require_active and not getattr(user, 'is_active', False):
        return False
    yr = int(year)
    if exclude_rights:
        if is_rights_user is None:
            is_rights_user = UseRecord.objects.filter(user=user, academic_year=yr, is_used=True).exists()
        if is_rights_user:
            return False
    yy = f'{yr % 100:02d}'
    code = (getattr(user, 'camp1_code', '') or '').upper()
    return bool(
        code.startswith(yy)
        or getattr(user, 'academic_year', None) == yr
        or getattr(user, 'base_academic_year', None) == yr
    )


def current_students_qs(year, *, require_active=True, exclude_rights=True):
    """QuerySet of current cohort students for `year`, ordered by `camp1_code`."""
    yr = int(year)
    qs = User.objects.filter(role=User.ROLE_MEMBER)
    if require_active:
        qs = qs.filter(is_active=True)
    if exclude_rights:
        used_ids = rights_user_ids_for_year(yr)
        if used_ids:
            qs = qs.exclude(pk__in=used_ids)
    return qs.filter(current_cohort_q(yr)).order_by('camp1_code')


def camp_members_for_year(year, *, camp_level=1, require_active=True):
    """Return `(qs, used_ids)` for members participating in `year` (current cohort + rights users for `camp_level`)."""
    yr = int(year)
    used_ids = rights_user_ids_for_year(yr, camp_level=camp_level)
    cur_q = current_cohort_q(yr)
    is_current_q = (~Q(pk__in=used_ids) & cur_q) if used_ids else cur_q
    qs = User.objects.filter(role=User.ROLE_MEMBER)
    if require_active:
        qs = qs.filter(is_active=True)
    if used_ids:
        qs = qs.filter(cur_q | Q(pk__in=used_ids))
    else:
        qs = qs.filter(cur_q)
    qs = qs.annotate(
        cohort_order=Case(
            When(is_current_q, then=Value(0)),
            default=Value(1),
            output_field=IntegerField(),
        )
    ).order_by('cohort_order', 'camp1_code')
    return qs, used_ids
