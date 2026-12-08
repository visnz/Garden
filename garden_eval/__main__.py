import argparse
import hashlib
import json
import random
import sqlite3
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

from garden_engine.prompts import BOOK, BOOK_PATH, documentation

from . import __version__
from .api import ZERO, encode, get_model, keyring, max_cost, request_json
from .cases import FIXTURES, FIXTURES_PATH, INPUT_LIMIT
from .emergent import OPEN_DAYS, OPEN_PATH
from .ledger import Ledger, StopRun, now
from .profiles import load_profiles
from .report import report
from .runner import Runner


def parser():
    cli = argparse.ArgumentParser(description="Garden P0 匿名模型评测")
    cli.add_argument("--config", default="profiles.json")
    commands = cli.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="本地 profile 与凭据存在性")
    commands.add_parser("prompts", help="输出完整版本化 Prompt")
    schema = commands.add_parser("validate", help="校验 Garden YAML 模板")
    schema.add_argument("--root", type=Path, default=Path("templates"))
    schema.add_argument("--kind", choices=("mod", "character", "player", "style"))
    schema.add_argument("--file", type=Path)
    schema.add_argument("--draft", action="store_true")
    for cmd in ("check", "plan", "run"):
        p = commands.add_parser(cmd)
        p.add_argument("--models", help="逗号分隔的 profile，可用 角色+世界；仅长线接受混合")
        if cmd != "check":
            p.add_argument("--suite", choices=("screen", "long", "open"), default="screen")
        p.add_argument("--seed", type=int, default=20261201)
        p.add_argument("--repeats", type=int, default=2)
        p.add_argument("--mixed-repeats", type=int, default=1)
        p.add_argument("--mock", action="store_true")
        p.add_argument("--budget", help="已获得批准的 CNY 上限")
        p.add_argument("--out", type=Path)
        if cmd == "check":
            p.add_argument("--catalog", action="store_true", help="仅查询供应商模型清单")
    for cmd in ("report", "resume"):
        p = commands.add_parser(cmd)
        p.add_argument("--out", type=Path, required=True)
    return cli


def digest(data):
    return hashlib.sha256(data).hexdigest()


def hashes(config):
    roots = (Path(__file__).parent, BOOK_PATH.parent)
    code = [f.read_text(encoding="utf-8").encode() for root in roots for f in sorted(root.glob("*.py"))]
    data = [f.read_text(encoding="utf-8").encode() for f in (FIXTURES_PATH, OPEN_PATH, BOOK_PATH)]
    return {"source_hash": digest(b"\0".join(code)), "fixture_hash": digest(b"\0".join(data)),
            "profile_hash": digest(encode(config).encode("utf-8"))}


def pairs_for(config, args):
    ids = args.models.split(",") if args.models else list(config["models"])
    pairs = [tuple(value.strip().split("+", 1)) for value in ids]
    pairs = [pair if len(pair) == 2 else pair * 2 for pair in pairs]
    if not pairs or len(set(pairs)) != len(pairs):
        raise ValueError("需要至少一个组合，且组合不得重复")
    for character, world in pairs:
        if character != world and args.suite not in {"long", "open"}:
            raise ValueError("混合组合仅用于七天长线")
        for profile_id in (character, world):
            _, model = get_model(config, profile_id)
            if model["currency"] != "CNY":
                raise ValueError("当前账本以 CNY 为单位")
    if args.repeats < 1 or args.mixed_repeats < 1:
        raise ValueError("重复次数至少为 1")
    return pairs


def plan(config, args, pairs):
    def line(id_, count, cap=512):
        _, model = get_model(config, id_)
        output = min(cap, model["max_output"])
        upper = max_cost(model, INPUT_LIMIT[args.suite], output)
        normal = max_cost(model, 1500 if args.suite in {"long", "open"} else 900, min(output, 220))
        return count, count * upper, count * normal

    entries = []
    for character, world in pairs:
        costs = []
        if args.suite in ("check", "screen"):
            costs.append(line(character, 1, 32))
            if args.suite == "screen":
                costs.append(line(character, len(FIXTURES["screen"])))
        else:
            runs = args.repeats if character == world else args.mixed_repeats
            days = (OPEN_DAYS if args.suite == "open" else sum(len(c["days"]) for c in FIXTURES["long"])) * runs
            summaries = (0 if args.suite == "open" else sum(len(c.get("summaries", [])) for c in FIXTURES["long"])) * runs
            costs.extend((line(character, days), line(world, days), line(world, summaries, 256)))
        total_calls, reserved, indicative = map(sum, zip(*costs))
        entries.append({"character": character, "world": world, "first_attempts": total_calls,
                        "first_attempts_reservation_cny": str(ZERO if args.mock else reserved),
                        "indicative_cny": str(ZERO if args.mock else indicative)})
    print(json.dumps(entries, ensure_ascii=False, indent=2))
    total = sum((Decimal(row["first_attempts_reservation_cny"]) for row in entries), ZERO)
    normal = sum((Decimal(row["indicative_cny"]) for row in entries), ZERO)
    print(f"总首发调用 {sum(e['first_attempts'] for e in entries)}，常见用量估算 ¥{normal:.6f}，"
          f"首发预留上界 ¥{total:.6f}，每请求含一次 429 重试的上界 ¥{total * 2:.6f}。")


def list_profiles(config, keys, catalog=False):
    for name, provider in config["providers"].items():
        key = keys.get(provider["api_key_env"])
        print(f"{name} | {provider['region']} | {provider['base_url']} | "
              f"{provider['api_key_env']} {'已设置' if key else '缺失'}")
        if catalog and key and provider.get("models_path"):
            result = request_json(provider, key, provider["models_path"])
            body = result.get("body")
            observed = body.get("data", []) if isinstance(body, dict) else []
            ids = [entry["id"] for entry in observed if isinstance(entry, dict) and isinstance(entry.get("id"), str)]
            print(f"  账户目录 HTTP {result['status']}，匹配公开候选 "
                  + ", ".join(m["model_id"] for m in config["models"].values()
                              if m["provider"] == name and m["model_id"] in ids))
        elif catalog:
            print("  账户目录未检查（缺凭据或当前 profile 未配置目录 API）")
    for name, profile in config["models"].items():
        print(f"{name} | {profile['model_id']} | {', '.join(profile['capabilities'])} | "
              f"{profile['price_date']} | {profile['currency']}: {profile['tiers']}")


def new_metadata(config, args, pairs, budget):
    names = sorted({m for pair in pairs for m in pair})
    aliases = [f"M{i:02d}" for i in range(1, len(names) + 1)]
    (random.Random(args.seed) if args.mock else random.SystemRandom()).shuffle(aliases)
    model_argument = ",".join(a if a == b else f"{a}+{b}" for a, b in pairs)
    def quote(value):
        return "'" + str(value).replace("'", "''") + "'"

    prefix = f"python -m garden_eval --config {quote(args.config)}"
    command = "check" if args.suite == "check" else f"run --suite {args.suite}"
    settings = (f"--models {quote(model_argument)} --seed {args.seed} --repeats {args.repeats} "
                f"--mixed-repeats {args.mixed_repeats}")
    mode = "--mock" if args.mock else f"--budget {budget}"
    reproduce = ("# 复跑（本地文件，含模型身份）\n\n"
                 "从 Garden 根目录用 PowerShell 执行。实测仅在预算已经批准且价格仍有效时复跑。\n\n"
                 f"```powershell\n{prefix} {command} {settings} {mode} --out 'reports/replay'\n"
                 f"{prefix} resume --out {quote(args.out)}\n"
                 f"{prefix} report --out {quote(args.out)}\n```\n")
    return {
        **hashes(config), "version": __version__, "prompt_version": BOOK["version"], "created_utc": now(),
        "suite": args.suite, "seed": args.seed, "repeats": args.repeats, "mixed_repeats": args.mixed_repeats,
        "pairs": pairs, "mock": args.mock, "budget": str(budget), "reproduce": reproduce,
        "models": {name: config["models"][name] for name in names},
        "providers": config["providers"], "aliases": dict(zip(names, aliases)),
    }


def run_evaluation(config, keys, ledger):
    runner = Runner(config, keys, ledger)
    try:
        if ledger.metadata["suite"] in {"long", "open"}:
            runner.long()
        else:
            runner.screening()
    finally:
        report(ledger)
        print(f"报告目录 {ledger.out.resolve()}，预算占用 ¥{ledger.used():.6f}")


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = parser().parse_args()
    if args.command == "prompts":
        print(documentation(), end="")
        return 0
    if args.command == "validate":
        from .templates import validate, validate_directory

        if bool(args.file) != bool(args.kind):
            raise ValueError("单文件校验需要同时指定 --kind 与 --file")
        if args.file:
            validate(args.file, args.kind, args.draft)
            print(f"通过 {args.file}")
        else:
            validate_directory(args.root)
        return 0
    if args.command == "report":
        with Ledger(args.out) as ledger:
            report(ledger)
        return 0
    config = load_profiles(args.config)
    if args.command == "check":
        args.suite = "check"
        if args.catalog and args.mock:
            raise ValueError("目录查询与离线 mock 不能同时启用")
    if args.command in ("list", "check") and (args.command == "list" or args.catalog):
        list_profiles(config, keyring(config), args.command == "check")
        return 0
    if args.command == "resume":
        with Ledger(args.out) as ledger:
            if any(ledger.metadata[key] != value for key, value in hashes(config).items()):
                raise ValueError("代码、案例或 profile 与原运行不一致。先恢复原版本或只重建报告。")
            run_evaluation(config, {} if ledger.metadata["mock"] else keyring(config), ledger)
        return 0
    pairs = pairs_for(config, args)
    if args.command == "plan":
        plan(config, args, pairs)
        return 0
    if args.mock:
        budget = ZERO
    else:
        budget = Decimal(args.budget) if args.budget else ZERO
        if not budget.is_finite() or budget <= 0:
            raise ValueError("真实请求需要通过 --budget 指定已确认的有限正数预算")
    if args.out is None:
        raise ValueError("需要 --out 指定一个新的报告目录")
    keys = {} if args.mock else keyring(config)
    if not args.mock:
        needed = {get_model(config, name)[0]["api_key_env"] for pair in pairs for name in pair}
        missing = sorted(name for name in needed if not keys.get(name))
        if missing:
            raise ValueError("本地缺少凭据 " + ", ".join(missing))
    metadata = new_metadata(config, args, pairs, budget)
    with Ledger(args.out, metadata) as ledger:
        run_evaluation(config, keys, ledger)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (FileNotFoundError, FileExistsError, StopRun, InvalidOperation, ValueError, KeyError, sqlite3.Error) as exc:
        # Avoid logging arbitrary configuration contents or credentials.
        message = exc if isinstance(exc, (StopRun, ValueError)) else type(exc).__name__
        print(f"Garden 评测已停 · {message}", file=sys.stderr)
        sys.exit(2)
