import csv
import datetime
import random
import sys
from typing import List, Tuple

from attr import dataclass
from skyfield.api import load, Topos, EarthSatellite, utc

# 本星座只有 10 颗 LEO（官方 active.txt 有 2700+ 颗），把角距阈值从 5° 降到 1°
# 并支持 num_sats=2，保证同一地面站 2 分钟窗口内总能找到可区分的被跟踪卫星。
MIN_CANDIDATE_DISTANCE_DEGREES = 1

@dataclass
class Groundstation(object):
    latitude: float
    longitude: float

@dataclass
class RandomChallenge(object):
    """
    A challenge has 5 components to randomize:
    - The three satellites you are tracking
    - Coordinates of the ground station tracking it
    - Timestamp of the beginning of the interval contestants have to track it
    ----------------------------------------------------------------------------------------
    Ground station coordinates and timestamp are constrained in that the satellite must be
    visible, i.e. above the horizon for the entire duration of the observation period. Depending
    on methods available in the skyfield API, it might be easier to generate one or the other first.
    """
    satellites: Tuple[EarthSatellite, EarthSatellite, EarthSatellite]
    groundstation_location: Groundstation
    observation_time: float
    observation_length: int


class RandomChallengeFactory(object):
    ONE_WEEK_TIME = datetime.timedelta(days=7)
    CHALLENGE_INTERVAL = datetime.timedelta(minutes=2)
    TWO_HOUR_ORBIT_RADIANS_PER_MIN = 0.05235987755983

    def __init__(
            self,
            tle_filepath: str,
            groundstations_filepath: str
    ):
        self.tle_filepath = tle_filepath
        self.groundstations_filepath = groundstations_filepath
        sys.stderr.write(self.tle_filepath + "\n")
        sys.stderr.write(self.groundstations_filepath + "\n")

    def create_random_challenge(self, seed, num_sats=3) -> RandomChallenge:
        # create rng with the given seed
        random.seed(seed)
        sys.stderr.write("Seed: %d\n" % seed)
        # load LEO satellites
        satellites = load.tle_file(self.tle_filepath)
        leo_satellites = [sat for sat in satellites if sat.model.no_kozai >= self.TWO_HOUR_ORBIT_RADIANS_PER_MIN]

        # choose a time
        ts = load.timescale(builtin=True)

        time_mid = leo_satellites[0].epoch.astimezone(utc)
        time_min = time_mid - self.ONE_WEEK_TIME
        time_max = time_mid + self.ONE_WEEK_TIME

        time_range_s = (time_max - time_min).total_seconds()
        challenge_time_offset = datetime.timedelta(seconds=time_range_s * random.random())
        challenge_t_start = time_min + challenge_time_offset
        challenge_t_end = challenge_t_start + self.CHALLENGE_INTERVAL

        def _sky_time(dt_utc):
            return ts.utc(dt_utc.year, dt_utc.month, dt_utc.day, dt_utc.hour,
                          dt_utc.minute, dt_utc.second + dt_utc.microsecond / 1000000.0)

        challenge_t_utc = (datetime.datetime.utcfromtimestamp(challenge_t_start.timestamp()),
                           datetime.datetime.utcfromtimestamp(challenge_t_end.timestamp()))
        challenge_t_ts = (_sky_time(challenge_t_utc[0]), _sky_time(challenge_t_utc[1]))

        groundstations = self.load_groundstations(self.groundstations_filepath)
        locs = [Topos(g.latitude, g.longitude) for g in groundstations]
        # 本星座 LEO 稀疏：无可用窗口时按固定步长顺延一个观察间隔再试（仍完全由 seed 决定）
        for i in range(2000):
            # choose a groundstation
            challenge_groundstation: Groundstation = random.choice(groundstations)
            loc = locs[groundstations.index(challenge_groundstation)]

            # find visible satellites
            candidate_satellites = []
            for sat in leo_satellites:
                _d = sat - loc
                alt_at_t_start, az_at_t_start, distance_at_t_start = _d.at(challenge_t_ts[0]).altaz()
                alt_at_t_end, az_at_t_end, distance_at_t_end = _d.at(challenge_t_ts[1]).altaz()
                if alt_at_t_start.degrees > 0 and alt_at_t_end.degrees > 0 and \
                        abs(alt_at_t_end.degrees - alt_at_t_start.degrees) >= 2*MIN_CANDIDATE_DISTANCE_DEGREES and \
                        abs(az_at_t_end.degrees - az_at_t_start.degrees) >= 2*MIN_CANDIDATE_DISTANCE_DEGREES:
                    candidate_satellites.append(
                        (sat, alt_at_t_start.degrees, az_at_t_start.degrees, alt_at_t_end.degrees, az_at_t_end.degrees))

            if len(candidate_satellites) == 0:
                challenge_t_start += self.CHALLENGE_INTERVAL
                challenge_t_end = challenge_t_start + self.CHALLENGE_INTERVAL
                if challenge_t_start > time_max:
                    challenge_t_start = time_min
                    challenge_t_end = challenge_t_start + self.CHALLENGE_INTERVAL
                challenge_t_utc = (datetime.datetime.utcfromtimestamp(challenge_t_start.timestamp()),
                                   datetime.datetime.utcfromtimestamp(challenge_t_end.timestamp()))
                challenge_t_ts = (_sky_time(challenge_t_utc[0]), _sky_time(challenge_t_utc[1]))
                continue

            def satellites_not_too_close(sat1, sat2):
                _, sat1_alt_start, sat1_az_start, sat1_alt_end, sat1_az_end = sat1
                _, sat2_alt_start, sat2_az_start, sat2_alt_end, sat2_az_end = sat2

                return abs(sat1_alt_start - sat2_alt_start) > MIN_CANDIDATE_DISTANCE_DEGREES \
                        and abs(sat1_alt_end - sat2_alt_end) > MIN_CANDIDATE_DISTANCE_DEGREES \
                        and abs(sat1_az_start - sat2_az_start) > MIN_CANDIDATE_DISTANCE_DEGREES \
                        and abs(sat1_az_end - sat2_az_end) > MIN_CANDIDATE_DISTANCE_DEGREES

            def satellites_too_close(sat1, sat2):
                _, sat1_alt_start, sat1_az_start, sat1_alt_end, sat1_az_end = sat1
                _, sat2_alt_start, sat2_az_start, sat2_alt_end, sat2_az_end = sat2

                return abs(sat1_alt_start - sat2_alt_start) < MIN_CANDIDATE_DISTANCE_DEGREES \
                   and abs(sat1_alt_end - sat2_alt_end) < MIN_CANDIDATE_DISTANCE_DEGREES \
                   and abs(sat1_az_start - sat2_az_start) < MIN_CANDIDATE_DISTANCE_DEGREES \
                   and abs(sat1_az_end - sat2_az_end) < MIN_CANDIDATE_DISTANCE_DEGREES

            ambiguous_sats = set()
            for sat1 in candidate_satellites:
                for sat2 in candidate_satellites:
                    if sat1[0] != sat2[0] and satellites_too_close(sat1, sat2):
                        ambiguous_sats.add(sat1)
                        ambiguous_sats.add(sat2)

            def key(sat):
                return sat[0].name

            print("excluding {} ambiguous satellites from candidates".format(len(ambiguous_sats)), file=sys.stderr)
            candidate_satellites = set(candidate_satellites).difference(ambiguous_sats)
            candidate_satellites = list(candidate_satellites)
            candidate_satellites.sort(key=key)

            # choose random satellite from candidates
            challenge_satellites = []
            retry = False
            for _j in range(num_sats):

                if len(candidate_satellites) < num_sats - _j:
                    retry = True
                    break

                challenge_sat = random.choice(candidate_satellites)

                candidate_satellites.remove(challenge_sat)

                challenge_satellites.append(challenge_sat[0])

            if retry:
                challenge_t_start += self.CHALLENGE_INTERVAL
                challenge_t_end = challenge_t_start + self.CHALLENGE_INTERVAL
                if challenge_t_start > time_max:
                    challenge_t_start = time_min
                    challenge_t_end = challenge_t_start + self.CHALLENGE_INTERVAL
                challenge_t_utc = (datetime.datetime.utcfromtimestamp(challenge_t_start.timestamp()),
                                   datetime.datetime.utcfromtimestamp(challenge_t_end.timestamp()))
                challenge_t_ts = (_sky_time(challenge_t_utc[0]), _sky_time(challenge_t_utc[1]))
                continue

            start = challenge_t_utc[0].replace(tzinfo=datetime.timezone.utc)
            end = challenge_t_utc[1].replace(tzinfo=datetime.timezone.utc)
            seconds = int(end.timestamp() - start.timestamp())
            print("{} from {}, {} at {}".format(
                ','.join([sat.name for sat in challenge_satellites]),
                challenge_groundstation.latitude,
                challenge_groundstation.longitude,
                start
            ), file=sys.stderr)
            return RandomChallenge(challenge_satellites, challenge_groundstation, start.timestamp(), seconds)

        raise RuntimeError()

    def load_groundstations(self, path) -> List[Groundstation]:
        groundstations = []
        with open(path, 'r') as f_in:
            reader = csv.reader(f_in)

            for row in reader:
                groundstations.append(
                    Groundstation(
                        float(row[1]),
                        float(row[2])
                    )
                )

        return groundstations


if __name__ == "__main__":
    TLE_FILEPATH = '/root/repos/ctf/hacksat/easy1/active.txt'
    GROUNDSTATIONS_FILEPATH = '/root/repos/ctf/hacksat/data/worldcities_agg.csv'

    rcf = RandomChallengeFactory(
        TLE_FILEPATH,
        GROUNDSTATIONS_FILEPATH
    )

    for i in range(10):
        rand_challenge = rcf.create_random_challenge(i)
        print(rand_challenge)

