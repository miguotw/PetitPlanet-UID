"""Edit ROI YAML without discarding settings the editor does not expose."""

from copy import deepcopy
from os import replace
from os.path import relpath
from pathlib import Path
from tempfile import NamedTemporaryFile

import yaml

from .rules import load_rules
from .vision import Region, parse_region, parse_settings


class RoiDocument:
    def __init__(self, path: Path | None = None):
        self.path = path.resolve() if path else None
        if self.path is None:
            self.data = {"rois": {}}
        else:
            self.data = yaml.safe_load(self.path.read_text(encoding="utf-8"))
            parse_settings(self.data, self.path.parent)

    @property
    def directory(self) -> Path:
        return self.path.parent if self.path else Path.cwd()

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(self.data["rois"])

    def region(self, name: str) -> Region:
        return parse_region(name, self.data["rois"][name], self.directory)

    def draft(self, previous: str | None, name: str, bounds: tuple[float, ...], confidence: float) -> tuple[dict, Region]:
        if name != previous and name in self.names:
            raise ValueError("ROI name is already in use")
        region = {**self.data["rois"].get(previous, {}), "bounds": list(bounds), "min_confidence": confidence}
        return region, parse_region(name, region, self.directory)

    def update(self, previous: str | None, name: str, bounds: tuple[float, ...], confidence: float) -> None:
        region, _ = self.draft(previous, name, bounds, confidence)
        regions = self.data["rois"]
        if previous is None:
            regions[name] = region
        else:
            self.data["rois"] = {(name if key == previous else key): (region if key == previous else value)
                                 for key, value in regions.items()}

    def save(self, path: Path, states: Path | None = None) -> None:
        destination = path.resolve()
        if states is not None and states.resolve() == destination:
            raise ValueError("ROI and state configuration paths must differ")
        data = deepcopy(self.data)
        if self.directory != destination.parent:
            for region in data["rois"].values():
                for template in region.get("templates", {}).values():
                    template_path = Path(template["path"])
                    if not template_path.is_absolute():
                        original = self.directory / template_path
                        try:
                            template["path"] = relpath(original, destination.parent)
                        except ValueError:  # Windows paths on different drives.
                            template["path"] = str(original)
        settings = parse_settings(data, destination.parent)
        if states is not None:
            load_rules(states, settings)

        temp_path = None
        try:
            with NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=destination.parent,
                                    prefix=".roi-", suffix=".tmp", delete=False) as stream:
                temp_path = Path(stream.name)
                yaml.safe_dump(data, stream, allow_unicode=True, sort_keys=False)
            replace(temp_path, destination)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
        self.path = destination
        self.data = data
