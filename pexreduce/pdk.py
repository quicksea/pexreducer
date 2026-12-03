# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Per-PDK profile (YAML or JSON): layer groups and conventions. No layer names are hard-coded in the tool."""
from __future__ import annotations
import json
from pathlib import Path
from typing import Dict, Set


class Profile:
    def __init__(self, data: dict):
        self.data = data
        self.groups: Dict[str, Set[str]] = {k: set(v) for k, v in data.get('layer_groups', {}).items()}
        self.ground: str = data.get('ground', 'VSS')
        # extractor layer name -> the name used in reports and what-if files (e.g. {metal4: M4}); empty = as printed
        self.layer_names: Dict[str, str] = {str(k): str(v) for k, v in (data.get('layer_names') or {}).items()}
        # the tool's device parameter -> the PDK's instance parameter (e.g. {DELVTRAND: delvto}); empty = same name
        self.device_params: Dict[str, str] = {str(k).upper(): str(v) for k, v in (data.get('device_params') or {}).items()}

    def in_group(self, layer: str, group: str) -> bool:
        return layer in self.groups.get(group, ())

    @classmethod
    def load(cls, path) -> 'Profile':
        text = Path(path).read_text()
        try:
            import yaml  # available in Anaconda
            return cls(yaml.safe_load(text))
        except ImportError:
            return cls(json.loads(text))
