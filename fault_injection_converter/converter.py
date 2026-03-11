from __future__ import annotations

from dataclasses import dataclass
from typing import Optional
import re
import textwrap


class ParseError(Exception):
    """구문 파싱 실패를 표현한다."""

    def __init__(self, message: str, position: Optional[int] = None) -> None:
        super().__init__(message)
        self.position = position


@dataclass
class Statement:
    kind: str
    start: int
    end: int
    inner_start: Optional[int] = None
    inner_end: Optional[int] = None
    if_node: Optional["IfNode"] = None


@dataclass
class IfNode:
    start: int
    cond_end: int
    then_stmt: Statement
    else_stmt: Optional[Statement]
    else_kw_start: Optional[int]
    end: int


@dataclass
class AlwaysSeqBlock:
    start: int
    end: int
    keyword: str
    header: str
    statement: Statement
    body_start: int
    body_end: int


@dataclass
class ConvertOptions:
    ifdef_mode: str = "off"
    ifdef_macro: str = "FAULT_INJECTION_CONVERTER"


@dataclass
class ConvertResult:
    text: str
    converted_blocks: int
    warnings: list[str]


def convert_text(text: str, options: ConvertOptions) -> ConvertResult:
    blocks = _find_always_seq_blocks(text)
    replacements: list[tuple[int, int, str]] = []
    warnings: list[str] = []
    converted_blocks = 0

    for idx, block in enumerate(blocks, start=1):
        converted, warning = _transform_block(text, block, options)
        if converted is None:
            warnings.append(f"{block.keyword}[{idx}] skip: {warning}")
            continue
        replacements.append((block.start, block.end, converted))
        converted_blocks += 1

    if not replacements:
        return ConvertResult(text=text, converted_blocks=0, warnings=warnings)

    parts: list[str] = []
    cursor = 0
    for start, end, replacement in replacements:
        parts.append(text[cursor:start])
        parts.append(replacement)
        cursor = end
    parts.append(text[cursor:])

    return ConvertResult(text="".join(parts), converted_blocks=converted_blocks, warnings=warnings)


def _transform_block(
    source_text: str,
    block: AlwaysSeqBlock,
    options: ConvertOptions,
) -> tuple[Optional[str], str]:
    if block.statement.kind != "begin":
        return None, "순차 always 블록 본문이 begin/end가 아님"

    body = source_text[block.body_start:block.body_end]
    stmt = _parse_statement(body, 0)
    trailing = _skip_ws_comments(body, stmt.end)
    if trailing != len(body):
        return None, "순차 always 블록 본문에 top-level 구문이 2개 이상 존재"
    if stmt.kind != "if" or stmt.if_node is None:
        return None, "순차 always 블록 본문이 top-level if문이 아님"

    if_node = stmt.if_node
    if if_node.else_stmt is None:
        return None, "reset/non-reset 분기가 없어 변환 불가"

    reset_stmt = body[if_node.then_stmt.start:if_node.then_stmt.end]
    nonreset_stmt = body[if_node.else_stmt.start:if_node.else_stmt.end]

    lhs_set = _extract_nonblocking_lhs(nonreset_stmt)
    if len(lhs_set) != 1:
        return None, "non-reset 분기의 nonblocking LHS가 1개가 아님"
    lhs = next(iter(lhs_set))
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", lhs):
        return None, "LHS가 단순 식별자가 아니어서 변환 불가"

    reset_lhs_set = _extract_nonblocking_lhs(reset_stmt)
    if reset_lhs_set - {lhs}:
        return None, "reset 분기의 LHS가 non-reset 분기와 다름"

    decl_prefix = _find_decl_prefix(source_text, lhs)
    if decl_prefix is None:
        return None, f"LHS '{lhs}' 선언을 찾지 못함"

    lhs_dvnxt = f"{lhs}_dvnxt"
    decl_line = f"{decl_prefix} {lhs_dvnxt};"

    if if_node.else_stmt.kind == "begin" and if_node.else_stmt.inner_start is not None:
        nonreset_inner = body[if_node.else_stmt.inner_start:if_node.else_stmt.inner_end]
    else:
        nonreset_inner = nonreset_stmt

    replaced_text, replace_count = _replace_lhs_nonblocking(nonreset_inner, lhs, lhs_dvnxt)
    if replace_count == 0:
        return None, "non-reset 분기에 치환 가능한 nonblocking 대입이 없음"

    converted_body = _normalize_block(replaced_text)
    reset_header = _normalize_block(body[if_node.start:if_node.then_stmt.start]).strip()
    reset_block = _normalize_block(reset_stmt)

    always_comb_lines = [
        "always_comb begin",
        f"  {lhs_dvnxt} = {lhs};",
    ]
    if converted_body:
        always_comb_lines.append("")
        always_comb_lines.append(_indent(converted_body, "  "))
    always_comb_lines.append("end")

    always_ff_lines = [
        f"{block.keyword} {block.header} begin",
        f"  {reset_header}",
    ]
    if reset_block:
        always_ff_lines.append(_indent(reset_block, "    "))
    always_ff_lines.append("  else")
    always_ff_lines.append(f"    {lhs} <= {lhs_dvnxt};")
    always_ff_lines.append("end")

    transformed = "\n\n".join(
        [
            decl_line,
            "\n".join(always_comb_lines),
            "\n".join(always_ff_lines),
        ]
    )

    original_block = source_text[block.start:block.end]
    if options.ifdef_mode == "on":
        transformed = "\n".join(
            [
                f"`ifdef {options.ifdef_macro}",
                transformed,
                "`else",
                original_block.rstrip(),
                "`endif",
            ]
        )

    return transformed, ""


def _find_always_seq_blocks(text: str) -> list[AlwaysSeqBlock]:
    blocks: list[AlwaysSeqBlock] = []
    i = 0
    while i < len(text):
        advanced = _skip_comment_or_string(text, i)
        if advanced is not None:
            i = advanced
            continue

        keyword: Optional[str] = None
        if _match_keyword(text, i, "always_ff"):
            keyword = "always_ff"
        elif _match_keyword(text, i, "always"):
            keyword = "always"

        if keyword is not None:
            start = i
            j = _skip_ws_comments(text, i + len(keyword))
            if j >= len(text) or text[j] != "@":
                if keyword == "always_ff":
                    raise ParseError("always_ff 이벤트 제어(@...)를 찾을 수 없음", position=j)
                i += len(keyword)
                continue

            if j + 1 < len(text) and text[j + 1] == "(":
                paren_end = _find_matching_paren(text, j + 1)
                header_end = paren_end + 1
            else:
                header_end = j + 1
                while header_end < len(text) and not text[header_end].isspace():
                    header_end += 1

            header = text[j:header_end].strip()
            header_lower = header.lower()
            if keyword == "always" and ("posedge" not in header_lower and "negedge" not in header_lower):
                i = header_end
                continue

            stmt_start = _skip_ws_comments(text, header_end)
            stmt = _parse_statement(text, stmt_start)
            if stmt.kind == "begin" and stmt.inner_start is not None and stmt.inner_end is not None:
                body_start = stmt.inner_start
                body_end = stmt.inner_end
            else:
                body_start = stmt.start
                body_end = stmt.end

            blocks.append(
                AlwaysSeqBlock(
                    start=start,
                    end=stmt.end,
                    keyword=keyword,
                    header=header,
                    statement=stmt,
                    body_start=body_start,
                    body_end=body_end,
                )
            )
            i = stmt.end
            continue

        i += 1

    return blocks


def _parse_statement(text: str, start: int) -> Statement:
    i = _skip_ws_comments(text, start)
    if i >= len(text):
        raise ParseError("statement 시작 위치를 찾을 수 없음", position=i)

    if _match_keyword(text, i, "begin"):
        return _parse_begin(text, i)
    if _match_keyword(text, i, "if"):
        return _parse_if(text, i)
    if _match_keyword(text, i, "case") or _match_keyword(text, i, "casex") or _match_keyword(text, i, "casez"):
        return _parse_case(text, i)
    return _parse_simple_statement(text, i)


def _parse_if(text: str, start: int) -> Statement:
    i = _skip_ws_comments(text, start + len("if"))
    if i >= len(text) or text[i] != "(":
        raise ParseError("if 조건식 '(' 누락", position=i)

    cond_paren_end = _find_matching_paren(text, i)
    then_stmt_start = _skip_ws_comments(text, cond_paren_end + 1)
    then_stmt = _parse_statement(text, then_stmt_start)

    cursor = _skip_ws_comments(text, then_stmt.end)
    else_stmt: Optional[Statement] = None
    else_kw_start: Optional[int] = None
    end = then_stmt.end

    if _match_keyword(text, cursor, "else"):
        else_kw_start = cursor
        else_stmt_start = _skip_ws_comments(text, cursor + len("else"))
        else_stmt = _parse_statement(text, else_stmt_start)
        end = else_stmt.end

    if_node = IfNode(
        start=start,
        cond_end=cond_paren_end + 1,
        then_stmt=then_stmt,
        else_stmt=else_stmt,
        else_kw_start=else_kw_start,
        end=end,
    )
    return Statement(kind="if", start=start, end=end, if_node=if_node)


def _parse_begin(text: str, start: int) -> Statement:
    depth = 0
    i = start
    inner_start: Optional[int] = None

    while i < len(text):
        advanced = _skip_comment_or_string(text, i)
        if advanced is not None:
            i = advanced
            continue

        if _match_keyword(text, i, "begin"):
            depth += 1
            i += len("begin")
            if depth == 1:
                i = _consume_optional_label(text, i)
                inner_start = i
            continue

        if _match_keyword(text, i, "end"):
            end_kw_start = i
            depth -= 1
            i += len("end")
            if depth < 0:
                raise ParseError("begin/end 깊이 불일치", position=i)
            if depth == 0:
                i = _consume_optional_label(text, i)
                return Statement(
                    kind="begin",
                    start=start,
                    end=i,
                    inner_start=inner_start,
                    inner_end=end_kw_start,
                )
            continue

        i += 1

    raise ParseError("begin 블록의 닫힘 end를 찾지 못함", position=start)


def _parse_case(text: str, start: int) -> Statement:
    depth = 0
    i = start
    while i < len(text):
        advanced = _skip_comment_or_string(text, i)
        if advanced is not None:
            i = advanced
            continue

        kw = _match_case_keyword(text, i)
        if kw is not None:
            depth += 1
            i += len(kw)
            continue

        if _match_keyword(text, i, "endcase"):
            depth -= 1
            i += len("endcase")
            if depth < 0:
                raise ParseError("case/endcase 깊이 불일치", position=i)
            if depth == 0:
                return Statement(kind="case", start=start, end=i)
            continue

        i += 1

    raise ParseError("case 블록의 endcase를 찾지 못함", position=start)


def _parse_simple_statement(text: str, start: int) -> Statement:
    paren = 0
    bracket = 0
    brace = 0
    i = start
    while i < len(text):
        advanced = _skip_comment_or_string(text, i)
        if advanced is not None:
            i = advanced
            continue

        ch = text[i]
        if ch == "(":
            paren += 1
        elif ch == ")":
            paren -= 1
        elif ch == "[":
            bracket += 1
        elif ch == "]":
            bracket -= 1
        elif ch == "{":
            brace += 1
        elif ch == "}":
            brace -= 1
        elif ch == ";" and paren == 0 and bracket == 0 and brace == 0:
            return Statement(kind="simple", start=start, end=i + 1)
        i += 1

    raise ParseError("simple statement 종료 ';'를 찾지 못함", position=start)


def _skip_ws_comments(text: str, i: int) -> int:
    while i < len(text):
        if text[i].isspace():
            i += 1
            continue
        if text.startswith("//", i):
            newline = text.find("\n", i + 2)
            if newline == -1:
                return len(text)
            i = newline + 1
            continue
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end == -1:
                raise ParseError("닫히지 않은 block comment", position=i)
            i = end + 2
            continue
        break
    return i


def _skip_comment_or_string(text: str, i: int) -> Optional[int]:
    if text.startswith("//", i):
        newline = text.find("\n", i + 2)
        if newline == -1:
            return len(text)
        return newline + 1

    if text.startswith("/*", i):
        end = text.find("*/", i + 2)
        if end == -1:
            raise ParseError("닫히지 않은 block comment", position=i)
        return end + 2

    if i < len(text) and text[i] == '"':
        i += 1
        while i < len(text):
            if text[i] == "\\" and i + 1 < len(text):
                i += 2
                continue
            if text[i] == '"':
                return i + 1
            i += 1
        raise ParseError("닫히지 않은 문자열 리터럴", position=i)

    return None


def _find_matching_paren(text: str, open_paren_idx: int) -> int:
    if open_paren_idx >= len(text) or text[open_paren_idx] != "(":
        raise ParseError("괄호 시작 '(' 위치가 아님", position=open_paren_idx)

    depth = 1
    i = open_paren_idx + 1
    while i < len(text):
        advanced = _skip_comment_or_string(text, i)
        if advanced is not None:
            i = advanced
            continue

        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1

    raise ParseError("닫히지 않은 괄호", position=open_paren_idx)


def _match_case_keyword(text: str, i: int) -> Optional[str]:
    for kw in ("casex", "casez", "case"):
        if _match_keyword(text, i, kw):
            return kw
    return None


def _match_keyword(text: str, i: int, keyword: str) -> bool:
    if not text.startswith(keyword, i):
        return False
    before_ok = i == 0 or not _is_ident_char(text[i - 1])
    j = i + len(keyword)
    after_ok = j >= len(text) or not _is_ident_char(text[j])
    return before_ok and after_ok


def _is_ident_char(ch: str) -> bool:
    return ch.isalnum() or ch in "_$"


def _consume_optional_label(text: str, i: int) -> int:
    cursor = i
    while cursor < len(text) and text[cursor] in (" ", "\t"):
        cursor += 1

    if cursor >= len(text) or text[cursor] != ":":
        return cursor

    cursor += 1
    while cursor < len(text) and text[cursor] in (" ", "\t"):
        cursor += 1

    if cursor >= len(text) or not (text[cursor].isalpha() or text[cursor] == "_"):
        raise ParseError("블록 라벨 식별자 누락", position=cursor)
    cursor += 1
    while cursor < len(text) and _is_ident_char(text[cursor]):
        cursor += 1
    return cursor


def _extract_nonblocking_lhs(text: str) -> set[str]:
    pattern = re.compile(r"(?<![\w$])([A-Za-z_][A-Za-z0-9_$]*)\s*<=")
    return {m.group(1) for m in pattern.finditer(text)}


def _replace_lhs_nonblocking(text: str, lhs: str, lhs_dvnxt: str) -> tuple[str, int]:
    pattern = re.compile(rf"(?<![\w$]){re.escape(lhs)}\s*<=")
    converted, count = pattern.subn(f"{lhs_dvnxt} =", text)
    return converted, count


def _find_decl_prefix(source_text: str, lhs: str) -> Optional[str]:
    decl_pattern = re.compile(r"\b(?:logic|reg)\b[^;]*;", re.DOTALL)
    lhs_pattern = re.compile(rf"(?<![\w$]){re.escape(lhs)}(?![\w$])")
    qualifiers = {"signed", "unsigned", "rand", "randc", "var", "wire"}

    for match in decl_pattern.finditer(source_text):
        stmt = match.group(0)
        if lhs_pattern.search(stmt) is None:
            continue

        kw_match = re.search(r"\b(logic|reg)\b", stmt)
        if kw_match is None:
            continue

        i = kw_match.end()
        bracket = 0
        while i < len(stmt):
            ch = stmt[i]
            if ch == "[":
                bracket += 1
                i += 1
                continue
            if ch == "]":
                bracket -= 1
                i += 1
                continue
            if bracket > 0:
                i += 1
                continue

            if ch.isalpha() or ch == "_":
                token_start = i
                i += 1
                while i < len(stmt) and _is_ident_char(stmt[i]):
                    i += 1
                token = stmt[token_start:i]
                if token in qualifiers:
                    continue

                suffix = i
                while suffix < len(stmt) and stmt[suffix].isspace():
                    suffix += 1
                if suffix < len(stmt) and stmt[suffix] in ("[", ",", "=", ";"):
                    prefix = stmt[:token_start].strip()
                    if prefix:
                        return prefix
                continue
            i += 1

    # fallback: 사용자 정의 타입 기반 단순 선언 (예: state_t state;)
    simple_decl = re.compile(
        r"^\s*(?P<type>[A-Za-z_][A-Za-z0-9_$:]*)\s+(?P<first>[A-Za-z_][A-Za-z0-9_$]*)\b(?P<rest>[^;]*);$",
        re.DOTALL,
    )
    disallowed_type = {
        "module",
        "endmodule",
        "if",
        "else",
        "case",
        "casex",
        "casez",
        "default",
        "always",
        "always_ff",
        "always_comb",
        "assign",
        "typedef",
        "parameter",
        "localparam",
    }
    stmt_pattern = re.compile(r"[^;]*;", re.DOTALL)
    for match in stmt_pattern.finditer(source_text):
        stmt = match.group(0)
        if lhs_pattern.search(stmt) is None:
            continue
        if "<=" in stmt or "{" in stmt or "}" in stmt:
            continue

        decl_match = simple_decl.match(stmt.strip())
        if decl_match is None:
            continue
        type_token = decl_match.group("type")
        if type_token in disallowed_type:
            continue
        return type_token

    return None


def _normalize_block(text: str) -> str:
    stripped = text.strip("\n")
    if not stripped:
        return ""
    lines = stripped.splitlines()
    return textwrap.dedent("\n".join(lines)).rstrip()


def _indent(text: str, prefix: str) -> str:
    return "\n".join(f"{prefix}{line}" if line else line for line in text.splitlines())
