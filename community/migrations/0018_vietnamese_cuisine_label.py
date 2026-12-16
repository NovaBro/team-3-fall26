"""Rewrite Southeast Asian cuisine labels that came from Vietnamese places.

Google's vietnamese_restaurant type used to map to "Southeast Asian", so the
Search "Vietnamese" filter never matched. Mapping now stores "Vietnamese";
this updates every existing row (active and inactive).
"""

from django.db import migrations


def rewrite_southeast_asian_to_vietnamese(apps, schema_editor):
    database = schema_editor.connection.alias
    Restaurant = apps.get_model("community", "Restaurant")
    Restaurant.objects.using(database).filter(cuisine="Southeast Asian").update(
        cuisine="Vietnamese"
    )


def rewrite_vietnamese_to_southeast_asian(apps, schema_editor):
    database = schema_editor.connection.alias
    Restaurant = apps.get_model("community", "Restaurant")
    Restaurant.objects.using(database).filter(cuisine="Vietnamese").update(
        cuisine="Southeast Asian"
    )


class Migration(migrations.Migration):
    dependencies = [
        ("community", "0017_dietlabel"),
    ]

    operations = [
        migrations.RunPython(
            rewrite_southeast_asian_to_vietnamese,
            rewrite_vietnamese_to_southeast_asian,
        ),
    ]
