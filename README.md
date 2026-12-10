# PACT-LB - Person 3 (nhanh `thanh`)

Load generator, scenario runner, thong ke va chay tu dong mot luot thuc nghiem.

## Thanh phan

| Thu muc | Noi dung |
|---|---|
| `load_generator/mail_generator.py` | Gui thu SMTP toi VIP theo thoi luong / bieu do toc do, seed co dinh |
| `logging/` | `csv_logger.py`, `validate_csv.py` (schema muc 3) |
| `scenario/runner.py` | Doc timeline YAML, kich hoat su kien dung gio (dry-run hoac live) |
| `scenario/timelines/M1..M8.yaml` | Kich ban thuc nghiem muc 6 |
| `analysis/statistics.py` | Ti le thanh cong, RT TB/P95/P99, throughput, phan bo, Jain, detection/recovery, % phien vao server bi flood |
| `analysis/extract_telemetry.py` | `logs/controller.log` (`[SERVER STATE] ...`) -> `telemetry.csv` |
| `analysis/plots.py` | Bieu do RT theo thoi gian (co vach flood) va phan bo phien |
| `scripts/run_experiment.sh` | Chay tron 1 luot, PASS/FAIL kem ly do, backup |

## Chay nhanh

```bash
# Dry-run (khong can Mininet)
./scripts/run_experiment.sh --scenario M4

# Chay that: Terminal 1 da chay Controller + Mininet (./start.sh EQUAL PACT)
sudo ./scripts/run_experiment.sh --live --algo PACT --scenario M4
```

Moi luot nam trong `results/runs/<run_id>/`:
`config.json` (commit, tham so), `timeline.yaml`, `events.csv` (runner),
`flood/events.csv` (flood.py), `results.csv`, `telemetry.csv`, `cpu.log`,
`validation.log`, `statistics.txt`, `plots/`, `status.txt`.
Tong hop moi luot: `results/runs_index.csv`.

## Quy uoc

- `timestamp` trong `results.csv` = thoi diem **bat dau** phien (UTC ISO).
- `phase` tinh theo thoi diem bat dau phien so voi cua so flood trong timeline.
- `smtp_stage` = buoc SMTP cuoi cung da toi: connect / ehlo / mail / rcpt / data / done.
- `status`: delivered; rejected (server tra 4xx/5xx, vd 421 qua gioi han phien);
  refused (khong ket noi TCP duoc hoac bi ngat); timeout.
- `server_id` doc tu banner SMTP `220 <host> PACT-LB <server_id>`
  (mail_server.py phai dat `ident=f"PACT-LB {SERVER_ID}"`).
- Luot FAIL khi: su kien lech > 1 s, su kien FAILED, thieu flood_start/flood_end,
  results.csv rong, hoac CPU VM ban >= 5 s lien tiep.

## Phu thuoc

`pyyaml`, `pandas`, `matplotlib` (va `aiosmtpd`, `hping3` phia server/flood).
