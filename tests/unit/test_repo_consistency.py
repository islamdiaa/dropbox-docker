"""Keep the image, its documentation and the Unraid template in sync."""
import os
import re
import subprocess
import xml.etree.ElementTree as ET

import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")

# Set by the image for its own use, not settings users configure
INTERNAL_ENV = {"LANG", "LC_ALL", "IMAGE_VERSION", "IMAGE_REVISION"}


def read(name):
    with open(os.path.join(ROOT, name)) as f:
        return f.read()


def dockerfile_settings():
    names = re.findall(r"^ENV\s+([A-Z_]+)=", read("Dockerfile"), re.MULTILINE)
    return sorted(set(names) - INTERNAL_ENV)


def template():
    return ET.parse(os.path.join(ROOT, "unraid-template.xml")).getroot()


def template_variables():
    return [c.get("Target") for c in template().findall("Config") if c.get("Type") == "Variable"]


@pytest.mark.parametrize("name", dockerfile_settings())
class TestSettingsDocumented:
    def test_in_readme(self, name):
        assert f"`{name}`" in read("README.md"), f"{name} is not documented in README.md"

    def test_in_env_example(self, name):
        assert re.search(rf"^#?\s*{name}=", read(".env.example"), re.MULTILINE), \
            f"{name} is missing from .env.example"

    def test_used_by_entrypoint(self, name):
        assert name in read("docker-entrypoint.sh"), f"{name} is set but never read"


@pytest.mark.parametrize("name", template_variables())
def test_template_variable_is_real(name):
    assert name in read("docker-entrypoint.sh"), f"Template sets {name}, which the entrypoint ignores"
    assert f"`{name}`" in read("README.md"), f"Template variable {name} is not documented"


class TestUnraidTemplate:
    """Community Applications requires these to be present and sensible."""

    @pytest.mark.parametrize("tag", [
        "Name", "Repository", "Registry", "Support", "Project", "Overview",
        "Category", "WebUI", "TemplateURL", "Icon", "Changes",
    ])
    def test_required_fields(self, tag):
        element = template().find(tag)
        assert element is not None and (element.text or "").strip(), f"<{tag}> is empty"

    def test_support_is_forum_thread(self):
        assert template().findtext("Support").startswith("https://forums.unraid.net/topic/")

    def test_webui_matches_status_port(self):
        assert template().findtext("WebUI") == "http://[IP]:[PORT:8001]/"
        ports = {c.get("Target") for c in template().findall("Config") if c.get("Type") == "Port"}
        assert "8001" in ports

    def test_template_url_points_at_main(self):
        assert template().findtext("TemplateURL") == \
            "https://raw.githubusercontent.com/islamdiaa/dropbox-docker/main/unraid-template.xml"

    def test_changes_lists_latest_release(self):
        latest = re.search(r"^## (\d+\.\d+\.\d+) ", read("CHANGELOG.md"), re.MULTILINE).group(1)
        assert latest in template().findtext("Changes")


def test_changelog_versions_are_semver_and_descending():
    versions = re.findall(r"^## (\S+) — \d{4}-\d{2}-\d{2}$", read("CHANGELOG.md"), re.MULTILINE)
    assert versions, "CHANGELOG.md has no '## X.Y.Z — YYYY-MM-DD' headings"
    parsed = [tuple(int(p) for p in v.split(".")) for v in versions]
    assert all(len(p) == 3 for p in parsed)
    assert parsed == sorted(parsed, reverse=True)


def test_base_image_packages_are_upgraded():
    # Ubuntu ships security fixes before it rebuilds the base image; without
    # an upgrade the scan failed on apt 2.8.3 (CVE-2026-109518) for days.
    # Only the final stage ships; build stages don't need the upgrade
    final_stage = read("Dockerfile").split("\nFROM ")[-1]
    run = final_stage.split("\nRUN apt-get update", 1)[1].split("\n\n", 1)[0]
    assert "apt-get upgrade -y" in run


def test_monthly_rebuild_checks_every_image_input():
    # The monthly rebuild moves `latest` and `stable` only when nothing that
    # goes into the image changed since the last release. A file the
    # Dockerfile copies but the check doesn't list could ship unreleased.
    check = re.search(r'git diff --quiet "v\$released" HEAD -- ([^;]+);', read(".github/workflows/ci.yml"))
    assert check, "the monthly rebuild's check was not found in ci.yml"
    checked = set(check.group(1).split())
    copied = set()
    for line in re.findall(r"^COPY\s+(.+)$", read("Dockerfile"), re.MULTILINE):
        if "--from=" in line:
            continue
        args = [a for a in line.split() if not a.startswith("--")]
        copied.update(a.rstrip("/") for a in args[:-1])
    assert "Dockerfile" in checked
    assert copied, "no COPY sources found in the Dockerfile"
    assert copied <= checked, f"not checked by the monthly rebuild: {sorted(copied - checked)}"



def test_monthly_rebuild_reports_the_release_version():
    # A monthly rebuild that moves `latest` carries the release's code, so
    # its first log line must say e.g. 1.6.3, not the build date.
    ci = read(".github/workflows/ci.yml")
    block = re.search(r'\n(\s*image_version="\$version"\n.*?\n\s*fi)\n', ci, re.DOTALL)
    assert block, "the image version choice was not found in ci.yml"
    cases = [
        ({"version": "1.7.0", "rebuild_minor": "", "released": ""}, "1.7.0"),
        ({"version": "", "rebuild_minor": "1.6", "released": "1.6.3"}, "1.6.3"),
        ({"version": "", "rebuild_minor": "", "released": "1.6.3"}, ""),
    ]
    for env, expected in cases:
        script = "\n".join(f"{k}={v!r}" for k, v in env.items())
        script += "\n" + block.group(1) + '\nprintf %s "$image_version"'
        out = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
        assert out.stdout == expected, f"{env}: got {out.stdout!r}, expected {expected!r}"
    build_arg = re.search(r"^\s*VERSION=\$\{\{ (.+?) \}\}$", ci, re.MULTILINE)
    assert build_arg and build_arg.group(1).startswith("steps.release.outputs.image_version ||")

def test_exposed_ports_documented():
    for port in re.findall(r"^EXPOSE (\d+)", read("Dockerfile"), re.MULTILINE):
        assert port in read("README.md")
