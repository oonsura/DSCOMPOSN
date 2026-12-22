from django.contrib import admin

from composn.admin import SoftDeleteAdmin

from .models import (AbsenceReason, AcademicYearConfig, Attendance, Camp2Candidate, Camp2Workflow,
                     CampSurvey, CampSurveyAnswer, CampSurveyQuestion, CertificateRecipient, CertificateRecord,
                     CertificateSetting, CertificateYearStatus, ExamRoom, ExamRoomProctor, ExamSeat,
                     ExamSeatAssignment, ExamSeatingPlan, ExamSeatingPlanRoom, FoodMenu, FoodOrder,
                     FoodSelection, QualificationResult, Score, ScoreApproval, ScoreCategory, TrainingDate,
                     TrainingScheduleSlot, WarningColor)


@admin.register(Attendance)
class AttendanceAdmin(SoftDeleteAdmin):
    list_display = ('user', 'date', 'session_period', 'status', 'reason', 'is_deleted')
    search_fields = ('user__camp1_code',)


@admin.register(Score)
class ScoreAdmin(SoftDeleteAdmin):
    list_display = ('user', 'category', 'exam_no', 'score', 'max_score', 'is_deleted')


admin.site.register([
    AbsenceReason, AcademicYearConfig, WarningColor, ScoreCategory, TrainingDate, TrainingScheduleSlot,
    ScoreApproval, QualificationResult, Camp2Workflow, Camp2Candidate,
    CampSurvey, CampSurveyQuestion, CampSurveyAnswer,
    FoodOrder, FoodMenu, FoodSelection,
    CertificateSetting, CertificateYearStatus, CertificateRecipient, CertificateRecord,
    ExamRoom, ExamSeat, ExamSeatingPlan, ExamSeatingPlanRoom, ExamRoomProctor, ExamSeatAssignment,
])
