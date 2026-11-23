from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from console.models import AppRole, UserRole, VideoPotholeTrack, VideoVisualizerAnalysis


class NotificationTests(TestCase):
    def test_notifications_reflect_current_review_and_job_state(self):
        user = get_user_model().objects.create_user(username="notifications-engineer")
        UserRole.objects.filter(user=user).update(role=AppRole.ENGINEER)
        self.client.force_login(user)
        completed = VideoVisualizerAnalysis.objects.create(status="complete", finished_at=timezone.now())
        failed = VideoVisualizerAnalysis.objects.create(status="failed", finished_at=timezone.now())
        old = VideoVisualizerAnalysis.objects.create(status="complete", finished_at=timezone.now() - timedelta(days=2))
        critical = VideoPotholeTrack.objects.create(analysis=completed, track_id=1, severity="critical", review_status="unresolved")
        VideoPotholeTrack.objects.create(analysis=completed, track_id=2, severity="critical", review_status="rejected")
        response = self.client.get("/api/notifications/")
        self.assertEqual(response["Cache-Control"], "private, no-store")
        items = response.json()["notifications"]
        self.assertEqual({item["id"] for item in items}, {"critical-review", f"analysis-failed-{failed.pk}", f"analysis-complete-{completed.pk}"})
        self.assertNotIn(f"analysis-complete-{old.pk}", {item["id"] for item in items})
        critical.review_status = "confirmed"
        critical.save(update_fields=["review_status"])
        self.assertNotIn("critical-review", {item["id"] for item in self.client.get("/api/notifications/").json()["notifications"]})
        self.client.logout()
        self.assertEqual(self.client.get("/api/notifications/").status_code, 401)
