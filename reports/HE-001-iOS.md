# HE-001-iOS parity

Review branch `fix/he-001-ios-parity` starts from accepted HE-001 commit `222cfe990d47e7eafdcac28e47ce87749312ff85`. The implementation is in `139e074`, with range-display and benchmark-clock corrections in `15ed24a`. It awaits PM acceptance and CTO approval.

## Behavior

The iOS coordinator classifies every real candidate before scoring. CRITICAL candidates bypass ordinary hold/switch counters and outrank warnings even when a warning has a higher score. Arbitration uses TTC and velocity keyed by the selected track ID. Equal scores choose the lower ID. Selected pan, proximity, range, TTC, velocity and threat move together in one decision. Uncertainty changes the cue and does not reduce the critical priority or warning volume.

The kinematics engine matches detections to retained tracks using centroid/IoU costs, retains IDs through detection-order changes and estimates velocity separately for each track. Static close hazards keep TTC infinity. Duplicate frame IDs and non-advancing timestamps return the prior result. AE settling freezes velocity updates while new close candidates remain eligible for critical preemption.

The coordinator keeps the exact last confirmed audible snapshot during the HE-001 0.60 s window. Retained output is marked STALE and carries its age. A fresh critical hazard replaces a stale hazard immediately. Empty detection after expiry is UNKNOWN/UNVERIFIED. Fault inputs carry a separate sensor-fault flag and centered fault PCM when no critical hazard owns the stream. CURRENT, STALE, UNVERIFIED and FAULT remain distinguishable without inventing distance or TTC.

The baseline Swift probe reproduced a static 35 cm TTC of 0.5 s and immediate loss of the audible coasting cue. The old coordinator copied primary TTC to every candidate. A simple 41/40 cm pair selected the 40 cm candidate at baseline, so that probe alone does not reproduce Python's per-obstacle TTC scoring failure. The shared fixtures exercise that requirement against the new per-track interface.

## Thread and PCM ownership

Pipeline calculations run on a serial queue with one frame in flight. IMU and UI inputs are sampled on the main thread. Completed decisions are delivered to UI/audio only when the pause generation still matches. Track processing supplies the detection list used by the coordinator and selected telemetry.

A small C11 atomic mailbox publishes all render parameters in one protected snapshot. Producer updates and earcon requests serialize. The audio reader makes one try and keeps its previous coherent snapshot on contention. The render callback performs no lock wait. The node closure retains the mailbox owner, avoiding a freed raw pointer during graph teardown. A 20,000-publication stress test checks snapshot coherence, and the macOS workflow runs the same tests with Thread Sanitizer.

AVAudioSourceNode renders the same production PCM renderer exercised by Swift tests. Winner changes and escalation to CRITICAL restart the cue in the next render block, including during an older warning's silence. Output is one stereo hazard stream. Processing is divided into blocks of at most 10 ms at the active hardware sample rate. The preferred I/O buffer duration is 10 ms, subject to the audio route's negotiated behavior. Device output latency and acoustic onset still require hardware measurement.

## Verification

The Swift package compiles the production Config, obstacle interfaces, kinematics, coordinator, C mailbox and PCM renderer. It excludes Apple camera/model/UI wrappers from host unit tests. The separate Xcode build compiles the full iOS application.

```powershell
swift test --package-path ios
swift test --package-path ios -c release
python test_pipeline.py --he001
```

On macOS the workflow also runs the following commands.

```sh
swift test --package-path ios --sanitize=thread
(cd ios && xcodegen generate)
xcodebuild -project ios/HorusEyes.xcodeproj -scheme HorusEyes -configuration Release \
  -sdk iphoneos -destination 'generic/platform=iOS' -derivedDataPath ios/build \
  CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO build
```

The six Swift unit tests cover the 6 HE-001 fixture sequences and 27 frames from the unchanged shared JSON, 512 seeded randomized ordering/tie/boundary cases, independent track TTC with stable IDs, duplicate timestamps/frame IDs, zero-proximity critical PCM, onset during silence, coasting at 0.2 s and 0.5 s, expiry, fresh-hazard replacement, fault PCM and concurrent mailbox publication. The shared `he001_cases` section supplies the auditory acceptance cases. The older optical golden scenarios require camera/model validation and are outside the portable core test harness.

The PCM benchmark times synchronous decision publication through the first nonzero production PCM block for 60 trials, at 44.1 kHz stereo and 441 frames. It includes the production mailbox and renderer. It excludes OS callback scheduling, queued hardware buffers and acoustic presentation. Its P50/P95/P99 values and host conditions are preserved in the verification log. An early Windows debug run used a low-resolution uptime clock and produced quantized zero measurements. The corrected harness uses DispatchTime nanoseconds.

## Executed results

CI run [50130241655](https://github.com/thehoganboy/visef27/actions/runs/50130241655) tested code revision `15ed24a19ab56d81dd1d3045ce4b975a13a5cf7c`. All six release tests and all six Thread Sanitizer tests passed. The complete unsigned iOS application build reported **BUILD SUCCEEDED**. The runner reported Apple M1 (Virtual), macOS 26.7.3 build 25G342, Apple Swift 6.3.3 and Xcode 26.6 build 17F113. These conditions are copied from the job output. [Full macOS job log](HE-001-iOS-ci-log.txt)

| Host run, 60 synchronous publication-to-PCM trials | P50 | P95 | P99 |
| --- | ---: | ---: | ---: |
| macOS release | 0.011 ms | 0.017 ms | 0.048 ms |
| macOS Thread Sanitizer | 0.878 ms | 2.264 ms | 9.032 ms |
| Windows release | 0.088 ms | 0.258 ms | 1.001 ms |

The local Windows x86_64 host used Swift 6.4.3 on an Intel Core i7-10610U. Both debug and release Swift runs passed six tests. Python HE-001 regression also passed the same 27 fixture frames, 512 randomized trials and production PCM integration checks. [Local verification output](HE-001-iOS-verification.txt)

The reported latency is the cost of publishing and synchronously rendering one block while an older warning is in silence. Callback wake-up time, frame-to-decision latency and acoustic output remain unmeasured. The existing iOS renderer was embedded inside AVAudioSourceNode and the Windows baseline probe measured its coordinator/kinematics only. A comparable baseline iOS PCM latency was not obtained.

## File changes

- AuditoryBudgetManager.swift, KinematicsEngine.swift, SpatialAudioEngine.swift and ContentView.swift implement the port.
- Config.swift adds the accepted coasting duration and PCM block duration.
- DepthEngine.swift moves value interfaces into ObstacleTypes.swift so the exact production interfaces can compile in the portable test target. Its disparity, distance and calibration implementation is unchanged.
- AudioMailbox.c/.h, AudioBridge.h and HazardPCMRenderer.swift provide coherent publication and the shared tested render path.
- Package.swift, Swift tests, project.yml and the parity workflow provide host tests, race checking and unsigned iOS compilation. The gitignore excludes Swift build output.

IMUManager.swift, its CoreMotion collection, and PCHIP calibration are unchanged. Walk-speed and yaw-rate inputs still reach the kinematics interface. The existing camera-only evasion policy keeps warning volume full.

## Remaining device checks and rollback

No physical iPhone was available. AVAudioSession route negotiation, wired/Bluetooth latency, acoustic pan/localization, CoreML runtime performance, camera tracking during real turns and IMU/camera timing remain unverified on device. Host tests supply deterministic detections. The unsigned CI app build does not exercise camera inference or load a neural model on a handset.

The HE-001 port does not add HE-002 health/watchdog behavior. Track identity remains a lightweight centroid/IoU estimate and can be ambiguous during crossing or prolonged occlusion.

```sh
git diff --stat 222cfe9..fix/he-001-ios-parity
git diff --name-status 222cfe9..fix/he-001-ios-parity
git switch --detach 222cfe9
```

The last command selects the accepted HE-001 checkout and preserves the review branch. To record an undo on the review branch, use `git revert --no-edit 222cfe9..HEAD`. Commits use the per-command Codex author identity because the workspace lacks a configured Git author.
