from django.db import migrations


def refresh_builtin_sdk_templates(apps, schema_editor):
    ActivityGameApp = apps.get_model('activities', 'ActivityGameApp')
    from activities.builtin_sdk_templates import BUILTIN_GAME_SEEDS
    from activities.services_customgame import sanitize_rules_html

    for item in BUILTIN_GAME_SEEDS:
        ActivityGameApp.objects.filter(
            builtin_key=item['builtin_key'],
            engine_mode='builtin',
        ).update(
            staff_code=item['staff_code'],
            student_code=item['student_code'],
            rules_html=sanitize_rules_html(item['rules_html']),
        )


class Migration(migrations.Migration):

    dependencies = [
        ('activities', '0015_seed_builtin_activity_games'),
    ]

    operations = [
        migrations.RunPython(refresh_builtin_sdk_templates, migrations.RunPython.noop),
    ]
