"""Every recipe passes AutoPkg's own preflight, AutoPackager.verify, which `autopkg run` does before
any step: each ParentRecipe resolves, each processor loads, and each required argument is set by
Input, an earlier step's output or the step's Arguments. It caught MAU.install and Synergy.install,
which failed before their first step, and nothing else here reads every recipe.

Some recipes need a parent or a shared processor from another recipe repo, named in OTHER_REPOS.
Those repos are searched in PREFLIGHT_RECIPE_REPOS (folders joined with os.pathsep), which CI
sets to its pinned checkouts, or else where `autopkg repo-add` puts them. A recipe whose other
repo is missing is skipped on a Mac and fails in CI."""

import importlib.util
import os
import plistlib
import subprocess
import types
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from typing import Dict, List, Set

# pyright: reportMissingImports=false
import autopkglib  # ty: ignore[import-not-found]  # pylint: disable=import-error

from tests.support import REPO_ROOT

# {text a recipe chain contains: the recipe repo that provides it}
OTHER_REPOS = {
    "com.github.n8felton.shared/": "n8felton-recipes",
    "com.github.dataJAR-recipes.": "dataJAR-recipes",
}
REPO_ADD_FOLDER = Path("~/Library/AutoPkg/RecipeRepos/com.github.autopkg.{}").expanduser()
# A Munki repo path that need not exist: verify() only checks that MUNKI_REPO is set.
MUNKI_REPO = "/tmp/arubdesu-recipes-preflight-munki-repo"


def recipe_paths() -> List[Path]:
    """The recipes git tracks, so CI's checkouts of other repos in the workspace are not read."""
    listed = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "ls-files", "-z", "*.recipe"],
        capture_output=True,
        check=True,
    )
    # A list comprehension over git's NUL-separated paths.
    return sorted(REPO_ROOT / name for name in listed.stdout.decode().split("\0") if name)


def other_repo_folders() -> Dict[str, Path]:
    """{repo name: its folder} for each repo in OTHER_REPOS that is here to search."""
    given = [
        Path(folder)
        for folder in os.environ.get("PREFLIGHT_RECIPE_REPOS", "").split(os.pathsep)
        if folder
    ]
    found = {}
    for name in set(OTHER_REPOS.values()):
        candidates = [folder for folder in given if folder.name.endswith(name)]
        candidates.append(Path(str(REPO_ADD_FOLDER).format(name)))
        for folder in candidates:
            if folder.is_dir():
                found[name] = folder
                break
    return found


class RecipePreflight(unittest.TestCase):
    def test_every_recipe_passes_verify(self) -> None:
        # The CLI sits beside the autopkglib package in AutoPkg's folder and in a source clone.
        cli_path = Path(autopkglib.__file__).resolve().parent.parent / "autopkg"
        # The CLI file has no .py suffix, so the loader is given rather than guessed from it. ty
        # reads typeshed's LoaderProtocol as wanting load_module, which SourceFileLoader has.
        loader = SourceFileLoader("autopkg_cli", str(cli_path))
        spec = importlib.util.spec_from_file_location(
            loader.name,
            cli_path,
            loader=loader,  # ty: ignore[invalid-argument-type]
        )
        assert spec is not None
        cli = importlib.util.module_from_spec(spec)
        loader.exec_module(cli)
        paths = recipe_paths()
        # {identifier: (recipe text, ParentRecipe)} for every recipe in this repo.
        recipes = {}
        for path in paths:
            text = path.read_text(encoding="utf-8")
            recipe = plistlib.loads(text.encode("utf-8"))
            recipes[recipe["Identifier"]] = (text, recipe.get("ParentRecipe"))
        folders = other_repo_folders()
        search_dirs = [str(REPO_ROOT), *(str(folder) for folder in folders.values())]
        environment = {
            "AUTOPKG_VERSION": autopkglib.get_autopkg_version(),
            "RECIPE_SEARCH_DIRS": search_dirs,
            "MUNKI_REPO": MUNKI_REPO,
        }
        missing: Set[str] = set()
        checked = 0
        for path in paths:
            relative = str(path.relative_to(REPO_ROOT))
            text = path.read_text(encoding="utf-8")
            chain = [text]
            parent = plistlib.loads(text.encode("utf-8")).get("ParentRecipe")
            # Up the chain while the parent is in this repo; one from elsewhere names its repo.
            while parent in recipes:
                chain.append(recipes[parent][0])
                parent = recipes[parent][1]
            chain.append(parent or "")
            # A set comprehension: the other repos this recipe's chain names.
            needs = {
                repo
                for marker, repo in OTHER_REPOS.items()
                if any(marker in part for part in chain)
            }
            if parent and not needs:
                self.fail(f"{relative}: parent {parent} is from a repo OTHER_REPOS does not name")
            if needs - set(folders):
                missing.update(needs - set(folders))
                continue
            with self.subTest(recipe=relative):
                recipe = cli.load_recipe(
                    str(path), [], search_dirs, make_suggestions=False, search_github=False
                )
                self.assertIsNotNone(recipe, "load_recipe found nothing")
                autopkg = autopkglib.AutoPackager(types.SimpleNamespace(verbose=0), environment)
                autopkg.verify(recipe)
                checked += 1
        if missing and os.environ.get("CI"):
            self.fail(f"CI has no checkout of {sorted(missing)}; set PREFLIGHT_RECIPE_REPOS")
        self.assertGreater(checked, 100)
        if missing:
            self.skipTest(f"{checked} recipes checked; those needing {sorted(missing)} skipped")


if __name__ == "__main__":
    unittest.main()
