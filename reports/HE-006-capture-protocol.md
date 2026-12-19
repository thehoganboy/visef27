# HE-006 physical capture preparation — NOT_RUN

Use the HE-005 checked ruler/laser protocol, static objects, a fixed camera and a sighted operator. No blind participants, walking trials or live navigation validation are authorized by this protocol. No native traces, native sampling-frequency measurements or physical accuracy results have been collected by Codex.

## Explicit debug capture

Android debug APK:

```powershell
adb shell am start -S -n com.horuseyes.app/.MainActivity --ez imu_geometry_research true --ez capture_inertial true
adb shell run-as com.horuseyes.app ls no_backup/inertial-research
# Copy capture.json and rgb.png from the reported session UUID directory using run-as/exec-out.
```

Both flags are explicit opt-in; no capture occurs by default. The first eligible camera callback saves one RGB and one atomic JSON in a unique app-private session directory, with a bounded IMU history. This is a snapshot, not an uninterrupted long-session recorder. Inspect timestamps and sample count before assuming enough data was captured. Repeat an explicitly requested capture if the initial history is insufficient. `onStop`, pause and destroy stop/reset acquisition; queued historical capture files cannot overwrite another session.

iOS: use an Xcode **Debug** build with launch arguments `--imu-geometry-research --capture-inertial-once`. Retrieve `Documents/inertial-research/<session UUID>/capture.json` and `rgb.png` from the app container. Release builds keep research acquisition disabled. Core Motion uses its own serial queue; image encoding/file writes use a separate queue. No native capture is claimed merely because an unsigned Release build succeeds.

## Measurement and coordinate preparation

1. Fix camera height relative to a checked **flat, horizontal** ground plane; record meters and a justified height-error bound. Preserve the measured optical reference/offset and uncertainty from HE-005. Heights/distances are not inferred from user acceleration.
2. Calibrate intrinsics for the actual saved image, including distortion/rectification and pixel-origin convention. Android raw Camera2 sensor intrinsics are only provenance; ImageProxy crop, resize and rotation mapping must be verified separately. iOS preserves the delivered-buffer intrinsic attachment as base64 when available, not a guessed FOV. A missing attachment is null.
3. Establish and version camera-to-device **proper rotation** independently of display orientation. Device axes are not camera optical axes. Record raw image orientation, crop/resize transforms, lens/camera identity and screen orientation. Core uses camera X right/Y down/Z forward and a RH gravity-defined world Z up; Android ENU and iOS arbitrary-horizontal reference axes are not interchangeable global headings. Keep a common world-reference/session epoch for consecutive poses.
4. Label a ground-contact/ground-reference pixel using a visible measured plane or independently established contact. Do not use bounding-box bottom center. Never label hanging objects, hidden feet, stairs or sloped/uneven surfaces as verified flat-ground contacts. Repeated frames of the same geometry are not independent scenes.
5. Capture original exposure/source timestamp, arrival timestamp and IMU source timestamps. Android REALTIME camera timestamps may be compared with SensorEvent elapsed-realtime timestamps; UNKNOWN must stay UNSYNCED. Do not fit clock offsets by equating callback arrival with exposure. iOS records PTS and explicit synchronizationClock-to-host-clock conversion; preserve conversion provenance and validate it on the actual device.
6. Measure timing/orientation/intrinsic/pixel uncertainty before providing bounds. Requested 50 Hz is not measured 50 Hz. Compute observed intervals from captured source timestamps, inspect gaps/reordering and device sleep/resume. Unknown native timing uncertainty is null, so alignment remains UNSYNCED until a justified sidecar bound is supplied. Numeric sensor accuracy codes are not quaternion variance or a confidence score.

## Offline replay

Raw native capture is intentionally incomplete for metric geometry: height, extrinsic, image mapping and ground-contact measurements are null/unverified. Add an **external sidecar**, retaining raw capture and its SHA-256. Do not edit raw measurements to make them agree with a model. The normalized capture format is `models/inertial-geometry.schema.json`.

```powershell
python replay_imu_geometry.py --capture capture.json --output availability-only.json
python replay_imu_geometry.py --capture capture.json --calibration measured-sidecar.json --output research-geometry.json
```

The first command reports availability without fabricating calibration. The sidecar must contain a measured `height_m`, rectified `[fx,fy,cx,cy]` as `k`, a Hamilton `[w,x,y,z]` `camera_to_device_wxyz`, verified `image_to_calibrated` 3x3 mapping, named provenance, explicit `intrinsics_verified`, `transform_verified`, `pixel_transform_verified`, `rectified`, `imu_validated`, measured `camera_timing_bound_s`, optional `measured_timestamp_bound_s`, and ground-contact labels. Set none of these flags true until the relevant measurement has actually been validated. UNKNOWN Android camera timebase cannot be overridden by a sidecar guess.

The `bounds` array is **bounded input error**, not a standard deviation/confidence:

`[dh_m, dfx_px, dfy_px, dcx_px, dcy_px, du_px, dv_px, orientation_rad, timing_s, angular_rate_bound_rad_s]`.

All bounds are nonnegative, finite and expressed in the calibrated image/physical coordinate system. R1 additionally requires explicit sidecar `angular_rate_bound_rad_s` and `angular_rate_bound_basis`. The speed limit must hold throughout the sample gap and clock margins, not simply reuse one gyro value. A bound from the Blender generator does not apply to native devices. `bounds[7]` contains endpoint orientation/extrinsic error only; `bounds[8]` is clock error only. Replay supplies the separate path-deviation bound, and HELD age contributes to its motion budget exactly once rather than to timestamp uncertainty. The explicit rate replaces the legacy rate slot during replay. See [R1 proof and assumptions](HE-006-R1.md).

Sampling interval and freshness multiplier may be configured using `sample_interval_s` and `freshness_intervals`; default 20 ms ×3 is an initial research setting, not a safety certification. No orientation extrapolation occurs. Newly acquired native packets must contain `capture_consistency=ATOMIC_IMU_EPOCH` and matching `generation`, `imu_generation`, `sample_generation` and per-sample `generation`. Legacy captures cannot establish atomicity retroactively and are rejected for bounded metric replay; reacquire them. Pause/reset after a capture does not change its historical snapshot or make it current evidence.

Labels use `ground_contacts: [{pixel:[u,v], verified_ground_contact:true, reference_optical_m:...}]`. A scalar measured ROI/reference is not dense whole-image GT. Keep optical Z, Euclidean ray distance and horizontal ground distance separate. Record distances 15/25/40/60/80/100/150/250 cm where the surface is visible; do not silently exclude a distance because it is difficult. Use geometry-disjoint development/validation/final physical groups and preserve unavailable cases in coverage.

At a fixed camera height, some requested near distances may be impossible as optical Z of a visible floor point. Record which distances are horizontal, ray or optical measurements; do not relabel a floor ruler distance as optical Z to fill a missing bin. Independent laser ray distance may be stored as `reference_ray_m`, and a checked horizontal ground measurement as `reference_horizontal_m`. Compare the same output basis. Do not derive reference optical Z using the tested estimator's own IMU/intrinsics/height equation and call the agreement independent physical accuracy.

Research output always remains UNVERIFIED, and never routes to production budget/audio. This protocol cannot approve a calibrated model, a ground detector, VIO/SLAM or a safety operating range.
