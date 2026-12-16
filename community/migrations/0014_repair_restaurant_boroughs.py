from django.db import migrations

from restaurants.boroughs import (
    borough_for_place,
    borough_for_zip,
    state_zip_from_address,
)


def repair_restaurant_boroughs(apps, schema_editor):
    restaurant = apps.get_model("community", "Restaurant")
    place_enrichment = apps.get_model("community", "PlaceEnrichment")
    alias = schema_editor.connection.alias
    rows = restaurant.objects.using(alias)
    enrichments = place_enrichment.objects.using(alias)
    changed = []

    # Some converted rows kept the inspection location even though their
    # Google place ID and formatted address pointed to a different location.
    for row in rows.only("place_id", "address", "zipcode", "boro", "active").iterator():
        state, zipcode = state_zip_from_address(row.address)
        if not state:
            continue
        boro = borough_for_zip(zipcode) if state == "NY" else ""
        if state == "NY" and not boro:
            continue
        if boro and boro != row.boro:
            # A ZIP can straddle boroughs. Keep a matching Google address's
            # more precise sublocality when we have it cached.
            components = (
                enrichments.filter(
                    kind="restaurant_google",
                    key=f"google:{row.place_id}",
                    formatted_address=row.address,
                )
                .values_list("raw_json__addressComponents", flat=True)
                .first()
            )
            boro = borough_for_place(components, zipcode)
        active = row.active and state == "NY"
        if (row.boro, row.zipcode, row.active) != (boro, zipcode, active):
            row.boro, row.zipcode, row.active = boro, zipcode, active
            changed.append(row)

    rows.bulk_update(changed, ["boro", "zipcode", "active"], batch_size=500)


class Migration(migrations.Migration):
    dependencies = [("community", "0013_restaurant_photo_checked_at")]

    operations = [
        migrations.RunPython(repair_restaurant_boroughs, migrations.RunPython.noop)
    ]
