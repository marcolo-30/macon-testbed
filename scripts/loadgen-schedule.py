#!/usr/bin/env python3
"""Build a k6 ramping-arrival-rate schedule from a load profile and a seed.

Same profile + same seed -> byte-identical schedule (replicable runs).
Different seeds -> different draws of the profile's parameter ranges.

Profile (loadgen/profiles/<name>.json):
  {"description": "...", "start_rate": 5, "max_rate": 60, "cycles": 1,
   "resolution_s": 5, "cpu_ms": {"mean": 50, "jitter": 0.0},
   "segments": [{"type": "...", ...}, ...]}

Any numeric segment parameter may be a [min, max] range, drawn per cycle.
Segment types (rates in req/s, times in s):
  hold   {duration, rate?}            jump to `rate` (if given) and stay
  ramp   {to, duration}               linear change from the current rate
  spike  {peak, rise, hold, fall}     up to `peak` and back to the current rate
  sine   {base, amplitude, period, cycles}
  onoff  {low, high, on, off, cycles} square wave
  walk   {mean, sigma, duration, step?, theta?}  mean-reverting random walk
"""
import argparse
import json
import math
import os
import random
import sys


def draw(rng, value):
    """A [min, max] range is drawn uniformly; anything else is used as is."""
    if isinstance(value, list):
        lo, hi = value
        return rng.uniform(lo, hi)
    return value


class Builder:
    def __init__(self, start_rate, max_rate, resolution):
        self.stages = []
        self.rate = float(start_rate)
        self.max_rate = float(max_rate)
        self.resolution = resolution

    def stage(self, target, duration):
        target = min(max(target, 0.0), self.max_rate)
        duration = max(1, int(round(duration)))
        self.stages.append({"target": int(round(target)), "duration": f"{duration}s"})
        self.rate = target

    def jump(self, target):
        self.stage(target, 1)


def build(profile, seed):
    rng = random.Random(seed)
    res = int(profile.get("resolution_s", 5))
    b = Builder(profile.get("start_rate", 5), profile.get("max_rate", 60), res)

    for _ in range(int(profile.get("cycles", 1))):
        for seg in profile["segments"]:
            p = {k: draw(rng, v) for k, v in seg.items() if k != "type"}
            kind = seg["type"]
            if kind == "hold":
                if "rate" in p:
                    b.jump(p["rate"])
                    p["duration"] -= 1
                b.stage(b.rate, p["duration"])
            elif kind == "ramp":
                b.stage(p["to"], p["duration"])
            elif kind == "spike":
                back = b.rate
                b.stage(p["peak"], p["rise"])
                b.stage(p["peak"], p["hold"])
                b.stage(back, p["fall"])
            elif kind == "sine":
                total = p["period"] * int(round(p["cycles"]))
                b.stage(p["base"], res)
                t = res
                while t <= total:
                    b.stage(p["base"] + p["amplitude"] * math.sin(2 * math.pi * t / p["period"]), res)
                    t += res
            elif kind == "onoff":
                for _ in range(int(round(p["cycles"]))):
                    b.jump(p["high"])
                    b.stage(p["high"], p["on"] - 1)
                    b.jump(p["low"])
                    b.stage(p["low"], p["off"] - 1)
            elif kind == "walk":
                step = p.get("step", res)
                theta = p.get("theta", 0.2)
                x = b.rate
                t = 0
                while t < p["duration"]:
                    x += theta * (p["mean"] - x) + p["sigma"] * rng.gauss(0, 1)
                    x = min(max(x, 0.0), b.max_rate)
                    b.stage(x, step)
                    t += step
            else:
                sys.exit(f"unknown segment type: {kind}")

    seconds = sum(int(s["duration"][:-1]) for s in b.stages)
    return {
        "profile": profile["name"],
        "seed": seed,
        "description": profile.get("description", ""),
        "start_rate": int(round(profile.get("start_rate", 5))),
        "cpu_ms": profile.get("cpu_ms", {"mean": 50, "jitter": 0.0}),
        "duration_s": seconds,
        "peak_rate": max(s["target"] for s in b.stages),
        "stages": b.stages,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--profile", required=True, help="profile name in loadgen/profiles/")
    ap.add_argument("--seed", type=int, required=True)
    args = ap.parse_args()
    path = os.path.join(os.path.dirname(__file__), "..", "loadgen", "profiles", f"{args.profile}.json")
    if not os.path.exists(path):
        sys.exit(f"profile not found: loadgen/profiles/{args.profile}.json")
    with open(path, encoding="utf-8") as f:
        profile = json.load(f)
    profile["name"] = args.profile
    json.dump(build(profile, args.seed), sys.stdout, indent=1)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
