# RoadVision / RoadSense

RoadVision is a Django application for authenticated pothole-video analysis, engineering review, model training, and dataset feedback. Production targets Django 5.2 LTS and MariaDB 10.11 or another currently supported database.

## Local setup

1. Start MariaDB 10.5 or newer. The old XAMPP MariaDB 10.4 line is development-only legacy data and is not supported by Django 5.2.
2. Install dependencies: `python -m pip install -r requirements.txt`
3. Apply schema changes: `python manage.py migrate`
4. Start the API: `python manage.py runserver`, then the React UI: `npm run dev`
5. Start a durable analysis worker in another terminal:

   `python manage.py run_video_visualizer_analysis --watch`

6. Start the automatic image-training worker in another terminal:

   `python manage.py run_yolo_training --watch`

## Frontend development

RoadVision uses a React single-page application built with Vite. React owns all
public and authenticated routes under `/` and `/app/*`. Django exposes JSON
under `/api/*` and continues to own sessions, permissions, validation, media,
analysis jobs, and training jobs.

The `frontend/` source is a Git submodule. Initialize it after cloning with
`git submodule update --init --recursive` (or clone with `--recurse-submodules`).

- Install frontend dependencies: `npm --prefix frontend ci`
- Build the React frontend: `npm --prefix frontend run build`
- The production bundle and HTML shell are written to `frontend/dist/`.
  A separate Caddy process serves those files and all React routes. Django
  serves the API and protected downloads; it does not render the frontend.

The `frontend/` repository contains its own package manifest, lockfile, Vite
config, and Nixpacks deployment config. Deploy it at `https://roadsense.site`;
deploy the Django repository separately at `https://api.roadsense.site`.
The frontend Caddy server forwards API and protected media requests to
`API_UPSTREAM=https://api.roadsense.site`, so React's relative API URLs and
session/CSRF cookies work through the frontend origin. The backend deployment
does not install Node, build React, or serve application pages.

For local full-stack development without MariaDB, use the isolated SQLite
profile in two terminals:

```powershell
python manage.py migrate --settings=config.settings_development
python manage.py bootstrap_bundled_model --settings=config.settings_development
python manage.py runserver 0.0.0.0:8000 --settings=config.settings_development
```

```powershell
npm run dev -- --host 0.0.0.0
```

Vite proxies `/api`, `/media`, and authenticated download routes to Django on
port 8000. Production remains configured for MariaDB and does not use this
development database.

The bundled YOLO11m model requires `ALLOW_DETECTION_MODE=true` in `.env`.
Bootstrap verifies the weights and registers the fallback when no ready model is
selected. It preserves an existing ready model, including a trained replacement.
The bundled weights provide boxes, not native segmentation; their declared
external validation score is not a local accuracy measurement.

The ignored `.env` contains the local database-scoped `roadsense_app` credentials. Use `.env.example` as the production template. Never deploy with the local file or default administrator password.

Administrators manage the active model, thresholds, tracker, device, overlays, and retry policy in **Settings**. **Video Analyzer** contains only survey upload/source fields and per-survey road, GPS, and calibration metadata.

## Road-defect survey workflow

Create or select a road report, attach survey footage in Video Analyzer, and review
each detected defect in Defect Inventory. An engineer can confirm or reject a
candidate, update its severity and location, and record field-measured length,
width, area, and depth. Field area is entered explicitly; it is not calculated
from a rectangular approximation. Apply migrations before using these fields.

The analyzer's engineering screening report and CSV separate report context,
unresolved candidates, reviewed findings, field-measured area, and
camera-calibrated estimates. When both a field area and a camera estimate exist
for a defect, the total uses the field area once. Missing measurements remain
unavailable; findings and quantities require engineering and field verification.

## Fleet camera intake

Administrators register vehicle cameras in **Fleet Cams** with a stable device ID, road section, and optional RTSP/HTTP/HTTPS stream URL. An online camera can send footage to **Video Analyzer** in either of two ways:

- **Start continuous detection** validates the configured feed, switches the analyzer to real-time mode, and keeps detecting until an operator stops it. The worker publishes the latest annotated frame, persists completed tracks and snapshots, and reconnects interrupted feeds automatically without creating an unbounded video archive.
- **Live camera capture** opens the phone, tablet, or laptop camera, records a clip of up to 45 seconds, and uploads it as a fleet dashcam analysis.

Browser capture requires camera permission and HTTPS (localhost is also accepted by modern browsers). Trusted private-network camera feeds require `ALLOW_PRIVATE_STREAMS=true`; leave it disabled when private RTSP/HTTP sources are not needed. Camera credentials must not be embedded in saved stream URLs.

In Video Analyzer, **Live camera detection** also works with browser-recognized
USB dashcams and laptop or phone cameras. It sends individual frames to the
configured detector and shows the analyzed frame with detections alongside the
live preview. This browser preview does not save a survey or create a report;
use a report-linked network stream or recorded clip to retain survey findings.

Fleet registration and the Analyzer source selector support Stream URL, dashcam,
laptop camera, and mobile camera sources. Browser capture previews the selected
camera, records up to 45 seconds without audio, and submits the clip for analysis.
Dashcams can use a network stream, an uploaded clip, or a USB camera recognized by
the browser. Stream URLs retain continuous detection. Camera tracks stop when
recording finishes, the source changes, or the capture dialog closes. Apply
database migrations before deploying the updated API so registered camera source
choices can be saved.

Continuous analysis is intended for RTSP/HTTP/HTTPS dashcam or IP-camera feeds. Browser-only phone cameras still use captured clips; expose the phone as a trusted stream source when it must operate as an always-on dashcam.

## Readiness gates

Run `python manage.py roadvision_readiness --strict` before processing production footage.

Analysis remains blocked until there is an active, validated pothole model with:

- a readable `.pt` artifact;
- an artifact that still matches its SHA-256 provenance hash;
- an enabled Ultralytics detection or segmentation task, with segmentation preferred when mask measurements are required;
- mAP50 at or above `MODEL_MIN_MAP50`;
- for segmentation models, an approved local held-out test evaluation with at least `MODEL_MIN_LOCAL_TEST_IMAGES` images;
- for segmentation models, local mask mAP50 at or above `MODEL_MIN_MAP50`.

Training remains blocked until every split contains approved annotated images. Defaults are 50 train, 10 validation, and 10 test images. These are minimum plumbing gates, not a claim that the resulting dataset is representative enough for deployment.

Register an externally evaluated model with:

`python manage.py register_pothole_model C:\path\best.pt --name pothole-v1 --map50 0.72 --map5095 0.48 --validated-by "DPWH external survey set 2026-07"`

Then evaluate it on RoadVision's approved, source-group-separated test split and activate only if it passes:

`python manage.py evaluate_pothole_model --session-id ID --image-size 512 --device auto --activate`

Users only upload road images in the Training module. The active validated
pothole model proposes masks for each upload. A person must review and approve
those masks; predictions are never treated as ground truth automatically. Supply
a stable source group (survey, route, or source-video ID) when uploading. Every
image in a source group stays in one of the 70/20/10 train/validation/test splits,
preventing adjacent frames from leaking into held-out results. A new session is
queued as soon as the reviewed dataset readiness gate passes. Run the durable automatic trainer with:

`python manage.py run_yolo_training --watch`

The Nixpacks startup script runs and supervises this training worker alongside
the API and video worker. Local development still needs the training command in
a separate terminal, using `--settings=config.settings_development` with SQLite.
Training History shows progress and errors and lets you retry failed sessions
with their original frozen dataset. Interrupted jobs become retryable after the
worker lease expires (`TRAINING_LEASE_SECONDS`, default one hour). Only models
that pass the held-out quality gate replace the active model. Keep the local
training export directory on persistent storage, including when uploads use S3.

When a trained model passes the held-out test gate, it automatically becomes
the active video-analysis and image-labeling model.

Automatic training supports YOLO11 and YOLO26 instance-segmentation models.
Administrators choose the default training architecture in **Settings**. Image and video results
render each pothole with a translucent magenta instance mask, a red bounding
box, and a `pothole confidence` label. Box-derived masks are never accepted as
model segmentation, held-out mask evidence, calibrated measurement, or reviewed
ground truth.

Set `ALLOW_DETECTION_MODE=true` to support validated object-detection models as
a standard boxes-and-tracking workflow. Set `DETECTION_MASK_REFINEMENT=true` to
add bounded GrabCut foreground estimates inside detected boxes. These orange
masks are visual aids, remain labeled `estimated`, do not contribute to mask
evaluation or calibrated measurements, and still require manual review before
dataset use. `DETECTION_MASK_MAX_SIZE=192` bounds refinement work per box and
can be tuned from 64 to 512 to trade throughput for contour detail. Segmentation models provide the authoritative magenta masks and
automatically unlock mask-derived features.

The Nixpacks deployment enables estimated detection masks by default. Set
`DETECTION_MASK_REFINEMENT=false` explicitly for boxes only. The Analyzer track
previews display saved polygons on their original full-frame snapshots, and
live-frame responses identify each polygon as `model`, `estimated`, or `none`.

Each queued training session freezes image IDs, source groups, image hashes,
label text, and label hashes, so later review changes cannot silently alter the experiment. Training is
deterministic by seed, supports pothole-oriented conservative/balanced/aggressive
augmentation profiles, uses cosine learning-rate decay and late mosaic shutdown,
and evaluates `best.pt` against the untouched test split. The validation gate
uses segmentation-mask metrics, and Training History reports local precision,
recall, mask mAP50, and mask mAP50-95.

For reproducible speed checks on representative footage, run:

`python manage.py benchmark_pothole_model C:\path\survey.mp4 --session-id ID --frames 20 --sizes 512,640,768 --device auto`

The operational default is 512-pixel input. `device=auto` selects CUDA when
available; real-time CPU analysis processes at least every third source frame.
Accurate mode honors the configured frame skip, including processing every frame
when it is set to 1, at the cost of longer processing time. Each completed analysis records inference FPS, source-frame throughput,
real-time factor, and the effective frame skip so speed figures are not confused.

## Job lifecycle

Video Analyzer is report-specific. Create or select a road report before adding
footage, a Stream URL, or a camera capture. Each report has its own analysis queue,
track results, and exports; the map and dashboard open that report's analyzer.
Direct links to an analysis restore its report context. Existing unlinked runs
remain available under Unassigned runs and are not automatically attached to a
report. The report-link migration preserves all existing analysis data.

The Reports sidebar module lists and searches road reports in pages of 50.
Approved engineers and administrators can edit report location, device, severity,
status, detection time, evidence image URL, and notes. Edits are validated and
audited, and preserve the report's linked analyses.

Analysis jobs use database leases and follow `queued -> running -> complete`, with retry, failed, and cancelled states. Expired worker leases are reclaimed. Each failure is appended to bounded error history, and the UI supports retry and cancellation.

Video uploads and processed outputs are streamed rather than copied into web-worker memory. Detailed frame detections are gzip artifacts instead of large MySQL JSON values. Set the optional S3-compatible variables from `.env.example` to move media out of the local filesystem.

## Output semantics

The Analyzer produces an annotated video, class-aware unique tracks, confidence statistics, timestamps, snapshots, GPS association, review state, and a CSV report. One-frame candidates are discarded by default, nearby fragmented tracks are merged by class/time/IoU, and the raw/discarded/merged counts remain auditable. Record an independently reviewed distinct-pothole count on an analysis and resolve every track to add a count-recall proxy, count error, and duplicate-rate evidence to model evaluation. This count proxy is not identity-matched event recall. Severity is a visual screening classification based on true mask area for segmentation models and bounding-box coverage for detection models. Physical length, width, area, and depth remain unavailable unless the track is explicitly camera-calibrated or field-measured.

The migration `0015_unify_legacy_analyses` exposes old `VideoAnalysis`/`DetectionEvent` records through the canonical Analyzer while retaining the legacy tables for traceability.

## Operations

- Liveness check: `GET /livez/`
- Database readiness check: `GET /healthz/`
- Readiness: `python manage.py roadvision_readiness`
- Inference deployment readiness: `python manage.py roadvision_readiness --scope analysis --strict`
- Training readiness: `python manage.py roadvision_readiness --scope training --strict`
- Worker: `python manage.py run_video_visualizer_analysis --watch`
- One job: `python manage.py run_video_visualizer_analysis --analysis-id ID`
- Local model evaluation: `python manage.py evaluate_pothole_model --session-id ID`
- Media diagnostics: `python manage.py check_media_storage --probe`
- Model/video benchmark: `python manage.py benchmark_pothole_model C:\path\survey.mp4 --session-id ID`
- Tests: `python manage.py test`
- Read-only concurrency smoke check: `python manage.py roadvision_load_check --requests 50 --concurrency 5`

For production, enable HTTPS, configure a strong `DJANGO_SECRET_KEY`, use
restricted MySQL credentials, rotate the default account, configure centralized
logs, and use durable object storage with retention policies.

The supported Coolify deployment uses Nixpacks. Follow
[COOLIFY.md](COOLIFY.md); `nixpacks.toml` and
`deploy/start-nixpacks.sh` define the build and combined web/analysis process.
