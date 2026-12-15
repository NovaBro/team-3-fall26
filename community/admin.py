from django.contrib import admin

from community.models import (
    CommunitySubject,
    ContentReport,
    MenuScrape,
    PlaceEnrichment,
    PlaceReview,
    Restaurant,
    UserComment,
    UserPhoto,
    UserRating,
)


@admin.register(PlaceEnrichment)
class PlaceEnrichmentAdmin(admin.ModelAdmin):
    list_display = ("display_name", "kind", "rating", "fetched_at")
    search_fields = ("display_name", "key", "place_id")


@admin.register(Restaurant)
class RestaurantAdmin(admin.ModelAdmin):
    list_display = ("name", "boro", "cuisine", "rating", "rating_count", "fetched_at")
    list_filter = ("boro", "business_status")
    search_fields = ("name", "place_id", "zipcode")


@admin.register(ContentReport)
class ContentReportAdmin(admin.ModelAdmin):
    list_display = ("id", "reason", "status", "comment", "photo", "created_at")
    list_filter = ("status", "reason")


@admin.register(MenuScrape)
class MenuScrapeAdmin(admin.ModelAdmin):
    list_display = (
        "place_id",
        "status",
        "meal_count",
        "median_calories",
        "website_uri",
        "computed_at",
    )
    list_filter = ("status",)
    search_fields = ("place_id", "website_uri", "raw_notes")


admin.site.register([PlaceReview, CommunitySubject, UserRating, UserComment, UserPhoto])
