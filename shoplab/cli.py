"""Run from the checkout with python -m shoplab.cli."""

import argparse

from . import runtime
from .seed import PLAN, SCALES, seed, warmup
from .verify import counts, verify
from .workload import PROFILES


def status():
    for name, port in (("MySQL", runtime.MYSQL), ("Redis", runtime.REDIS)):
        if not runtime.online(port):
            print(name, port, "stopped")
            continue
        runtime.check(port)
        print(name, port, "online")
        if port == runtime.MYSQL:
            with runtime.connect("shop_app") as db, db.cursor() as c:
                print(counts(c))
        else:
            print(
                "Cached products:",
                sum(1 for _ in runtime.cache().scan_iter("shoplab:product:*", count=500)),
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    from .experiments import SCENARIOS

    commands.add_parser("console", help="Isolated interactive ShopLab on 127.0.0.1:28000")
    evaluate = commands.add_parser(
        "evaluate", help="Repeated end-to-end diagnostics in a disposable lab"
    )
    evaluate.add_argument("--scenario", choices=[*SCENARIOS, "all"], default="all")
    evaluate.add_argument("--rounds", type=int, choices=range(1, 6), default=1)
    evaluate.add_argument("--duration", type=int, default=4)

    experiment = commands.add_parser("experiment", help="Temporary isolated Windows fault lab")
    experiment.add_argument("--scenario", choices=[*SCENARIOS, "all"], required=True)
    experiment.add_argument("--duration", type=int, default=30)
    experiment.add_argument(
        "--workbench",
        action="store_true",
        help="Serve DBPilot on 127.0.0.1:28000 during the experiment",
    )
    experiment.add_argument("--recovery", type=int, default=10)
    serve = commands.add_parser("serve")
    serve.add_argument("--pool-size", type=int, choices=range(1, 51), default=10)
    load = commands.add_parser("load", help="Run local HTTP traffic. Writes real lab orders.")
    load.add_argument("--scenario", choices=PROFILES, default="normal")
    load.add_argument("--concurrency", type=int)
    load.add_argument("--duration", type=int)
    load.add_argument("--rps", type=int, default=100)
    load.add_argument("--seed", type=int, default=42)
    for name in ("init", "start", "stop", "status", "verify", "warmup"):
        commands.add_parser(name)
    generate = commands.add_parser("seed")
    generate.add_argument("--scale", choices=SCALES, default="small")
    generate.add_argument("--seed", type=int, default=42)
    reset = commands.add_parser("reset", help="Delete ShopLab business records and cached products")
    reset.add_argument("--confirm", choices=["shoplab"], required=True)
    args = parser.parse_args()
    if args.command in ("console", "evaluate"):
        from .experiments import run

        if args.command == "evaluate" and not 4 <= args.duration <= 30:
            parser.error("duration 4..30 seconds")
        run(args)
    elif args.command == "experiment":
        from .experiments import run

        if not (4 <= args.duration <= 120 and 0 <= args.recovery <= 120):
            parser.error("duration 4..120 seconds, recovery 0..120 seconds")
        run(args)
    elif args.command == "serve":
        import uvicorn

        from .main import create_app

        uvicorn.run(create_app(args.pool_size), host=runtime.HOST, port=18081, access_log=False)
    elif args.command == "load":
        import asyncio

        import httpx

        from .workload import run

        try:
            asyncio.run(run(args))
        except KeyboardInterrupt:
            print("Stopped")
        except ValueError as e:
            parser.error(str(e))
        except (httpx.HTTPError, RuntimeError):
            parser.error("Start a seeded local ShopLab service first: python -m shoplab.cli serve")
    elif args.command == "seed":
        seed(args.scale, args.seed)
    elif args.command == "warmup":
        print("Cached products:", warmup())
    elif args.command == "verify":
        verify()
    elif args.command == "reset":
        if not PLAN.exists():
            parser.error("No ShopLab seed manifest")
        from .seed import reset_data

        reset_data()
    elif args.command == "stop":
        runtime.stop()
    else:
        if args.command == "init":
            runtime.init()
        elif args.command == "start":
            runtime.start()
        status()


if __name__ == "__main__":
    main()
