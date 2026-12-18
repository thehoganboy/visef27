# HE-005 mobile deployment feasibility

No new model is deployed. This is a decision record, not an ONNX/Core ML conversion success report.

| Candidate / check | Actual result |
| --- | --- |
| B0 Android FP32 | Existing asset retained; research ORT CPU inference executed. APK/JVM regression build passes. No new device latency measured. |
| C1 official PyTorch metric checkpoint | PASS: checksum, strict load, fixed-photo inference and known RGB-D screening completed. |
| C1 FP32 ONNX export | NOT_RUN / DEFERRED by near-range selection gate. Known NYU near-as-far is worse than B0 and desktop cost is substantially higher. |
| C1 operator compatibility with Android ORT 1.17.0 | NOT_RUN; host ORT 1.30.0 evidence for B0 does not prove C1 compatibility. No unsupported operator is invented. |
| C1 PyTorch-versus-ONNX fixture parity | NOT_RUN because no C1 ONNX export was performed. |
| C1 Core ML conversion | NOT_RUN / DEFERRED by selection gate; coremltools is not installed here and this Windows environment cannot validate the native Core ML runtime. |
| C1 Android/iPhone latency, memory, thermals | NOT_RUN; no mobile inference was executed. Desktop FPS is not extrapolated. |
| C2 export/conversion | BLOCKED: no trustworthy official pretrained weights acquired. |

The HE-005 Stage E condition is to proceed only for a promising candidate after earlier stages. C1 is a useful metric research model, but lower global MAE alone does not pass a near-range promotion gate: in known NYU its near-as-far rate rises from 0% to about 9.40%; on TUM its near MAE increases, and overall farther-zone rate rises substantially. Physical 15–40 cm validation is still absent. Accordingly no compute is spent making an unapproved mobile asset. This is a selection deferral, **not evidence that export is impossible**.

If PM requests a separate controlled conversion investigation after reviewing the accuracy limits:

1. Use the pinned metric source/checkpoint, CPU FP32 and the identical official preprocessing. Start with fixed `[1,3,518,686]` for the 4:3 fixtures. The existing app's MiDaS input geometry is different; assets are not interchangeable.
2. Export the model forward pass in meters (without GT-based alignment) with an explicit supported ONNX opset, run `onnx.checker`, record every operator, IR/opset version, external-data file, checksum and exporter version. Validate with the **actual ORT 1.17.0** intended for Android, not only this host's newer ORT. Record exact conversion/runtime errors if any.
3. Run the same hashed photographs through pinned PyTorch and ORT. Compare native/reprojected output geometry, finite masks, maximum and percentile absolute differences, RMSE and metric scale. Do not apply MiDaS PCHIP. Re-run the near-range benchmark for any numerical or input-resolution change.
4. On macOS, attempt Core ML conversion with explicit input normalization/geometry, output meters and FP32 compute precision. Verify native Core ML against the same PyTorch arrays before any phone integration. ImageType normalization and BGR/RGB handling must match the original source exactly.
5. Profile actual Android/iPhone devices or clearly identified emulators, with warmup/repeats, full preprocessing/inference/postprocessing and memory/thermal conditions. Preserve UNVERIFIED trust and experimental UI isolation. Do not quantize, reduce input resolution or activate production guidance as an incidental export workaround.

The remaining device and conversion work is explicitly unexecuted. Existing production fail-safe behavior and calibration approval remain unchanged.
