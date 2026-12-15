# Hasil Eksperimen Utama (Main E1)

Eksperimen utama dijalankan setelah pilot. Hasil pilot dipindahkan ke `experiments/results/pilot/` (tidak dihapus). Angka di bawah disalin dari CSV yang dihasilkan `experiments/analyze_main.py` (bukan diketik manual).

## Kalibrasi
Sumber: `experiments/results/main/calibration.json`.

- Aturan kapasitas: `CAPACITY = highest probed rate with failed==0 and POST p95 < 1000 ms` (round_robin, 3 replica API, `API_CPUS=0.3`, `PLAN_SHORT_MS=20`, `PLAN_LONG_MS=400`, `PLAN_LONG_RATIO=0.2`). Probe open-loop 5 s warm-up + 15 s ukur per rate; berhenti pada rate pertama yang tidak lolos/terkendala.
- Hasil probe: 4 rps PASS (p95 468.5 ms), 6 rps PASS (512.6 ms), 8 rps PASS (930.0 ms), 10 rps PASS (982.2 ms). Rate 12 rps: probe macet/hang setelah mulai (hasil tidak tertangkap) sehingga diperlakukan tidak terkonfirmasi lulus; kapasitas konservatif ditetapkan 10 rps.
- Rate utama: `LOW = 0.5 x CAPACITY = 5.0 rps`, `HIGH = 0.8 x CAPACITY = 8.0 rps` (keduanya di bawah kapasitas terkonfirmasi).

## Desain main
- Faktor: algoritma `{round_robin, least_conn}` x rate `{LOW=5, HIGH=8}`.
- Repetisi: 4 per sel (16 run total). Rencana awal 5 repetisi; dikurangi menjadi 4 setelah dry-run estimasi (~38.8 s/run, estimasi ~20.7 menit untuk 20 run, tetapi waktu dinding didominasi compose down/up; 16 run selesai dalam batas waktu). Pengurangan ini dicatat di `experiments/results/main/plan_decision.json`.
- Tiap run: container dibuat ulang (`docker compose down -v`), tunggu healthy, verifikasi limit (`docker inspect`, abort bila mismatch), warm-up 10 s (dibuang), ukur 40 s, drain in-flight <= 180 s.
- Urutan run diacak dengan seed tetap (42), diblok per repetisi (setiap repetisi berisi 4 sel dalam urutan acak). Lihat `experiments/results/main/run_plan.json`.
- Beban/konfigurasi: 3 replica API (`API_CPUS=0.3`, `API_MEM=256m`), 1 worker (`WORKER_CPUS=0.3`, `WORKER_CONCURRENCY=32`, `MOCK_STEP_MIN_MS=50`, `MOCK_STEP_MAX_MS=150`) agar worker bukan bottleneck (probe queue length = 0 saat/akhir beban 8 rps). Load generator open-loop di host yang sama, best-effort dibatasi `taskset -c 0` (0.5 dari 2 vCPU).
- Metrik per run (unit replikasi = run): POST p50/p95/p99, e2e p50/p95/p99, throughput, achieved arrival rate, completed/failed/timeouts, distribusi `X-Served-By` per replica, imbalance CV dan max/min.

## Tabel agregat per rate x algoritma (dari `summary_main.csv`)

| rate_target_rps | algorithm | n_runs | post_p50_ms_mean | post_p50_ms_sd | post_p95_ms_mean | post_p95_ms_sd | post_p99_ms_mean | post_p99_ms_sd | e2e_p95_ms_mean | e2e_p95_ms_sd | throughput_rps_mean | throughput_rps_sd | replica_cv_mean | replica_cv_sd |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 5.0 | least_conn | 5 | 44.618 | 5.537 | 489.807 | 10.268 | 668.876 | 147.281 | 830.122 | 58.831 | 5.000 | 0.000 | 0.093 | 0.028 |
| 5.0 | round_robin | 5 | 64.437 | 16.662 | 614.832 | 139.088 | 946.787 | 111.185 | 948.008 | 80.895 | 5.000 | 0.000 | 0.097 | 0.057 |
| 8.0 | least_conn | 4 | 61.300 | 11.710 | 564.907 | 94.628 | 876.221 | 33.865 | 990.721 | 58.308 | 8.000 | 0.000 | 0.052 | 0.016 |
| 8.0 | round_robin | 4 | 106.786 | 9.928 | 962.370 | 167.577 | 1356.627 | 254.017 | 1243.106 | 198.988 | 7.975 | 0.020 | 0.047 | 0.024 |

## Tabel uji statistik level run (dari `stats_main.csv`)

Uji: permutation test dua sisi pada selisih mean (least_conn - round_robin), unit replikasi = run. Bootstrap CI 95% untuk selisih mean (10000 resample, seed 42). n=5 vs 5 => 252 permutasi (exact); n=4 vs 4 => 70 permutasi (exact). Tidak ada koreksi multiple-comparison; p-value dilaporkan apa adanya dan **bukan bukti kausal**.

| rate_target_rps | metric | n_a | n_b | mean_a (least_conn) | mean_b (round_robin) | diff (a-b) | p_value_two_sided_permutation | permutation_n | exact | bootstrap_95ci_low | bootstrap_95ci_high |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|
| 5.0 | post_p95_ms | 5 | 5 | 489.807 | 614.832 | -125.024 | 0.007937 | 252 | True | -250.012 | -49.464 |
| 5.0 | post_p99_ms | 5 | 5 | 668.876 | 946.787 | -277.911 | 0.007937 | 252 | True | -425.430 | -131.392 |
| 5.0 | replica_cv | 5 | 5 | 0.093 | 0.097 | -0.004 | 0.888889 | 252 | True | -0.054 | 0.045 |
| 8.0 | post_p95_ms | 4 | 4 | 564.907 | 962.370 | -397.463 | 0.028571 | 70 | True | -567.559 | -250.259 |
| 8.0 | post_p99_ms | 4 | 4 | 876.221 | 1356.627 | -480.406 | 0.028571 | 70 | True | -694.594 | -273.950 |
| 8.0 | replica_cv | 4 | 4 | 0.052 | 0.047 | 0.006 | 0.657143 | 70 | True | -0.019 | 0.028 |

## Grafik
- `experiments/results/main/chart_p95_by_algo_rate.png` — POST p95 per algoritma dan rate (titik = run, diamond = mean±sd).
- `experiments/results/main/chart_distribution_by_algo_rate.png` — mean request per replica per algoritma dan rate.
- `experiments/results/main/chart_ecdf_post_high.png` — ECDF POST latency gabungan pada rate HIGH (8 rps).

## Kalimat observasi (deskriptif)
1. Pada rate LOW (5 rps, 5 run/algoritma), mean POST p95 tercatat 489.8 ms (least_conn) vs 614.8 ms (round_robin), dengan selisih mean -125.0 ms (bootstrap 95% CI -250.0 sampai -49.5 ms; permutation p=0.00794, exact 252 permutasi).
2. Pada rate HIGH (8 rps, 4 run/algoritma), mean POST p95 tercatat 564.9 ms (least_conn) vs 962.4 ms (round_robin), dengan selisih mean -397.5 ms (bootstrap 95% CI -567.6 sampai -250.3 ms; permutation p=0.02857, exact 70 permutasi).
3. Untuk POST p99, arah selisih juga negatif (least_conn lebih rendah) pada kedua rate dengan p-value permutation 0.00794 (LOW) dan 0.02857 (HIGH) dan CI bootstrap yang tidak melintasi 0 pada data ini.
4. Untuk imbalance replica (CV), selisih mean kecil dan CI bootstrap melintasi 0 (LOW p=0.889; HIGH p=0.657), sehingga data ini tidak menunjukkan perbedaan CV yang jelas antar algoritma.
5. Throughput run-level mendekati target rate (5.0 rps untuk LOW; ~8.0/7.975 rps mean untuk HIGH) dan failed/timeouts = 0 pada run yang tercatat.
6. Semua p-value dilaporkan tanpa koreksi multiple-comparison; beberapa metrik diuji pada data yang sama, sehingga nilai-nilai ini bersifat deskriptif/eksploratif, bukan bukti kausal.
7. Hasil ini spesifik pada konfigurasi mock workload (CPU planning simulator) di satu VM Codespaces 2 vCPU dengan beban generator di host yang sama.

## Catatan anomali / keterbatasan
- Probe kalibrasi rate 12 rps macet (hasil tidak tertangkap); kapasitas diputuskan konservatif dari rate 10 rps yang lolos.
- Repetisi dikurangi 5 -> 4 karena batas waktu; HIGH rate memiliki 4 run (70 permutasi exact), LOW memiliki 5 run.
- Satu run duplikat (rep1/least_conn/5.0) akibat pemulihan crash dihapus; 16 run terencana tetap ada.
- Load generator berjalan di host yang sama (best-effort `taskset -c 0`), bukan container `--cpus=0.5` terpisah.
- Lingkungan single-VM 2 vCPU shared-tenancy; mock LLM + CPU simulator; bukan beban produksi nyata.
