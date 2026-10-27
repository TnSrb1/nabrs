"""File name length rule (owner 26.10.2026): basename ≤ 63 characters, characters, not bytes.

The expectations are literals from the fact (names from docs/audits/, the tree of commit 2e458efd).
Counter-fact: the tree 2e458efd (web upload, name 341 bytes) turns red on check.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scripts import filenames

ROOT = Path(__file__).resolve().parents[1]
COUNTERFACT_COMMIT = "2e458efdb0bc3e744cb693d03b12ada2d0ac26b5"

# Five violators on main 26.10 → folded names (literals, not a recount).
FOLDED = {
    "nab.rs _ TenderSRB_ независимый стратегический анализ и направления развития.docx": (
        "nab.rs _ TenderSRB_ независимый стратегический ан~93e4e73c.docx"
    ),
    "nab.rs_ механика RFQ-пилота, рынок остатков и стратегия SIMMA.md": (
        "nab.rs_ механика RFQ-пилота, рынок остатков и страт~67ab49a0.md"
    ),
    "Технический план реализации RFQ и marketplace остатков для nab.rs.md": (
        "Технический план реализации RFQ и marketplace остат~ba9f4d83.md"
    ),
    "Углубленный аудит плана развития nab.rs_ что улучшить, чтобы повысить шансы на результат.docx": (
        "Углубленный аудит плана развития nab.rs_ что улуч~424cf80f.docx"
    ),
    "Углубленный аудит плана развития nab.rs_ что улучшить, чтобы повысить шансы на результат.md": (
        "Углубленный аудит плана развития nab.rs_ что улучши~f8d946cf.md"
    ),
}


def _git(*args: str, cwd: Path = ROOT) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


def test_limit_is_63() -> None:
    assert filenames.MAX_NAME_CHARS == 63


def test_boundary_counts_characters_not_bytes() -> None:
    # 63 Cyrillic characters = 126 bytes: passes, because we count characters.
    assert filenames.find_violations(["docs/" + "ж" * 63], {}) == []
    assert len(filenames.find_violations(["docs/" + "ж" * 64], {})) == 1


def test_boundary_with_extension() -> None:
    assert filenames.find_violations(["docs/" + "ж" * 60 + ".md"], {}) == []
    assert len(filenames.find_violations(["docs/" + "ж" * 61 + ".md"], {})) == 1


def test_fold_literals_for_five_audits() -> None:
    for original, folded in FOLDED.items():
        assert filenames.fold_name(original) == folded
        assert len(folded) == 63


def test_fold_is_short_and_keeps_extension() -> None:
    name = "а" * 200 + ".docx"
    folded = filenames.fold_name(name)
    assert len(folded) == 63
    assert folded.endswith(".docx")
    assert folded == filenames.fold_name(name)  # deterministic


def test_fold_restore_roundtrip() -> None:
    for original, folded in FOLDED.items():
        manifest = {f"docs/audits/{folded}": original}
        assert filenames.original_name(manifest, f"docs/audits/{folded}") == original


def test_restore_without_manifest_returns_name() -> None:
    assert filenames.original_name({}, "docs/x/short.md") == "short.md"


def test_real_tree_is_clean() -> None:
    paths = filenames.git_ls_files(ROOT)
    assert filenames.find_violations(paths, filenames.read_manifest(ROOT)) == []


def test_counterfact_commit_2e458efd_is_red() -> None:
    if subprocess.run(
        ["git", "cat-file", "-e", COUNTERFACT_COMMIT], cwd=ROOT, capture_output=True
    ).returncode:
        pytest.skip("коммит 2e458efd недоступен (shallow clone)")
    paths = [
        p
        for p in _git("ls-tree", "-r", "-z", "--name-only", COUNTERFACT_COMMIT).split(
            "\0"
        )
        if p
    ]
    violations = filenames.find_violations(paths, {})
    assert len(violations) == 5
    # The name "Uglublennyi audit…md" (Cyrillic title) in 2e458efd was duplicated: 192 characters, 341 bytes - what broke the auto-deploy.
    assert any("192 зн." in v and "Углубленный аудит" in v for v in violations)


def test_export_writes_original_name(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    _git("init", "-q", cwd=repo)
    original = "ж" * 70 + ".md"
    (repo / "docs" / original).write_text("тело", encoding="utf-8")
    _git("add", "-A", cwd=repo)

    assert filenames.main(["fold", str(repo / "docs" / original)], root=repo) == 0
    folded = filenames.fold_name(original)
    assert (repo / "docs" / folded).is_file()
    assert not (repo / "docs" / original).exists()
    assert filenames.read_manifest(repo) == {f"docs/{folded}": original}

    out = tmp_path / "outbox"
    assert (
        filenames.main(
            ["export", str(repo / "docs" / folded), "--to", str(out)], root=repo
        )
        == 0
    )
    assert (out / original).read_text(encoding="utf-8") == "тело"


def test_export_refuses_name_over_fs_limit(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    _git("init", "-q", cwd=repo)
    (repo / "docs" / "short.md").write_text("x", encoding="utf-8")
    too_long = "а" * 200 + ".md"  # 404 bytes > 255
    (repo / "docs" / "FILENAMES.tsv").write_text(
        f"docs/short.md\t{too_long}\n", encoding="utf-8"
    )
    _git("add", "-A", cwd=repo)

    out = tmp_path / "outbox"
    assert (
        filenames.main(
            ["export", str(repo / "docs" / "short.md"), "--to", str(out)], root=repo
        )
        == 2
    )
    assert "ФС не примет" in capsys.readouterr().err
    assert not any(out.iterdir())


def test_short_name_is_not_touched(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    _git("init", "-q", cwd=repo)
    (repo / "docs" / "short.md").write_text("x", encoding="utf-8")
    _git("add", "-A", cwd=repo)

    assert filenames.main(["fold", str(repo / "docs" / "short.md")], root=repo) == 0
    assert (repo / "docs" / "short.md").is_file()


# --- Review 26.10: directories folded without a manifest, broken TSV, path traversal ---


def test_dir_component_over_63_is_violation() -> None:
    # Web upload as a directory: a long path component, not a basename. Previously not caught.
    violations = filenames.find_violations(["docs/" + "д" * 64 + "/a.md"], {})
    assert len(violations) == 1
    assert "каталог" in violations[0] and "64 зн." in violations[0]


def test_dir_component_63_is_not_violation() -> None:
    assert filenames.find_violations(["docs/" + "д" * 63 + "/a.md"], {}) == []


def test_folded_name_without_manifest_is_violation() -> None:
    assert len(filenames.find_violations(["docs/x~deadbeef.md"], {})) == 1
    assert (
        filenames.find_violations(
            ["docs/x~deadbeef.md"], {"docs/x~deadbeef.md": "x.md"}
        )
        == []
    )


def test_bad_manifest_line_reports_line_number(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    _git("init", "-q", cwd=repo)
    (repo / "docs" / "FILENAMES.tsv").write_text(
        "docs/a.md\tb.md\nбез табуляции\n", encoding="utf-8"
    )
    with pytest.raises(SystemExit, match=r"FILENAMES\.tsv:2"):
        filenames.main(["check"], root=repo)


@pytest.mark.parametrize(
    "original", ["../evil.md", "sub/x.md", "..\\evil.md", ".", "..", "", "a\x00b.md"]
)
def test_export_refuses_unsafe_original_name(tmp_path: Path, original: str) -> None:
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    _git("init", "-q", cwd=repo)
    (repo / "docs" / "short.md").write_text("x", encoding="utf-8")
    (repo / "docs" / "FILENAMES.tsv").write_text(
        f"docs/short.md\t{original}\n", encoding="utf-8"
    )
    _git("add", "-A", cwd=repo)

    out = tmp_path / "outbox"
    with pytest.raises(SystemExit):
        filenames.main(
            ["export", str(repo / "docs" / "short.md"), "--to", str(out)], root=repo
        )
    assert not (tmp_path / "evil.md").exists()
    assert not out.exists() or not any(out.iterdir())


def test_fold_refuses_long_directory(tmp_path: Path) -> None:
    # A directory is not folded: a long file name inside a long directory - a refusal, without git mv.
    repo = tmp_path / "repo"
    long_dir = repo / "docs" / ("д" * 64)
    long_dir.mkdir(parents=True)
    _git("init", "-q", cwd=repo)
    original = "ж" * 70 + ".md"
    (long_dir / original).write_text("x", encoding="utf-8")
    _git("add", "-A", cwd=repo)

    assert filenames.main(["fold", str(long_dir / original)], root=repo) == 1
    assert (long_dir / original).is_file()
