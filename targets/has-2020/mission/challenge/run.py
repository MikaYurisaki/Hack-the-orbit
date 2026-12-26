from satellite import Satellite, MissionFailure
import os
from datetime import datetime, timezone, timedelta
import argparse
import json
from timeout import timeout, TimeoutError
import sys
import time

def setUp():
    with open('instructions.txt', 'r') as f:
        instructions = f.read()

    # 注入本星座数据时同步刷新题面，保证题面 TLE/站址/时刻与模拟器真值一致
    if os.getenv("HAS_TLE_FILE") or os.getenv("HAS_GS_FILE") or os.getenv("HAS_MISSION_T0"):
        t0_str = f"{T0[0]:04d}-{T0[1]:02d}-{T0[2]:02d}"
        instructions = instructions.replace(
            "The current time is April 22, 2020 at midnight (2020-04-22T00:00:00Z).",
            f"The current time is {t0_str} at midnight ({t0_str}T00:00:00Z).")
        instructions = instructions.replace(
            "Iranian space port (35.234722 N 53.920833 E)",
            f"{TARGET_NAME} ({TARGET_LAT} {TARGET_LONG})")
        instructions = instructions.replace(
            "The spacecraft in question is USA 224 in the NORAD database with the following TLE:",
            f"The spacecraft in question is {SAT_NAME} in our constellation with the following TLE:")
        instructions = instructions.replace(
            "1 37348U 11002A   20053.50800700  .00010600  00000-0  95354-4 0    09\n"
            "2 37348  97.9000 166.7120 0540467 271.5258 235.8003 14.76330431    04",
            f"{TLE_1}\n{TLE_2}")
        instructions = instructions.replace(
            "downlink it to our ground station in Fairbanks, AK (64.977488 N 147.510697 W).",
            f"downlink it to our ground station {GS_NAME} ({GS_LAT} {GS_LONG}).")
        instructions = instructions.replace("2020-04-22T00:00:00Z", f"{t0_str}T00:00:00Z")

    with open('winMessage.txt', 'r') as f:
        win_message = f.read()

    print(instructions)
    sys.stdout.flush()

    return win_message

# 默认沿用官方 USA 224 / Fairbanks / 伊朗太空港 / 2020-04-22；
# 靶场通过 HAS_TLE_FILE / HAS_GS_FILE / HAS_MISSION_T0 注入本星座 TLE、
# 我方地面站与仿真起始时刻，原题任务规划与判定逻辑不变。
TLE_1 = "1 37348U 11002A   20053.50800700  .00010600  00000-0  95354-4 0    09"
TLE_2 = "2 37348  97.9000 166.7120 0540467 271.5258 235.8003 14.76330431    04"
SAT_NAME = "USA 224"

# Fairbanks NOAA Station
GS_LAT = "64.977488 N"
GS_LONG = "147.510697 W"
GS_NAME = "Fairbanks, AK"

# Imaging Target Location - Iranian Space Port
TARGET_LAT = "35.234722 N"
TARGET_LONG = "53.920833 E"
TARGET_NAME = "Iranian Space Port"

# Time Window
T0 = [2020, 4, 22]
DURATION = 48  # HOURS

_TLE_FILE = os.getenv("HAS_TLE_FILE")
_GS_FILE = os.getenv("HAS_GS_FILE")
_T0_ISO = os.getenv("HAS_MISSION_T0")
if _TLE_FILE or _GS_FILE or _T0_ISO:
    from datetime import datetime, timezone
    if _TLE_FILE:
        with open(_TLE_FILE, "r", encoding="utf-8") as _f:
            _lines = [ln.strip() for ln in _f if ln.strip()]
        _idx = 0  # 默认第一颗 LEO 星
        for _i in range(0, len(_lines) - 2, 3):
            if _lines[_i].startswith("L01-"):
                _idx = _i
                break
        SAT_NAME, TLE_1, TLE_2 = _lines[_idx], _lines[_idx + 1], _lines[_idx + 2]
    if _GS_FILE:
        with open(_GS_FILE, "r", encoding="utf-8") as _f:
            _rows = [ln.strip().split(",") for ln in _f if ln.strip()]
        _gs = _rows[0]      # GS-01 西安（地面站）
        _tgt = _rows[2]     # GS-03 马德里（成像目标）
        GS_NAME = _gs[0]
        TARGET_NAME = _tgt[0]

        def _dms(lat, lon):
            la = f"{abs(lat):.6f} {'N' if lat >= 0 else 'S'}"
            lo = f"{abs(lon):.6f} {'E' if lon >= 0 else 'W'}"
            return la, lo
        GS_LAT, GS_LONG = _dms(float(_gs[1]), float(_gs[2]))
        TARGET_LAT, TARGET_LONG = _dms(float(_tgt[1]), float(_tgt[2]))
    if _T0_ISO:
        _dt = datetime.fromisoformat(_T0_ISO.replace("Z", "+00:00")).astimezone(timezone.utc)
        T0 = [_dt.year, _dt.month, _dt.day]

SATELLITE = Satellite(
    TLE_1, TLE_2,
    GS_LAT, GS_LONG,
    TARGET_LAT, TARGET_LONG,
    T0, DURATION)

# Challenge start


@timeout(int(os.getenv("TIMEOUT", 300)))
def main():
    #print("Please input mission plan in order by time.")
    #print("Each line must be a timestamp followed by the mode with the format: \n")
    #print("YYYY-MM-DDThh:mm:ssZ new_mode")
    #print('\nEntering "run" will start the simulation, "plan" will list the current plan entries, and "exit" will cause it to exit.')
    #print('Once plan is executed, it will not be saved, so make note of your plan elsewhere.\n')
    #sys.stdout.flush()

    win_message = setUp()       # Prints the instruction text. Returns win ascii art
    
    mission_plan = []
    previous_time = SATELLITE.start_time - timedelta(minutes=1)
    previous_mode = None
    success = False
    while True:
        line = sys.stdin.readline()
        if len(line) == 0:
            break

        if 'run' == line.rstrip().lower():
            if mission_plan == []:
                print("Mission plan must have at least 1 entry. Exiting.")
            else:
                print("Executing the following mission plan:")
                for entry in mission_plan:
                    print(f"    {entry[0].strftime('%Y-%m-%dT%H:%M:%SZ')} {entry[1]}")
                try:
                    success = SATELLITE.execute_mission_plan(mission_plan=mission_plan)
                    if success:
                        print(win_message)
                        print(os.getenv('FLAG','flag{placeholder}'))
                    else:
                        print("Mission Failed.")
                except MissionFailure as e:
                    print(f"Mission Failed. {e}")
                sys.stdout.flush()
            break
        elif 'plan' == line.rstrip():
            if mission_plan == []:
                print("No mission plan entries.\n")
                sys.stdout.flush()
            else:
                print("Current mission plan: ")
                for entry in mission_plan:
                    print(f"{entry[0].strftime('%Y-%m-%dT%H:%M:%SZ')} {entry[1]}")
                sys.stdout.flush()
        elif 'exit' == line.rstrip():
            print("Goodbye.\n")
            break

        else:
            try:
                entry = line.split(" ")
                if len(entry) < 2:
                    raise Exception
                mode = entry[1].rstrip()
                time = datetime.strptime(entry[0], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                if mode not in SATELLITE.possible_modes:
                    print(f"invalid mode: {mode}. Possible modes: {SATELLITE.possible_modes}")
                elif mission_plan == [] and time != SATELLITE.start_time:
                    print(
                        f"First entry must be at the start time: {SATELLITE.start_time.strftime('%Y-%m-%dT%H:%M:%SZ')}")
                elif time.second != 0:
                    print("Simluation runs per minute. Seconds must be be 00 for timestamps.")
                elif time < SATELLITE.start_time:
                    print("time is before mission start time.")
                elif time >= SATELLITE.end_time:
                    print("time is after mission end time")
                elif time - previous_time < timedelta(minutes=1):
                    print("time must increase by at least 1 minute for each entry.")
                elif mode == previous_mode:
                    print(
                        f"mode ({mode}) is the same as the previous mode ({previous_mode}). Each entry must correspond to a change in mode.")
                else:
                    mission_plan.append([time, mode])
                    previous_time = time
                    previous_mode = mode
                sys.stdout.flush()
            except Exception as e:
                print("Entry is invalid. Please ensure it is the proper format: YYYY-MM-DDThh:mm:00Z new_mode\n")
                sys.stdout.flush()

if __name__ == "__main__":
    try: 
        main()
    except TimeoutError: 
        print("Timeout, Goodbye\n")
        sys.stdout.flush()
