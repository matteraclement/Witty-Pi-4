"""Raw vendor full-date producers composed with the actual MCU alarm comparator."""
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from test_firmware_handlers import ROOT
from test_rtc import compile_rtc


class ScheduleHorizon(unittest.TestCase):
    def test_long_off_interval_cannot_publish_an_earlier_month_alias(self):
        self.schedule_case(off_days=40)

    def test_representable_schedule_keeps_its_first_actual_occurrence(self):
        self.schedule_case(off_days=1)

    def test_long_on_interval_cannot_publish_an_earlier_shutdown_alias(self):
        self.schedule_case(off_days=1, on_hours=40 * 24)

    def schedule_case(self, *, off_days, on_hours=1):
        software = ROOT.parent / "Software/wittypi"
        now = int(datetime(2026, 11, 1, 12, tzinfo=timezone.utc).timestamp())
        requested = now + on_hours * 3600 + off_days * 86400
        with tempfile.TemporaryDirectory() as d:
            directory = Path(d)
            (directory / "runScript.sh").write_bytes((software / "runScript.sh").read_bytes())
            (directory / "schedule.wpi").write_text(
                f"BEGIN 2026-11-01 12:00:00\nEND 2027-01-01 00:00:00\nON H{on_hours}\nOFF D{off_days}\n")
            writes = directory / "writes"
            (directory / "utilities.sh").write_text((software / "utilities.sh").read_text() + f'''
export LC_ALL=C
current_timestamp() {{ echo {now}; }}
check_sys_and_rtc_time() {{ :; }}
schedule_script_interrupted() {{ return 1; }}
log() {{ echo "$*"; }}
i2c_read() {{
  case "$3" in
    12) echo 0x0c;; 13|54|58) echo 0x00;; 74) echo 0x01;;
    *) echo 0x00;;
  esac
}}
i2c_write() {{ printf '%d %d\\n' "$3" "$4" >> "$WRITES"; }}
''')
            result = subprocess.run(["bash", str(directory / "runScript.sh")],
                                    capture_output=True, text=True, timeout=10,
                                    env={**os.environ, "TZ": "UTC", "WRITES": str(writes)})
            registers = dict(tuple(map(int, line.split())) for line in
                             (writes.read_text().splitlines() if writes.exists() else []))
            if off_days == 1 and on_hours == 1:
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            # If the producer accepts the full date, independently ask the real
            # MCU when its four published bytes first trigger. Four agreeing
            # bytes are not proof of the requested month/year.
            if result.returncode == 0:
                for variant in ("WittyPi4", "WittyPi4_L3V7"):
                    with self.subTest(variant=variant):
                        native = directory / variant
                        native.mkdir()
                        assignments = "\n".join(f"i2cReg[{reg}]={value};"
                                                 for reg, value in registers.items())
                        scenario = r'''
int main() {
  softWireMaster.begin(); rtc[3]=0xA5;
  powerIsOn=false;
''' + assignments + f'''
  for (std::time_t instant={now}+{on_hours}*3600; instant<={requested}; instant+=86400) {{
    std::tm calendar=*gmtime(&instant);
    int fields[]={{calendar.tm_sec,calendar.tm_min,calendar.tm_hour,
                  calendar.tm_mday,calendar.tm_wday,calendar.tm_mon+1,calendar.tm_year-100}};
    for (int i=0;i<7;++i) rtc[4+i]=(fields[i]/10)*16+fields[i]%10;
    processAlarmIfNeeded();
    if (clicks) {{ std::printf("%lld\\n", (long long)instant); return 0; }}
  }}
  return 2;
}}
'''
                        binary = compile_rtc(native, variant, scenario)
                        occurrence = subprocess.run([str(binary)], capture_output=True, text=True, check=True)
                        self.assertEqual(int(occurrence.stdout), requested,
                                         "accepted full-date startup aliases an earlier MCU occurrence")
            else:
                # Rejection must leave the unsafe wake unpublished; changing
                # the exit code alone must not hide an already armed alias.
                self.assertFalse(registers.get(30, 0), result.stdout + result.stderr)
                if on_hours > 24:
                    self.assertFalse(registers.get(35, 0), result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
