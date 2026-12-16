"""Reporting comments and photos, and the admin Reports queue."""

import io
import tempfile

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from community.keys import GOOGLE, google_key
from community.models import CommunitySubject, ContentReport, UserComment, UserPhoto
from nycfood.test_utils import ALL_DATABASES

PASSWORD = "sTr0ngPass!2026x"


def _png():
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buffer, "PNG")
    return SimpleUploadedFile("meal.png", buffer.getvalue(), content_type="image/png")


class ReportTestBase(TestCase):
    databases = ALL_DATABASES

    def setUp(self):
        self.author = User.objects.create_user(username="author", password=PASSWORD)
        self.reader = User.objects.create_user(username="reader", password=PASSWORD)
        self.kind, self.key = GOOGLE, google_key("1")
        self.subject = CommunitySubject.objects.create(
            kind=self.kind, key=self.key, name="Joe's Pizza"
        )
        self.comment = UserComment.objects.create(
            subject=self.subject, user_id=self.author.pk, text="Buy cheap pills here"
        )

    def report(self, **data):
        return self.client.post(
            reverse("community:report", kwargs={"kind": self.kind, "key": self.key}),
            data,
        )


class ReportViewTests(ReportTestBase):
    def test_login_required(self):
        response = self.report(comment_id=self.comment.pk, reason="spam")
        self.assertEqual(response.status_code, 302)
        self.assertFalse(ContentReport.objects.exists())

    def test_report_comment(self):
        self.client.force_login(self.reader)
        response = self.report(
            comment_id=self.comment.pk, reason="spam", details="  advert  "
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        report = ContentReport.objects.get()
        self.assertEqual(report.comment, self.comment)
        self.assertEqual(report.reporter_id, self.reader.pk)
        self.assertEqual(report.subject, self.subject)
        self.assertEqual(report.details, "advert")
        self.assertEqual(report.status, ContentReport.OPEN)

    def test_reporting_twice_updates_one_report(self):
        self.client.force_login(self.reader)
        self.report(comment_id=self.comment.pk, reason="spam")
        response = self.report(comment_id=self.comment.pk, reason="offensive")
        self.assertIn("already reported", response.json()["message"])
        self.assertEqual(ContentReport.objects.get().reason, "offensive")

    def test_cannot_report_own_comment(self):
        self.client.force_login(self.author)
        response = self.report(comment_id=self.comment.pk, reason="spam")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(ContentReport.objects.exists())

    def test_invalid_reason_rejected(self):
        self.client.force_login(self.reader)
        response = self.report(comment_id=self.comment.pk, reason="boring")
        self.assertEqual(response.status_code, 400)

    def test_needs_exactly_one_target(self):
        self.client.force_login(self.reader)
        self.assertEqual(self.report(reason="spam").status_code, 400)
        photo = UserPhoto.objects.create(
            subject=self.subject, user_id=self.author.pk, image="community/x.png"
        )
        both = self.report(comment_id=self.comment.pk, photo_id=photo.pk, reason="spam")
        self.assertEqual(both.status_code, 400)

    def test_comment_from_another_place_not_found(self):
        other = CommunitySubject.objects.create(kind=self.kind, key=google_key("2"))
        elsewhere = UserComment.objects.create(
            subject=other, user_id=self.author.pk, text="Hi"
        )
        self.client.force_login(self.reader)
        response = self.report(comment_id=elsewhere.pk, reason="spam")
        self.assertEqual(response.status_code, 404)

    def test_details_length_limit(self):
        self.client.force_login(self.reader)
        response = self.report(
            comment_id=self.comment.pk, reason="other", details="x" * 501
        )
        self.assertEqual(response.status_code, 400)

    def test_report_photo(self):
        photo = UserPhoto.objects.create(
            subject=self.subject, user_id=self.author.pk, image="community/x.png"
        )
        self.client.force_login(self.reader)
        response = self.report(photo_id=photo.pk, reason="offensive")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ContentReport.objects.get().photo, photo)

    def test_payload_marks_reportable_items(self):
        detail = reverse(
            "community:detail", kwargs={"kind": self.kind, "key": self.key}
        )
        self.assertFalse(self.client.get(detail).json()["comments"][0]["can_report"])
        self.client.force_login(self.reader)
        self.assertTrue(self.client.get(detail).json()["comments"][0]["can_report"])
        self.client.force_login(self.author)
        self.assertFalse(self.client.get(detail).json()["comments"][0]["can_report"])


class AdminReportTests(ReportTestBase):
    def setUp(self):
        super().setUp()
        self.admin = User.objects.create_superuser(
            username="boss", password=PASSWORD, email="boss@example.com"
        )
        self.report_row = ContentReport.objects.create(
            subject=self.subject,
            comment=self.comment,
            reporter_id=self.reader.pk,
            reason=ContentReport.SPAM,
        )

    def act(self, action, report=None):
        report = report or self.report_row
        return self.client.post(
            reverse("accounts:admin_report_action", args=[report.pk]),
            {"action": action},
        )

    def test_non_admin_forbidden(self):
        self.client.force_login(self.reader)
        self.assertEqual(self.act("dismiss").status_code, 403)
        response = self.client.get(reverse("accounts:admin_dashboard") + "?tab=reports")
        self.assertEqual(response.status_code, 403)

    def test_reports_tab_lists_open_reports(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("accounts:admin_dashboard") + "?tab=reports")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Buy cheap pills here")
        self.assertContains(response, "Spam or advertising")
        self.assertContains(response, "Reports (1)")

    def test_dismiss(self):
        self.client.force_login(self.admin)
        self.act("dismiss")
        self.report_row.refresh_from_db()
        self.assertEqual(self.report_row.status, ContentReport.DISMISSED)
        self.assertEqual(self.report_row.resolved_by_id, self.admin.pk)
        self.assertIsNotNone(self.report_row.resolved_at)
        self.assertTrue(UserComment.objects.filter(pk=self.comment.pk).exists())

    def test_delete_comment_removes_it_and_its_reports(self):
        self.client.force_login(self.admin)
        self.act("delete")
        self.assertFalse(UserComment.objects.filter(pk=self.comment.pk).exists())
        self.assertFalse(ContentReport.objects.exists())

    def test_suspend_author(self):
        self.client.force_login(self.admin)
        self.act("suspend")
        self.author.refresh_from_db()
        self.assertFalse(self.author.is_active)
        self.report_row.refresh_from_db()
        self.assertEqual(self.report_row.status, ContentReport.RESOLVED)

    def test_cannot_suspend_admin(self):
        comment = UserComment.objects.create(
            subject=self.subject, user_id=self.admin.pk, text="Admin note"
        )
        report = ContentReport.objects.create(
            subject=self.subject,
            comment=comment,
            reporter_id=self.reader.pk,
            reason=ContentReport.OTHER,
        )
        self.client.force_login(self.admin)
        self.act("suspend", report)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_active)
        report.refresh_from_db()
        self.assertEqual(report.status, ContentReport.OPEN)

    def test_reactivate(self):
        self.author.is_active = False
        self.author.save()
        self.client.force_login(self.admin)
        self.client.post(
            reverse("accounts:admin_reactivate_user", args=[self.author.pk])
        )
        self.author.refresh_from_db()
        self.assertTrue(self.author.is_active)

    def test_reporting_again_reopens_dismissed_report(self):
        self.client.force_login(self.admin)
        self.act("dismiss")
        self.client.force_login(self.reader)
        self.report(comment_id=self.comment.pk, reason="offensive")
        self.report_row.refresh_from_db()
        self.assertEqual(self.report_row.status, ContentReport.OPEN)
        self.assertIsNone(self.report_row.resolved_by_id)


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class AdminDeletePhotoTests(ReportTestBase):
    def test_delete_reported_photo(self):
        admin = User.objects.create_superuser(username="boss", password=PASSWORD)
        photo = UserPhoto.objects.create(
            subject=self.subject, user_id=self.author.pk, image=_png()
        )
        report = ContentReport.objects.create(
            subject=self.subject,
            photo=photo,
            reporter_id=self.reader.pk,
            reason=ContentReport.OFFENSIVE,
        )
        storage, name = photo.image.storage, photo.image.name
        self.assertTrue(storage.exists(name))
        self.client.force_login(admin)
        self.client.post(
            reverse("accounts:admin_report_action", args=[report.pk]),
            {"action": "delete"},
        )
        self.assertFalse(UserPhoto.objects.filter(pk=photo.pk).exists())
        self.assertFalse(storage.exists(name))


class AdminSuspendReactivateTests(ReportTestBase):
    def setUp(self):
        super().setUp()
        self.admin = User.objects.create_superuser(username="boss", password=PASSWORD)
        self.client.force_login(self.admin)

    def test_suspend_and_reactivate_from_accounts_list(self):
        accounts_tab = reverse("accounts:admin_dashboard") + "?tab=users"
        response = self.client.post(
            reverse("accounts:admin_suspend_user", args=[self.author.pk]),
            {"next": accounts_tab},
        )
        self.assertRedirects(response, accounts_tab, fetch_redirect_response=False)
        self.author.refresh_from_db()
        self.assertFalse(self.author.is_active)
        self.assertContains(self.client.get(accounts_tab), "Reactivate")

        self.client.post(
            reverse("accounts:admin_reactivate_user", args=[self.author.pk]),
            {"next": accounts_tab},
        )
        self.author.refresh_from_db()
        self.assertTrue(self.author.is_active)

    def test_cannot_suspend_admin_directly(self):
        other = User.objects.create_superuser(username="boss2", password=PASSWORD)
        self.client.post(reverse("accounts:admin_suspend_user", args=[other.pk]))
        other.refresh_from_db()
        self.assertTrue(other.is_active)

    def test_reports_tab_offers_reactivate_for_suspended_author(self):
        ContentReport.objects.create(
            subject=self.subject,
            comment=self.comment,
            reporter_id=self.reader.pk,
            reason=ContentReport.SPAM,
        )
        self.author.is_active = False
        self.author.save()
        response = self.client.get(reverse("accounts:admin_dashboard") + "?tab=reports")
        self.assertContains(response, "Reactivate author")
        self.assertNotContains(response, "Suspend author")

    def test_non_admin_cannot_suspend(self):
        self.client.force_login(self.reader)
        response = self.client.post(
            reverse("accounts:admin_suspend_user", args=[self.author.pk])
        )
        self.assertEqual(response.status_code, 403)
