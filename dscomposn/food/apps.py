import uuid

from django.apps import AppConfig
from django.core.cache import cache
from django.db.models.signals import post_delete, post_migrate, post_save

DEFAULT_REASONS = ['ปกติ', 'ป่วย', 'ลากิจ', 'อื่นๆ']
DEFAULT_COLORS = [
    ('สีเหลือง', '#ffc107', 1),
    ('สีส้ม', '#fd7e14', 3),
    ('สีแดง', '#dc3545', 5),
]


def _invalidate_food_order_cache(sender, **kwargs):
    cache.delete('dscomposn:open_food_orders')


def _invalidate_survey_cache(sender, **kwargs):
    cache.delete('dscomposn:open_surveys')


def _invalidate_exam_seating_cache(sender, **kwargs):
    cache.delete('dscomposn:has_open_exam_plans')
    cache.set('dscomposn:exam_seating_ver', uuid.uuid4().hex[:12], 3600)


def ensure_defaults(sender, **kwargs):
    from .models import AbsenceReason, WarningColor

    if not AbsenceReason.objects.exists():
        for i, name in enumerate(DEFAULT_REASONS, start=1):
            AbsenceReason.objects.create(name=name, order=i)
    if not WarningColor.objects.exists():
        for i, (name, color, min_abs) in enumerate(DEFAULT_COLORS, start=1):
            WarningColor.objects.create(name=name, color=color, min_absences=min_abs, order=i)


class FoodConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'food'
    verbose_name = 'Food (เวลาเรียน / คะแนน / อาหาร)'

    def ready(self):
        post_migrate.connect(ensure_defaults, sender=self)
        from .models import (
            CampSurvey, CampSurveyQuestion, ExamRoom, ExamRoomProctor,
            ExamSeat, ExamSeatAssignment, ExamSeatingPlan, ExamSeatingPlanRoom, FoodOrder, TrainingDate,
        )
        for sig in (post_save, post_delete):
            sig.connect(_invalidate_food_order_cache, sender=FoodOrder)
            sig.connect(_invalidate_survey_cache, sender=CampSurvey)
            sig.connect(_invalidate_survey_cache, sender=CampSurveyQuestion)
            for exam_cls in (
                ExamRoom, ExamSeat, ExamSeatingPlan, ExamSeatingPlanRoom, ExamRoomProctor, ExamSeatAssignment,
                TrainingDate,
            ):
                sig.connect(_invalidate_exam_seating_cache, sender=exam_cls)
