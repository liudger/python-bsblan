"""Keep the advertised Python versions consistent across project configuration."""

import tomllib
from pathlib import Path

import yaml
from packaging.specifiers import SpecifierSet

ROOT = Path(__file__).resolve().parents[1]
SUPPORTED_VERSIONS = {"3.13", "3.14", "3.15"}


def test_package_python_version_contract() -> None:
    """Metadata excludes Python 3.12 and advertises the supported releases."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    requirement = project["requires-python"]
    assert requirement == ">=3.13"
    versions = SpecifierSet(requirement)
    assert "3.12.9" not in versions
    assert all(f"{version}.0" in versions for version in SUPPORTED_VERSIONS)
    classifiers = {
        classifier.removeprefix("Programming Language :: Python :: ")
        for classifier in project["classifiers"]
        if classifier.startswith("Programming Language :: Python :: 3.")
    }
    assert classifiers == SUPPORTED_VERSIONS


def test_ci_python_matrix() -> None:
    """CI exercises every advertised Python minor version."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/tests.yaml").read_text())
    matrix = workflow["jobs"]["pytest"]["strategy"]["matrix"]["python"]
    assert set(matrix) == SUPPORTED_VERSIONS


def test_analysis_python_targets() -> None:
    """Static analysis targets the current supported minimum and releases."""
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert config["tool"]["mypy"]["python_version"] == "3.13"
    properties = (ROOT / "sonar-project.properties").read_text().splitlines()
    target = next(
        line for line in properties if line.startswith("sonar.python.version=")
    )
    assert set(target.partition("=")[2].replace(" ", "").split(",")) == (
        SUPPORTED_VERSIONS
    )


def test_current_documentation_python_minimum() -> None:
    """Contributor and agent guidance use the package's minimum Python version."""
    for filename in ("README.md", "AGENTS.md", ".github/CONTRIBUTING.md"):
        text = (ROOT / filename).read_text()
        assert "Python 3.13+" in text
        assert "Python 3.12+" not in text
