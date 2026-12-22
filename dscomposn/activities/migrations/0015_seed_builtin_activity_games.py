from django.db import migrations


def seed_builtin_games(apps, schema_editor):
    ActivityGameApp = apps.get_model('activities', 'ActivityGameApp')
    from activities.builtin_sdk_templates import BUILTIN_GAME_SEEDS

    for item in BUILTIN_GAME_SEEDS:
        ActivityGameApp.objects.get_or_create(
            slug=item['slug'],
            defaults={
                'title': item['title'],
                'icon': item['icon'],
                'color_class': item['color_class'],
                'description': item['description'],
                'rules_html': item['rules_html'],
                'builtin_key': item['builtin_key'],
                'engine_mode': 'builtin',
                'supports_groups': item['supports_groups'],
                'lock_latecomers': item['lock_latecomers'],
                'enable_chat': item['enable_chat'],
                'staff_code': item['staff_code'],
                'student_code': item['student_code'],
                'sort_order': item['sort_order'],
                'is_enabled': True,
            },
        )


class Migration(migrations.Migration):

    dependencies = [
        ('activities', '0014_activitygameapp_customgamesession_and_more'),
    ]

    operations = [
        migrations.RunPython(seed_builtin_games, migrations.RunPython.noop),
    ]
