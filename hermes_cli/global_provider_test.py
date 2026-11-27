from hermes_cli.web_models import CustomEndpointUpdate
from hermes_cli.web_routers import config_env


def test_global_provider_scope_writes_provider_and_key_to_managed_files(monkeypatch):
    written = {}
    monkeypatch.setattr(config_env, "load_managed_config", lambda **_: {})
    monkeypatch.setattr(config_env, "load_managed_env", lambda **_: {})
    monkeypatch.setattr(config_env, "write_managed_files", lambda config, env: written.update(config=config, env=env))

    result = config_env._write_global_custom_endpoint(CustomEndpointUpdate(
        id="autodl", name="AutoDL", base_url="https://auto.example/v1", model="qwen",
        models=["qwen", "llama"], discover_models=False, make_default=True, api_key="secret",
    ))

    assert result["providers"]["autodl"]["models"] == ["qwen", "llama"]
    assert result["providers"]["autodl"]["discover_models"] is False
    assert result["providers"]["autodl"]["key_env"]
    assert written["env"][result["providers"]["autodl"]["key_env"]] == "secret"
    assert "model" not in result
