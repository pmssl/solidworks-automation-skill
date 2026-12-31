"""Validate the native modeling skill without starting SolidWorks."""

import ast
from pathlib import Path

try:
    from .capabilities import load_capabilities
    from .api_inventory import REPORT, _render
except ImportError:
    from capabilities import load_capabilities
    from api_inventory import REPORT, _render


ROOT = Path(__file__).resolve().parents[1]
REQUIRED = (
    "references/api-evidence.json", "references/api-verification.md", "requirements-dev.txt", "pytest.ini",
    "scripts/sw_part_progress.py", "examples/create_bracket_from_drawing.py", "SKILL.md", "README.md", "LICENSE", "requirements.txt", "agents/openai.yaml",
    "references/parametric-workflow.md", "references/native-capability-catalog.md", "references/api-routing.md",
    "scripts/sw_skill_session.py", "scripts/sw_native_parametric.py",
    "scripts/sw_connect.py", "scripts/sw_preflight.py", "scripts/sw_part.py",
    "scripts/sw_review.py", "scripts/sw_entity_reference.py", "scripts/api_router.py",
    "scripts/sw_document_data.py", "scripts/sw_hole_features.py",
)


def main():
    missing = [name for name in REQUIRED if not (ROOT / name).is_file()]
    if missing:
        raise SystemExit("Missing skill files: " + ", ".join(missing))
    frontmatter = (ROOT / "SKILL.md").read_text(encoding="utf-8").split("---", 2)
    if len(frontmatter) != 3 or frontmatter[0] or "name: solidworks-automation" not in frontmatter[1]:
        raise SystemExit("Invalid SKILL.md frontmatter")
    files = [path for folder in ("scripts", "tests", "examples") for path in (ROOT / folder).glob("*.py")]
    for path in files:
        ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    capabilities = load_capabilities()
    expected = _render()
    if REPORT.read_text(encoding="utf-8") != expected:
        raise SystemExit("Review stale API evidence, then run python scripts/api_inventory.py --write")
    print(expected.splitlines()[2])
    print(f"Validated {len(files)} Python files and {len(capabilities['capabilities'])} capability groups.")


if __name__ == "__main__":
    main()
