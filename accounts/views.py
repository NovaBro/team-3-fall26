import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.contrib.messages.views import SuccessMessageMixin
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.core.mail import send_mail
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.encoding import force_bytes, force_str
from django.utils.http import (
    url_has_allowed_host_and_scheme,
    urlsafe_base64_decode,
    urlsafe_base64_encode,
)
from django.views.decorators.http import require_POST

from accounts.checkin import FIELDS as CHECKIN_FIELDS
from accounts.checkin import picker_context, save_today
from accounts.forms import (
    MoodLogForm,
    ResendVerificationForm,
    SignupForm,
    UserProfileForm,
)
from accounts.models import MoodLog, UserProfile
from accounts.mood import NYC_TZ, today_ny, upsert_today_mood
from accounts.tokens import email_verification_token
from community.models import (
    ContentReport,
    RecommendationFeedback,
    UserComment,
    UserPhoto,
    UserRating,
)

logger = logging.getLogger(__name__)

SIGNUP_RESEND_COOLDOWN = 60
MOOD_HISTORY_LIMIT = 10
ADMIN_PAGE_SIZE = 25
LIKED_PLACES_SHOWN = 50
# Shown under "Food preferences" on the profile page (they shape Top picks).
FOOD_FIELDS = ("favorite_foods", "disliked_foods", "health_goals", "allergies")
WIDE_FIELDS = {
    "home_address",
    "favorite_foods",
    "disliked_foods",
    "health_goals",
    "allergies",
}


def _send_verification_email(request, user, *, to_email=None, change=False):
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = email_verification_token.make_token(user)
    verify_url = request.build_absolute_uri(
        reverse("accounts:verify_email", args=[uid, token])
    )
    recipient = to_email or user.email
    if change:
        subject = "Confirm your new email for NYC Food Search"
        body = (
            f"Hi {user.username},\n\n"
            "Confirm this address to finish changing the email on your account:\n"
            f"{verify_url}\n\n"
            "If you didn't request this change, you can ignore this email."
        )
    else:
        subject = "Confirm your NYC Food Search account"
        body = (
            f"Hi {user.username},\n\n"
            "Confirm your email address to finish creating your account:\n"
            f"{verify_url}\n\n"
            "If you didn't sign up for NYC Food Search, you can ignore this email."
        )
    send_mail(
        subject=subject,
        message=body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[recipient],
    )


def signup(request):
    if request.user.is_authenticated:
        return redirect("accounts:profile")
    if request.method == "POST":
        form = SignupForm(request.POST)
        if form.is_valid():
            user = form.save(commit=False)
            user.is_active = False
            user.save()
            UserProfile.objects.get_or_create(
                user=user, defaults={"name": form.cleaned_data["name"]}
            )
            _send_verification_email(request, user)
            messages.success(
                request,
                "Almost there! We emailed you a link to confirm your account.",
            )
            return redirect("accounts:login")
        if "email" in form.errors and any(
            "already exists" in error for error in form.errors["email"]
        ):
            messages.error(request, "An account with this email already exists.")
        else:
            messages.error(request, "Unable to register. Please fix the errors below.")
    else:
        form = SignupForm()
    return render(request, "registration/signup.html", {"form": form})


def _pending_signup_for_email(email):
    try:
        user = User.objects.select_related("profile").get(email__iexact=email)
    except (User.DoesNotExist, User.MultipleObjectsReturned):
        return None
    # Existing signups have a named profile and cannot log in until activated.
    if (
        user.is_active
        or user.last_login is not None
        or user.is_staff
        or user.is_superuser
        or not user.has_usable_password()
        or not getattr(getattr(user, "profile", None), "name", "")
    ):
        return None
    return user


def resend_verification(request):
    if request.user.is_authenticated:
        return redirect("accounts:profile")
    form = ResendVerificationForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        user = _pending_signup_for_email(form.cleaned_data["email"])
        if user is not None and cache.add(
            f"signup-verification-resend:{user.pk}", True, SIGNUP_RESEND_COOLDOWN
        ):
            try:
                _send_verification_email(request, user)
            except OSError:
                logger.exception("Could not resend signup verification for %s", user.pk)
        messages.info(
            request,
            "If an unverified account matches, we'll send a new confirmation link.",
        )
        return redirect("accounts:login")
    return render(request, "registration/resend_verification.html", {"form": form})


class PasswordResetView(SuccessMessageMixin, auth_views.PasswordResetView):
    """Forgot password: email a reset link, then go back to log in.

    Django only emails active accounts, so an unconfirmed signup can't use
    this to skip email verification. The message is the same whether or not
    the address has an account, so it doesn't reveal who's signed up.
    """

    template_name = "registration/password_reset.html"
    email_template_name = "registration/password_reset_email.txt"
    subject_template_name = "registration/password_reset_subject.txt"
    success_url = reverse_lazy("accounts:login")
    success_message = (
        "If an account uses that email, we sent a link to reset your password."
    )


class PasswordResetConfirmView(
    SuccessMessageMixin, auth_views.PasswordResetConfirmView
):
    """The link from the email: pick a new password, then log in."""

    template_name = "registration/password_reset_confirm.html"
    success_url = reverse_lazy("accounts:login")
    success_message = "Password changed. Please log in."


def verify_email(request, uidb64, token):
    try:
        uid = force_str(urlsafe_base64_decode(uidb64))
        user = User.objects.get(pk=uid)
    except (TypeError, ValueError, OverflowError, User.DoesNotExist):
        user = None

    if user is None or not email_verification_token.check_token(user, token):
        messages.error(request, "This verification link is invalid or has expired.")
        return redirect("accounts:login")

    profile, _created = UserProfile.objects.get_or_create(user=user)
    pending = (profile.pending_email or "").strip()
    if pending:
        # Email-change confirmation (#188). Never auto-login.
        if User.objects.filter(email__iexact=pending).exclude(pk=user.pk).exists():
            profile.pending_email = ""
            profile.save(update_fields=["pending_email"])
            messages.error(
                request,
                "That email is already used by another account. "
                "The pending change was cancelled.",
            )
            return redirect("accounts:login")
        user.email = pending
        user.save(update_fields=["email"])
        profile.pending_email = ""
        profile.save(update_fields=["pending_email"])
        messages.success(request, "Email updated. Please log in with your account.")
        return redirect("accounts:login")

    if user.is_active:
        # Already confirmed (link opened twice): send them to log in normally.
        messages.info(request, "This account is already confirmed. Please log in.")
        return redirect("accounts:login")

    # Activate only — do not auto-login. The clicker owns the mailbox, not
    # necessarily the password chosen at signup (Testing Party #187).
    user.is_active = True
    user.save(update_fields=["is_active"])
    messages.success(request, "Email confirmed. Please log in.")
    return redirect("accounts:login")


@require_POST
@login_required
def quick_checkin(request):
    """Save today's mood or energy from the home page dropdowns.

    POST kind=mood|energy and value=1..5. With JavaScript (``Accept:
    application/json``) the answer is JSON with the new icons and banner text;
    a plain form post goes back to the page it came from.
    """
    kind = request.POST.get("kind", "")
    try:
        value = int(request.POST.get("value", ""))
    except ValueError:
        value = 0
    wants_json = "application/json" in request.headers.get("Accept", "")
    if kind not in CHECKIN_FIELDS or not 1 <= value <= 5:
        if wants_json:
            return JsonResponse({"error": "Pick one of the options."}, status=400)
        return redirect("search:home")
    save_today(request.user, kind, value)
    if wants_json:
        context = picker_context(request.user)
        current = context["mood_now" if kind == "mood" else "energy_now"]
        return JsonResponse(
            {
                "kind": kind,
                "value": value,
                "label": current["label"],
                "icon": str(current["icon"]),
                "title": context["hero_title"],
                "lede": context["hero_lede"],
            }
        )
    back = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(
        back, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        back = reverse("search:home")
    return redirect(back)


@login_required
def profile(request):
    instance, _created = UserProfile.objects.get_or_create(user=request.user)
    mood_history = MoodLog.objects.filter(user=request.user)[:MOOD_HISTORY_LIMIT]
    edit_log_id = None
    mood_history = list(mood_history)  # step224
    for _log in mood_history:
        _log.is_today = _is_today_ny(_log.created_at)
    today_mood = MoodLog.objects.filter(user=request.user, log_date=today_ny()).first()

    if request.method == "POST":
        if request.POST.get("action") == "delete_mood":  # step224
            log = get_object_or_404(
                MoodLog, pk=request.POST.get("log_id") or 0, user=request.user
            )
            log.delete()
            messages.success(request, "Check-in deleted.")
            return redirect(reverse("accounts:profile") + "#checkin-log")
        if request.POST.get("action") == "edit_mood":  # step175
            log = get_object_or_404(
                MoodLog, pk=request.POST.get("log_id") or 0, user=request.user
            )
            if not _is_today_ny(log.created_at):  # step224
                messages.error(request, "Only today's check-in can be edited.")
                return redirect(reverse("accounts:profile") + "#checkin-log")
            mood_form = MoodLogForm(request.POST, instance=log)
            fixed_form = UserProfileForm(instance=instance)
            if mood_form.is_valid():
                mood_form.save()
                messages.success(request, "Check-in updated.")
                return redirect(reverse("accounts:profile") + "#checkin-log")
            messages.error(request, "Please fix the errors below.")
            edit_log_id = log.pk
        elif request.POST.get("action") == "log_mood":
            mood_form = MoodLogForm(request.POST, instance=today_mood)
            fixed_form = UserProfileForm(instance=instance)
            if mood_form.is_valid():
                upsert_today_mood(
                    request.user,
                    mood_form.cleaned_data["mood"],
                    mood_form.cleaned_data["energy_level"],
                )
                messages.success(request, "Check-in saved.")
                return redirect("accounts:profile")
            messages.error(request, "Please fix the errors below.")
        else:
            fixed_form = UserProfileForm(request.POST, request.FILES, instance=instance)
            mood_form = MoodLogForm(instance=today_mood)
            if fixed_form.is_valid():
                fixed = fixed_form.save(commit=False)
                fixed.user = request.user
                new_email = (fixed_form.cleaned_data.get("email") or "").strip()
                current_email = (request.user.email or "").strip()
                email_changed = new_email.lower() != current_email.lower()
                if email_changed and new_email:
                    # Keep User.email until the new address is confirmed (#188).
                    fixed.pending_email = new_email
                else:
                    fixed.pending_email = ""
                    if email_changed:
                        request.user.email = ""
                fixed.save()
                request.user.first_name = fixed_form.cleaned_data.get("first_name", "")
                request.user.last_name = fixed_form.cleaned_data.get("last_name", "")
                user_fields = ["first_name", "last_name"]
                if email_changed and not new_email:
                    user_fields.append("email")
                request.user.save(update_fields=user_fields)
                if email_changed and new_email:
                    _send_verification_email(
                        request, request.user, to_email=new_email, change=True
                    )
                    messages.success(
                        request,
                        "Profile updated. Confirm the new email via the link "
                        "we just sent — your login email stays the same until then.",
                    )
                else:
                    messages.success(request, "Profile updated.")
                return redirect("accounts:profile")
            # ModelForm validation copies valid fields onto the instance even
            # when the submission fails. The account card shows saved values.
            instance.refresh_from_db()
            messages.error(request, "Please fix the errors below.")
    else:
        fixed_form = UserProfileForm(instance=instance)
        mood_form = MoodLogForm(instance=today_mood)

    feedback = RecommendationFeedback.objects.filter(user_id=request.user.pk).order_by(
        "-updated_at"
    )
    return render(
        request,
        "accounts/profile.html",
        {
            "fixed_form": fixed_form,
            "mood_form": mood_form,
            "edit_log_id": edit_log_id,
            "mood_history": mood_history,
            "checkin_timezone": NYC_TZ,
            "today_mood": today_mood,
            "wide_fields": WIDE_FIELDS,
            "food_fields": FOOD_FIELDS,
            "profile": instance,
            "liked_places": feedback.filter(value=RecommendationFeedback.LIKE)[
                :LIKED_PLACES_SHOWN
            ],
            "hidden_places": feedback.filter(
                value=RecommendationFeedback.NOT_INTERESTED
            )[:LIKED_PLACES_SHOWN],
        },
    )


def view_profile(request, username):
    user = get_object_or_404(User, username=username)
    profile, _created = UserProfile.objects.get_or_create(user=user)
    return render(
        request,
        "accounts/view_profile.html",
        {
            "profile_user": user,
            "profile": profile,
            "is_own_profile": request.user.pk == user.pk,
        },
    )


@login_required
@require_POST
def delete_liked_places(request):
    """Remove the user's Likes: the ticked places, or all of them."""
    likes = RecommendationFeedback.objects.filter(
        user_id=request.user.pk, value=RecommendationFeedback.LIKE
    )
    if request.POST.get("action") != "delete_all":
        likes = likes.filter(place_id__in=request.POST.getlist("place_id"))
    removed, _ = likes.delete()
    if removed:
        messages.success(
            request, f"Removed {removed} liked place{'s' if removed != 1 else ''}."
        )
    else:
        messages.info(request, "No places were selected.")
    return redirect(reverse("accounts:profile") + "#liked-places")


@login_required
@require_POST
def restore_hidden_places(request):
    """Undo Not interested for the ticked places, or all of them, so they can
    show up in Top picks and Explore more again."""
    hidden = RecommendationFeedback.objects.filter(
        user_id=request.user.pk, value=RecommendationFeedback.NOT_INTERESTED
    )
    if request.POST.get("action") != "show_all":
        hidden = hidden.filter(place_id__in=request.POST.getlist("place_id"))
    restored, _ = hidden.delete()
    if restored:
        messages.success(
            request,
            f"{restored} place{'s' if restored != 1 else ''} can show up again.",
        )
    else:
        messages.info(request, "No places were selected.")
    return redirect(reverse("accounts:profile") + "#not-interested")


@login_required
def admin_dashboard(request):
    if not request.user.is_superuser:
        raise PermissionDenied

    tab = request.GET.get("tab", "overview")
    if tab not in {"overview", "users", "comments", "reports"}:
        tab = "overview"
    context = {
        "active_tab": tab,
        "user_count": User.objects.count(),
        "active_user_count": User.objects.filter(is_active=True).count(),
        "comment_count": UserComment.objects.count(),
        "rating_count": UserRating.objects.count(),
        "open_report_count": ContentReport.objects.filter(
            status=ContentReport.OPEN
        ).count(),
    }

    if tab == "users":
        query = request.GET.get("q", "").strip()
        users = User.objects.all().order_by("username")
        if query:
            users = users.filter(
                Q(username__icontains=query)
                | Q(email__icontains=query)
                | Q(first_name__icontains=query)
                | Q(last_name__icontains=query)
                | Q(profile__name__icontains=query)
            ).distinct()
        page = Paginator(users, ADMIN_PAGE_SIZE).get_page(request.GET.get("page"))
        user_ids = [user.pk for user in page.object_list]
        profiles = {
            profile.user_id: profile
            for profile in UserProfile.objects.filter(user_id__in=user_ids)
        }
        activity_counts = _admin_activity_counts(user_ids)
        context.update(
            {
                "query": query,
                "user_page": page,
                "user_rows": [
                    {
                        "account": user,
                        "name": (
                            profiles[user.pk].name
                            if user.pk in profiles and profiles[user.pk].name
                            else user.get_full_name() or "Not provided"
                        ),
                        "activity": activity_counts[user.pk],
                    }
                    for user in page.object_list
                ],
            }
        )

    if tab == "comments":
        query = request.GET.get("q", "").strip()
        comments = UserComment.objects.select_related("subject").all()
        if query:
            matching_user_ids = list(
                User.objects.filter(
                    Q(username__icontains=query)
                    | Q(email__icontains=query)
                    | Q(first_name__icontains=query)
                    | Q(last_name__icontains=query)
                ).values_list("pk", flat=True)
            )
            comments = comments.filter(
                Q(user_id__in=matching_user_ids)
                | Q(text__icontains=query)
                | Q(subject__name__icontains=query)
            )
        comment_page = Paginator(comments, ADMIN_PAGE_SIZE).get_page(
            request.GET.get("page")
        )
        authors = _admin_author_labels(
            {comment.user_id for comment in comment_page.object_list}
        )
        context.update(
            {
                "query": query,
                "comment_page": comment_page,
                "admin_comments": [
                    {
                        "comment": comment,
                        "author": authors.get(comment.user_id, "Former account"),
                    }
                    for comment in comment_page.object_list
                ],
            }
        )

    if tab == "reports":
        context.update(_admin_report_context(request))

    return render(request, "accounts/admin_dashboard.html", context)


ADMIN_REPORT_STATUSES = {"open", "resolved", "dismissed", "all"}


def _admin_report_context(request):
    status = request.GET.get("status", ContentReport.OPEN)
    if status not in ADMIN_REPORT_STATUSES:
        status = ContentReport.OPEN
    reports = ContentReport.objects.select_related(
        "subject", "comment", "photo"
    ).order_by("-created_at", "-pk")
    if status != "all":
        reports = reports.filter(status=status)
    report_page = Paginator(reports, ADMIN_PAGE_SIZE).get_page(request.GET.get("page"))
    rows = list(report_page.object_list)
    people = _admin_author_labels(
        {r.reporter_id for r in rows}
        | {r.author_id for r in rows if r.author_id is not None}
        | {r.resolved_by_id for r in rows if r.resolved_by_id is not None}
    )
    inactive_authors = set(
        User.objects.filter(
            pk__in={r.author_id for r in rows if r.author_id is not None},
            is_active=False,
        ).values_list("pk", flat=True)
    )
    # How many open reports each item has, so repeat offenders stand out.
    open_counts = {}
    for field in ("comment_id", "photo_id"):
        ids = {getattr(r, field) for r in rows if getattr(r, field)}
        open_rows = (
            ContentReport.objects.filter(
                status=ContentReport.OPEN, **{f"{field}__in": ids}
            )
            .values(field)
            .annotate(total=Count("id"))
        )
        for row in open_rows:
            open_counts[(field, row[field])] = row["total"]
    return {
        "report_status": status,
        "report_page": report_page,
        "admin_reports": [
            {
                "report": r,
                "reporter": people.get(r.reporter_id, "Former account"),
                "author": people.get(r.author_id, "Former account"),
                "author_id": r.author_id,
                "author_suspended": r.author_id in inactive_authors,
                "resolved_by": people.get(r.resolved_by_id, ""),
                "open_count": open_counts.get(
                    (
                        ("comment_id", r.comment_id)
                        if r.comment_id
                        else ("photo_id", r.photo_id)
                    ),
                    0,
                ),
            }
            for r in rows
        ],
    }


def _close_reports(reports, status, admin_user):
    reports.filter(status=ContentReport.OPEN).update(
        status=status, resolved_at=timezone.now(), resolved_by_id=admin_user.pk
    )


def _delete_reported_photo(photo):
    image = photo.image
    photo.delete()
    if image and not UserPhoto.objects.filter(image=image.name).exists():
        image.delete(save=False)


@require_POST
@login_required
def admin_report_action(request, report_id):
    """Dismiss a report, delete the reported item, or suspend its author."""
    if not request.user.is_superuser:
        raise PermissionDenied

    report = get_object_or_404(
        ContentReport.objects.select_related("comment", "photo"), pk=report_id
    )
    action = request.POST.get("action", "")
    target = report.target
    same_target = ContentReport.objects.filter(
        comment_id=report.comment_id, photo_id=report.photo_id
    )

    if action == "dismiss":
        _close_reports(same_target, ContentReport.DISMISSED, request.user)
        messages.success(request, "Report dismissed.")
    elif action == "delete":
        if target is None:
            messages.error(request, "That item was already removed.")
        elif isinstance(target, UserPhoto):
            _delete_reported_photo(target)
            messages.success(request, "Photo was deleted.")
        else:
            target.delete()
            messages.success(request, "Comment was deleted.")
    elif action == "suspend":
        author = User.objects.filter(pk=report.author_id).first()
        if author is None:
            messages.error(request, "The author's account no longer exists.")
        elif author.pk == request.user.pk or author.is_superuser:
            messages.error(request, "Administrator accounts cannot be suspended.")
        else:
            author.is_active = False
            author.save(update_fields=["is_active"])
            _close_reports(same_target, ContentReport.RESOLVED, request.user)
            messages.success(request, f'Account "{author.username}" was suspended.')
    else:
        messages.error(request, "Unknown action.")

    next_url = request.POST.get("next", "")
    if next_url and url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(next_url)
    return redirect(reverse("accounts:admin_dashboard") + "?tab=reports")


def _redirect_back(request, fallback):
    next_url = request.POST.get("next", "")
    if next_url and url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(next_url)
    return redirect(fallback)


@require_POST
@login_required
def admin_reactivate_user(request, user_id):
    """Undo a suspension so the person can log in again."""
    if not request.user.is_superuser:
        raise PermissionDenied
    managed_user = get_object_or_404(User, pk=user_id)
    managed_user.is_active = True
    managed_user.save(update_fields=["is_active"])
    messages.success(request, f'Account "{managed_user.username}" was reactivated.')
    return _redirect_back(
        request, reverse("accounts:admin_user_detail", args=[managed_user.pk])
    )


@require_POST
@login_required
def admin_suspend_user(request, user_id):
    """Block an account from logging in without deleting anything it posted."""
    if not request.user.is_superuser:
        raise PermissionDenied
    managed_user = get_object_or_404(User, pk=user_id)
    if managed_user.pk == request.user.pk or managed_user.is_superuser:
        messages.error(request, "Administrator accounts cannot be suspended.")
    else:
        managed_user.is_active = False
        managed_user.save(update_fields=["is_active"])
        messages.success(request, f'Account "{managed_user.username}" was suspended.')
    return _redirect_back(
        request, reverse("accounts:admin_user_detail", args=[managed_user.pk])
    )


@login_required
def admin_user_detail(request, user_id):
    if not request.user.is_superuser:
        raise PermissionDenied

    managed_user = get_object_or_404(User, pk=user_id)
    profile = UserProfile.objects.filter(user_id=managed_user.pk).first()
    comments = UserComment.objects.filter(user_id=managed_user.pk).select_related(
        "subject"
    )
    comment_page = Paginator(comments, ADMIN_PAGE_SIZE).get_page(
        request.GET.get("page")
    )
    counts = _admin_activity_counts([managed_user.pk]).get(managed_user.pk, {})
    return render(
        request,
        "accounts/admin_user_detail.html",
        {
            "managed_user": managed_user,
            "profile": profile,
            "comment_page": comment_page,
            "counts": counts,
        },
    )


@require_POST
@login_required
def admin_delete_user(request, user_id):
    if not request.user.is_superuser:
        raise PermissionDenied

    managed_user = get_object_or_404(User, pk=user_id)

    if managed_user.pk == request.user.pk:
        messages.error(request, "You cannot delete your own account.")
        return redirect("accounts:admin_user_detail", user_id=managed_user.pk)

    if managed_user.is_superuser:
        messages.error(request, "Cannot delete another administrator account.")
        return redirect("accounts:admin_user_detail", user_id=managed_user.pk)

    username = managed_user.username
    managed_user.delete()
    messages.success(request, f'Account "{username}" was deleted.')
    return redirect("accounts:admin_dashboard")


@require_POST
@login_required
def admin_delete_comment(request, comment_id):
    if not request.user.is_superuser:
        raise PermissionDenied

    comment = get_object_or_404(UserComment, pk=comment_id)
    comment.delete()
    messages.success(request, "Comment was deleted.")

    next_url = request.POST.get("next", "")
    if next_url and url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(next_url)
    return redirect("accounts:admin_dashboard")


def _admin_activity_counts(user_ids):
    if not user_ids:
        return {}
    counts = {
        user_id: {"comments": 0, "ratings": 0, "photos": 0} for user_id in user_ids
    }
    for model, key in (
        (UserComment, "comments"),
        (UserRating, "ratings"),
        (UserPhoto, "photos"),
    ):
        for row in (
            model.objects.filter(user_id__in=user_ids)
            .values("user_id")
            .annotate(total=Count("id"))
        ):
            counts[row["user_id"]][key] = row["total"]
    return counts


def _admin_author_labels(user_ids):
    users = User.objects.filter(pk__in=user_ids).only(
        "id", "username", "first_name", "last_name"
    )
    return {user.pk: user.get_full_name() or user.username for user in users}


@require_POST
def logout_view(request):
    logout(request)
    messages.success(request, "You have been logged out.")
    return redirect("search:index")


def _is_today_ny(when):
    """True if a timestamp falls on today's date in New York (step224)."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from django.utils import timezone

    ny = ZoneInfo("America/New_York")
    return timezone.localtime(when, ny).date() == datetime.now(ny).date()
