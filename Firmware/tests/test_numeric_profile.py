"""Resource-saving arithmetic retains protection precision and RTC correction."""
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import unittest

from test_firmware_handlers import ROOT, extract


PREFIX = r"""
#include <cassert>
#include <cstdint>
#include <cmath>
using byte=unsigned char;
byte i2cReg[50], skipAdjustRtcCount, lastOffset;
int adc;
char temperature;
bool temperatureRead=true;
int analogRead(byte) { return adc; }
bool getTemperature(char &t) {
  if (!temperatureRead) return false;
  t=temperature;
  return true;
}
void writeToDevice(byte, byte, volatile byte* data, byte count) {
  assert(count==1); lastOffset=*data;
}
"""
SCENARIOS = r"""
int main() {
  for (adc=0;adc<1024;++adc) {
    for (uint16_t scale: {uint16_t(1100),uint16_t(22000),uint16_t(62700)}) {
      uint16_t measured=scaledAdc(0,scale);
      double exact=double(scale)*adc/1023;
      assert(measured<=exact && exact-measured<1.001);
    }
    for (int correction=-128;correction<128;++correction) {
      i2cReg[I2C_CONF_ADJ_VIN]=byte(correction);
      int16_t delta=getAdjustValue(I2C_CONF_ADJ_VIN);
      assert(delta==10*correction);
      uint16_t measured=adjusted(scaledAdc(0,62700),delta);
      int64_t exact=62700L*adc+int64_t(delta)*1023;
      for (int threshold=1;threshold<255;++threshold) {
        // Millivolt quantization never delays a low-voltage shutdown. Strict
        // greater-than recovery may be conservative by less than one mV.
        assert((measured<threshold*100)==(exact<int64_t(threshold)*100*1023));
        if (measured>threshold*100) assert(exact>int64_t(threshold)*100*1023);
      }
    }
  }
  for (int t=-128;t<128;++t) {
    char expected=0;
    if (t<26) expected=(t-26)*0.126728111f;
    else if (t>32 && t<=42) expected=(t-32)*-0.092165899f;
    else if (t>42) expected=-0.921658986f+(t-42)*-0.276497696f;
    for (int offset=0;offset<256;++offset) {
      i2cReg[I2C_CONF_RTC_ENABLE_TC]=1;
      i2cReg[I2C_CONF_RTC_OFFSET]=offset;
      skipAdjustRtcCount=254; temperature=t;
      adjustRTCIfNeeded();
      assert(lastOffset==value2Offset(offset2Value(offset)+expected));
    }
  }
  // A failed LM75B read leaves the RTC offset alone; without temperature
  // compensation the configured offset is still written.
  temperatureRead=false;
  for (byte tc=0; tc<2; ++tc) {
    i2cReg[I2C_CONF_RTC_ENABLE_TC]=tc;
    i2cReg[I2C_CONF_RTC_OFFSET]=0x05;
    lastOffset=0xAA; skipAdjustRtcCount=254;
    adjustRTCIfNeeded();
    assert(skipAdjustRtcCount==0);
    assert(lastOffset==(tc ? 0xAA : 0x05));
  }
}
"""


class NumericProfile(unittest.TestCase):
    def test_adc_thresholds_and_all_temperature_offsets(self):
        for variant in ("WittyPi4", "WittyPi4_L3V7"):
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as d:
                source = (ROOT / variant / (variant + ".ino")).read_text()
                defines = "\n".join(re.findall(
                    r"^#define (?:I2C_\w+|ADDRESS_\w+)\s+[^\n]+", source, re.MULTILINE))
                signatures = ("uint16_t adjusted(", "uint16_t scaledAdc(",
                    "int16_t getAdjustValue(", "char offset2Value(",
                    "byte value2Offset(", "void adjustRTCIfNeeded()")
                cpp = Path(d) / "numeric.cpp"
                cpp.write_text("#include <initializer_list>\n" + defines + "\n" + PREFIX +
                               "\n".join(extract(source, s) for s in signatures) + SCENARIOS)
                binary = Path(d) / "numeric"
                subprocess.run([*shlex.split(os.environ.get("CXX", "c++")), "-std=c++17",
                    "-fsigned-char", "-O2", "-Wall", "-Wextra", "-Werror", str(cpp),
                    "-o", str(binary)], check=True)
                subprocess.run([str(binary)], check=True)

    def test_real_menus_roundtrip_every_signed_correction_through_mcu(self):
        menus = (ROOT.parents[1] / "install/wittypi_software",
                 ROOT.parent / "Software/wittypi")
        for menu in menus:
            functions = "\n".join(extract((menu / "wittyPi.sh").read_text(), name + "()")
                                  for name in ("set_vin_adjustment", "set_vout_adjustment",
                                               "set_iout_adjustment", "other_settings"))
            functions += "\n" + extract((menu / "utilities.sh").read_text(), "calc()")
            program = functions + r"""
declare -A registers
I2C_BUS=1 I2C_MC_ADDRESS=8
I2C_CONF_ADJ_VIN=24 I2C_CONF_ADJ_VOUT=25 I2C_CONF_ADJ_IOUT=26
firmwareRev=0
log() { :; }
sleep() { :; }
i2c_write() { registers[$3]=$4; }
i2c_read() { echo "${registers[$3]:-0}"; }
hex2dec() { printf '%d' "$1"; }
for ((correction=-127; correction<=127; ++correction)); do
  value=$(awk "BEGIN {printf \"%.2f\", $correction/100}")
  for channel in vin vout iout; do
    set_${channel}_adjustment <<< "$value" > /dev/null
  done
  printf 'WIRE %d %d %d %d\n' "$correction" "${registers[24]}" "${registers[25]}" "${registers[26]}"
  printf 'DISPLAY %d\n' "$correction"
  other_settings <<< "" 
done
"""
            # Give unrelated menu reads one ordinary register, rather than
            # letting empty shell keys obscure the producer/consumer boundary.
            names = set(re.findall(r"\$(I2C_CONF_\w+)", functions))
            defaults = "\n".join(f"{name}=1" for name in names if name not in
                                 {"I2C_CONF_ADJ_VIN", "I2C_CONF_ADJ_VOUT", "I2C_CONF_ADJ_IOUT"})
            program = defaults + "\n" + program
            result = subprocess.run(["bash"], input=program, capture_output=True, text=True,
                                    timeout=60, env={**os.environ, "LC_ALL": "C"})
            self.assertEqual(result.returncode, 0, result.stderr)
            wire = re.findall(r"^WIRE (-?\d+) (\d+) (\d+) (\d+)$", result.stdout, re.M)
            self.assertEqual(len(wire), 255)
            for variant in ("WittyPi4", "WittyPi4_L3V7"):
                with self.subTest(menu=menu, variant=variant), tempfile.TemporaryDirectory() as d:
                    source = (ROOT / variant / (variant + ".ino")).read_text()
                    oracle = Path(d) / "oracle.cpp"
                    oracle.write_text(
                        "#include <cstdio>\n#include <cstdint>\nusing byte=unsigned char;\n"
                        "byte i2cReg[50];\n" + extract(source, "int16_t getAdjustValue(") + r"""
int main() {
  int requested, vin, vout, iout;
  while (std::scanf("%d %d %d %d", &requested, &vin, &vout, &iout)==4) {
    for (int encoded : {vin, vout, iout}) {
      i2cReg[24]=encoded;
      std::printf("%d\n", getAdjustValue(24));
    }
  }
}
""")
                    # The initializer-list is an explicit native language dependency.
                    compiler = [*shlex.split(os.environ.get("CXX", "c++")), "-std=c++17",
                                "-fsigned-char", "-include", "initializer_list",
                                str(oracle), "-o", str(Path(d) / "oracle")]
                    subprocess.run(compiler, check=True, capture_output=True, text=True)
                    applied = subprocess.run([str(Path(d) / "oracle")],
                        input="\n".join(" ".join(row) for row in wire), capture_output=True,
                        text=True, check=True)
                    self.assertEqual([int(value) for value in applied.stdout.split()],
                                     [correction * 10 for correction in range(-127, 128)
                                      for _ in range(3)])
            displays = re.split(r"^DISPLAY -?\d+\n", result.stdout, flags=re.M)[1:]
            for correction, display in zip(range(-127, 128), displays):
                for channel, unit in (("Vin", "V"), ("Vout", "V"), ("Iout", "A")):
                    self.assertIn(f"{channel} adjustment [{correction / 100:.2f}{unit}]", display)


if __name__ == "__main__":
    unittest.main()
