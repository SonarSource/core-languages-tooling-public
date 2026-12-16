import argparse
import json
import os
import re
import shlex

from pvf_comment_payload import PvfCommentPayload

PVF_COMMAND_PREFIX = '/pvf'
SEPARATORS = ' ', ',', '\t'
ALL = "ALL", "all", '*'
NO_FPS = "NOFPS", "nofps", "NO-FPS", "no-fps"
FULL = "FULL", "full"
PARAMS_FLAG = "--params"
PARAMS_FLAG_PATTERN = re.compile(rf"(?:^|[ \t]){re.escape(PARAMS_FLAG)}(?=[ \t]|$)")


def main():
    arg_parser = argparse.ArgumentParser()
    arg_parser.add_argument("--comment", required=True, help="Comment to parse")
    arg_parser.add_argument("--rule-prefixes", default="S", help="Space-separated prefixes")
    args = arg_parser.parse_args()

    output_path = os.environ.get("GITHUB_OUTPUT")

    rule_prefixes = [p for p in args.rule_prefixes.split() if p]
    for line in args.comment.splitlines():
        command, params_text = _split_params(line)
        if (extracted := _extract_pvf_payload(command)) is not None:
            payload = _parse_payload(extracted, rule_prefixes, _parse_params(params_text))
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


def _split_params(line: str) -> tuple[str, str]:
    """
    Split a line at the ``--params`` flag.
    :param line: One line of PR description or comment text.
    :return: The text before the flag and the raw text after it; the second part is empty without the flag.
    """
    match = PARAMS_FLAG_PATTERN.search(line)
    if match is None:
        return line, ""
    return line[:match.start()], line[match.end():]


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


def _parse_payload(
    payload: list[str], rule_prefixes: list[str], params: dict[str, str] | None = None,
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
    fps = not has_flag(NO_FPS)
    is_light_mode = not has_flag(FULL)
    used = {*ALL, *NO_FPS, *FULL}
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
            handle.write("fps=true\n")
            handle.write("languages=[]\n")
            handle.write("mode=light\n")
            handle.write("params={}\n")
            return

        rules_request = "" if payload.all_flag or not payload.rules else ",".join(payload.rules)
        languages_json = json.dumps(payload.languages, separators=(",", ":"))
        handle.write("found=true\n")
        handle.write(f"rules-request={rules_request}\n")
        handle.write(f"fps={'true' if payload.fps else 'false'}\n")
        handle.write(f"languages={languages_json}\n")
        handle.write(f"mode={'light' if payload.light_mode else 'full'}\n")
        handle.write(f"params={json.dumps(payload.params, separators=(',', ':'))}\n")


if __name__ == '__main__':
    main()
