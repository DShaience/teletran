from pathlib import Path

from typer.testing import CliRunner

from teletran.cli import app

runner = CliRunner()


def test_init_scaffolds_repo(tmp_path: Path) -> None:
    result = runner.invoke(app, ["init", "--path", str(tmp_path), "--product-name", "Widget"])

    assert result.exit_code == 0
    assert (tmp_path / "poc-mas.yaml").exists()
    assert (tmp_path / "poc-results" / "ledger").is_dir()
    assert (tmp_path / "poc-results" / "collector.log").exists()


def test_init_creates_target_directory_if_missing(tmp_path: Path) -> None:
    target = tmp_path / "does" / "not" / "exist" / "yet"

    result = runner.invoke(app, ["init", "--path", str(target), "--product-name", "Widget"])

    assert result.exit_code == 0
    assert (target / "poc-mas.yaml").exists()


def test_init_does_not_overwrite_existing_config(tmp_path: Path) -> None:
    config_path = tmp_path / "poc-mas.yaml"
    config_path.write_text("product_name: Existing\n", encoding="utf-8")

    result = runner.invoke(app, ["init", "--path", str(tmp_path), "--product-name", "Widget"])

    assert result.exit_code == 0
    assert "already exists" in result.stdout
    assert config_path.read_text(encoding="utf-8") == "product_name: Existing\n"


def test_serve_reports_not_implemented() -> None:
    result = runner.invoke(app, ["serve"])

    assert result.exit_code == 1


def test_collect_without_config_errors(tmp_path: Path) -> None:
    result = runner.invoke(app, ["collect", "--path", str(tmp_path)])

    assert result.exit_code == 1
    assert "poc-mas.yaml" in result.stdout
