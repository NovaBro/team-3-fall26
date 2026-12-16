from django.urls import path

from community import views

app_name = "community"

urlpatterns = [
    path("<slug:kind>/<path:key>/rating/", views.rate, name="rate"),
    path("<slug:kind>/<path:key>/comment/", views.comment, name="comment"),
    path(
        "<slug:kind>/<path:key>/comment/<int:comment_id>/edit/",
        views.comment_edit,
        name="comment_edit",
    ),
    path(
        "<slug:kind>/<path:key>/comment/<int:comment_id>/delete/",
        views.comment_delete,
        name="comment_delete",
    ),
    path("<slug:kind>/<path:key>/photo/", views.photo, name="photo"),
    path(
        "<slug:kind>/<path:key>/photo/<int:photo_id>/delete/",
        views.photo_delete,
        name="photo_delete",
    ),
    path("<slug:kind>/<path:key>/report/", views.report, name="report"),
    path("<slug:kind>/<path:key>/", views.detail, name="detail"),
]
