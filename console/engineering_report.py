"""Engineering screening summaries for video analysis results."""

from decimal import Decimal

from .models import VideoPotholeTrack, VideoTrackReviewStatus, VideoVisualizerStatus


def track_engineering_insight(track):
    analysis = track.analysis
    session = analysis.model_session
    task = session.model_task if session else None
    if task == "segment":
        coverage_method = "model segmentation mask"
    elif task == "detect":
        coverage_method = "detection bounding box"
    else:
        coverage_method = "recorded image region (model task unavailable)"
    area_method = "No reliable physical area is available from this detection."
    if track.field_area_sqm is not None:
        area_method = "Area was entered from a field measurement."
    elif track.measurement_basis == VideoPotholeTrack.MeasurementBasis.CALIBRATED and track.estimated_surface_area_sqm is not None:
        area_method = "Camera-calibrated estimate: mask area in pixels multiplied by the square of the supplied meters-per-pixel scale."
    elif track.measurement_basis == VideoPotholeTrack.MeasurementBasis.FIELD_MEASURED:
        area_method = "Field measurements are recorded; they do not establish the source of any recorded camera area."
    return {
        "coveragePercent": round(float(track.relative_bbox_size) * 100, 3),
        "coverageMethod": coverage_method,
        "areaMethod": area_method,
        "depthMethod": "Field-entered depth" if track.measured_depth_mm is not None else "Depth is not determined from video.",
        "severityMethod": "Initial severity uses maximum image coverage across the track; the displayed severity may have been changed during review. It is not a structural condition rating.",
    }


def engineering_summary(analysis, tracks):
    potholes = [track for track in tracks if track.label.strip().lower() == "pothole"]
    confirmed = [track for track in potholes if track.review_status == VideoTrackReviewStatus.CONFIRMED]
    unresolved = [track for track in potholes if track.review_status == VideoTrackReviewStatus.UNRESOLVED]
    rejected = [track for track in potholes if track.review_status == VideoTrackReviewStatus.REJECTED]
    field_areas = [track.field_area_sqm for track in confirmed if track.field_area_sqm is not None]
    camera_areas = [
        track.estimated_surface_area_sqm for track in confirmed
        if track.field_area_sqm is None
        and track.measurement_basis == VideoPotholeTrack.MeasurementBasis.CALIBRATED
        and track.estimated_surface_area_sqm is not None
    ]
    area = sum(field_areas + camera_areas, Decimal("0"))
    report = analysis.report if analysis.report_id else None
    critical_count = sum(track.severity == "critical" for track in confirmed)
    missing_area = len(confirmed) - len(field_areas) - len(camera_areas)
    priorities = []
    if unresolved:
        priorities.append(f"Review {len(unresolved)} unresolved pothole candidate(s).")
    if critical_count:
        priorities.append(f"Verify the {critical_count} confirmed critical finding(s) on site.")
    if missing_area:
        priorities.append(f"Measure the {missing_area} confirmed defect(s) without a usable area before estimating repair quantities.")
    if not priorities:
        priorities.append("Review the report context and field conditions before making a repair decision.")
    return {
        "isFinal": analysis.status == VideoVisualizerStatus.COMPLETE,
        "confirmed": len(confirmed),
        "unresolved": len(unresolved),
        "rejected": len(rejected),
        "criticalConfirmed": critical_count,
        "confirmedWithArea": len(field_areas) + len(camera_areas),
        "confirmedWithoutArea": missing_area,
        "confirmedAreaSqm": float(area) if field_areas or camera_areas else None,
        "fieldAreaSqm": float(sum(field_areas, Decimal("0"))) if field_areas else None,
        "cameraAreaSqm": float(sum(camera_areas, Decimal("0"))) if camera_areas else None,
        "priorities": priorities,
        "reportContext": {
            "id": report.pk,
            "city": report.city,
            "latitude": report.lat,
            "longitude": report.lng,
            "reportedSeverity": report.severity,
            "status": report.status,
            "notes": report.notes,
        } if report else None,
    }
