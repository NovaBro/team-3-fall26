from django.db import migrations

# Google place IDs from issue #207. Keep the scope fixed so this migration
# remains independent of future changes to the MenuStat matching rules.
REPORTED_PLACE_IDS = (
    "ChIJ7XYBGZ1ewokRCKXcLmlVdMY",  # Joe's
    "ChIJHW2sNhxewokRiuHtH0lPjnw",  # Dee's
    "ChIJa6n6ZaFbwokRwWghstJ_s6o",  # Gen
    "ChIJL2DQuUxhwokRMMr5aYckqKU",  # El Rey Del Taco
)


def invalidate_reported_caches(apps, schema_editor):
    database = schema_editor.connection.alias
    for model_name in ("HealthScore", "ReasonBlurb"):
        model = apps.get_model("community", model_name)
        model.objects.using(database).filter(place_id__in=REPORTED_PLACE_IDS).delete()


class Migration(migrations.Migration):
    dependencies = [("community", "0013_restaurant_photo_checked_at")]

    operations = [
        migrations.RunPython(invalidate_reported_caches, migrations.RunPython.noop)
    ]
