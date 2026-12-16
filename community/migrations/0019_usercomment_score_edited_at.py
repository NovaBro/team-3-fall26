from django.db import migrations, models
import django.core.validators


def copy_ratings_onto_comments(apps, schema_editor):
    """Attach each UserRating to that user's newest top-level Healthy Eats comment."""
    UserRating = apps.get_model("community", "UserRating")
    UserComment = apps.get_model("community", "UserComment")
    for rating in UserRating.objects.all().iterator():
        comment = (
            UserComment.objects.filter(
                subject_id=rating.subject_id,
                user_id=rating.user_id,
                parent__isnull=True,
                google_review__isnull=True,
                score__isnull=True,
            )
            .order_by("-created_at", "-pk")
            .first()
        )
        if comment is not None:
            comment.score = rating.score
            comment.save(update_fields=["score"])


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("community", "0018_vietnamese_cuisine_label"),
    ]

    operations = [
        migrations.AddField(
            model_name="usercomment",
            name="score",
            field=models.PositiveSmallIntegerField(
                blank=True,
                null=True,
                validators=[
                    django.core.validators.MinValueValidator(1),
                    django.core.validators.MaxValueValidator(5),
                ],
            ),
        ),
        migrations.AddField(
            model_name="usercomment",
            name="edited_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="usercomment",
            name="text",
            field=models.TextField(blank=True),
        ),
        migrations.RunPython(copy_ratings_onto_comments, noop_reverse),
    ]
