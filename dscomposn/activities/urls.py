from django.urls import path

from . import views

app_name = 'activities'

urlpatterns = [
    # ครู / เจ้าหน้าที่
    path('staff/activities/groups/', views.staff_groups, name='staff_groups'),
    path('staff/activities/masterlogic/', views.staff_masterlogic, name='staff_masterlogic'),
    path('staff/activities/positionx/', views.staff_positionx, name='staff_positionx'),
    path('staff/activities/trophyline/', views.staff_trophyline, name='staff_trophyline'),
    path('staff/activities/fruitbasket/', views.staff_fruitbasket, name='staff_fruitbasket'),
    path('staff/activities/settings/', views.staff_game_settings, name='staff_game_settings'),
    path('staff/activities/settings/new/', views.staff_game_settings_edit, name='staff_game_settings_new'),
    path('staff/activities/settings/<int:app_id>/edit/', views.staff_game_settings_edit, name='staff_game_settings_edit'),
    path('staff/activities/settings/<int:app_id>/export/', views.staff_game_settings_export, name='staff_game_settings_export'),
    path('staff/activities/play/<slug:slug>/', views.staff_custom_game, name='staff_custom_game'),

    # นักเรียนปัจจุบัน
    path('activities/', views.student_lobby, name='student_lobby'),
    path('activities/groups/', views.student_groups, name='student_groups'),
    path('activities/masterlogic/', views.student_masterlogic, name='student_masterlogic'),
    path('activities/positionx/', views.student_positionx, name='student_positionx'),
    path('activities/trophyline/', views.student_trophyline, name='student_trophyline'),
    path('activities/fruitbasket/', views.student_fruitbasket, name='student_fruitbasket'),
    path('activities/play/<slug:slug>/', views.student_custom_game, name='student_custom_game'),

    # JSON APIs (ข้าม RememberPageStateMiddleware ภายใต้ /api/)
    path('api/activities/groups/<int:session_id>/state/', views.api_groups_state, name='api_groups_state'),
    path('api/activities/groups/<int:session_id>/student-move/', views.api_groups_student_move, name='api_groups_student_move'),
    path('api/activities/groups/<int:session_id>/teacher-action/', views.api_groups_teacher_action, name='api_groups_teacher_action'),

    path('api/activities/masterlogic/<int:game_id>/state/', views.api_masterlogic_state, name='api_masterlogic_state'),
    path('api/activities/masterlogic/<int:game_id>/guess/', views.api_masterlogic_guess, name='api_masterlogic_guess'),
    path('api/activities/masterlogic/<int:game_id>/teacher-action/', views.api_masterlogic_teacher_action, name='api_masterlogic_teacher_action'),

    path('api/activities/positionx/defaults/', views.api_positionx_defaults, name='api_positionx_defaults'),
    path('api/activities/positionx/<int:game_id>/state/', views.api_positionx_state, name='api_positionx_state'),
    path('api/activities/positionx/<int:game_id>/select-card/', views.api_positionx_select_card, name='api_positionx_select_card'),
    path('api/activities/positionx/<int:game_id>/choose-row/', views.api_positionx_choose_row, name='api_positionx_choose_row'),
    path('api/activities/positionx/<int:game_id>/teacher-action/', views.api_positionx_teacher_action, name='api_positionx_teacher_action'),

    path('api/activities/trophyline/defaults/', views.api_trophyline_defaults, name='api_trophyline_defaults'),
    path('api/activities/trophyline/<int:game_id>/state/', views.api_trophyline_state, name='api_trophyline_state'),
    path('api/activities/trophyline/<int:game_id>/submit/', views.api_trophyline_submit, name='api_trophyline_submit'),
    path('api/activities/trophyline/<int:game_id>/teacher-action/', views.api_trophyline_teacher_action, name='api_trophyline_teacher_action'),

    path('api/activities/fruitbasket/<int:game_id>/state/', views.api_fruitbasket_state, name='api_fruitbasket_state'),
    path('api/activities/fruitbasket/<int:game_id>/play/', views.api_fruitbasket_play, name='api_fruitbasket_play'),
    path('api/activities/fruitbasket/<int:game_id>/team-chat/', views.api_fruitbasket_team_chat, name='api_fruitbasket_team_chat'),
    path('api/activities/fruitbasket/<int:game_id>/teacher-action/', views.api_fruitbasket_teacher_action, name='api_fruitbasket_teacher_action'),

    path('api/activities/custom/<int:session_id>/state/', views.api_custom_game_state, name='api_custom_game_state'),
    path('api/activities/custom/<int:session_id>/submit/', views.api_custom_game_submit, name='api_custom_game_submit'),
    path('api/activities/custom/<int:session_id>/action/', views.api_custom_game_action, name='api_custom_game_action'),
    path('api/activities/custom/<int:session_id>/chat/', views.api_custom_game_chat, name='api_custom_game_chat'),
    path('api/activities/custom/<int:session_id>/staff-action/', views.api_custom_game_staff_action, name='api_custom_game_staff_action'),
]
