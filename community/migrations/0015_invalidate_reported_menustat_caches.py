from datetime import datetime, timezone

from django.db import migrations

# Google place IDs from issue #207. Keep the scope fixed so this migration
# remains independent of future changes to the MenuStat matching rules.
REPORTED_PLACE_IDS = (
    "ChIJ7XYBGZ1ewokRCKXcLmlVdMY",  # Joe's
    "ChIJHW2sNhxewokRiuHtH0lPjnw",  # Dee's
    "ChIJa6n6ZaFbwokRwWghstJ_s6o",  # Gen
    "ChIJL2DQuUxhwokRMMr5aYckqKU",  # El Rey Del Taco
)

# PR #263 merged at this instant. Keep scores calculated after the fix merged.
MATCHING_FIX_MERGED_AT = datetime(2026, 12, 3, 3, 14, 26, tzinfo=timezone.utc)


def invalidate_reported_scores(apps, schema_editor):
    database = schema_editor.connection.alias
    health_scores = apps.get_model("community", "HealthScore")
    health_scores.objects.using(database).filter(
        place_id__in=REPORTED_PLACE_IDS, computed_at__lt=MATCHING_FIX_MERGED_AT
    ).delete()


class Migration(migrations.Migration):
    dependencies = [("community", "0014_repair_restaurant_boroughs")]

    operations = [
        migrations.RunPython(invalidate_reported_scores, migrations.RunPython.noop)
    ]
