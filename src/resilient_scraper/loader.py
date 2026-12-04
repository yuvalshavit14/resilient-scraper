"""Load a site module from a file path."""

from __future__ import annotations

import importlib.util
import inspect
import sys
from pathlib import Path

from resilient_scraper.site import Site


def load_site(path: str | Path) -> Site:
    """Import `path` and return the site it defines.

    The module either exposes a `site` instance or defines exactly one `Site`
    subclass, which is instantiated with no arguments.
    """
    path = Path(path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"site module not found: {path}")
    module_name = f"resilient_scraper_site_{path.stem}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"can't import {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module  # needed for pydantic forward refs and dataclasses
    spec.loader.exec_module(module)

    site = getattr(module, "site", None)
    if isinstance(site, Site):
        return site
    classes = [
        obj
        for obj in vars(module).values()
        if inspect.isclass(obj)
        and issubclass(obj, Site)
        and obj is not Site
        and obj.__module__ == module_name
    ]
    if len(classes) != 1:
        names = ", ".join(c.__name__ for c in classes) or "none"
        raise ImportError(
            f"{path} must define exactly one Site subclass or a `site` instance (found: {names})"
        )
    return classes[0]()
