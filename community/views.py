from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import router, transaction
from django.db.models import Avg, Count
from django.forms import ImageField
from django.http import Http404, JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from community.keys import FARMERS_MARKET, GOOGLE, GROCERY, KINDS
from community.models import (
    CommunitySubject,
    ContentReport,
    PlaceEnrichment,
    PlaceReview,
    UserComment,
    UserPhoto,
    UserRating,
)

GOOGLE_ENRICHMENT_KINDS = {GOOGLE, FARMERS_MARKET, GROCERY}

COMMENT_LIMIT = 50
PHOTO_LIMIT = 24
COMMENT_MAX_LENGTH = 2000
REPORT_DETAILS_MAX_LENGTH = 500
# Keep under nginx client_max_body_size (Testing Party #177).
PHOTO_MAX_BYTES = 8 * 1024 * 1024


def _subject(kind, key, name="", address=""):
    """Get or create a subject for authenticated writes.

    Name/address are only applied on *create*. Clients cannot rename an
    existing place by posting new values (Testing Party #175).
    """
    if kind not in KINDS or not key:
        raise Http404("Unknown place")
    subject, _created = CommunitySubject.objects.get_or_create(
        kind=kind,
        key=key,
        defaults={"name": (name or "")[:255], "address": (address or "")[:512]},
    )
    return subject


def _empty_panel_payload(request, kind, key):
    """Public panel for a place with no CommunitySubject row yet — no DB write."""
    return {
        "kind": kind,
        "key": key,
        "name": "",
        "address": "",
        "authenticated": request.user.is_authenticated,
        "login_url": reverse("accounts:login"),
        "user_rating": None,
        "average_rating": None,
        "rating_count": 0,
        "comments": [],
        "photos": [],
        "google": _google_payload(kind, key),
    }


def _author_labels(user_ids):
    users = User.objects.filter(pk__in=user_ids).only(
        "id", "username", "first_name", "last_name"
    )
    return {user.pk: user.get_full_name() or user.username for user in users}


def _google_payload(
    kind,
    key,
    comments_by_review=None,
    labels=None,
    photos_by_comment=None,
    replies_by_parent=None,
    viewer_id=None,
):
    if kind not in GOOGLE_ENRICHMENT_KINDS or not key:
        return None
    place = (
        PlaceEnrichment.objects.filter(kind=kind, key=key)
        .prefetch_related("reviews")
        .first()
    )
    if place is None:
        return None
    comments_by_review = comments_by_review or {}
    labels = labels or {}
    photos_by_comment = photos_by_comment or {}
    replies_by_parent = replies_by_parent or {}
    return {
        "rating": place.rating,
        "user_rating_count": place.user_rating_count,
        "reviews": [
            {
                "id": review.id,
                "author_name": review.author_name,
                "rating": review.rating,
                "text": review.text,
                "relative_time": review.relative_time,
                "comments": [
                    _comment_dict(
                        comment,
                        labels,
                        photos_by_comment,
                        replies_by_parent,
                        viewer_id=viewer_id,
                    )
                    for comment in comments_by_review.get(review.id, [])
                ],
            }
            for review in place.reviews.all()
        ],
    }


def _can_delete_photo(photo, user_id, comment_user_id=None):
    """Uploader, or the author of the comment it is attached to (#192)."""
    if user_id is None:
        return False
    return user_id in (photo.user_id, comment_user_id)


def _photo_dict(photo, labels, viewer_id=None, comment_user_id=None):
    if not photo.image:
        return None
    return {
        "id": photo.id,
        "url": photo.image.url,
        "author": labels.get(photo.user_id, "User"),
        "created_at": photo.created_at.isoformat(),
        "can_delete": _can_delete_photo(photo, viewer_id, comment_user_id),
        "can_report": viewer_id is not None and photo.user_id != viewer_id,
    }


def _comment_dict(
    comment,
    labels,
    photos_by_comment,
    replies_by_parent=None,
    viewer_id=None,
):
    photos = [
        item
        for item in (
            _photo_dict(photo, labels, viewer_id, comment.user_id)
            for photo in photos_by_comment.get(comment.id, [])
        )
        if item is not None
    ]
    is_mine = viewer_id is not None and comment.user_id == viewer_id
    payload = {
        "id": comment.id,
        "author": labels.get(comment.user_id, "User"),
        "text": comment.text,
        "created_at": comment.created_at.isoformat(),
        "edited_at": comment.edited_at.isoformat() if comment.edited_at else None,
        "photos": photos,
        "is_mine": is_mine,
        "can_delete": is_mine,
        "can_report": viewer_id is not None and comment.user_id != viewer_id,
    }
    # Per-post stars on top-level Healthy Eats reviews (not replies).
    if replies_by_parent is not None:
        payload["rating"] = comment.score
        payload["replies"] = [
            _comment_dict(reply, labels, photos_by_comment, viewer_id=viewer_id)
            for reply in replies_by_parent.get(comment.id, [])
        ]
    return payload


def _recent_comments(subject):
    """The newest COMMENT_LIMIT comments, oldest first (#184).

    Taking the oldest ones instead would hide every comment past the limit.
    A recent reply keeps its thread by pulling in its parent comment even
    when the parent is older than the limit.
    """
    recent = list(
        subject.comments.select_related("parent", "google_review").order_by(
            "-created_at", "-pk"
        )[:COMMENT_LIMIT]
    )
    by_id = {comment.pk: comment for comment in recent}
    for comment in recent:
        parent = comment.parent
        if parent is not None and parent.subject_id == subject.pk:
            by_id.setdefault(parent.pk, parent)
    return sorted(by_id.values(), key=lambda item: (item.created_at, item.pk))


def panel_payload(request, subject):
    # Average from per-post scores on top-level Healthy Eats reviews.
    stats = subject.comments.filter(
        parent__isnull=True,
        google_review__isnull=True,
        score__isnull=False,
    ).aggregate(average=Avg("score"), count=Count("id"))
    comments = _recent_comments(subject)
    viewer_id = request.user.id if request.user.is_authenticated else None
    photos = list(subject.photos.select_related("comment").all()[:PHOTO_LIMIT])
    labels = _author_labels(
        {item.user_id for item in comments} | {item.user_id for item in photos}
    )
    photos_by_comment = {}
    pin_photos = []
    for photo in photos:
        if photo.comment_id:
            photos_by_comment.setdefault(photo.comment_id, []).append(photo)
        else:
            pin_photos.append(photo)
    replies_by_parent = {}
    top_level = []
    comments_by_review = {}
    for comment in comments:
        if comment.parent_id:
            replies_by_parent.setdefault(comment.parent_id, []).append(comment)
        elif comment.google_review_id:
            comments_by_review.setdefault(comment.google_review_id, []).append(comment)
        else:
            top_level.append(comment)
    top_level.reverse()
    for review_comments in comments_by_review.values():
        review_comments.reverse()
    average = stats["average"]
    return {
        "kind": subject.kind,
        "key": subject.key,
        "name": subject.name,
        "address": subject.address,
        "authenticated": request.user.is_authenticated,
        "login_url": reverse("accounts:login"),
        # Always null so each new review picks fresh stars.
        "user_rating": None,
        "average_rating": round(average, 1) if average is not None else None,
        "rating_count": stats["count"] or 0,
        "comments": [
            _comment_dict(
                comment,
                labels,
                photos_by_comment,
                replies_by_parent,
                viewer_id=viewer_id,
            )
            for comment in top_level
        ],
        "photos": [
            item
            for item in (_photo_dict(photo, labels, viewer_id) for photo in pin_photos)
            if item is not None
        ],
        "google": _google_payload(
            subject.kind,
            subject.key,
            comments_by_review=comments_by_review,
            labels=labels,
            photos_by_comment=photos_by_comment,
            replies_by_parent=replies_by_parent,
            viewer_id=viewer_id,
        ),
    }


@require_GET
def detail(request, kind, key):
    if kind not in KINDS or not key:
        raise Http404("Unknown place")
    subject = CommunitySubject.objects.filter(kind=kind, key=key).first()
    if subject is None:
        # Read-only: never create or rename from GET query params (#175).
        return JsonResponse(_empty_panel_payload(request, kind, key))
    return JsonResponse(panel_payload(request, subject))


@login_required
@require_POST
def rate(request, kind, key):
    subject = _subject(
        kind,
        key,
        name=request.POST.get("name", ""),
        address=request.POST.get("address", ""),
    )
    try:
        score = int(request.POST.get("rating", ""))
    except (TypeError, ValueError):
        score = None
    if score not in range(1, 6):
        return JsonResponse({"error": "Rating must be from 1 to 5."}, status=400)
    UserRating.objects.update_or_create(
        subject=subject,
        user_id=request.user.id,
        defaults={"score": score},
    )
    return JsonResponse(panel_payload(request, subject))


def _parent_comment(subject, raw_parent_id):
    """Return a top-level comment on *subject*, or an error response."""
    if raw_parent_id in (None, ""):
        return None, None
    try:
        parent_id = int(raw_parent_id)
    except (TypeError, ValueError):
        return None, JsonResponse({"error": "Invalid parent comment."}, status=400)
    parent = UserComment.objects.filter(pk=parent_id, subject=subject).first()
    if parent is None:
        return None, JsonResponse({"error": "Parent comment not found."}, status=400)
    if parent.parent_id is not None:
        return None, JsonResponse(
            {"error": "Replies can only be added to top-level comments."}, status=400
        )
    return parent, None


def _comment_for_photo(subject, raw_comment_id, user_id):
    """Return the viewer's own comment on *subject*, or an error (#192)."""
    if raw_comment_id in (None, ""):
        return None, None
    try:
        comment_id = int(raw_comment_id)
    except (TypeError, ValueError):
        return None, JsonResponse({"error": "Invalid comment."}, status=400)
    comment = UserComment.objects.filter(pk=comment_id, subject=subject).first()
    if comment is None:
        return None, JsonResponse({"error": "Comment not found."}, status=400)
    if comment.user_id != user_id:
        return None, JsonResponse(
            {"error": "You can only add photos to your own comments."}, status=403
        )
    return comment, None


def _google_review_for_subject(subject, raw_review_id):
    if raw_review_id in (None, ""):
        return None, None
    try:
        review_id = int(raw_review_id)
    except (TypeError, ValueError):
        return None, JsonResponse({"error": "Invalid Google review."}, status=400)
    if subject.kind != GOOGLE or not subject.key.startswith("google:"):
        return None, JsonResponse(
            {"error": "Google reviews are not available here."}, status=400
        )
    review = (
        PlaceReview.objects.filter(
            pk=review_id, place__kind=GOOGLE, place__key=subject.key
        )
        .select_related("place")
        .first()
    )
    if review is None:
        return None, JsonResponse({"error": "Google review not found."}, status=400)
    return review, None


def _parse_score(raw):
    """Return a 1–5 int, None if blank, or raise ValueError if invalid."""
    if raw in (None, ""):
        return None
    try:
        score = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("Rating must be from 1 to 5.") from exc
    if score not in range(1, 6):
        raise ValueError("Rating must be from 1 to 5.")
    return score


def _own_comment(subject, comment_id, user_id):
    """Load a comment on *subject* owned by *user_id*, or an error response."""
    comment = UserComment.objects.filter(pk=comment_id, subject=subject).first()
    if comment is None:
        return None, JsonResponse({"error": "Comment not found."}, status=404)
    if comment.user_id != user_id:
        return None, JsonResponse(
            {"error": "You can only change your own comments."}, status=403
        )
    return comment, None


@login_required
@require_POST
def comment(request, kind, key):
    subject = _subject(
        kind,
        key,
        name=request.POST.get("name", ""),
        address=request.POST.get("address", ""),
    )
    text = (request.POST.get("text") or "").strip()
    if len(text) > COMMENT_MAX_LENGTH:
        return JsonResponse(
            {"error": "Comment must be 2000 characters or fewer."}, status=400
        )
    parent, error = _parent_comment(subject, request.POST.get("parent_id"))
    if error is not None:
        return error
    google_review, error = _google_review_for_subject(
        subject, request.POST.get("google_review_id")
    )
    if error is not None:
        return error
    if parent is not None and google_review is not None:
        return JsonResponse(
            {"error": "A reply cannot also target a Google review."}, status=400
        )
    is_top_level_review = parent is None and google_review is None
    score = None
    if is_top_level_review:
        try:
            score = _parse_score(request.POST.get("rating"))
        except ValueError as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        if score is None:
            # Old cached composers POST /rating/ then /comment/ without rating.
            score = (
                UserRating.objects.filter(subject=subject, user_id=request.user.id)
                .values_list("score", flat=True)
                .first()
            )
        if score is None:
            return JsonResponse({"error": "Choose a rating from 1 to 5."}, status=400)
        # Stars-only reviews are allowed (empty text).
    elif not text:
        return JsonResponse({"error": "Write a comment first."}, status=400)
    created = UserComment.objects.create(
        subject=subject,
        parent=parent,
        google_review=google_review,
        user_id=request.user.id,
        text=text,
        score=score,
    )
    payload = panel_payload(request, subject)
    payload["created_comment_id"] = created.id
    return JsonResponse(payload)


@login_required
@require_POST
def comment_edit(request, kind, key, comment_id):
    """Update the author's own comment text (and score for top-level reviews)."""
    subject = CommunitySubject.objects.filter(kind=kind, key=key).first()
    if subject is None:
        raise Http404("Place not found.")
    comment, error = _own_comment(subject, comment_id, request.user.id)
    if error is not None:
        return error
    text = (request.POST.get("text") or "").strip()
    if len(text) > COMMENT_MAX_LENGTH:
        return JsonResponse(
            {"error": "Comment must be 2000 characters or fewer."}, status=400
        )
    is_top_level_review = comment.parent_id is None and comment.google_review_id is None
    update_fields = ["text", "edited_at"]
    if is_top_level_review:
        raw_rating = request.POST.get("rating")
        if raw_rating not in (None, ""):
            try:
                score = _parse_score(raw_rating)
            except ValueError as exc:
                return JsonResponse({"error": str(exc)}, status=400)
            comment.score = score
            update_fields.append("score")
        if not text and comment.score is None:
            return JsonResponse(
                {"error": "Write a comment or keep a rating."}, status=400
            )
    elif not text:
        return JsonResponse({"error": "Write a comment first."}, status=400)
    comment.text = text
    comment.edited_at = timezone.now()
    comment.save(update_fields=update_fields)
    return JsonResponse(panel_payload(request, subject))


@login_required
@require_POST
def comment_delete(request, kind, key, comment_id):
    """Remove the author's own comment (replies and photos cascade)."""
    subject = CommunitySubject.objects.filter(kind=kind, key=key).first()
    if subject is None:
        raise Http404("Place not found.")
    comment, error = _own_comment(subject, comment_id, request.user.id)
    if error is not None:
        return error
    comment.delete()
    return JsonResponse(panel_payload(request, subject))


@login_required
@require_POST
def photo(request, kind, key):
    subject = _subject(
        kind,
        key,
        name=request.POST.get("name", ""),
        address=request.POST.get("address", ""),
    )
    upload = request.FILES.get("photo")
    if upload is None:
        return JsonResponse({"error": "Choose an image to upload."}, status=400)
    if getattr(upload, "size", 0) > PHOTO_MAX_BYTES:
        return JsonResponse(
            {"error": "Photo must be 8 MB or smaller. Try a smaller image."},
            status=400,
        )
    try:
        cleaned = ImageField().clean(upload)
    except ValidationError:
        return JsonResponse({"error": "Upload an image file."}, status=400)
    linked_comment, error = _comment_for_photo(
        subject, request.POST.get("comment_id"), request.user.id
    )
    if error is not None:
        return error
    UserPhoto.objects.create(
        subject=subject,
        comment=linked_comment,
        user_id=request.user.id,
        image=cleaned,
    )
    return JsonResponse(panel_payload(request, subject))


@login_required
@require_POST
def photo_delete(request, kind, key, photo_id):
    """Remove a photo; allowed for its uploader or the linked comment's author."""
    subject = CommunitySubject.objects.filter(kind=kind, key=key).first()
    if subject is None:
        raise Http404("Place not found.")
    item = (
        UserPhoto.objects.filter(pk=photo_id, subject=subject)
        .select_related("comment")
        .first()
    )
    if item is None:
        raise Http404("Photo not found.")
    comment_user_id = item.comment.user_id if item.comment_id else None
    if not _can_delete_photo(item, request.user.id, comment_user_id):
        return JsonResponse(
            {"error": "You can only remove your own photos."}, status=403
        )
    image = item.image
    using = router.db_for_write(UserPhoto)
    with transaction.atomic(using=using):
        item.delete()

    def delete_unreferenced_image():
        # Remove the stored file only once the row is gone for good, and only
        # if no other photo row still points at the same file.
        if image and not UserPhoto.objects.filter(image=image.name).exists():
            image.delete(save=False)

    transaction.on_commit(delete_unreferenced_image, using=using, robust=True)
    return JsonResponse(panel_payload(request, subject))


def _report_target(subject, request):
    """The comment or photo named in the POST, or an error response."""
    comment_id = (request.POST.get("comment_id") or "").strip()
    photo_id = (request.POST.get("photo_id") or "").strip()
    if bool(comment_id) == bool(photo_id):
        return None, JsonResponse(
            {"error": "Choose one comment or photo to report."}, status=400
        )
    model, raw_id = (UserComment, comment_id) if comment_id else (UserPhoto, photo_id)
    try:
        pk = int(raw_id)
    except ValueError:
        return None, JsonResponse({"error": "Item not found."}, status=404)
    target = model.objects.filter(pk=pk, subject=subject).first()
    if target is None:
        return None, JsonResponse({"error": "Item not found."}, status=404)
    return target, None


@login_required
@require_POST
def report(request, kind, key):
    """Flag another user's comment or photo for the admin team (one per user)."""
    subject = CommunitySubject.objects.filter(kind=kind, key=key).first()
    if subject is None:
        raise Http404("Place not found.")
    target, error = _report_target(subject, request)
    if error is not None:
        return error
    if target.user_id == request.user.id:
        return JsonResponse({"error": "You cannot report your own post."}, status=400)
    reason = request.POST.get("reason", "")
    if reason not in dict(ContentReport.REASON_CHOICES):
        return JsonResponse({"error": "Choose a reason for the report."}, status=400)
    details = (request.POST.get("details") or "").strip()
    if len(details) > REPORT_DETAILS_MAX_LENGTH:
        return JsonResponse(
            {"error": "Details must be 500 characters or fewer."}, status=400
        )
    if isinstance(target, UserComment):
        lookup = {"comment": target}
    else:
        lookup = {"photo": target}
    _report, created = ContentReport.objects.update_or_create(
        reporter_id=request.user.id,
        **lookup,
        defaults={
            "subject": subject,
            "reason": reason,
            "details": details,
            # Reporting again re-opens a report an admin already closed.
            "status": ContentReport.OPEN,
            "resolved_at": None,
            "resolved_by_id": None,
        },
    )
    message = (
        "Thanks. An admin will review this."
        if created
        else "You already reported this. We updated your report."
    )
    return JsonResponse({"ok": True, "message": message})
