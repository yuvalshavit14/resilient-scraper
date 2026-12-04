"""Command line entry point: `resilient-scraper run SITE --out OUT`."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from pathlib import Path

from resilient_scraper._version import __version__
from resilient_scraper.alerts import AlertHook, StdoutAlert, WebhookAlert
from resilient_scraper.dedup import DedupStore
from resilient_scraper.exporters import open_exporter
from resilient_scraper.fetcher import FetchConfig, Fetcher
from resilient_scraper.loader import load_site
from resilient_scraper.report import RunReport
from resilient_scraper.retry import RetryPolicy
from resilient_scraper.runner import Runner

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_UNHEALTHY = 3

log = logging.getLogger("resilient_scraper")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="resilient-scraper",
        description="Run a site module: crawl, validate, dedupe, export, and alert on breakage.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="crawl a site module and export its items")
    run.add_argument("site", help="path to a site module, e.g. examples/books.py")
    run.add_argument(
        "-o",
        "--out",
        required=True,
        help="out.jsonl, out.csv, '-' for JSON Lines on stdout, or a postgresql:// URL",
    )
    run.add_argument(
        "--state",
        default=".resilient-scraper/state.db",
        help="SQLite file used to dedupe across runs (default: %(default)s)",
    )
    run.add_argument(
        "--all",
        dest="export_all",
        action="store_true",
        help="export every valid item, not only new or changed ones",
    )
    run.add_argument("--rejects", help="write items that fail validation to this JSONL file")
    run.add_argument("--report", help="write the run report as JSON to this file")

    net = run.add_argument_group("network")
    net.add_argument(
        "--concurrency", type=int, default=2, help="parallel requests per domain (default: 2)"
    )
    net.add_argument(
        "--rate",
        type=float,
        default=1.0,
        help="requests per second per domain, 0 for no limit (default: 1)",
    )
    net.add_argument("--timeout", type=float, default=20.0, help="seconds (default: 20)")
    net.add_argument(
        "--retries", type=int, default=3, help="retries on 429/5xx/timeouts (default: 3)"
    )
    net.add_argument("--proxies", help="file with one proxy URL per line, used round-robin")
    net.add_argument("--max-pages", type=int, help="stop following links after this many pages")
    net.add_argument(
        "--ignore-robots",
        action="store_true",
        help="skip robots.txt checks (only for sites you own or have permission to crawl)",
    )

    run.add_argument(
        "--webhook",
        default=os.environ.get("RESILIENT_SCRAPER_WEBHOOK"),
        help="POST an alert here when a run is unhealthy (env: RESILIENT_SCRAPER_WEBHOOK)",
    )
    run.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    run.add_argument("-q", "--quiet", action="store_true", help="only log warnings and errors")
    return parser


def read_proxies(path: str) -> list[str]:
    lines = Path(path).read_text().splitlines()
    return [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]


def build_fetcher(args: argparse.Namespace) -> Fetcher:
    config = FetchConfig(
        concurrency_per_domain=args.concurrency,
        rate_per_domain=args.rate or None,
        timeout=args.timeout,
        retry=RetryPolicy(max_attempts=args.retries + 1),
        proxies=read_proxies(args.proxies) if args.proxies else (),
        obey_robots=not args.ignore_robots,
    )
    return Fetcher(config)


async def run_command(args: argparse.Namespace) -> RunReport:
    site = load_site(args.site)
    fieldnames = list(site.item_model.model_fields)
    alert_stream = sys.stderr if args.out == "-" else sys.stdout
    alerts: list[AlertHook] = [StdoutAlert(alert_stream)]
    if args.webhook:
        alerts.append(WebhookAlert(args.webhook))

    dedup = DedupStore(args.state)
    try:
        exporter = open_exporter(args.out, site=site.name, fieldnames=fieldnames)
        async with build_fetcher(args) as fetcher:
            runner = Runner(
                site,
                fetcher=fetcher,
                exporter=exporter,
                dedup=dedup,
                alerts=alerts,
                rejects_path=args.rejects,
                export_all=args.export_all,
                max_pages=args.max_pages,
            )
            return await runner.run()
    finally:
        dedup.close()


def configure_logging(args: argparse.Namespace) -> None:
    level = logging.DEBUG if args.verbose else logging.WARNING if args.quiet else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stderr,
    )
    if not args.verbose:
        # httpx logs every request at INFO; our own logs already cover that.
        logging.getLogger("httpx").setLevel(logging.WARNING)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging(args)
    try:
        report = asyncio.run(run_command(args))
    except KeyboardInterrupt:
        log.error("interrupted, nothing exported")
        return EXIT_ERROR
    except Exception as exc:
        log.error("run failed: %s", exc, exc_info=args.verbose)
        return EXIT_ERROR

    print(report.summary(), file=sys.stderr)
    if args.report:
        Path(args.report).write_text(json.dumps(report.to_dict(), indent=2) + "\n")
    return EXIT_OK if report.healthy else EXIT_UNHEALTHY


if __name__ == "__main__":
    sys.exit(main())
