import argparse
import json
import os
import re
import shlex

from pvf_comment_payload import PvfCommentPayload

PVF_COMMAND_PREFIX = '/pvf'
SEPARATORS = ' ', ',', '\t'
ALL = "ALL", "all", '*'
FPS = "FPS", "fps"
FULL = "FULL", "full"
PARAMS_FLAG = "--params"
OVERRIDES_FLAG = "--overrides"


def main():
    arg_parser = argparse.ArgumentParser()
    arg_parser.add_argument("--comment", required=True, help="Comment to parse")
    arg_parser.add_argument("--rule-prefixes", default="S", help="Space-separated prefixes")
    args = arg_parser.parse_args()

    output_path = os.environ.get("GITHUB_OUTPUT")

    rule_prefixes = [p for p in args.rule_prefixes.split() if p]
    for line in args.comment.splitlines():
        command, params_text, overrides_text = _split_flags(line)
        if (extracted := _extract_pvf_payload(command)) is not None:
            baseline_overrides, candidate_overrides = _parse_overrides(overrides_text)
            payload = _parse_payload(
                extracted, rule_prefixes, _parse_params(params_text), baseline_overrides, candidate_overrides)
            print(payload)
            _write_github_outputs(payload, output_path)
            return

    _write_github_outputs(None, output_path)


def _extract_pvf_payload(line: str) -> list[str] | None:
    """
    Extract the /pvf command payload from a single line.
    :param line: One line of PR description or comment text.
    :return: Tokens after ``/pvf``, or ``""`` for a bare ``/pvf`` line; ``None`` if not a /pvf command.
    """
    stripped: str = line.lstrip(" \t")

    # python split doesn't accept multiple separators, so we normalize to the first separator
    for sep in SEPARATORS[1:]:
        stripped = stripped.replace(sep, SEPARATORS[0])

    tokens = [t for t in stripped.split(SEPARATORS[0]) if t]

    if tokens and tokens[0] == PVF_COMMAND_PREFIX:
        return tokens[1:]
    return None


def _flag_pattern(flag: str) -> re.Pattern[str]:
    return re.compile(rf"(?:^|[ \t]){re.escape(flag)}(?=[ \t]|$)")


def _split_flags(line: str) -> tuple[str, str, str]:
    """
    Remove the ``--params`` and ``--overrides`` sections from a line, ignoring flags inside quotes.
    :param line: One line of PR description or comment text.
    :return: The command text, the raw text after ``--params``, and the raw text after ``--overrides``.
    """
    first_start = None
    for flag in (PARAMS_FLAG, OVERRIDES_FLAG):
        match = _flag_pattern(flag).search(line)
        if match is not None and (first_start is None or match.start() < first_start):
            first_start = match.start()
    if first_start is None:
        return line, "", ""

    command = line[:first_start]
    tail = line[first_start:]
    found = []
    quote = ""
    index = 0
    while index < len(tail):
        char = tail[index]
        if quote:
            if char == quote:
                quote = ""
            index += 1
            continue
        if char in ('"', "'"):
            quote = char
            index += 1
            continue
        matched = False
        for flag in (PARAMS_FLAG, OVERRIDES_FLAG):
            end = index + len(flag)
            before_ok = index == 0 or tail[index - 1] in (" ", "\t")
            after_ok = end <= len(tail) and (end == len(tail) or tail[end] in (" ", "\t"))
            if before_ok and after_ok and tail[index:end] == flag:
                found.append((index, end, flag))
                index = end
                matched = True
                break
        if not matched:
            index += 1

    texts = {PARAMS_FLAG: "", OVERRIDES_FLAG: ""}
    for pos, (_start, end, flag) in enumerate(found):
        next_start = found[pos + 1][0] if pos + 1 < len(found) else len(tail)
        texts[flag] = tail[end:next_start]
    return command, texts[PARAMS_FLAG], texts[OVERRIDES_FLAG]


def _split_params(line: str) -> tuple[str, str]:
    """
    Split a line at the ``--params`` flag.
    :param line: One line of PR description or comment text.
    :return: The text before the flag and the raw text after it; the second part is empty without the flag.
    """
    command, params_text, _overrides_text = _split_flags(line)
    return command, params_text


def _parse_params(text: str) -> dict[str, str]:
    """
    Parse space-separated ``key=value`` scanner properties; a bare ``key`` means ``key=true``.
    Quotes group a value that contains spaces and backslashes are kept as they are, so regular
    expressions survive. Unbalanced quotes fall back to splitting on whitespace.
    :param text: Raw text after ``--params``.
    :return: Properties in input order; a repeated key keeps its last value.
    """
    lexer = shlex.shlex(text, posix=True)
    lexer.whitespace_split = True
    lexer.escape = ""
    lexer.commenters = ""
    try:
        tokens = list(lexer)
    except ValueError:
        tokens = text.split()

    params: dict[str, str] = {}
    for token in tokens:
        key, separator, value = token.partition("=")
        if key:
            params[key] = value if separator else "true"
    return params


def _parse_overrides(text: str) -> tuple[str, str]:
    """
    Parse ``artifactId:version`` tokens into the baseline and candidate override lists.
    ``baseline:`` and ``candidate:`` limit a token to that side. A token without a side applies to both.
    A repeated artifact keeps its last version. The result is the semicolon-separated form PVF reads.
    """
    lexer = shlex.shlex(text, posix=True)
    lexer.whitespace_split = True
    lexer.escape = ""
    lexer.commenters = ""
    try:
        tokens = list(lexer)
    except ValueError:
        tokens = text.split()

    baseline: dict[str, str] = {}
    candidate: dict[str, str] = {}
    for token in tokens:
        side = ""
        body = token
        if token.startswith("baseline:"):
            side, body = "baseline", token.removeprefix("baseline:")
        elif token.startswith("candidate:"):
            side, body = "candidate", token.removeprefix("candidate:")
        artifact, separator, version = body.partition(":")
        if not artifact or not separator or not version:
            continue
        if side != "candidate":
            baseline[artifact] = version
        if side != "baseline":
            candidate[artifact] = version
    return (
        ";".join(f"{artifact}:{version}" for artifact, version in baseline.items()),
        ";".join(f"{artifact}:{version}" for artifact, version in candidate.items()),
    )


def _parse_payload(
    payload: list[str], rule_prefixes: list[str], params: dict[str, str] | None = None,
    baseline_overrides: str = "", candidate_overrides: str = "",
) -> PvfCommentPayload:
    def has_flag(matchers: tuple[str]) -> bool:
        return any(t in matchers for t in payload)

    def is_rule(token: str) -> bool:
        for rp in rule_prefixes:
            if token.startswith(rp) and re.fullmatch(r"\d+(?:\.\d+)*", token[len(rp):]):
                return True
        return False

    rule_prefixes = [rp.upper() for rp in rule_prefixes]

    all_flag = has_flag(ALL)
    fps = has_flag(FPS)
    is_light_mode = not has_flag(FULL)
    used = {*ALL, *FPS, *FULL}
    rules = [tu for t in payload if is_rule(tu := t.upper()) and t not in used]
    used_rules = set(rules)
    languages = [t for t in payload if t not in used and t.upper() not in used_rules]

    if all_flag:
        rules = []
    elif not rules:
        all_flag = True

    return PvfCommentPayload(
        rules=rules,
        languages=languages,
        fps=fps,
        all_flag=all_flag,
        light_mode=is_light_mode,
        params=params or {},
        baseline_overrides=baseline_overrides,
        candidate_overrides=candidate_overrides,
    )


def _write_github_outputs(payload: PvfCommentPayload | None, output_path: str | None) -> None:
    """
    Write composite-action outputs to ``GITHUB_OUTPUT``.
    :param payload: Parsed payload, or ``None`` when no /pvf command was found.
    :param output_path: Path to the ``GITHUB_OUTPUT`` file.
    """
    if not output_path:
        return

    with open(output_path, "a", encoding="utf-8") as handle:
        if payload is None:
            handle.write("found=false\n")
            handle.write("rules-request=\n")
            handle.write("fps=false\n")
            handle.write("languages=[]\n")
            handle.write("mode=light\n")
            handle.write("params={}\n")
            handle.write("baseline-overrides=\n")
            handle.write("candidate-overrides=\n")
            return

        rules_request = "" if payload.all_flag or not payload.rules else ",".join(payload.rules)
        languages_json = json.dumps(payload.languages, separators=(",", ":"))
        handle.write("found=true\n")
        handle.write(f"rules-request={rules_request}\n")
        handle.write(f"fps={'true' if payload.fps else 'false'}\n")
        handle.write(f"languages={languages_json}\n")
        handle.write(f"mode={'light' if payload.light_mode else 'full'}\n")
        handle.write(f"params={json.dumps(payload.params, separators=(',', ':'))}\n")
        handle.write(f"baseline-overrides={payload.baseline_overrides}\n")
        handle.write(f"candidate-overrides={payload.candidate_overrides}\n")


if __name__ == '__main__':
    main()
