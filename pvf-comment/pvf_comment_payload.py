from dataclasses import dataclass, field


@dataclass
class PvfCommentPayload:
    rules: list[str]
    languages: list[str]
    fps: bool
    all_flag: bool
    light_mode: bool
    params: dict[str, str] = field(default_factory=dict)
    baseline_overrides: str = ""
    candidate_overrides: str = ""
