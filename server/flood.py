import subprocess, time, csv

LEVELS = {'low': 100, 'medium': 20, 'high': 2}  # ms giữa các gói, càng nhỏ càng mạnh

def run_flood(target, level, duration, size=64, events_csv='events.csv'):
    interval_ms = LEVELS[level]
    start_ts = time.time()
    log_event(events_csv, 'flood_start', target, level, start_ts)
    cmd = ['hping3', '--icmp', '--flood' if level == 'high' else '-i', f'u{interval_ms*1000}',
           '-d', str(size), target]
    proc = subprocess.Popen(cmd)
    time.sleep(duration)
    proc.terminate()
    end_ts = time.time()
    log_event(events_csv, 'flood_end', target, level, end_ts)

def log_event(path, event_type, target, level, ts):
    with open(path, 'a', newline='') as f:
        csv.writer(f).writerow([ts, event_type, target, level])

