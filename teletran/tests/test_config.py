from pathlib import Path

from teletran.config import ProductConfig, load_config, save_config


def test_round_trip(tmp_path: Path) -> None:
    config = ProductConfig(product_name="Test Product")
    path = tmp_path / "poc-mas.yaml"
    save_config(config, path)

    loaded = load_config(path)

    assert loaded.product_name == "Test Product"
    assert loaded.base_branch == "main"
    assert loaded.rubric_weights["impact"] == 1.5


def test_context_docs_and_source_token_env_round_trip(tmp_path: Path) -> None:
    config = ProductConfig(
        product_name="Test Product",
        context_docs=["docs/strategy.prd"],
        sources={"github": {"token_env": "GITHUB_TOKEN"}},
    )
    path = tmp_path / "poc-mas.yaml"
    save_config(config, path)

    loaded = load_config(path)

    assert loaded.context_docs == ["docs/strategy.prd"]
    assert loaded.sources["github"].token_env == "GITHUB_TOKEN"
