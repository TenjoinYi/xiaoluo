#!/usr/bin/env python3
"""小洛「要不要说话」策略回归测试。

思路来自 build-your-own-x → AI Model → Building an LLM evaluation harness：
把「关心是否恰当」这种拍脑袋的判断，变成一组可重复运行的用例。
policy.decide() 是纯规则、零 LLM，所以这个 harness 跑一次 0.05 秒、0 成本。

用法：
    python3 runner.py            # 跑全部用例
    python3 runner.py -v         # 显示每条判断的 reason
    python3 runner.py --json     # 机器可读输出
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, "/root/xiaoluo")

from assist import policy  # noqa: E402

CASES = Path(__file__).with_name("cases.json")


def run_one(case):
    env = case.get("env", {})
    avail = env.get("available", [True, "ok"])
    alive = env.get("alive_hours")
    recent = bool(env.get("recent"))

    # 全部打桩：不碰真实状态文件、不发网络请求
    policy.send.available = lambda: (avail[0], avail[1])
    policy.send.last_success_hours = lambda: alive
    policy._recent_attempt = lambda trig, secs: recent

    try:
        got = policy.decide(dict(case["sig"]))
    except Exception as e:  # 策略本身崩了也算失败
        return {"case": case, "pass": False, "error": "%s: %s" % (type(e).__name__, e),
                "got": [], "got_kinds": []}

    kinds = [d["kind"] for d in got]
    exp = case["expect"]
    ok = (len(got) == exp["count"]) and (kinds == exp["kinds"])
    return {"case": case, "pass": ok, "got": got, "got_kinds": kinds, "error": None}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    cases = json.loads(CASES.read_text(encoding="utf-8"))
    results = [run_one(c) for c in cases]
    passed = sum(1 for r in results if r["pass"])

    if args.json:
        print(json.dumps({
            "total": len(results), "passed": passed,
            "failed": [r["case"]["id"] for r in results if not r["pass"]],
            "rows": [{"id": r["case"]["id"], "pass": r["pass"],
                      "want": r["case"]["expect"]["kinds"], "got": r["got_kinds"]}
                     for r in results],
        }, ensure_ascii=False, indent=1))
        return 0 if passed == len(results) else 1

    print("策略回归测试  %d/%d 通过\n" % (passed, len(results)))
    for r in results:
        mark = "PASS" if r["pass"] else "FAIL"
        c = r["case"]
        print("[%s] %-22s %s" % (mark, c["id"], c["desc"]))
        if not r["pass"]:
            print("      期望 %s → 实际 %s" % (c["expect"]["kinds"], r["got_kinds"]))
            if r["error"]:
                print("      异常 %s" % r["error"])
        elif args.verbose:
            for d in r["got"]:
                print("      ↳ %s score=%.2f %s" % (d["kind"], d["score"], d["reason"]))
    print("\n%s" % ("全部通过" if passed == len(results) else "有 %d 条不符合预期" % (len(results) - passed)))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
