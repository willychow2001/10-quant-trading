"""Runnable offline demo and read-only research report."""
import argparse
import json
from pathlib import Path

from .evidence import ingest
from .runner import Research
from .seats import FakeTransport
from .store import ResearchStore


def main():
    parser = argparse.ArgumentParser(description="Offline SEC research fixtures; no M1 account")
    parser.add_argument("command", choices=["demo", "report"])
    parser.add_argument("--db", default=":memory:")
    parser.add_argument("--run", default="invented-sec-demo-v1")
    parser.add_argument("--fixtures", type=Path, default=Path(__file__).parent / "fixtures")
    args = parser.parse_args()
    store = ResearchStore(args.db)
    try:
        research = Research(store)
        if args.command == "demo":
            keys = []
            for name in ("prior", "current", "amendment"):
                raw = (args.fixtures / (name + ".html")).read_bytes()
                metadata = json.loads((args.fixtures / (name + ".json")).read_text(encoding="utf-8"))
                artifact = ingest(raw, metadata)
                keys.append(store.artifact(artifact, raw))
            research.freeze(args.run, keys[0], keys[1], "2026-01-06T21:30:00Z", "2026-01-06T21:35:00Z",
                            "2026-01-06T21:30:00Z", current_amendments=[keys[2]])
            row, _ = research._run(args.run)
            if not row["closed"]:
                research.resume(args.run, row["last_at"])
                for seat, choice in ((1, "BUY"), (10, "NO_BUY")):
                    research.dispatch(args.run, seat, FakeTransport(choice), lambda: "2026-01-06T21:30:01Z")
                research.finish(args.run, "2026-01-06T21:30:02Z")
            report = research.report(args.run)
        else:
            report = research.report(args.run)
        print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        store.close()


if __name__ == "__main__":
    main()
