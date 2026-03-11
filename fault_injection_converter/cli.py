from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import sys
import traceback

from .converter import ConvertOptions, ParseError, convert_text


@dataclass
class RunStats:
    scanned_files: int = 0
    written_files: int = 0
    converted_blocks: int = 0
    warnings: int = 0
    parse_failures: int = 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fault-injection-converter",
        description="always_ff 블록을 dvnxt 기반 always_comb + always_ff 구조로 변환한다.",
    )
    parser.add_argument("--input", required=True, help="입력 파일 또는 디렉토리")
    parser.add_argument("--output", default="out", help="출력 루트 디렉토리 (기본: out)")
    parser.add_argument(
        "--extensions",
        default=".v,.sv,.svh",
        help="디렉토리 스캔 시 대상 확장자 목록 (쉼표 구분)",
    )
    parser.add_argument(
        "--ifdef-mode",
        choices=("off", "on"),
        default="off",
        help="변환 결과를 `ifdef 래핑할지 여부",
    )
    parser.add_argument(
        "--ifdef-macro",
        default="FAULT_INJECTION_CONVERTER",
        help="`ifdef 매크로 이름",
    )
    parser.add_argument(
        "--fail-fast",
        action="store_true",
        help="파싱 실패 발생 시 즉시 종료",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    input_path = Path(args.input).resolve()
    output_root = Path(args.output).resolve()
    log_path = output_root / "logs" / "parse_failures.log"

    if not input_path.exists():
        print(f"[ERROR] 입력 경로가 존재하지 않습니다: {input_path}", file=sys.stderr)
        return 2

    extensions = _parse_extensions(args.extensions)
    files = _collect_input_files(input_path, extensions)
    if not files:
        print("[INFO] 처리 대상 파일이 없습니다.")
        print(f"[SUMMARY] scanned=0 written=0 converted_blocks=0 warnings=0 parse_failures=0 log={log_path}")
        return 0

    options = ConvertOptions(ifdef_mode=args.ifdef_mode, ifdef_macro=args.ifdef_macro)
    stats = RunStats()
    stats.scanned_files = len(files)

    for src in files:
        out_path = _resolve_output_path(input_path, src, output_root)
        try:
            src_text = src.read_text(encoding="utf-8")
            result = convert_text(src_text, options)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(result.text, encoding="utf-8")
            stats.written_files += 1
            stats.converted_blocks += result.converted_blocks

            for warning in result.warnings:
                stats.warnings += 1
                print(f"[WARN] file={src} {warning}", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001
            stats.parse_failures += 1
            _log_parse_failure(log_path, src, exc)
            if args.fail_fast:
                break

    print(
        "[SUMMARY] "
        f"scanned={stats.scanned_files} "
        f"written={stats.written_files} "
        f"converted_blocks={stats.converted_blocks} "
        f"warnings={stats.warnings} "
        f"parse_failures={stats.parse_failures} "
        f"log={log_path}"
    )

    if args.fail_fast and stats.parse_failures > 0:
        return 1
    return 0


def _parse_extensions(raw: str) -> set[str]:
    exts: set[str] = set()
    for part in raw.split(","):
        ext = part.strip().lower()
        if not ext:
            continue
        if not ext.startswith("."):
            ext = f".{ext}"
        exts.add(ext)
    return exts


def _collect_input_files(input_path: Path, extensions: set[str]) -> list[Path]:
    if input_path.is_file():
        return [input_path]

    candidates: list[Path] = []
    for path in input_path.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix.lower() in extensions:
            candidates.append(path)
    candidates.sort()
    return candidates


def _resolve_output_path(input_path: Path, src_file: Path, output_root: Path) -> Path:
    if input_path.is_file():
        return output_root / src_file.name
    rel = src_file.relative_to(input_path)
    return output_root / rel


def _parse_error_line(exc: Exception) -> str:
    if isinstance(exc, ParseError) and exc.position is not None:
        return f"pos={exc.position}"
    return "pos=unknown"


def _log_parse_failure(log_path: Path, file_path: Path, exc: Exception) -> None:
    reason = str(exc).replace("\n", " ").strip() or exc.__class__.__name__
    line_info = _parse_error_line(exc)
    brief = f"[PARSE_FAIL] file={file_path} reason={reason} {line_info}"
    print(brief, file=sys.stderr, flush=True)

    timestamp = datetime.now().isoformat(timespec="seconds")
    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    detail = (
        f"[{timestamp}] file={file_path}\n"
        f"type={exc.__class__.__name__}\n"
        f"reason={reason}\n"
        f"{line_info}\n"
        f"traceback:\n{tb}\n"
    )
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fp:
        fp.write(detail)


if __name__ == "__main__":
    raise SystemExit(main())

