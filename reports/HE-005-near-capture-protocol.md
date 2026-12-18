# HE-005 physical near-range capture protocol (NOT_RUN)

This document specifies future CTO collection. No real near-range measurements were collected by Codex. Do not involve blind or visually impaired participants. Use a fixed camera and static objects on a clear bench with a sighted operator.

1. Check the ruler/laser against a known reference; record make, serial, calibration/check date and uncertainty. A laser minimum range may exceed 15 cm: use a checked ruler or alternative suitable instrument there.
2. Fix phone/camera on a tripod. Disable digital zoom and changing lenses; lock focus/exposure where supported, record lens, focus, resolution, stabilization/crop and orientation. Save original RGB, not a screenshot or AI-enhanced image. Record intrinsics, distortion and calibration method if available; mark unavailable values explicitly.
3. Define camera reference: the optical/perspective center of the active lens, approximated by a measured mechanical reference plus a documented offset and uncertainty. Do not silently measure from the front of the housing. Record camera-to-reference offset. Lens entrance pupil/optical center uncertainty limits the close-range claim.
4. Align a flat target perpendicular to the optical axis. Record reference distances **15, 25, 40, 60, 80, 100, 150, 250 cm**, measured along that axis. For oblique targets record ray/slant measurement and angle separately; do not label it axial Z without a justified conversion. Use several object/texture/lighting/scene geometries. Include narrow poles, low objects, chair/box/table and overhead targets with the camera safely supported.
5. Mark the measured reference point in the RGB and a small target ROI containing only that surface. Record ROI bounds in the original image coordinates. Treat a reference distance as an ROI-level target measurement: compare ROI median prediction to that scalar. **Never broadcast that scalar to a whole-image depth map.** Multiple surfaces or nonplanar objects require separate measurements/ROIs. Record uncertainty, alignment tolerance, occlusion and failed shots; never silently drop difficult samples.
6. Capture at least three repeated frames per setup after settling. Repeated images of the same object/scene remain one geometry/scene group. Repeat in independent rooms/backgrounds and with independent object arrangements; different exposure or viewpoint alone is not an independent scene. Assign group-based development/validation/held-out sets before model comparison, and detect duplicate content hashes. Keep the final physical set unseen during model selection.
7. Preserve timestamp, device/software, scene ID, geometry ID, object ID, repetition ID, illumination/lux if measured (otherwise description), reference measurement and unit, uncertainty, ROI and measured point, camera pose/intrinsics provenance. Store image SHA-256. Annotate observations; do not fabricate missing lux or intrinsics.

Create records using `models/near-capture.schema.json`, with top-level `data_kind: REAL_PHYSICAL_ROI`. Use one record per measured ROI and repetition. Validate using:

```powershell
python validate_near_capture.py --index C:/datasets/near-range/captures.json --root C:/datasets/near-range
```

The validator checks metadata, file hash, ROI bounds, finite positive reference distance, uncertainty and explicit optical-axis convention. It does not certify the measurement or create per-pixel GT. Collecting and assessing these records remains NOT_RUN. Production remains fail-safe and all research model trust remains UNVERIFIED.
