# Hasil Eksperimen E1

Sumber data: `experiments/results/summary.csv` (agregasi dari 3 repetisi x 2 algoritma, mode full). Angka diambil langsung dari artefak run.

## Tabel ringkas (agregat)

| algorithm | runs | requests_total | requests_completed | requests_failed | throughput_rps | post_mean_ms | post_median_ms | post_p95_ms | post_p99_ms | e2e_mean_ms | e2e_median_ms | e2e_p95_ms | e2e_p99_ms | replica_cv | replica_max_min_ratio |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| least_conn | 3 | 772 | 772 | 0 | 5.719 | 111.078 | 42.983 | 367.408 | 399.662 | 33021.052 | 33293.980 | 37156.198 | 38730.857 | 0.100 | 1.435 |
| round_robin | 3 | 747 | 747 | 0 | 5.533 | 99.547 | 40.694 | 360.693 | 395.450 | 33541.730 | 33286.337 | 37257.306 | 38182.553 | 0.060 | 1.197 |

## Tabel per run

| run_id | algorithm | rep | total_measured | completed | failed | throughput_rps | post_p95_ms | e2e_p95_ms | dist_post |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| 20261215T021839Z-least_conn-rep1-full | least_conn | 1 | 253 | 253 | 0 | 5.622 | 373.446 | 36097.964 | `{"60c46cb0c65a": 84, "97b7a07aaa70": 69, "e7a41f2b8810": 100}` |
| 20261215T022157Z-round_robin-rep1-full | round_robin | 1 | 249 | 249 | 0 | 5.533 | 358.082 | 37925.645 | `{"124acc083228": 82, "28fa83205586": 88, "7243689540b7": 79}` |
| 20261215T022516Z-least_conn-rep2-full | least_conn | 2 | 264 | 264 | 0 | 5.867 | 360.095 | 37983.754 | `{"cb2b57797dce": 88, "d2fec06a845e": 85, "e9e2a61f810c": 91}` |
| 20261215T022834Z-round_robin-rep2-full | round_robin | 2 | 264 | 264 | 0 | 5.867 | 351.013 | 37524.224 | `{"5287a239b71e": 91, "7d6cb6e0f4d3": 88, "c56ad469a772": 85}` |
| 20261215T023152Z-round_robin-rep3-full | round_robin | 3 | 234 | 234 | 0 | 5.200 | 370.658 | 36189.777 | `{"946c78508eb1": 81, "c0f744819a55": 76, "cfa139604a7f": 77}` |
| 20261215T023510Z-least_conn-rep3-full | least_conn | 3 | 255 | 255 | 0 | 5.667 | 361.161 | 38463.344 | `{"3e9da0290a61": 76, "8c3fb73b390d": 94, "c2b34b3790a9": 85}` |

## Ringkasan observasi (deskriptif, n=3)

1. Pada konfigurasi uji (3 replica API, 1 worker, 8 rps, 45 s ukur + 10 s warm-up, 3 repetisi), kedua algoritma menyelesaikan seluruh request terukur tanpa kegagalan (0 failed).
2. Throughput agregat tercatat 5.719 rps (least_conn, 772 selesai/135 s) vs 5.533 rps (round_robin, 747 selesai/135 s); selisihnya kecil pada skala n=3.
3. Latensi POST (waktu respons API menerima & enqueue) memiliki median ~41–43 ms dan p95 ~361–367 ms untuk kedua algoritma; mean lebih tinggi dari median, konsisten dengan adanya sebagian request "panjang" (~300 ms) dari simulator planning.
4. Latensi end-to-end (submit sampai event `done`) jauh lebih besar (median ~33 dtk, p95 ~37 dtk) dibanding latensi POST; ini menunjukkan waktu tunggu/pemrosesan di antrean worker mendominasi e2e pada laju ini.
5. Distribusi request antar replica pada window terukur relatif merata untuk keduanya (CV 0.060 round_robin vs 0.100 least_conn; rasio max/min 1.197 vs 1.435 pada agregat per-run/container).
6. Perbedaan p95/p99 end-to-end antar algoritma kecil dan tidak konsisten arah antar metrik (mis. e2e p95 lebih rendah pada round_robin, e2e p99 lebih rendah pada round_robin, tetapi throughput agregat sedikit lebih tinggi pada least_conn).
7. Dengan hanya 3 repetisi pada satu VM bersama, angka-angka ini tidak cukup untuk klaim keunggulan kausal salah satu algoritma; hasil diperlakukan sebagai observasi deskriptif untuk workload mock ini.

## Artefak
- `experiments/results/summary.csv` (agregat)
- `experiments/results/aggregate_summary.json`
- `experiments/results/chart_latency_distribution.png`
- `experiments/results/chart_distribution.png`
- `experiments/results/chart_p95_p99.png`
- `experiments/results/<run_id>/` (raw.csv, summary.json, meta.json) per run
