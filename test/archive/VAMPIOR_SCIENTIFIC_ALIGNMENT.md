# VAMPIOR scientific alignment and release verification

Baseline 65debc61d048a3890b0f1f81130ca245cc503018 on feature/vampior-final-integration. The structural migration is de037cb. The local 15-page study reference is BC.FINAL.pdf, SHA-256 2b3287889e6a9e2ecc5d73a4830d772d980e3c73f84db4e9c33549b59f9b2993. The requested filename variant BC.FINAL(1).pdf was unavailable. The available version contains sections III.2.1 and III.2.4 and their protocol counts.

## Traceability

| Report requirement | Executable paths | Verification and limits |
| --- | --- | --- |
| II.3.1 adaptive source | AdaptiveDepthManager, DepthSourcePolicy, NativeDepthCapture | Existing source policy, Stereo pairing, calibration and dense disparity tests. Retained calibrated physical Stereo gating and source epochs. |
| II.2.5 and II.3.2 MiDaS calibration | Config, PchipInterpolator, MiDaSSpatialAnalysis | Tests cover 11 knots, both domain boundaries and invalid measurements. The pinned iOS exporter compares against upstream Torch and Android FP32. |
| II.3.3 distance, five directions and TTC | DistanceRisk, fiveSectorP10, MetricSpatialObservation, KinematicsEngine, MetricObstacleTracker, DirectionalAdvisory | Exact distance classes are 30, 70 and 150 cm on iOS. Existing conservative navigation geometry and TTC escalation still apply. A repeated-median range-rate fit rejects isolated outliers and requires valid association and recent supported range. The spatial engine retains 24 internal bins for local obstruction and uncertainty, with five P10 bands for clearance confirmation and replay. Android and Python use the aligned threshold constants. |
| II.3.4 auditory occupancy | WarningCueScheduler, RollingAudioBudget, SpatialAudioEngine | Rendered envelope time, suppression, preemption and critical budget override counters. The provisional ordinary limit is 20% over 10 s. The callback uses one finite cue and caps gain and critical cadence. Recorded acoustic validation is pending. |
| II.3.5 quality | ObservationQuality, AdaptiveDepthManager | Mean luminance, Laplacian variance, freshness, support, settling, yaw and Stereo pair skew. LiDAR guidance uses independent depth evidence. Defaults of 24 luminance, 30 variance and 0.85 degradation are provisional. |
| III.2.4 termination | WarningTermination and iOS research CSV | A ∧ ¬H ∧ ¬N ∧ S. Confirmation requires three distinct observations and at least 100 ms. Degraded input transitions to caution while retaining the pending decision. Pause, interruptions and source transitions invalidate the current warning. |
| III.2.1 and III.2.4 experiments | experiment/experiment_01, experiment/experiment_04, experiment/common/Replay.swift | CSV, chart and provenance outputs. B0* fits on separate development recordings. The alternate configurations are executable reconstructions from the available protocol. Full device replay and physical audio parity remain to be measured. |

## Model and evidence

iOS ships FLOAT32 Core ML through the pinned export. Android defaults to its FP32 asset and desktop loads the same ONNX asset. The retained Android INT8 variant contains dynamic quantization and integer convolutions. Its artifact format differs from the study's calibrated INT8 deployment. On Windows ONNX Runtime 1.30.0 CPU with four inference threads, both packaged graphs returned finite 256 × 192 output on the recorded NYU fixture. Across 20 timed runs after one warm-up, P50/P95 were 105/171 ms for FP32 and 380/506 ms for dynamic INT8. Raw disparity differences were 22.18 MAE and 27.18 RMSE against FP32. These figures quantify output divergence and host latency. The original calibration corpus and comparable device data are needed for FP16 or INT8 selection and for publication-quality accuracy and latency claims.

The verified study recordings and independent annotation sets were unavailable. The original cross-platform benchmark files and figures remain in the repository. Study results are pending acquisition. Engineering fixtures have separate synthetic provenance.

## Repository changes

Moved the portable tests, benchmarking modules and tools from testing/ to test/. Moved historical reports from report/archive/ to test/archive/. Updated the workflow, executable imports and active documentation links. The move commit shows the complete rename list. Preserved original measurement files and historical research documents. No tracked file was discarded for lack of proven redundancy.

## Release verification

Baseline and final Python/calibration suites passed 66 tests. The native replay smoke test requires a working Swift compiler and was skipped by the Windows pytest run. Android passed 27 unit tests and assembled its debug APK. GitHub Actions runs the native behavior tests, warning policy regressions, synthetic research commands, Core ML export parity, clean iPhoneOS build, and unsigned IPA packaging. Actual device depth accuracy, coverage, tracking robustness, P50/P95 latency, thermal and memory behavior, rendered-to-acoustic timing and participant evidence remain physical validation requirements.
