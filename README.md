# Evaluasi Kinerja Algoritma Load Balancing (Round Robin vs Least Connections) pada Platform Agentic AI Berbasis Docker di Lingkungan Cloud

## Tujuan
Proyek kecil ini membangun platform Agentic AI minimal (API + worker + Redis + Nginx) sebagai *workload* untuk membandingkan dua algoritma load balancing Nginx: **Round Robin** dan **Least Connections**. Seluruh angka pada laporan berasal dari hasil eksekusi nyata (bukan angka buatan).

**Penting (simulasi):** LLM bersifat *mock* (tanpa panggilan model/API nyata). Beban CPU "planning" pada API adalah simulator beban yang deterministik, bukan inferensi LLM sungguhan.

## Arsitektur

```mermaid
flowchart LR
    C[Client / Load Generator] --> N[Nginx LB :80]
    N --> A1[api replica 1<br/>FastAPI]
    N --> A2[api replica 2<br/>FastAPI]
    N --> A3[api replica 3<br/>FastAPI]
    A1 --> R[(Redis 7)]
    A2 --> R
    A3 --> R
    R --> W[worker<br/>mock agent loop]
    W --> R
```

- `api` bersifat *stateless*; seluruh state tugas dan event disimpan di Redis sehingga replica mana pun bisa melayani request apa pun.
- `POST /api/tasks` melakukan simulasi CPU "planning" (busy loop hashing) **sebelum** enqueue ke Redis, sehingga beban CPU terjadi di replica yang menerima request.
- `worker` mengambil tugas dari Redis list (`BLPOP`), menjalankan *mock agent loop* (tool: `calculator` evaluasi AST aman, `current_time`), dan mem-publish event per langkah.
- SSE (`GET /api/tasks/{id}/events`) melakukan **replay** event historis dari Redis list lalu streaming event live (Redis pub/sub). Ini bekerja lintas replica.

## Komponen & Endpoint
- `POST /api/tasks` `{prompt, steps}` -> `202 {id, status:"queued"}` (validasi: prompt 1..2000, steps 1..8).
- `GET /api/tasks/{id}` -> status/detail tugas.
- `GET /api/tasks/{id}/events` -> SSE (event: `queued/started/step/done/error`).
- `GET /healthz` -> `{status, replica, redis}`.
- Setiap response API menyertakan header `X-Served-By: <hostname container>`.
- Nginx menyertakan header `X-LB-Algo` untuk algoritma aktif.

## Cara Menjalankan (GitHub Codespaces / Linux + Docker)

Prasyarat: Docker + Docker Compose v2.

1. Salin env (opsional, default sudah ada di compose):
   ```bash
   cp .env.example .env
   ```
2. Jalankan lint & test (lokal, tanpa Docker):
   ```bash
   python -m pip install -r requirements-dev.txt
   make lint
   make test
   ```
3. Jalankan stack (build, scale 3 API replica, restart nginx agar resolve DNS semua replica):
   ```bash
   make up
   docker compose ps
   ```
4. Cek health dan distribusi replica:
   ```bash
   curl -s -i http://localhost/healthz | grep -i x-served-by
   for i in $(seq 1 12); do curl -si http://localhost/healthz | tr -d '\r' | grep -i '^x-served-by:'; done | sort | uniq -c
   ```
5. Submit task dan baca SSE:
   ```bash
   curl -s -X POST http://localhost/api/tasks -H 'Content-Type: application/json' \
     -d '{"prompt":"calculate: 2+2","steps":3}'
   curl -N http://localhost/api/tasks/<ID>/events
   ```
6. Ganti algoritma LB (toggle satu file config):
   ```bash
   bash scripts/set_lb.sh round_robin
   bash scripts/set_lb.sh least_conn
   ```
7. Hentikan & bersihkan:
   ```bash
   make down
   ```

## Desain Eksperimen (E1)

**Faktor (yang diubah):** algoritma load balancing Nginx = `{round_robin, least_conn}`.

**Kontrol (tetap):** jumlah replica API = 3, `API_CPUS=0.5`, `API_MEM=256m`, 1 worker (`WORKER_CONCURRENCY=1`), urutan/seed request sama (deterministik), image & konfigurasi sama. Setiap run dimulai dari state bersih (`docker compose down -v`, recreate, tunggu healthy).

**Parameter beban (tercatat di meta.json):**
- `rate_rps=8` (open-loop, constant arrival rate), `duration_s=45` (pengukuran) + `warmup_s=10` (dibuang dari statistik), `reps=3` per algoritma.
- Urutan eksekusi: untuk tiap repetisi, kedua algoritma dijalankan dengan urutan diacak (seed tetap). Total 6 run (3 x 2).
- Simulator planning API: 80% request ~20 ms, 20% request ~300 ms (deterministik berdasarkan prompt+seed), `PLAN_SEED=42`.
- Mock worker step delay: 100–400 ms (deterministik per task/step).

**Metodologi:**
- Generator beban *open-loop* (asyncio + httpx): mengirim POST pada laju konstan, lalu membuka SSE `/events` untuk tiap task dan mengukur waktu end-to-end (submit -> event `done`).
- Metrik per request: latensi POST, latensi end-to-end, status, `X-Served-By` (POST & events), kegagalan/timeout.
- Warm-up 10 detik dieksklusi dari statistik; setelah jendela ukur, generator menunggu request in-flight selesai (timeout 120 s).
- Sebelum run, skrip memverifikasi limit container via `docker inspect` (`NanoCpus`/`Memory`) dan **abort** jika tidak sesuai.
- Agregasi: `experiments/analyze.py` menghitung mean/median/p95/p99/min/max/stdev, throughput (task selesai / detik jendela ukur), distribusi request per replica, koefisien variasi (CV) dan rasio max/min. Laporan **hanya statistik deskriptif** (bukan uji signifikansi; n=3 repetisi).

**Menjalankan E1:**
```bash
# dry run singkat (membuktikan pipeline)
python experiments/e1.py --mode dry --rate 5 --duration 15 --warmup 5 --reps 1

# run penuh (3 repetisi x 2 algoritma)
make e1
# atau: python experiments/e1.py --mode full --rate 8 --duration 45 --warmup 10 --reps 3
```
Output: `experiments/results/<run_id>/` (raw.csv, summary.json, meta.json) + `experiments/results/summary.csv` + grafik PNG.

## Hasil Pilot (E1 awal, disimpan di `experiments/results/pilot/`)

Eksperimen pilot awal (3 repetisi x 2 algoritma, rate 8 rps, 45 s ukur) disimpan sebagai baseline/pilot di `experiments/results/pilot/`. Pada pilot, latensi end-to-end didominasi antrean worker (bottleneck bukan di API/LB), sehingga pilot dipakai sebagai bukti pipeline, bukan pembanding LB utama.

Ringkasan pilot (dari `experiments/results/pilot/summary.csv`):

| algorithm | runs | requests_total | requests_completed | requests_failed | throughput_rps | post_mean_ms | post_median_ms | post_p95_ms | post_p99_ms | e2e_mean_ms | e2e_median_ms | e2e_p95_ms | e2e_p99_ms | replica_cv | replica_max_min_ratio |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| least_conn | 3 | 772 | 772 | 0 | 5.719 | 111.078 | 42.983 | 367.408 | 399.662 | 33021.052 | 33293.980 | 37156.198 | 38730.857 | 0.100 | 1.435 |
| round_robin | 3 | 747 | 747 | 0 | 5.533 | 99.547 | 40.694 | 360.693 | 395.450 | 33541.730 | 33286.337 | 37257.306 | 38182.553 | 0.060 | 1.197 |

## Hasil Utama (Main E1, bottleneck di API tier)

Lihat detail lengkap di `RESULTS_MAIN.md` dan artefak `experiments/results/main/`.

**Kalibrasi (ringkas):** CAPACITY = rate tertinggi dengan `failed==0` dan `POST p95 < 1000 ms` (round_robin, 3 API replica, `API_CPUS=0.3`). Probe: 4/6/8/10 rps PASS (p95 468.5/512.6/930.0/982.2 ms). Rate 12 rps macet (tidak tertangkap) -> kapasitas konservatif 10 rps. `LOW=5 rps`, `HIGH=8 rps`.

**Desain main:** algoritma {round_robin,least_conn} x rate {5,8}, 4 repetisi/sel = 16 run (dikurangi dari 5 karena batas waktu; dicatat). Tiap run: recreate container, verifikasi limit, warm-up 10 s, ukur 40 s. Worker dibuat non-bottleneck (`WORKER_CONCURRENCY=32`, step 50-150 ms; probe queue=0).

**Tabel agregat (dari `experiments/results/main/summary_main.csv`):**

| rate_target_rps | algorithm | n_runs | post_p50_ms_mean | post_p50_ms_sd | post_p95_ms_mean | post_p95_ms_sd | post_p99_ms_mean | post_p99_ms_sd | e2e_p95_ms_mean | e2e_p95_ms_sd | throughput_rps_mean | replica_cv_mean | replica_cv_sd |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 5.0 | least_conn | 5 | 44.618 | 5.537 | 489.807 | 10.268 | 668.876 | 147.281 | 830.122 | 58.831 | 5.000 | 0.093 | 0.028 |
| 5.0 | round_robin | 5 | 64.437 | 16.662 | 614.832 | 139.088 | 946.787 | 111.185 | 948.008 | 80.895 | 5.000 | 0.097 | 0.057 |
| 8.0 | least_conn | 4 | 61.300 | 11.710 | 564.907 | 94.628 | 876.221 | 33.865 | 990.721 | 58.308 | 8.000 | 0.052 | 0.016 |
| 8.0 | round_robin | 4 | 106.786 | 9.928 | 962.370 | 167.577 | 1356.627 | 254.017 | 1243.106 | 198.988 | 7.975 | 0.047 | 0.024 |

**Uji statistik level run (dari `experiments/results/main/stats_main.csv`, permutation test dua sisi exact + bootstrap 95% CI, seed 42; tanpa koreksi multiple-comparison):**

| rate | metric | mean least_conn | mean round_robin | diff (lc-rr) | p_perm | 95% CI low | 95% CI high |
|---:|---|---:|---:|---:|---:|---:|---:|
| 5.0 | post_p95_ms | 489.807 | 614.832 | -125.024 | 0.007937 | -250.012 | -49.464 |
| 5.0 | post_p99_ms | 668.876 | 946.787 | -277.911 | 0.007937 | -425.430 | -131.392 |
| 5.0 | replica_cv | 0.093 | 0.097 | -0.004 | 0.888889 | -0.054 | 0.045 |
| 8.0 | post_p95_ms | 564.907 | 962.370 | -397.463 | 0.028571 | -567.559 | -250.259 |
| 8.0 | post_p99_ms | 876.221 | 1356.627 | -480.406 | 0.028571 | -694.594 | -273.950 |
| 8.0 | replica_cv | 0.052 | 0.047 | 0.006 | 0.657143 | -0.019 | 0.028 |

Observasi deskriptif: pada data ini POST p95/p99 lebih rendah pada least_conn di kedua rate (CI bootstrap selisih tidak melintasi 0; p permutation kecil pada sampel kecil ini), sedangkan CV replica tidak menunjukkan perbedaan jelas (CI melintasi 0, p besar). Ini bukan bukti kausal; n kecil (4-5 run/sel), satu VM 2 vCPU bersama, beban mock.

Grafik: `experiments/results/main/chart_p95_by_algo_rate.png`, `chart_distribution_by_algo_rate.png`, `chart_ecdf_post_high.png`.

## Cara Reproduksi Main E1

```bash
# pastikan dependency terpasang
python -m pip install -r requirements-dev.txt
# kalibrasi (tulis experiments/results/main/calibration.json)
taskset -c 0 python -u experiments/e1_main.py --calibrate --seed 42
# eksperimen utama (butuh waktu; jalankan di background)
nohup taskset -c 0 python -u experiments/e1_main.py --main --seed 42 --reps 4 --duration 40 --warmup 10 > /tmp/main_e1.log 2>&1 &
tail -f /tmp/main_e1.log
# analisis
python experiments/analyze_main.py --results-dir experiments/results/main --out-dir experiments/results/main
```

## Keterbatasan
- **Lingkungan tunggal (single VM 2 vCPU):** semua container dan generator beban berjalan di satu mesin Codespaces; kontensi CPU/memori/I/O.
- **Generator beban di host yang sama:** load generator berjalan sebagai proses Python host (best-effort `taskset -c 0`), bukan container terisolasi `--cpus=0.5`.
- **Mock LLM / workload simulasi:** planning CPU adalah busy-loop deterministik (bukan inferensi model nyata); worker mock sleep+tool.
- **Sampel kecil:** 4-5 repetisi per sel; uji statistik bersifat deskriptif/eksploratif, tanpa koreksi multiple-comparison.
- **Kalibrasi parsial:** probe rate 12 rps macet/tidak tertangkap; kapasitas dipilih konservatif dari rate 10 rps yang lolos.
- **Durasi singkat (40 s ukur, 10 s warmup).**
- **Nginx open-source `least_conn`** berbasis koneksi aktif (bukan least-time).

## Catatan
- `nginx` me-resolve nama service `api` saat start; setelah `--scale` harus `docker compose restart nginx` (di-handle oleh `make up` / skrip).
- `set_lb.sh` menulis `nginx/lb.conf` lalu reload nginx.
- Pin versi Python package sesuai yang benar-benar terpasang (`requirements.txt` / `requirements-dev.txt`). Image Docker: `python:3.12-slim`, `redis:7.2-alpine`, `nginx:1.27-alpine`.

## Belum terverifikasi
- Pengujian pada VM/cloud terpisah (multi-node) atau di luar Codespaces.
- Uji signifikansi dengan n lebih besar / koreksi multiple-comparison / uji hipotesis praregistrasi.
- Pengaruh sweep rate/replica/worker/concurrency yang lebih luas.
- Perilaku di bawah latensi/jitter jaringan nyata antar node.
- Reproduksi di mesin spesifikasi berbeda (hasil spesifik ke Codespaces 2 vCPU yang dipakai).
- Hasil rate 12 rps (probe macet) dan titik saturasi penuh.
