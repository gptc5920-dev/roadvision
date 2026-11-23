from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from unittest.mock import patch

from console.models import (
    AppRole,
    PotholeReport,
    ReportStatus,
    Severity,
    UserRole,
    VideoDatasetSample,
    VideoPotholeTrack,
    VideoVisualizerAnalysis,
    VideoVisualizerStatus,
    TrainingSession,
)


class ReactSpaApiTests(TestCase):
    def test_track_api_exposes_saved_mask_coordinates_and_provenance(self):
        self.client.force_login(self.user)
        for task, source in [("detect", "estimated"), ("segment", "model")]:
            session = TrainingSession.objects.create(model_task=task)
            analysis = VideoVisualizerAnalysis.objects.create(
                original_filename="masked.mp4", file_hash="a"*64, file_type="mp4",
                status=VideoVisualizerStatus.COMPLETE, model_session=session,
            )
            polygon = [[.2, .2], [.4, .2], [.3, .4]]
            track = VideoPotholeTrack.objects.create(analysis=analysis, track_id=1, best_segmentation_points=polygon)
            response = self.client.get(f"/api/analyzer/?analysis={analysis.pk}")
            self.assertEqual(response.status_code, 200)
            serialized = response.json()["selected"]["tracks"][0]
            self.assertEqual(serialized["segmentationPoints"], polygon)
            self.assertEqual(serialized["maskSource"], source)
            inventory = self.client.get(f"/api/detections/?analysis={analysis.pk}")
            self.assertEqual(inventory.json()["tracks"][0]["maskSource"], source)
            track.best_segmentation_points = []
            track.save(update_fields=["best_segmentation_points"])
            self.assertEqual(self.client.get(f"/api/detections/?analysis={analysis.pk}").json()["tracks"][0]["maskSource"], "none")

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="spa-admin@example.com",
            email="spa-admin@example.com",
            password="RoadVision-SPA-2026!",
        )
        UserRole.objects.update_or_create(user=self.user, defaults={"role": AppRole.ADMIN})

    def test_remove_analysis_deletes_only_the_requested_run_and_its_tracks(self):
        self.client.force_login(self.user)
        retained = VideoVisualizerAnalysis.objects.create(
            original_filename="keep.mp4", file_hash="b" * 64, file_type="mp4",
            status=VideoVisualizerStatus.COMPLETE,
        )
        retained_track = VideoPotholeTrack.objects.create(analysis=retained, track_id=1)
        for status in [
            VideoVisualizerStatus.QUEUED, VideoVisualizerStatus.RETRYING,
            VideoVisualizerStatus.COMPLETE, VideoVisualizerStatus.FAILED,
            VideoVisualizerStatus.CANCELLED,
        ]:
            with self.subTest(status=status):
                analysis = VideoVisualizerAnalysis.objects.create(
                    original_filename="remove.mp4", file_hash="a" * 64,
                    file_type="mp4", status=status,
                )
                track = VideoPotholeTrack.objects.create(analysis=analysis, track_id=1)
                analysis_id, track_id = analysis.pk, track.pk
                response = self.client.post(
                    "/api/actions/analyzer/",
                    {"action": "remove_analysis", "analysis_id": analysis_id},
                )
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.json()["ok"])
                self.assertEqual(response.json()["redirect"], "/app/analyzer")
                self.assertFalse(VideoVisualizerAnalysis.objects.filter(pk=analysis_id).exists())
                self.assertFalse(VideoPotholeTrack.objects.filter(pk=track_id).exists())
                self.assertTrue(VideoVisualizerAnalysis.objects.filter(pk=retained.pk).exists())
                self.assertTrue(VideoPotholeTrack.objects.filter(pk=retained_track.pk).exists())

    def test_direct_track_details_open_before_analysis_completes(self):
        self.client.force_login(self.user)
        for status in VideoVisualizerStatus.values:
            with self.subTest(status=status):
                analysis = VideoVisualizerAnalysis.objects.create(
                    original_filename="survey.mp4", file_hash="a" * 64,
                    file_type="mp4", status=status,
                )
                track = VideoPotholeTrack.objects.create(analysis=analysis, track_id=1)
                response = self.client.get(f"/api/detections/?analysis={analysis.pk}&track={track.pk}")
                self.assertEqual(response.status_code, 200)
                self.assertEqual([item["id"] for item in response.json()["tracks"]], [track.pk])
                self.assertEqual(response.json()["counts"]["total"], 1)
                mismatched = self.client.get(f"/api/detections/?analysis={analysis.pk + 100}&track={track.pk}")
                self.assertEqual(mismatched.json()["tracks"], [])
                inventory = self.client.get(f"/api/detections/?analysis={analysis.pk}").json()
                self.assertEqual(len(inventory["tracks"]), int(status == VideoVisualizerStatus.COMPLETE))

    def test_remove_running_analysis_returns_conflict_without_changing_it(self):
        self.client.force_login(self.user)
        analysis = VideoVisualizerAnalysis.objects.create(
            original_filename="running.mp4", file_hash="a" * 64, file_type="mp4",
            status=VideoVisualizerStatus.RUNNING, worker_id="active-worker",
        )
        track = VideoPotholeTrack.objects.create(analysis=analysis, track_id=1)
        response = self.client.post(
            "/api/actions/analyzer/",
            {"action": "remove_analysis", "analysis_id": analysis.pk},
        )
        self.assertEqual(response.status_code, 409)
        self.assertFalse(response.json()["ok"])
        analysis.refresh_from_db()
        self.assertEqual(analysis.status, VideoVisualizerStatus.RUNNING)
        self.assertEqual(analysis.worker_id, "active-worker")
        self.assertTrue(VideoPotholeTrack.objects.filter(pk=track.pk).exists())

    def test_remove_analysis_requires_staff_and_a_valid_record(self):
        analysis = VideoVisualizerAnalysis.objects.create(
            original_filename="protected.mp4", file_hash="a" * 64, file_type="mp4",
        )
        action = {"action": "remove_analysis", "analysis_id": analysis.pk}
        self.assertEqual(self.client.post("/api/actions/analyzer/", action).status_code, 401)
        self.client.force_login(self.user)
        UserRole.objects.filter(user=self.user).update(role=AppRole.VIEWER)
        self.assertEqual(self.client.post("/api/actions/analyzer/", action).status_code, 403)
        self.assertTrue(VideoVisualizerAnalysis.objects.filter(pk=analysis.pk).exists())
        UserRole.objects.filter(user=self.user).update(role=AppRole.ENGINEER)
        for identifier, expected in [("invalid", 400), (analysis.pk + 100, 404)]:
            with self.subTest(identifier=identifier):
                response = self.client.post(
                    "/api/actions/analyzer/",
                    {"action": "remove_analysis", "analysis_id": identifier},
                )
                self.assertEqual(response.status_code, expected)
        self.assertEqual(self.client.post("/api/actions/analyzer/", action).status_code, 200)

    def test_backend_root_is_json_and_does_not_serve_react(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["application"], "RoadVision API")

    def test_frontend_routes_and_unknown_apis_are_not_served_by_django(self):
        for path in ["/login", "/app/dashboard", "/app/analyzer", "/app/dataset?tab=annotate", "/api/missing/"]:
            response = self.client.get(path)
            self.assertEqual(response.status_code, 404, path)
            self.assertIn("error", response.json())

    def test_session_and_login_are_json(self):
        anonymous = self.client.get("/api/session/")
        self.assertEqual(anonymous.status_code, 200)
        self.assertFalse(anonymous.json()["authenticated"])

        login = self.client.post(
            "/api/auth/login/",
            data='{"email":"spa-admin@example.com","password":"RoadVision-SPA-2026!"}',
            content_type="application/json",
        )
        self.assertEqual(login.status_code, 200)
        session = self.client.get("/api/session/").json()
        self.assertTrue(session["authenticated"])
        self.assertTrue(session["user"]["isAdmin"])

    def test_login_rejects_malformed_and_non_object_json(self):
        malformed = self.client.post(
            "/api/auth/login/",
            data='{"email":',
            content_type="application/json",
        )
        self.assertEqual(malformed.status_code, 400)
        self.assertIn("malformed JSON", malformed.json()["error"])

        non_object = self.client.post(
            "/api/auth/login/",
            data="[]",
            content_type="application/json",
        )
        self.assertEqual(non_object.status_code, 400)
        self.assertIn("must be an object", non_object.json()["error"])

    def test_spa_csrf_token_survives_login_rotation(self):
        browser = Client(enforce_csrf_checks=True)
        initial_token = browser.get("/api/session/").json()["csrfToken"]
        login = browser.post(
            "/api/auth/login/",
            data='{"email":"spa-admin@example.com","password":"RoadVision-SPA-2026!"}',
            content_type="application/json",
            HTTP_X_CSRFTOKEN=initial_token,
        )

        self.assertEqual(login.status_code, 200)
        rotated_token = login.json()["csrfToken"]
        self.assertNotEqual(rotated_token, initial_token)
        logout = browser.post("/api/auth/logout/", HTTP_X_CSRFTOKEN=rotated_token)
        self.assertEqual(logout.status_code, 200)

    def test_protected_api_rejects_anonymous_users(self):
        response = self.client.get("/api/overview/")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["error"], "Authentication required.")

    @override_settings(
        ALLOWED_HOSTS=["api.roadsense.site"],
        CSRF_TRUSTED_ORIGINS=["https://roadsense.site"],
    )
    def test_frontend_proxy_login_preserves_csrf_and_session_cookies(self):
        browser = Client(enforce_csrf_checks=True)
        headers = {
            "HTTP_HOST": "api.roadsense.site",
            "HTTP_X_FORWARDED_HOST": "api.roadsense.site",
            "HTTP_X_FORWARDED_PROTO": "https",
        }
        token = browser.get("/api/session/", **headers).json()["csrfToken"]
        response = browser.post(
            "/api/auth/login/",
            data='{"email":"spa-admin@example.com","password":"RoadVision-SPA-2026!"}',
            content_type="application/json",
            HTTP_ORIGIN="https://roadsense.site",
            HTTP_X_CSRFTOKEN=token,
            **headers,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.cookies["sessionid"]["domain"], "")
        self.assertEqual(response.cookies["csrftoken"]["domain"], "")
        session = browser.get("/api/session/", **headers).json()
        self.assertTrue(session["authenticated"])
        rejected = browser.post(
            "/api/auth/logout/",
            HTTP_ORIGIN="https://untrusted.example",
            HTTP_X_CSRFTOKEN=session["csrfToken"],
            **headers,
        )
        self.assertEqual(rejected.status_code, 403)

    def test_overview_and_report_action_use_json_contract(self):
        self.client.force_login(self.user)
        report = PotholeReport.objects.create(
            lat=14.5995,
            lng=120.9842,
            severity=Severity.HIGH,
            status=ReportStatus.OPEN,
            detected_at=timezone.now(),
            city="Manila",
            device_id="CAM-01",
        )
        overview = self.client.get("/api/overview/")
        self.assertEqual(overview.status_code, 200)
        self.assertEqual(overview.json()["metrics"]["openReports"], 1)

        update = self.client.post(
            "/api/actions/modules/live-map/",
            {"action": "update_report_status", "report_id": report.pk, "status": ReportStatus.RESOLVED},
        )
        self.assertEqual(update.status_code, 200)
        self.assertTrue(update.json()["ok"])
        report.refresh_from_db()
        self.assertEqual(report.status, ReportStatus.RESOLVED)

    def test_invalid_report_status_is_not_reported_as_success(self):
        self.client.force_login(self.user)
        report = PotholeReport.objects.create(
            lat=14.5995,
            lng=120.9842,
            severity=Severity.HIGH,
            status=ReportStatus.OPEN,
            detected_at=timezone.now(),
            city="Manila",
            device_id="CAM-01",
        )
        response = self.client.post(
            "/api/actions/modules/live-map/",
            {"action": "update_report_status", "report_id": report.pk, "status": "invalid"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["ok"])
        report.refresh_from_db()
        self.assertEqual(report.status, ReportStatus.OPEN)

    def test_action_routes_reject_missing_cross_domain_and_json_actions(self):
        self.client.force_login(self.user)
        missing = self.client.post("/api/actions/modules/live-map/", {})
        self.assertEqual(missing.status_code, 400)

        cross_domain = self.client.post(
            "/api/actions/modules/live-map/",
            {"action": "add_sample", "name": "Wrong route"},
        )
        self.assertEqual(cross_domain.status_code, 400)
        self.assertFalse(VideoDatasetSample.objects.exists())

        json_action = self.client.post(
            "/api/actions/modules/live-map/",
            data='{"action":"update_report_status"}',
            content_type="application/json",
        )
        self.assertEqual(json_action.status_code, 415)

    def test_removed_dispatch_routes_do_not_update_reports(self):
        self.client.force_login(self.user)
        report = PotholeReport.objects.create(
            lat=14.5995,
            lng=120.9842,
            severity=Severity.HIGH,
            status=ReportStatus.OPEN,
            detected_at=timezone.now(),
            city="Manila",
            device_id="CAM-01",
        )
        action = {
            "action": "update_report_status",
            "report_id": report.pk,
            "status": ReportStatus.RESOLVED,
        }
        for path in ["/_authenticated/admin/dispatch/", "/api/actions/modules/dispatch/"]:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404 if path.startswith("/_authenticated/") else 405)
                self.assertEqual(self.client.post(path, action).status_code, 404)
        report.refresh_from_db()
        self.assertEqual(report.status, ReportStatus.OPEN)

    def test_invalid_source_and_track_values_return_field_errors(self):
        self.client.force_login(self.user)
        source = self.client.post(
            "/api/actions/modules/detection-sources/",
            {
                "action": "add_sample",
                "name": "Survey",
                "road_name": "Road 1",
                "city": "Manila",
                "duration_seconds": "not-a-number",
                "frame_count": "10",
                "fps": "30",
            },
        )
        self.assertEqual(source.status_code, 400)
        self.assertIn("duration_seconds", source.json()["fields"])
        self.assertFalse(VideoDatasetSample.objects.exists())

        analysis = VideoVisualizerAnalysis.objects.create(
            original_filename="review.mp4",
            file_hash="a" * 64,
            file_type="mp4",
            status=VideoVisualizerStatus.COMPLETE,
        )
        track = VideoPotholeTrack.objects.create(analysis=analysis, track_id=1)
        review = self.client.post(
            "/api/actions/modules/detections/",
            {
                "action": "review_track",
                "track_id": track.pk,
                "review_status": "confirmed",
                "severity": "high",
                "measured_depth_mm": "not-a-number",
                "latitude": "91",
                "longitude": "181",
            },
        )
        self.assertEqual(review.status_code, 400)
        self.assertIn("measured_depth_mm", review.json()["fields"])
        self.assertIn("latitude", review.json()["fields"])

    def test_profile_update_rejects_duplicate_email(self):
        duplicate = get_user_model().objects.create_user(
            username="duplicate@example.com",
            email="duplicate@example.com",
            password="Duplicate-2026!",
        )
        self.client.force_login(self.user)
        response = self.client.post(
            "/api/actions/modules/settings/",
            {
                "action": "update_profile",
                "full_name": "SPA Admin",
                "email": duplicate.email.upper(),
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("email", response.json()["fields"])
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "spa-admin@example.com")

    def test_reports_are_bounded_and_query_parameters_are_validated(self):
        self.client.force_login(self.user)
        for index in range(3):
            PotholeReport.objects.create(
                lat=14.5,
                lng=120.9,
                severity=Severity.LOW,
                detected_at=timezone.now(),
                city="Manila",
                device_id=f"CAM-{index}",
            )
        response = self.client.get("/api/reports/?limit=2")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["reports"]), 2)
        self.assertTrue(response.json()["pagination"]["truncated"])
        self.assertEqual(response["Cache-Control"], "private, no-store")
        self.assertEqual(self.client.get("/api/reports/?limit=all").status_code, 400)
        self.assertEqual(self.client.get("/api/analyzer/?analysis=0").status_code, 400)

    @patch("console.api.views.analysis_frame_detections")
    def test_analyzer_api_does_not_load_unused_frame_artifacts(self, frame_loader):
        self.client.force_login(self.user)
        analysis = VideoVisualizerAnalysis.objects.create(
            original_filename="complete.mp4",
            file_hash="b" * 64,
            file_type="mp4",
            status=VideoVisualizerStatus.COMPLETE,
        )
        response = self.client.get(f"/api/analyzer/?analysis={analysis.pk}")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("frameDetections", response.json()["selected"])
        frame_loader.assert_not_called()

    def test_engineering_summary_and_csv_include_only_confirmed_measured_potholes(self):
        import csv
        from io import StringIO

        self.client.force_login(self.user)
        analysis = VideoVisualizerAnalysis.objects.create(
            original_filename="inspection.mp4", file_hash="c" * 64, file_type="mp4",
            status=VideoVisualizerStatus.COMPLETE,
        )
        for track_id, label, status, basis, area, severity in [
            (1, "Pothole", "confirmed", "calibrated", 1.25, "critical"),
            (2, "Pothole", "confirmed", "visual-estimate", 9, "low"),
            (3, "Pothole", "unresolved", "field-measured", 5, "high"),
            (4, "Pothole", "rejected", "field-measured", 7, "low"),
            (5, "road damage", "confirmed", "field-measured", 10, "critical"),
            (6, "Pothole", "confirmed", "field-measured", 12, "low"),
        ]:
            VideoPotholeTrack.objects.create(
                analysis=analysis, track_id=track_id, label=label, review_status=status,
                measurement_basis=basis, estimated_surface_area_sqm=area, severity=severity,
            )
        summary = self.client.get(f"/api/analyzer/?analysis={analysis.pk}").json()["selected"]["engineering"]
        self.assertEqual(summary, {
            "isFinal": True, "confirmed": 3, "unresolved": 1, "rejected": 1,
            "criticalConfirmed": 1, "confirmedWithArea": 1,
            "confirmedWithoutArea": 2, "confirmedAreaSqm": 1.25, "reportContext": None,
            "fieldAreaSqm": None, "cameraAreaSqm": 1.25,
            "priorities": ["Review 1 unresolved pothole candidate(s).", "Verify the 1 confirmed critical finding(s) on site.", "Measure the 2 confirmed defect(s) without a usable area before estimating repair quantities."],
        })
        response = self.client.get(f"/_authenticated/admin/video-visualizer/{analysis.pk}/report/")
        self.assertEqual(response.status_code, 200)
        rows = list(csv.reader(StringIO(response.content.decode())))
        self.assertIn(["Confirmed camera-calibrated area sqm", "1.25"], rows)
        self.assertIn(["Confirmed potholes without usable area", "2"], rows)
        insight = self.client.get(f"/api/analyzer/?analysis={analysis.pk}").json()["selected"]["tracks"][-1]["engineeringInsight"]
        self.assertIn("do not establish", insight["areaMethod"])
        self.assertEqual(insight["depthMethod"], "Depth is not determined from video.")

    def test_field_measurements_are_saved_and_used_in_engineering_report(self):
        self.client.force_login(self.user)
        analysis = VideoVisualizerAnalysis.objects.create(
            original_filename="field.mp4", file_hash="e" * 64, file_type="mp4",
            status=VideoVisualizerStatus.COMPLETE,
        )
        track = VideoPotholeTrack.objects.create(
            analysis=analysis, track_id=1, measurement_basis="calibrated", estimated_surface_area_sqm=2,
        )
        payload = {
            "action": "review_track", "track_id": track.pk, "review_status": "confirmed",
            "severity": "high", "field_length_m": "1.20", "field_width_m": "0.80",
            "field_area_sqm": "0.700", "measured_depth_mm": "45",
        }
        self.assertEqual(self.client.post("/api/actions/modules/detections/", payload).status_code, 200)
        selected = self.client.get(f"/api/analyzer/?analysis={analysis.pk}").json()["selected"]
        self.assertEqual(selected["engineering"]["fieldAreaSqm"], 0.7)
        self.assertEqual(selected["engineering"]["confirmedAreaSqm"], 0.7)
        self.assertIsNone(selected["engineering"]["cameraAreaSqm"])
        self.assertEqual(selected["tracks"][0]["fieldLengthM"], 1.2)
        self.assertEqual(selected["tracks"][0]["fieldAreaSqm"], 0.7)
        self.assertIn("field measurement", selected["tracks"][0]["engineeringInsight"]["areaMethod"])
        payload.pop("field_area_sqm")
        self.assertEqual(self.client.post("/api/actions/modules/detections/", payload).status_code, 200)
        track.refresh_from_db()
        self.assertEqual(float(track.field_area_sqm), 0.7)
        self.assertEqual(self.client.post("/api/actions/modules/detections/", payload | {"field_area_sqm": "-1"}).status_code, 400)

    def test_engineering_summary_uses_the_linked_report_context(self):
        self.client.force_login(self.user)
        report = PotholeReport.objects.create(
            lat=14.5, lng=120.9, severity=Severity.HIGH, status=ReportStatus.OPEN,
            detected_at=timezone.now(), city="Manila", device_id="CAM-1", notes="Near junction",
        )
        analysis = VideoVisualizerAnalysis.objects.create(
            report=report, original_filename="survey.mp4", file_hash="d" * 64, file_type="mp4",
            status=VideoVisualizerStatus.COMPLETE,
        )
        VideoPotholeTrack.objects.create(analysis=analysis, track_id=1, review_status="confirmed", severity="low")
        data = self.client.get(f"/api/analyzer/?report={report.pk}").json()["selected"]["engineering"]
        self.assertEqual(data["reportContext"]["reportedSeverity"], "high")
        self.assertEqual(data["reportContext"]["notes"], "Near junction")
        self.assertEqual(data["confirmed"], 1)
        self.assertEqual(data["criticalConfirmed"], 0)
        response = self.client.get(f"/_authenticated/admin/video-visualizer/{analysis.pk}/report/")
        self.assertContains(response, "Reported severity,high")
        self.assertContains(response, "Report notes,Near junction")

    def test_overview_query_count_stays_bounded(self):
        self.client.force_login(self.user)
        self.client.get("/api/overview/")
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get("/api/overview/")
        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(len(queries), 12)

    def test_legacy_console_route_redirects_to_spa(self):
        self.client.force_login(self.user)
        response = self.client.get("/_authenticated/admin/overview/")
        self.assertRedirects(response, "/app/dashboard", fetch_redirect_response=False)

    def test_every_spa_read_api_returns_json(self):
        self.client.force_login(self.user)
        for path in [
            "/api/overview/",
            "/api/reports/",
            "/api/fleet/",
            "/api/detections/",
            "/api/analyzer/",
            "/api/dataset/",
            "/api/sources/",
            "/api/personnel/",
            "/api/settings/",
        ]:
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertEqual(response["Content-Type"], "application/json")
