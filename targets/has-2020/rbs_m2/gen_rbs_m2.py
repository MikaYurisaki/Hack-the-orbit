#!/usr/bin/env python3
"""rbs_m2 附件生成器：按官方 generator 逻辑产出 signal_0..2.bin，打包为 zip。

官方 generator 用 GNU Radio 3.8 流图合成两路舵机 PWM 侧信道（方位/俯仰）的
dBm 风格浮点采样，再由 solver 从脉冲峰对恢复占空比。本文件保留官方
randomize_challenge / orbit / antenna_control 计算（与 challenge.py 完全同源），
仅把 GNU Radio 流图换成等价的纯 numpy 合成：

  - 每个观测秒 102400 个采样点（2048 点 × 50 个 PWM 周期）；
  - 每个周期内 duty 比例处放置一对脉冲峰（周期起点 & 占空比脉宽处），
    峰对间距 / 周期 = duty cycle ∈ [0.05, 0.35]；
  - 立体声 float32 交错 (az, el)，底噪恒定 -90（低于 solver 的 -60 阈值），
    不产生假峰；相比官方高斯底噪去除随机噪声，使附件可压缩到约 1MB 内。

环境变量：SEED（十进制字符串）、HAS_RBS_OUT（输出 zip 路径）。
"""
import os
import sys
import zipfile

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from randomize_challenge import RandomChallengeFactory  # noqa: E402
from orbit import SatelliteObserver  # noqa: E402
from antenna_control import AntennaController  # noqa: E402

MAX_DUTY_PERCENT = 0.35
MIN_DUTY_PERCENT = 0.05
OBSERVATION_TIME = 120
WAIT_SEC = 1

SAMPLE_RATE = 50 * 2048
PERIOD = 2048
N_SAMPLES = SAMPLE_RATE  # 每秒输出 102400 个复采样（az, el）
BASE_DBM = -90.0
PEAK_DBM = 20.0
NOISE_SIGMA = 0.0  # 官方为 0.06*36；置零后底噪恒定低于 -60 阈值，zip 可高倍压缩且不影响求解


def make_observations(challenge, tle_file, satellite_index):
    """与官方 signal_generator.make_observations 相同的占空比序列。"""
    observations = []
    observer = SatelliteObserver.from_strings(
        challenge.groundstation_location.longitude,
        challenge.groundstation_location.latitude,
        challenge.satellites[satellite_index].name,
        tle_file,
    )
    antenna = AntennaController(motion_restrict=False, simulate=True)

    for i in range(1, OBSERVATION_TIME + 1):
        current_time = challenge.observation_time + (i - 1) * WAIT_SEC
        altitude, azimuth, distance = observer.altAzDist_at(current_time)
        visible = observer.above_horizon(current_time)
        if visible:
            antenna.set_azimuth(azimuth)
            antenna.set_elevation(altitude)
        else:
            antenna.set_azimuth(0)
            antenna.set_elevation(0)
        az_duty, el_duty = antenna.get_duty_cycles()

        def int_duty_to_percent(duty, servo):
            return round(
                ((float(duty) - servo._min_duty) / servo._duty_range)
                * (MAX_DUTY_PERCENT - MIN_DUTY_PERCENT) + MIN_DUTY_PERCENT,
                4,
            )

        observations.append((
            current_time,
            int_duty_to_percent(az_duty, antenna.azimuth_servo),
            int_duty_to_percent(el_duty, antenna.elevation_servo),
        ))
    return observations


def synth_channel(duty_cycle, rng):
    """合成单路 PWM 侧信道：每周期一对峰，间距 = duty * PERIOD。"""
    if NOISE_SIGMA > 0:
        out = (BASE_DBM + rng.normal(0.0, NOISE_SIGMA, N_SAMPLES)).astype(np.float32)
    else:
        out = np.full(N_SAMPLES, BASE_DBM, dtype=np.float32)
    width = int(round(float(duty_cycle) * PERIOD))
    width = max(1, min(PERIOD - 2, width))
    start = 4
    for k in range(N_SAMPLES // PERIOD):
        p1 = k * PERIOD + start
        p2 = p1 + width
        if p2 < N_SAMPLES:
            out[p1] = PEAK_DBM
            out[p2] = PEAK_DBM
    return out


def synth_channel_pair(az_duty_cycles, el_duty_cycles, noise_seed):
    """把 120 个观测秒拼成官方格式的 interleaved float32 (az, el)。"""
    n_obs = len(az_duty_cycles)
    data = np.empty((n_obs * N_SAMPLES, 2), dtype=np.float32)
    rng_az = np.random.RandomState(noise_seed & 0x7FFFFFFF)
    rng_el = np.random.RandomState((noise_seed * 2) & 0x7FFFFFFF)
    for idx in range(n_obs):
        az = synth_channel(az_duty_cycles[idx], rng_az)
        el = synth_channel(el_duty_cycles[idx], rng_el)
        sl = slice(idx * N_SAMPLES, (idx + 1) * N_SAMPLES)
        data[sl, 0] = az
        data[sl, 1] = el
    return data.tobytes()


def main():
    seed = int(os.environ["SEED"])
    out_path = os.environ["HAS_RBS_OUT"]
    tle_file = os.environ.get("HAS_TLE_FILE", os.path.join(HERE, "active.txt"))
    ground_file = os.environ.get("HAS_GS_FILE", os.path.join(HERE, "worldcities_agg.csv"))

    rcf = RandomChallengeFactory(tle_file, ground_file)
    num_sats = 2  # 与 challenge.py NUM_CHALLENGE_SATS 一致
    challenge = rcf.create_random_challenge(seed >> 2, num_sats=num_sats)

    tmp_dir = out_path + ".d"
    os.makedirs(tmp_dir, exist_ok=True)
    try:
        with zipfile.ZipFile(out_path + ".tmp", "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for i in range(num_sats):
                obs = make_observations(challenge, tle_file, i)
                az_dc = [o[1] for o in obs]
                el_dc = [o[2] for o in obs]
                print(f"[gen_rbs_m2] signal_{i}.bin az {az_dc[0]:.2%}->{az_dc[-1]:.2%} el {el_dc[0]:.2%}->{el_dc[-1]:.2%}",
                      file=sys.stderr, flush=True)
                blob = synth_channel_pair(az_dc, el_dc, seed + i)
                zf.writestr(f"signal_{i}.bin", blob)
        os.replace(out_path + ".tmp", out_path)
    finally:
        try:
            os.rmdir(tmp_dir)
        except OSError:
            pass


if __name__ == "__main__":
    main()
