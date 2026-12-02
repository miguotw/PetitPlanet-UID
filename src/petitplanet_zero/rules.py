"""Translate fresh ROI observations into state evidence using a YAML profile."""

from dataclasses import dataclass
from pathlib import Path
from unicodedata import category, normalize

import yaml

from .fsm import OBSERVABLE, State
from .vision import Observation, Settings


def _normalize(text: str) -> str:
    return "".join(char for char in normalize("NFKC", text).casefold()
                   if not char.isspace() and not category(char).startswith("P"))


@dataclass(frozen=True)
class Rule:
    state: State
    region: str
    text: frozenset[str]
    template: str | None
    min_confidence: float
    progress_bar: bool = False
    confirmation_button: bool = False

    def matches(self, observation: Observation) -> bool:
        if self.progress_bar and observation.progress is None:
            return False
        if self.confirmation_button and observation.confirmation is None:
            return False
        if self.template and not any(hit.name == self.template and hit.confidence >= self.min_confidence
                                     for hit in observation.templates):
            return False
        if not self.text:
            return True
        return self.matched_text(observation) is not None

    def matched_text(self, observation: Observation) -> str | None:
        """Return the normalized rule term for a matching OCR reading."""
        if not observation.text or any(hit.confidence < self.min_confidence for hit in observation.text):
            return None
        term = _normalize("".join(hit.text for hit in observation.text))
        return term if term in self.text else None


@dataclass(frozen=True)
class RuleBook:
    rules: tuple[Rule, ...]
    regions: frozenset[str]
    confirmations: dict[State, int]
    timeout: float

    def classify(self, observations: tuple[Observation, ...]) -> frozenset[State] | None:
        latest = {item.region: item for item in observations}
        if not self.regions.issubset(latest):
            return None
        return frozenset(rule.state for rule in self.rules if rule.matches(latest[rule.region]))


def load_rules(path: Path, settings: Settings) -> RuleBook:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("rules"), list) or not data["rules"]:
        raise ValueError("The state profile needs a nonempty rules list")
    regions = {region.name: region for region in settings.regions}
    rules = []
    for item in data["rules"]:
        if not isinstance(item, dict) or not isinstance(item.get("roi"), str) or item["roi"] not in regions:
            raise ValueError("Each rule needs a configured ROI")
        region = regions[item["roi"]]
        state = State(item.get("state"))
        if state not in OBSERVABLE:
            raise ValueError("Rules must target an observable state")
        raw_text = item.get("text", [])
        if not isinstance(raw_text, list) or any(not isinstance(text, str) for text in raw_text):
            raise ValueError("Rule text must be a list of strings")
        terms = frozenset(map(_normalize, raw_text))
        if "" in terms or (terms and not region.ocr):
            raise ValueError("Text rules need nonempty terms and an OCR-enabled ROI")
        template = item.get("template")
        if template is not None and (not isinstance(template, str)
                                     or template not in {value.name for value in region.templates}):
            raise ValueError("Rule template must exist in the ROI")
        progress_bar = item.get("progress_bar", False)
        if type(progress_bar) is not bool or (progress_bar and (not region.progress_bar or state != State.PROGRESS)):
            raise ValueError("Progress bar evidence requires a progress_bar ROI and the PROGRESS state")
        confirmation_button = item.get("confirmation_button", False)
        if type(confirmation_button) is not bool or (confirmation_button and (
                not region.confirmation_button or state != State.CONFIRM_DIALOG)):
            raise ValueError("Confirmation button evidence requires a confirmation_button ROI and the CONFIRM_DIALOG state")
        if not (terms or template or progress_bar or confirmation_button):
            raise ValueError("Each rule needs text, a template, or a visual detector")
        if state == State.READY and (not terms or terms & {"開始遊戲", "進入遊戲", "startgame", "entergame"}):
            raise ValueError("READY needs explicit readiness text beyond the start button")
        confidence = item.get("min_confidence", 0.80)
        if type(confidence) not in (int, float) or not 0 < confidence <= 1:
            raise ValueError("min_confidence must be above 0 and at most 1")
        rules.append(Rule(state, region.name, terms, template, confidence, progress_bar, confirmation_button))

    overrides = data.get("confirmations", {})
    if not isinstance(overrides, dict):
        raise ValueError("confirmations must be a mapping")
    confirmations = {}
    for key, count in overrides.items():
        state = State(key)
        if state not in (*OBSERVABLE, State.UNKNOWN) or type(count) is not int or not 1 <= count <= 100:
            raise ValueError("Confirmation counts must be between 1 and 100")
        if state == State.READY and count < 2:
            raise ValueError("READY requires at least two consecutive confirmations")
        confirmations[state] = count
    timeout = data.get("connection_timeout_ms", 15_000)
    if type(timeout) is not int or not 1 <= timeout <= 3_600_000:
        raise ValueError("connection_timeout_ms must be between 1 and 3600000")
    return RuleBook(tuple(rules), frozenset(rule.region for rule in rules), confirmations, timeout / 1000)
