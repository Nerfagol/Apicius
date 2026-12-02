import subprocess
import tarfile
from io import BytesIO
from pathlib import Path


def test_posix_shell_scripts_are_packaged_with_lf_line_endings():
    repository = Path(__file__).resolve().parents[1]
    shell_scripts = sorted((repository / "scripts").rglob("*.sh"))
    archive_bytes = subprocess.check_output(
        [
            "git",
            "archive",
            "--worktree-attributes",
            "--format=tar",
            "HEAD",
            "scripts",
        ],
        cwd=repository,
    )

    assert shell_scripts
    with tarfile.open(fileobj=BytesIO(archive_bytes)) as release_archive:
        for script in shell_scripts:
            relative_path = script.relative_to(repository).as_posix()
            attributes = subprocess.run(
                ["git", "check-attr", "eol", "--", relative_path],
                cwd=repository,
                check=True,
                capture_output=True,
                text=True,
            )
            packaged_script = release_archive.extractfile(relative_path)

            assert attributes.stdout.strip().endswith("eol: lf"), relative_path
            assert packaged_script is not None
            assert b"\r\n" not in packaged_script.read(), relative_path
