"""Run selected collectors in order, continuing after independent failures."""
import sys
import time

from . import parser, sync_anilist, sync_bangumi, sync_jikan


COLLECTORS = {"anilist": sync_anilist.run, "bangumi": sync_bangumi.run, "jikan": sync_jikan.run}


def main(argv=None):
    p = parser()
    p.add_argument("--only", default=",".join(COLLECTORS))
    args = p.parse_args(argv)
    selected = dict.fromkeys(name.strip() for name in args.only.split(","))
    if not selected.keys() <= COLLECTORS.keys():
        p.error("--only accepts comma-separated anilist,bangumi,jikan")
    failed = []
    start = time.monotonic()
    for name in selected:
        step = time.monotonic()
        try:
            if COLLECTORS[name](args):
                failed.append(name)
        except Exception as exc:
            failed.append(name)
            print(f"[{name}] coverage=unknown elapsed={time.monotonic()-step:.1f}s "
                  f"{type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
    print(f"total={time.monotonic()-start:.1f}s failed={','.join(failed) or 'none'}")
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())
