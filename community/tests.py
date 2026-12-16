import io
import tempfile

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import router
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from PIL import Image

from community.keys import (
    GOOGLE,
    FARMERS_MARKET,
    GROCERY,
    farmers_market_key,
    google_key,
    grocery_key,
)
from community.models import (
    CommunitySubject,
    PlaceEnrichment,
    PlaceReview,
    UserComment,
    UserPhoto,
    UserRating,
)
from community.views import COMMENT_LIMIT, PHOTO_MAX_BYTES
from nycfood.test_utils import ALL_DATABASES


def _png():
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buffer, "PNG")
    return SimpleUploadedFile("meal.png", buffer.getvalue(), content_type="image/png")


class PinKeyTests(SimpleTestCase):
    def test_google_key(self):
        self.assertEqual(google_key("ChIJtest"), "google:ChIJtest")

    def test_grocery_key(self):
        self.assertEqual(
            grocery_key("Healthy Corner", "100 Main St", "11201"),
            "Healthy Corner|100 Main St|11201",
        )

    def test_farmers_market_key(self):
        self.assertEqual(
            farmers_market_key(2026, "Union Square Greenmarket", "E 17th St"),
            "2026|Union Square Greenmarket|E 17th St",
        )


class CommunityPanelTests(TestCase):
    databases = ALL_DATABASES

    def setUp(self):
        self.user = User.objects.create_user(
            username="foodie", password="sTr0ngPass!2026x"
        )
        self.kind = GOOGLE
        self.key = google_key("1")
        place = PlaceEnrichment.objects.create(
            kind=GOOGLE,
            key=self.key,
            place_id="1",
            display_name="Joe's Pizza",
            rating=4.5,
            user_rating_count=10,
        )
        PlaceReview.objects.create(
            place=place,
            author_name="Sam",
            rating=5,
            text="Best slice.",
            relative_time="a week ago",
        )

    def _detail(self):
        return reverse("community:detail", kwargs={"kind": self.kind, "key": self.key})

    def test_public_payload_includes_google_reviews(self):
        response = self.client.get(
            self._detail(), {"name": "Joe's Pizza", "address": "1 Main St"}
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertFalse(payload["authenticated"])
        self.assertEqual(payload["google"]["rating"], 4.5)
        self.assertEqual(payload["google"]["reviews"][0]["text"], "Best slice.")
        self.assertEqual(payload["comments"], [])
        self.assertIsNone(payload["average_rating"])

    def test_post_requires_login(self):
        response = self.client.post(
            reverse("community:rate", kwargs={"kind": self.kind, "key": self.key}),
            {"rating": "5"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("accounts:login"), response.url)

    def test_legacy_rate_endpoint_still_writes_userrating(self):
        """Standalone /rating/ still updates UserRating; panel avg uses post scores."""
        self.client.force_login(self.user)
        rate = reverse("community:rate", kwargs={"kind": self.kind, "key": self.key})
        first = self.client.post(rate, {"rating": "4", "name": "Joe's Pizza"})
        self.assertEqual(first.status_code, 200)
        self.assertIsNone(first.json()["user_rating"])
        self.assertIsNone(first.json()["average_rating"])
        second = self.client.post(rate, {"rating": "2"})
        self.assertIsNone(second.json()["user_rating"])
        self.assertEqual(UserRating.objects.count(), 1)
        rejected = self.client.post(rate, {"rating": "9"})
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(UserRating.objects.get().score, 2)

    def test_comment_is_saved(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("community:comment", kwargs={"kind": self.kind, "key": self.key}),
            {"text": "  Crowded but worth it.  ", "rating": "4"},
        )
        self.assertEqual(response.status_code, 200)
        comment = response.json()["comments"][0]
        self.assertEqual(comment["text"], "Crowded but worth it.")
        self.assertEqual(comment["author"], "foodie")
        self.assertEqual(comment["rating"], 4)
        self.assertEqual(comment["replies"], [])
        self.assertEqual(comment["photos"], [])
        self.assertTrue(comment["can_delete"])
        self.assertEqual(response.json()["created_comment_id"], comment["id"])
        self.assertEqual(UserComment.objects.count(), 1)

        empty = self.client.post(
            reverse("community:comment", kwargs={"kind": self.kind, "key": self.key}),
            {"text": "   "},
        )
        self.assertEqual(empty.status_code, 400)
        self.assertEqual(UserComment.objects.count(), 1)

    def test_comment_falls_back_to_prior_userrating(self):
        """Old JS: /rating/ then text-only /comment/ still creates a scored post."""
        self.client.force_login(self.user)
        rate = reverse("community:rate", kwargs={"kind": self.kind, "key": self.key})
        comment = reverse(
            "community:comment", kwargs={"kind": self.kind, "key": self.key}
        )
        self.assertEqual(self.client.post(rate, {"rating": "4"}).status_code, 200)
        response = self.client.post(comment, {"text": "From cached composer."})
        self.assertEqual(response.status_code, 200)
        row = response.json()["comments"][0]
        self.assertEqual(row["text"], "From cached composer.")
        self.assertEqual(row["rating"], 4)
        self.assertEqual(UserComment.objects.get().score, 4)

    def test_comment_without_rating_or_userrating_is_rejected(self):
        self.client.force_login(self.user)
        other = User.objects.create_user(
            username="norating", password="sTr0ngPass!2026x"
        )
        self.client.force_login(other)
        response = self.client.post(
            reverse("community:comment", kwargs={"kind": self.kind, "key": self.key}),
            {"text": "No stars."},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("rating", response.json()["error"].lower())
        self.assertEqual(UserComment.objects.count(), 0)

    def test_second_review_creates_another_post(self):
        """Users may leave multiple Healthy Eats reviews per place."""
        self.client.force_login(self.user)
        url = reverse("community:comment", kwargs={"kind": self.kind, "key": self.key})
        first = self.client.post(url, {"text": "Good.", "rating": "5"})
        second = self.client.post(
            url, {"text": "Better after a second visit.", "rating": "3"}
        )
        self.assertEqual(UserComment.objects.count(), 2)
        self.assertNotEqual(
            second.json()["created_comment_id"], first.json()["created_comment_id"]
        )
        texts = {c.text for c in UserComment.objects.all()}
        self.assertEqual(texts, {"Good.", "Better after a second visit."})
        scores = {c.score for c in UserComment.objects.all()}
        self.assertEqual(scores, {5, 3})
        self.assertEqual(second.json()["average_rating"], 4.0)
        self.assertEqual(second.json()["rating_count"], 2)

    def test_replies_are_still_added_separately(self):
        self.client.force_login(self.user)
        url = reverse("community:comment", kwargs={"kind": self.kind, "key": self.key})
        top = self.client.post(url, {"text": "Good.", "rating": "4"}).json()[
            "created_comment_id"
        ]
        self.client.post(url, {"text": "Reply one", "parent_id": top})
        self.client.post(url, {"text": "Reply two", "parent_id": top})
        self.assertEqual(UserComment.objects.count(), 3)

    def test_newest_comments_are_shown_when_there_are_many(self):
        """Past COMMENT_LIMIT the oldest drop off, not the newest (#184)."""
        subject = CommunitySubject.objects.create(kind=self.kind, key=self.key)
        old_parent = UserComment.objects.create(
            subject=subject, user_id=self.user.id, text="old parent"
        )
        for n in range(COMMENT_LIMIT):
            UserComment.objects.create(
                subject=subject, user_id=self.user.id + n + 1, text=f"c{n}"
            )
        UserComment.objects.create(
            subject=subject,
            parent=old_parent,
            user_id=self.user.id,
            text="fresh reply",
        )
        payload = self.client.get(self._detail()).json()
        texts = [item["text"] for item in payload["comments"]]
        self.assertIn(f"c{COMMENT_LIMIT - 1}", texts)
        # The old parent is kept because a recent reply hangs off it.
        self.assertIn("old parent", texts)
        parent = next(c for c in payload["comments"] if c["text"] == "old parent")
        self.assertEqual([r["text"] for r in parent["replies"]], ["fresh reply"])

    def test_comment_carries_post_rating(self):
        """Each Healthy Eats review carries its own stars."""
        self.client.force_login(self.user)
        comment_url = reverse(
            "community:comment", kwargs={"kind": self.kind, "key": self.key}
        )
        missing = self.client.post(comment_url, {"text": "No stars yet."})
        self.assertEqual(missing.status_code, 400)

        rated = self.client.post(comment_url, {"text": "Great.", "rating": "2"})
        comment = rated.json()["comments"][0]
        self.assertEqual(comment["rating"], 2)
        self.assertEqual(rated.json()["average_rating"], 2.0)

        self.client.post(
            comment_url, {"text": "Agreed!", "parent_id": str(comment["id"])}
        )
        reply = self.client.get(self._detail()).json()["comments"][0]["replies"][0]
        self.assertNotIn("rating", reply)

    def test_author_can_edit_own_review(self):
        self.client.force_login(self.user)
        comment_url = reverse(
            "community:comment", kwargs={"kind": self.kind, "key": self.key}
        )
        created = self.client.post(
            comment_url, {"text": "First take.", "rating": "3"}
        ).json()
        comment_id = created["created_comment_id"]
        edit_url = reverse(
            "community:comment_edit",
            kwargs={"kind": self.kind, "key": self.key, "comment_id": comment_id},
        )
        edited = self.client.post(edit_url, {"text": "Revised take.", "rating": "5"})
        self.assertEqual(edited.status_code, 200)
        row = edited.json()["comments"][0]
        self.assertEqual(row["text"], "Revised take.")
        self.assertEqual(row["rating"], 5)
        self.assertIsNotNone(row["edited_at"])
        self.assertEqual(edited.json()["average_rating"], 5.0)

        other = User.objects.create_user(
            username="intruder", password="sTr0ngPass!2026x"
        )
        self.client.force_login(other)
        forbidden = self.client.post(edit_url, {"text": "Hijack.", "rating": "1"})
        self.assertEqual(forbidden.status_code, 403)

    def test_author_can_delete_own_review(self):
        self.client.force_login(self.user)
        comment_url = reverse(
            "community:comment", kwargs={"kind": self.kind, "key": self.key}
        )
        top = self.client.post(comment_url, {"text": "Keep me.", "rating": "4"}).json()[
            "created_comment_id"
        ]
        doomed = self.client.post(
            comment_url, {"text": "Remove me.", "rating": "2"}
        ).json()["created_comment_id"]
        self.client.post(comment_url, {"text": "nested", "parent_id": doomed})
        self.assertEqual(UserComment.objects.count(), 3)
        self.assertEqual(self.client.get(self._detail()).json()["average_rating"], 3.0)

        delete_url = reverse(
            "community:comment_delete",
            kwargs={"kind": self.kind, "key": self.key, "comment_id": doomed},
        )
        other = User.objects.create_user(
            username="intruder", password="sTr0ngPass!2026x"
        )
        self.client.force_login(other)
        self.assertEqual(self.client.post(delete_url).status_code, 403)
        self.assertEqual(UserComment.objects.count(), 3)

        self.client.force_login(self.user)
        removed = self.client.post(delete_url)
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(UserComment.objects.count(), 1)
        self.assertEqual(UserComment.objects.get().pk, top)
        self.assertEqual(removed.json()["average_rating"], 4.0)
        self.assertEqual(removed.json()["rating_count"], 1)

    def test_reply_and_comment_photo(self):
        self.client.force_login(self.user)
        comment_url = reverse(
            "community:comment", kwargs={"kind": self.kind, "key": self.key}
        )
        photo_url = reverse(
            "community:photo", kwargs={"kind": self.kind, "key": self.key}
        )
        parent = self.client.post(
            comment_url, {"text": "Try the slices.", "rating": "5"}
        )
        parent_id = parent.json()["created_comment_id"]

        reply = self.client.post(
            comment_url, {"text": "Agreed!", "parent_id": parent_id}
        )
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(len(reply.json()["comments"]), 1)
        self.assertEqual(reply.json()["comments"][0]["replies"][0]["text"], "Agreed!")
        self.assertEqual(UserComment.objects.count(), 2)

        nested = self.client.post(
            comment_url,
            {
                "text": "too deep",
                "parent_id": reply.json()["created_comment_id"],
            },
        )
        self.assertEqual(nested.status_code, 400)
        self.assertEqual(UserComment.objects.count(), 2)

        with tempfile.TemporaryDirectory() as media_root, override_settings(
            MEDIA_ROOT=media_root
        ):
            saved = self.client.post(
                photo_url, {"photo": _png(), "comment_id": parent_id}
            )
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()["photos"], [])
        self.assertEqual(len(saved.json()["comments"][0]["photos"]), 1)
        self.assertEqual(UserPhoto.objects.get().comment_id, parent_id)

    def test_photo_on_someone_elses_comment_is_forbidden(self):
        # Testing Party #192: only a comment's author may attach photos to it.
        other = User.objects.create_user(
            username="intruder", password="sTr0ngPass!2026x"
        )
        self.client.force_login(self.user)
        comment_url = reverse(
            "community:comment", kwargs={"kind": self.kind, "key": self.key}
        )
        photo_url = reverse(
            "community:photo", kwargs={"kind": self.kind, "key": self.key}
        )
        created = self.client.post(comment_url, {"text": "Mine.", "rating": "4"})
        comment_id = created.json()["created_comment_id"]
        self.assertTrue(created.json()["comments"][0]["is_mine"])

        self.client.force_login(other)
        panel = self.client.get(
            reverse("community:detail", kwargs={"kind": self.kind, "key": self.key})
        )
        self.assertFalse(panel.json()["comments"][0]["is_mine"])
        with tempfile.TemporaryDirectory() as media_root, override_settings(
            MEDIA_ROOT=media_root
        ):
            response = self.client.post(
                photo_url, {"photo": _png(), "comment_id": comment_id}
            )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(UserPhoto.objects.exists())

    def test_photo_delete_permissions(self):
        # Testing Party #192: the comment's author can remove photos on it.
        other = User.objects.create_user(
            username="intruder", password="sTr0ngPass!2026x"
        )
        third = User.objects.create_user(
            username="bystander", password="sTr0ngPass!2026x"
        )
        subject = CommunitySubject.objects.create(kind=self.kind, key=self.key)
        comment = UserComment.objects.create(
            subject=subject, user_id=self.user.id, text="Mine."
        )
        with tempfile.TemporaryDirectory() as media_root, override_settings(
            MEDIA_ROOT=media_root
        ):
            # Simulates a photo attached before the #192 fix.
            planted = UserPhoto.objects.create(
                subject=subject, comment=comment, user_id=other.id, image=_png()
            )
            own_pin = UserPhoto.objects.create(
                subject=subject, user_id=other.id, image=_png()
            )

            def delete_url(photo):
                return reverse(
                    "community:photo_delete",
                    kwargs={"kind": self.kind, "key": self.key, "photo_id": photo.id},
                )

            self.client.force_login(third)
            panel = self.client.get(
                reverse("community:detail", kwargs={"kind": self.kind, "key": self.key})
            ).json()
            self.assertFalse(panel["comments"][0]["photos"][0]["can_delete"])
            self.assertFalse(panel["photos"][0]["can_delete"])
            self.assertEqual(self.client.post(delete_url(planted)).status_code, 403)
            self.assertEqual(self.client.post(delete_url(own_pin)).status_code, 403)

            # The comment's author can remove someone else's photo on it...
            self.client.force_login(self.user)
            response = self.client.post(delete_url(planted))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["comments"][0]["photos"], [])
            # ...but not a pin photo uploaded by someone else.
            self.assertFalse(response.json()["photos"][0]["can_delete"])
            self.assertEqual(self.client.post(delete_url(own_pin)).status_code, 403)

            # The uploader can remove their own photo.
            self.client.force_login(other)
            stored = own_pin.image.name
            storage = own_pin.image.storage
            self.assertTrue(storage.exists(stored))
            with self.captureOnCommitCallbacks(
                using=router.db_for_write(UserPhoto), execute=True
            ):
                response = self.client.post(delete_url(own_pin))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["photos"], [])
            self.assertFalse(UserPhoto.objects.exists())
            # The file goes only after the row delete commits.
            self.assertFalse(storage.exists(stored))

            missing = reverse(
                "community:photo_delete",
                kwargs={"kind": self.kind, "key": self.key, "photo_id": 9999},
            )
            self.assertEqual(self.client.post(missing).status_code, 404)
            unknown = reverse(
                "community:photo_delete",
                kwargs={"kind": self.kind, "key": "google:nope", "photo_id": 1},
            )
            self.assertEqual(self.client.post(unknown).status_code, 404)

    def test_photo_delete_keeps_file_still_used_by_another_row(self):
        subject = CommunitySubject.objects.create(kind=self.kind, key=self.key)
        with tempfile.TemporaryDirectory() as media_root, override_settings(
            MEDIA_ROOT=media_root
        ):
            first = UserPhoto.objects.create(
                subject=subject, user_id=self.user.id, image=_png()
            )
            second = UserPhoto.objects.create(
                subject=subject, user_id=self.user.id, image=first.image.name
            )
            storage = first.image.storage
            self.client.force_login(self.user)
            url = reverse(
                "community:photo_delete",
                kwargs={"kind": self.kind, "key": self.key, "photo_id": first.id},
            )
            with self.captureOnCommitCallbacks(
                using=router.db_for_write(UserPhoto), execute=True
            ):
                self.assertEqual(self.client.post(url).status_code, 200)
            self.assertTrue(UserPhoto.objects.filter(pk=second.pk).exists())
            self.assertTrue(storage.exists(first.image.name))

    def test_photo_delete_requires_login(self):
        url = reverse(
            "community:photo_delete",
            kwargs={"kind": self.kind, "key": self.key, "photo_id": 1},
        )
        self.assertEqual(self.client.post(url).status_code, 302)

    def test_comment_under_google_review(self):
        self.client.force_login(self.user)
        review = PlaceReview.objects.get(author_name="Sam")
        response = self.client.post(
            reverse("community:comment", kwargs={"kind": self.kind, "key": self.key}),
            {"text": "Same here!", "google_review_id": review.id},
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["comments"], [])
        google_comments = payload["google"]["reviews"][0]["comments"]
        self.assertEqual(google_comments[0]["text"], "Same here!")
        self.assertEqual(UserComment.objects.get().google_review_id, review.id)

    def test_photo_upload_and_rejection(self):
        self.client.force_login(self.user)
        url = reverse("community:photo", kwargs={"kind": self.kind, "key": self.key})
        rejected = self.client.post(
            url,
            {
                "photo": SimpleUploadedFile(
                    "note.txt", b"hello", content_type="text/plain"
                )
            },
        )
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(UserPhoto.objects.count(), 0)

        with tempfile.TemporaryDirectory() as media_root, override_settings(
            MEDIA_ROOT=media_root
        ):
            saved = self.client.post(url, {"photo": _png()})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(len(saved.json()["photos"]), 1)
        self.assertTrue(saved.json()["photos"][0]["url"])
        self.assertIsNone(UserPhoto.objects.get().comment_id)
        self.assertEqual(UserPhoto.objects.count(), 1)

    def test_photo_rejects_oversized_upload(self):
        self.client.force_login(self.user)
        url = reverse("community:photo", kwargs={"kind": self.kind, "key": self.key})
        rejected = self.client.post(
            url,
            {
                "photo": SimpleUploadedFile(
                    "huge.png",
                    b"x" * (PHOTO_MAX_BYTES + 1),
                    content_type="image/png",
                )
            },
        )
        self.assertEqual(rejected.status_code, 400)
        self.assertIn("8 MB or smaller", rejected.json()["error"])
        self.assertEqual(UserPhoto.objects.count(), 0)

    def test_unknown_kind_is_not_found(self):
        response = self.client.get(
            reverse("community:detail", kwargs={"kind": "not-a-pin", "key": "x"})
        )
        self.assertEqual(response.status_code, 404)

    def test_signed_out_get_does_not_create_or_rename_subject(self):
        fake_key = "zz-tester-probe|none|00000"
        url = reverse("community:detail", kwargs={"kind": GROCERY, "key": fake_key})
        response = self.client.get(
            url,
            {
                "name": "Renamed By Anyone (signed out)",
                "address": "Anywhere",
            },
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["name"], "")
        self.assertEqual(payload["address"], "")
        self.assertFalse(
            CommunitySubject.objects.filter(kind=GROCERY, key=fake_key).exists()
        )

        # Existing subject must not be renamed via GET either.
        CommunitySubject.objects.create(
            kind=self.kind, key=self.key, name="Joe's Pizza", address="1 Main St"
        )
        renamed = self.client.get(
            self._detail(),
            {"name": "Hacked Name", "address": "Nowhere"},
        )
        self.assertEqual(renamed.status_code, 200)
        self.assertEqual(renamed.json()["name"], "Joe's Pizza")
        subject = CommunitySubject.objects.get(kind=self.kind, key=self.key)
        self.assertEqual(subject.name, "Joe's Pizza")
        self.assertEqual(subject.address, "1 Main St")

    def test_authenticated_post_does_not_rename_existing_subject(self):
        CommunitySubject.objects.create(
            kind=self.kind, key=self.key, name="Joe's Pizza", address="1 Main St"
        )
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("community:rate", kwargs={"kind": self.kind, "key": self.key}),
            {
                "rating": "5",
                "name": "Hacked Name",
                "address": "Nowhere",
            },
        )
        self.assertEqual(response.status_code, 200)
        subject = CommunitySubject.objects.get(kind=self.kind, key=self.key)
        self.assertEqual(subject.name, "Joe's Pizza")
        self.assertEqual(subject.address, "1 Main St")

    def test_market_and_grocery_google_payload(self):
        market_key = farmers_market_key(2026, "Union Square", "E 17th St")
        grocery_key_value = grocery_key("Healthy Corner", "100 Main St", "11201")
        PlaceEnrichment.objects.create(
            kind=FARMERS_MARKET,
            key=market_key,
            display_name="Union Square Greenmarket",
            rating=4.2,
            user_rating_count=50,
        )
        store = PlaceEnrichment.objects.create(
            kind=GROCERY,
            key=grocery_key_value,
            display_name="Healthy Corner",
            rating=4.0,
            user_rating_count=12,
        )
        PlaceReview.objects.create(
            place=store,
            author_name="Alex",
            rating=4,
            text="Fresh produce.",
        )

        market = self.client.get(
            reverse(
                "community:detail",
                kwargs={"kind": FARMERS_MARKET, "key": market_key},
            ),
            {"name": "Union Square"},
        )
        self.assertEqual(market.status_code, 200)
        self.assertEqual(market.json()["google"]["rating"], 4.2)
        self.assertEqual(market.json()["google"]["reviews"], [])

        grocery = self.client.get(
            reverse(
                "community:detail",
                kwargs={"kind": GROCERY, "key": grocery_key_value},
            ),
            {"name": "Healthy Corner"},
        )
        self.assertEqual(grocery.status_code, 200)
        self.assertEqual(
            grocery.json()["google"]["reviews"][0]["text"], "Fresh produce."
        )
