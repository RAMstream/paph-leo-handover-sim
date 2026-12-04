"""Command-line entry point for local experiments."""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys

from paph.config import load_config, scenario_config, scenario_ids
from paph.io import canonical
from paph.policies.base import POLICY_IDS


def _config(args: argparse.Namespace) -> None:
    path = args.config.resolve() if args.config is not None else None
    cfg = (load_config(path) if args.scenario is None else
           scenario_config(args.scenario, path=path))
    print(canonical(cfg.model_dump(mode="json")).decode())


def _path(value: str) -> Path:
    return Path(value).expanduser().resolve()


def _dataset(value: str | None, root: Path) -> Path | None:
    if value is None:
        return None
    return (root / value / "manifest.json").resolve() if re.fullmatch(r"[0-9a-f]{16}", value) else _path(value)


def _data(args: argparse.Namespace) -> None:
    from paph.environment.tle import fetch_tle, freeze_tle

    if args.data_action == "fetch-tle":
        print(fetch_tle(args.output))
    else:
        print(freeze_tle(args.input, args.output, load_config(args.config)))


def _policies(value: str) -> tuple[str, ...]:
    ids = tuple(p.strip() for p in value.split(","))
    if not ids or len(set(ids)) != len(ids) or any(p not in POLICY_IDS for p in ids):
        raise argparse.ArgumentTypeError(f"Expected distinct policy IDs from: {', '.join(POLICY_IDS)}")
    return ids


def _simulate(args: argparse.Namespace) -> None:
    from paph.benchmark.cases import execute_case
    from paph.io import read_json

    overrides = {key: getattr(args, key) for key in
                 ("seed", "duration_s", "orbit_dataset_id", "horizon_steps", "candidate_limit")
                 if getattr(args, key) is not None}
    if args.config is None and args.calibration is not None:
        metadata = read_json(args.calibration / "manifest.json")
        if metadata.get("purpose") == "demo":
            fixed = read_json(args.calibration / "selection.json")["policies"]["risk_aware_mpc"]
            for key in ("horizon_steps", "candidate_limit"):
                overrides.setdefault(key, fixed[key])
            overrides["planning"] = {"risk_quantile": fixed["risk_quantile"]}
    if args.dataset_manifest is not None:
        overrides["constellation"] = {"dataset_path": args.dataset_manifest}
    elif args.orbit_dataset_id not in (None, "fixture", "synthetic"):
        overrides["constellation"] = {"dataset_path": _dataset(args.orbit_dataset_id, args.dataset_root)}
    scenario = args.scenario if args.scenario is not None else load_config(args.config).scenario_id
    cfg = scenario_config(scenario, terminal_count=args.terminals, overrides=overrides, path=args.config)
    manifest = execute_case(cfg, args.policies, args.output, calibration=args.calibration, cache_dir=args.cache)
    print(canonical({"run_id": manifest["run_id"], "status": manifest["status"], "output": str(args.output)}).decode())
    if manifest["status"] != "succeeded":
        raise ValueError("Not all policies succeeded; see the run manifest")


def _calibrate(args: argparse.Namespace) -> None:
    from paph.benchmark.calibrate import calibrate

    calibrate(args.profile, args.output, dataset_path=_dataset(args.dataset, args.dataset_root), selection=args.selection,
              checkpoint_dir=args.checkpoint_dir)
    print(args.output / "manifest.json")


def _benchmark(args: argparse.Namespace) -> None:
    from paph.io import member, read_json

    if args.operation == "summarize":
        from paph.benchmark.statistics import summarize_benchmark

        if args.path is None or args.profile is not None or args.checkpoint_dir is not None:
            raise ValueError("Use paph benchmark summarize PATH")
        summarize_benchmark(args.path)
        manifest = read_json(args.path / "manifest.json")
        key = "scaling" if manifest["profile"] == "scaling" else "summary"
        print(member(args.path, manifest["summary_artifacts"][key]["path"]))
    else:
        from paph.benchmark.runner import benchmark

        if args.profile is None or args.output is None:
            raise ValueError("benchmark requires --profile and --output")
        benchmark(args.profile, args.output, calibration=args.calibration, dataset_path=_dataset(args.dataset, args.dataset_root),
                  checkpoint_dir=args.checkpoint_dir)
        status = read_json(args.output / "manifest.json")["status"]
        print(canonical({"output": str(args.output), "status": status}).decode())
        if status != "succeeded":
            raise ValueError("Benchmark incomplete; see the manifest")


def _replay(args: argparse.Namespace) -> None:
    from paph.simulation.artifacts import verify

    if not args.verify:
        raise ValueError("Specify --verify to check saved artifacts, optionally with --rerun")
    print(canonical(verify(args.path, rerun=args.rerun)).decode())


def _serve(args: argparse.Namespace) -> None:
    import uvicorn
    from paph.api.app import DEFAULT_ORIGINS, create_app, is_loopback

    if not is_loopback(args.host) or not 1 <= args.port <= 65535:
        raise ValueError("This unauthenticated API needs a loopback host and a port in 1–65535")
    app = create_app(args.store_root, calibrations=tuple(args.calibration), dataset_root=args.dataset_root,
                     origins=tuple(args.allow_origin) if args.allow_origin else DEFAULT_ORIGINS)
    uvicorn.run(app, host=args.host, port=args.port, workers=1, proxy_headers=False)


def _materials(args: argparse.Namespace) -> None:
    from paph.materials.build import build_materials

    ui_dir = args.ui or (args.benchmark.parent / "ui")
    print(build_materials(args.benchmark, args.output, project=args.project, ui_dir=ui_dir,
                          timing_followup=args.timing_followup, report_only=args.report_only))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="paph", description="LEO handover research simulator")
    commands = parser.add_subparsers(dest="command", required=True)
    config = commands.add_parser("config", help="print the validated experiment configuration")
    config.add_argument("--config", type=_path)
    config.add_argument("--scenario", choices=scenario_ids())
    config.set_defaults(handler=_config)
    simulate = commands.add_parser("simulate", help="run a paired selection experiment")
    simulate.add_argument("--config", type=_path)
    simulate.add_argument("--scenario", "--scenario-id", choices=scenario_ids())
    simulate.add_argument("--policies", "--policy-ids", type=_policies, default=("strongest_signal",))
    simulate.add_argument("--seed", type=int)
    simulate.add_argument("--duration", "--duration-s", dest="duration_s", type=float)
    simulate.add_argument("--terminals", "--terminal-count", type=int)
    simulate.add_argument("--orbit-dataset-id")
    simulate.add_argument("--dataset-manifest", type=_path)
    simulate.add_argument("--horizon-steps", type=int)
    simulate.add_argument("--candidate-limit", type=int)
    simulate.add_argument("--calibration", type=_path)
    simulate.add_argument("--cache", type=_path)
    simulate.add_argument("--dataset-root", type=_path, default=Path("data/tle").resolve())
    simulate.add_argument("--output", type=_path, required=True)
    simulate.set_defaults(handler=_simulate)
    calibrate = commands.add_parser("calibrate", help="fit and freeze an independent calibration package")
    calibrate.add_argument("--profile", choices=("demo", "research", "tle"), required=True)
    calibrate.add_argument("--output", type=_path, required=True)
    calibrate.add_argument("--checkpoint-dir", type=_path, help="persist and resume verified research validation trials")
    calibrate.add_argument("--dataset", help="frozen dataset ID or manifest path")
    calibrate.add_argument("--dataset-root", type=_path, default=Path("data/tle").resolve())
    calibrate.add_argument("--selection", type=_path)
    calibrate.set_defaults(handler=_calibrate)
    bench = commands.add_parser("benchmark", help="run or summarize a registered benchmark profile")
    bench.add_argument("operation", nargs="?", choices=("summarize",))
    bench.add_argument("path", nargs="?", type=_path)
    bench.add_argument("--profile", choices=("smoke", "paper", "ablation", "scaling", "tle"))
    bench.add_argument("--calibration", type=_path)
    bench.add_argument("--output", type=_path)
    bench.add_argument("--checkpoint-dir", type=Path, help="retain and resume verified complete simulation cases (not scaling)")
    bench.add_argument("--dataset", help="frozen dataset ID or manifest path")
    bench.add_argument("--dataset-root", type=_path, default=Path("data/tle").resolve())
    bench.set_defaults(handler=_benchmark)
    replay = commands.add_parser("replay", help="verify saved data; rerun only if explicitly requested")
    replay.add_argument("path", type=_path)
    replay.add_argument("--verify", action="store_true")
    replay.add_argument("--rerun", action="store_true")
    replay.set_defaults(handler=_replay)
    data = commands.add_parser("data", help="acquire or freeze a public orbit snapshot")
    inputs = data.add_subparsers(dest="data_action", required=True)
    fetch = inputs.add_parser("fetch-tle")
    fetch.add_argument("--output", type=_path, required=True)
    freeze = inputs.add_parser("freeze-tle")
    freeze.add_argument("--input", type=_path, required=True)
    freeze.add_argument("--output", type=_path, required=True)
    freeze.add_argument("--config", type=_path)
    data.set_defaults(handler=_data)
    serve = commands.add_parser("serve", help="run the local API with one FIFO owner")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--store-root", type=_path, default=Path("artifacts").resolve())
    serve.add_argument("--dataset-root", type=_path, default=Path("data/tle").resolve())
    serve.add_argument("--calibration", type=_path, action="append", default=[])
    serve.add_argument("--allow-origin", action="append", help="exact loopback frontend origin; repeat as needed")
    serve.set_defaults(handler=_serve)
    materials = commands.add_parser("materials", help="build the evidence-bound report, editable deck and offline archive")
    materials.add_argument("--benchmark", type=_path, required=True, help="parent of all published study profiles")
    materials.add_argument("--output", type=_path, required=True)
    materials.add_argument("--project", type=_path, default=Path.cwd(), help="installed source/tool workspace")
    materials.add_argument("--ui", type=_path, help="verified screenshot directory; rehearsal is not required in report-only mode")
    materials.add_argument("--report-only", action="store_true", help="build only the verified report, figures and PDF previews")
    materials.add_argument("--timing-followup", type=_path, help="refresh report and PPT with verified timing follow-up; do not rebuild the archive")
    materials.set_defaults(handler=_materials)
    args = parser.parse_args(argv)
    try:
        args.handler(args)
    except ModuleNotFoundError as exc:
        extra = {"skyfield": "tle", "sgp4": "tle", "fastapi": "api", "uvicorn": "api",
                 "docx": "materials", "pptx": "materials"}.get(exc.name)
        if extra is None:
            raise
        print(f"paph: missing {exc.name}; run uv sync --frozen --extra {extra}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"paph: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
