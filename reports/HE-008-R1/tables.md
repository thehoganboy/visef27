# Generated HE-008 evidence tables

All values below use synthetic input and actual production PCM on a host. Occupancy means normalized either-channel amplitude >1e-4. Case means are descriptive, not independent statistical trials.

| Platform | Split | Variant | Mean warning % | Mean total % | Mean alerts/min | Target switches | Missed critical | Max warning silence s |
|---|---|---|---:|---:|---:|---:|---:|---:|
| Python/Windows | development | A0 | 8.2459 | 10.9730 | 127.50 | 16 | 0 | 0.628005 |
| Python/Windows | development | A1 | 8.2459 | 10.9730 | 127.50 | 16 | 0 | 0.628005 |
| Python/Windows | development | A2 | 7.8302 | 10.5573 | 122.50 | 16 | 0 | 1.305760 |
| Python/Windows | development | A3 | 7.8302 | 10.5573 | 122.50 | 16 | 0 | 1.305760 |
| Python/Windows | held_out | A0 | 9.1987 | 17.4983 | 197.00 | 141 | 0 | 1.220023 |
| Python/Windows | held_out | A1 | 9.3064 | 17.6060 | 198.50 | 147 | 0 | 1.220023 |
| Python/Windows | held_out | A2 | 9.1150 | 17.4146 | 196.00 | 141 | 0 | 1.305760 |
| Python/Windows | held_out | A3 | 9.2227 | 17.5223 | 197.50 | 147 | 0 | 1.305760 |
| Kotlin/JVM Ubuntu CI | development | A0 | 8.2607 | 10.5300 | 127.50 | 16 | 0 | 0.627868 |
| Kotlin/JVM Ubuntu CI | development | A1 | 8.2607 | 10.5300 | 127.50 | 16 | 0 | 0.627868 |
| Kotlin/JVM Ubuntu CI | development | A2 | 7.8444 | 10.1138 | 122.50 | 16 | 0 | 1.305714 |
| Kotlin/JVM Ubuntu CI | development | A3 | 7.8444 | 10.1138 | 122.50 | 16 | 0 | 1.305714 |
| Kotlin/JVM Ubuntu CI | held_out | A0 | 9.2198 | 17.5132 | 197.00 | 141 | 0 | 1.220000 |
| Kotlin/JVM Ubuntu CI | held_out | A1 | 9.3280 | 17.6214 | 198.50 | 147 | 0 | 1.220000 |
| Kotlin/JVM Ubuntu CI | held_out | A2 | 9.1360 | 17.4294 | 196.00 | 141 | 0 | 1.305714 |
| Kotlin/JVM Ubuntu CI | held_out | A3 | 9.2442 | 17.5376 | 197.50 | 147 | 0 | 1.305714 |
| Swift/macOS CI Release | development | A0 | 8.2607 | 10.9860 | 127.50 | 16 | 0 | 0.628027 |
| Swift/macOS CI Release | development | A1 | 8.2607 | 10.9860 | 127.50 | 16 | 0 | 0.628027 |
| Swift/macOS CI Release | development | A2 | 7.8444 | 10.5697 | 122.50 | 16 | 0 | 1.306667 |
| Swift/macOS CI Release | development | A3 | 7.8444 | 10.5697 | 122.50 | 16 | 0 | 1.306667 |
| Swift/macOS CI Release | held_out | A0 | 9.2185 | 17.5146 | 197.00 | 141 | 0 | 1.220000 |
| Swift/macOS CI Release | held_out | A1 | 9.3267 | 17.6228 | 198.50 | 147 | 0 | 1.220000 |
| Swift/macOS CI Release | held_out | A2 | 9.1346 | 17.4308 | 196.00 | 141 | 0 | 1.306667 |
| Swift/macOS CI Release | held_out | A3 | 9.2429 | 17.5390 | 197.50 | 147 | 0 | 1.306667 |

| Platform | Sustained warning A0 % | A3 % | Relative reduction % | Held-out cases lower/equal/higher warning occupancy A3 vs A0 |
|---|---:|---:|---:|---|
| Python/Windows | 7.486017 | 6.654573 | 11.107 | 4/14/2 |
| Kotlin/JVM Ubuntu CI | 7.493197 | 6.660620 | 11.111 | 3/16/1 |
| Swift/macOS CI Release | 7.493197 | 6.660620 | 11.111 | 3/16/1 |

Per-case values, all latency quantiles and stage overhead: [CSV](cross-platform-summary.csv).
Full precision, sensitivity, conditions and onset arrays where captured: [JSON](cross-platform-results.json).
Overhead quantiles are per-trace host wall durations; they are not CPU utilization or device guarantees.
