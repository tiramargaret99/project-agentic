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

## Hasil E1 (dari `experiments/results/summary.csv`)

<!-- RESULTS_TABLE_START -->
| algorithm | runs | requests_total | requests_completed | requests_failed | throughput_rps | post_mean_ms | post_median_ms | post_p95_ms | post_p99_ms | e2e_mean_ms | e2e_median_ms | e2e_p95_ms | e2e_p99_ms | replica_cv | replica_max_min_ratio |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| least_conn | 3 | 772 | 772 | 0 | 5.719 | 111.078 | 42.983 | 367.408 | 399.662 | 33021.052 | 33293.980 | 37156.198 | 38730.857 | 0.100 | 1.435 |
| round_robin | 3 | 747 | 747 | 0 | 5.533 | 99.547 | 40.694 | 360.693 | 395.450 | 33541.730 | 33286.337 | 37257.306 | 38182.553 | 0.060 | 1.197 |
<!-- RESULTS_TABLE_END -->

**Per-run (ringkas):**

| run_id | algorithm | rep | total_measured | completed | failed | throughput_rps | post_p95_ms | e2e_p95_ms | dist_post |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| 20261215T021839Z-least_conn-rep1-full | least_conn | 1 | 253 | 253 | 0 | 5.622 | 373.446 | 36097.964 | `{"60c46cb0c65a": 84, "97b7a07aaa70": 69, "e7a41f2b8810": 100}` |
| 20261215T022157Z-round_robin-rep1-full | round_robin | 1 | 249 | 249 | 0 | 5.533 | 358.082 | 37925.645 | `{"124acc083228": 82, "28fa83205586": 88, "7243689540b7": 79}` |
| 20261215T022516Z-least_conn-rep2-full | least_conn | 2 | 264 | 264 | 0 | 5.867 | 360.095 | 37983.754 | `{"cb2b57797dce": 88, "d2fec06a845e": 85, "e9e2a61f810c": 91}` |
| 20261215T022834Z-round_robin-rep2-full | round_robin | 2 | 264 | 264 | 0 | 5.867 | 351.013 | 37524.224 | `{"5287a239b71e": 91, "7d6cb6e0f4d3": 88, "c56ad469a772": 85}` |
| 20261215T023152Z-round_robin-rep3-full | round_robin | 3 | 234 | 234 | 0 | 5.200 | 370.658 | 36189.777 | `{"946c78508eb1": 81, "c0f744819a55": 76, "cfa139604a7f": 77}` |
| 20261215T023510Z-least_conn-rep3-full | least_conn | 3 | 255 | 255 | 0 | 5.667 | 361.161 | 38463.344 | `{"3e9da0290a61": 76, "8c3fb73b390d": 94, "c2b34b3790a9": 85}` |

Grafik (dihasilkan otomatis):
- `experiments/results/chart_latency_distribution.png` (distribusi latensi POST & end-to-end, box plot)
- `experiments/results/chart_distribution.png` (distribusi request per replica per algoritma)
- `experiments/results/chart_p95_p99.png` (p95/p99)

## Keterbatasan
- **Lingkungan tunggal (single VM):** semua container (nginx, 3 api, worker, redis) dan generator beban berjalan di satu mesin Codespaces yang berbagi CPU/memori/I/O; ada kontensi sumber daya.
- **Generator beban satu mesin & tidak di-cap CPU:** load generator berjalan sebagai proses Python di host yang sama (bukan container dengan `--cpus`), sehingga ikut memakai CPU yang sama dengan sistem uji. Ini dicatat di `meta.json`.
- **Mock LLM / workload simulasi:** tidak ada panggilan model nyata; "planning" adalah busy-loop CPU deterministik dan langkah worker adalah sleep + tool tiruan.
- **Skala kecil (n=3):** hanya 3 repetisi per algoritma, tanpa uji signifikansi statistik; hasil bersifat deskriptif.
- **Durasi singkat (45 s ukur):** cukup untuk demo, belum mewakili beban produksi jangka panjang.
- **Algoritma Nginx default:** `least_conn` pada Nginx open-source berbasis jumlah koneksi aktif (bukan least-time); perilaku dipengaruhi keep-alive/konkurensi.
- **End-to-end mencakup waktu tunggu worker:** e2e di atas ~33 dtk didominasi antrean/penyelesaian di worker (1 worker, konkurensi 1) pada laju 8 rps, bukan hanya overhead LB.

## Catatan
- `nginx` me-resolve nama service `api` saat start; setelah `--scale` harus `docker compose restart nginx` (sudah di-handle oleh `make up` dan `scripts/set_lb.sh --restart` bila diperlukan).
- `set_lb.sh` menulis `nginx/lb.conf` (direktif `least_conn;` atau kosong untuk round robin) lalu reload nginx.
- Pin versi Python package sesuai yang benar-benar terpasang (`requirements.txt` / `requirements-dev.txt`). Image Docker memakai tag minor stabil (`python:3.12-slim`, `redis:7.2-alpine`, `nginx:1.27-alpine`).

## Belum terverifikasi
- Pengujian pada VM/cloud terpisah (multi-node) atau di luar Codespaces.
- Uji signifikansi statistik (jumlah repetisi lebih banyak, interval kepercayaan/uji hipotesis).
- Pengaruh variasi laju lebih tinggi/rendah (sweep RATE) dan jumlah replica/worker berbeda.
- Perilaku di bawah beban jaringan nyata antar node (latency/jitter jaringan).
- Reproduksi di mesin dengan spesifikasi berbeda (hasil ini spesifik ke environment Codespaces yang dipakai).
